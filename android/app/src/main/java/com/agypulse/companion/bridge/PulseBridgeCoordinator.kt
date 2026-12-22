package com.agypulse.companion.bridge

import android.os.Build
import com.agypulse.companion.BuildConfig
import com.agypulse.companion.action.ActionExecutionContext
import com.agypulse.companion.action.ActionRegistry
import com.agypulse.companion.action.ActionResult
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.data.SettingsRepository
import com.agypulse.companion.data.db.ActivityLogDao
import com.agypulse.companion.data.db.ActivityLogEntity
import com.agypulse.companion.data.db.ChatMessageDao
import com.agypulse.companion.data.db.ChatMessageEntity
import com.agypulse.companion.data.db.ChatOutboxDao
import com.agypulse.companion.data.db.ChatOutboxEntity
import com.agypulse.companion.data.db.QueuedEventDao
import com.agypulse.companion.data.db.QueuedEventEntity
import com.agypulse.companion.protocol.ChatAttachmentPayload
import com.agypulse.companion.protocol.DeviceContextSnapshot
import com.agypulse.companion.protocol.IncomingCommand
import com.agypulse.companion.protocol.IncomingServerFrame
import com.agypulse.companion.protocol.ProtocolCodec
import com.agypulse.companion.protocol.PulseJson
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

enum class ApprovalSendOutcome {
    SENT,
    ALREADY_RESOLVED,
    ALREADY_IN_FLIGHT,
    OFFLINE,
}

class PulseBridgeCoordinator(
    private val settingsRepository: SettingsRepository,
    private val queuedEventDao: QueuedEventDao,
    private val activityLogDao: ActivityLogDao,
    private val chatMessageDao: ChatMessageDao,
    private val chatOutboxDao: ChatOutboxDao,
    val actionRegistry: ActionRegistry,
    private val actionContextProvider: () -> ActionExecutionContext,
    private val onChatNotification: (title: String, body: String) -> Unit = { _, _ -> },
    private val onApprovalNotification: (IncomingServerFrame.ApprovalRequestFrame) -> Unit = { _ -> },
    private val onCancelApprovalNotification: (approvalId: String) -> Unit = { _ -> },
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val flushMutex = Mutex()
    private val chatFlushMutex = Mutex()
    private val running = AtomicBoolean(false)
    private val appInForeground = AtomicBoolean(false)
    private val typingSeq = AtomicLong(0L)
    private val inFlightEventIds = ConcurrentHashMap.newKeySet<String>()
    private val inFlightChatIds = ConcurrentHashMap.newKeySet<String>()
    private val inFlightApprovalIds = ConcurrentHashMap.newKeySet<String>()

    private val okHttpClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(12, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(25, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    @Volatile
    private var activeSocket: WebSocket? = null

    @Volatile
    private var handshakeComplete: Boolean = false

    private var reconnectJob: Job? = null
    private var heartbeatJob: Job? = null
    private var cancelResetJob: Job? = null
    private var reconnectAttempt: Int = 0

    private val _state = MutableStateFlow(BridgeRuntimeState())
    val state: StateFlow<BridgeRuntimeState> = _state.asStateFlow()

    fun setAppForeground(inForeground: Boolean) {
        appInForeground.set(inForeground)
    }

    fun updateListenerState(connected: Boolean) {
        _state.update { it.copy(listenerConnected = connected) }
    }

    fun updateAccessibilityState(connected: Boolean) {
        _state.update { it.copy(accessibilityConnected = connected) }
    }

    fun start() {
        if (!running.compareAndSet(false, true)) return
        reconnectAttempt = 0
        openConnection()
    }

    fun stop() {
        running.set(false)
        reconnectJob?.cancel()
        reconnectJob = null
        heartbeatJob?.cancel()
        heartbeatJob = null
        cancelResetJob?.cancel()
        cancelResetJob = null
        handshakeComplete = false
        inFlightEventIds.clear()
        inFlightChatIds.clear()
        val ws = activeSocket
        activeSocket = null
        ws?.close(1000, "Stopped by user")
        _state.update {
            it.copy(
                status = ConnectionStatus.STOPPED,
                sessionId = "",
                reconnectAttempt = 0,
                typing = TypingIndicatorState(),
                quietHours = it.quietHours.copy(saving = false),
            )
        }
    }

    fun reconnectNow() {
        if (!running.get()) {
            start()
            return
        }
        reconnectJob?.cancel()
        heartbeatJob?.cancel()
        cancelResetJob?.cancel()
        cancelResetJob = null
        handshakeComplete = false
        inFlightEventIds.clear()
        inFlightChatIds.clear()
        activeSocket?.close(1000, "Manual reconnect")
        activeSocket = null
        reconnectAttempt = 0
        openConnection()
    }

    fun enqueueEvent(
        kind: String,
        dedupeKey: String,
        priority: String,
        data: JsonObject,
        logTitle: String,
        logDetail: String,
    ) {
        scope.launch {
            val now = System.currentTimeMillis()
            val eventId = "and_${now}_${UUID.randomUUID().toString().take(6)}"
            val inserted = queuedEventDao.enqueue(
                QueuedEventEntity(
                    eventId = eventId,
                    kind = kind,
                    dedupeKey = dedupeKey,
                    priority = priority,
                    dataJson = data.toString(),
                    createdAtMs = now,
                ),
            )
            if (inserted == -1L) {
                return@launch
            }
            queuedEventDao.pruneOlderThan(now - 24L * 3600L * 1000L)
            queuedEventDao.trimToMax(500)

            activityLogDao.insert(
                ActivityLogEntity(
                    timestampMs = now,
                    direction = "outbound",
                    kind = kind,
                    title = logTitle,
                    detail = "$logDetail [$eventId]".trim(),
                    status = "queued",
                ),
            )
            activityLogDao.trimToMax(300)

            flushQueue()
        }
    }

    fun sendChatMessage(text: String, attachments: List<ChatAttachmentPayload> = emptyList()) {
        val cleanText = text.trim()
        if (cleanText.isEmpty() && attachments.isEmpty()) return

        scope.launch {
            val now = System.currentTimeMillis()
            val clientMsgId = "cmsg_${now}_${UUID.randomUUID().toString().take(6)}"
            val attSummary = attachments.joinToString(" · ") { att ->
                val kb = ((att.sizeBytes + 1023L) / 1024L).coerceAtLeast(1L)
                val icon = if (att.mimeType.startsWith("image/")) "🖼️" else "📎"
                "$icon ${att.filename} (${kb}KB)"
            }
            val attJson = PulseJson.encodeToString(
                ListSerializer(ChatAttachmentPayload.serializer()),
                attachments,
            )

            chatMessageDao.insertIgnore(
                ChatMessageEntity(
                    localKey = clientMsgId,
                    role = "user",
                    source = "android_chat",
                    text = cleanText.ifEmpty { "(첨부파일 ${attachments.size}개)" },
                    attachmentSummary = attSummary,
                    status = "pending",
                    timestampMs = now,
                ),
            )
            chatMessageDao.trimToMax(500)

            chatOutboxDao.enqueue(
                ChatOutboxEntity(
                    clientMsgId = clientMsgId,
                    text = cleanText,
                    attachmentsJson = attJson,
                    createdAtMs = now,
                ),
            )

            flushChatOutbox()
        }
    }

    fun launchAsyncTask(onFinally: () -> Unit = {}, block: suspend () -> Unit) {
        scope.launch {
            try {
                block()
            } finally {
                onFinally()
            }
        }
    }

    fun sendApprovalDecision(approvalId: String, approved: Boolean, always: Boolean = false) {
        scope.launch {
            val outcome = submitApprovalDecision(
                approvalId = approvalId,
                approved = approved,
                always = always,
                waitForReconnectMs = 0L,
            )
            if (outcome == ApprovalSendOutcome.OFFLINE) {
                chatMessageDao.insertIgnore(
                    ChatMessageEntity(
                        localKey = "sys_appr_offline_${System.currentTimeMillis()}",
                        role = "system",
                        source = "system",
                        text = "⚠️ 현재 데몬과 연결되어 있지 않아 승인 결정을 전송할 수 없습니다.",
                        status = "delivered",
                        timestampMs = System.currentTimeMillis(),
                    ),
                )
            }
        }
    }

    suspend fun submitApprovalDecision(
        approvalId: String,
        approved: Boolean,
        always: Boolean = false,
        waitForReconnectMs: Long = 0L,
        onWaitingForReconnect: (() -> Unit)? = null,
    ): ApprovalSendOutcome {
        val cleanId = approvalId.trim()
        if (cleanId.isEmpty()) return ApprovalSendOutcome.ALREADY_RESOLVED
        if (!inFlightApprovalIds.add(cleanId)) {
            return ApprovalSendOutcome.ALREADY_IN_FLIGHT
        }
        try {
            val existing = chatMessageDao.findByApprovalId(cleanId)
            if (existing != null && existing.status != "approval_pending") {
                onCancelApprovalNotification(cleanId)
                return ApprovalSendOutcome.ALREADY_RESOLVED
            }

            if (trySendApprovalNow(cleanId, approved, always)) {
                markOptimisticApprovalSent(cleanId, approved, always)
                return ApprovalSendOutcome.SENT
            }

            if (waitForReconnectMs > 0L) {
                onWaitingForReconnect?.invoke()
                ensureConnectingForQuickAction()
                withTimeoutOrNull(waitForReconnectMs) {
                    state.first { it.status == ConnectionStatus.CONNECTED }
                }

                val afterWait = chatMessageDao.findByApprovalId(cleanId)
                if (afterWait != null && afterWait.status != "approval_pending") {
                    onCancelApprovalNotification(cleanId)
                    return ApprovalSendOutcome.ALREADY_RESOLVED
                }

                if (trySendApprovalNow(cleanId, approved, always)) {
                    markOptimisticApprovalSent(cleanId, approved, always)
                    return ApprovalSendOutcome.SENT
                }
            }

            return ApprovalSendOutcome.OFFLINE
        } finally {
            inFlightApprovalIds.remove(cleanId)
        }
    }

    private fun trySendApprovalNow(approvalId: String, approved: Boolean, always: Boolean): Boolean {
        val ws = activeSocket ?: return false
        if (!handshakeComplete) return false
        return ws.send(ProtocolCodec.encodeApprovalDecision(approvalId, approved, always))
    }

    private suspend fun markOptimisticApprovalSent(approvalId: String, approved: Boolean, always: Boolean) {
        val pendingReason = when {
            approved && always -> "항상 허용 요청 전송됨…"
            approved -> "승인 요청 전송됨…"
            else -> "거절 요청 전송됨…"
        }
        chatMessageDao.resolveApprovalIfPending(
            approvalId = approvalId,
            status = if (approved) "approved" else "rejected",
            reason = pendingReason,
        )
        onCancelApprovalNotification(approvalId)
    }

    private fun ensureConnectingForQuickAction() {
        val currentStatus = state.value.status
        if (!running.get()) {
            if (settingsRepository.current.bridgeEnabled) {
                start()
            }
            return
        }
        if (currentStatus == ConnectionStatus.RECONNECTING || currentStatus == ConnectionStatus.ERROR) {
            reconnectNow()
        }
    }

    fun pushProactivePreference(enabled: Boolean) {
        val ws = activeSocket ?: return
        if (!handshakeComplete) return
        ws.send(ProtocolCodec.encodeChatPrefs(enabled))
    }

    fun cancelActiveTurn(reason: String = "user_requested"): Boolean {
        val ws = activeSocket
        if (ws == null || !handshakeComplete) {
            cancelResetJob?.cancel()
            cancelResetJob = null
            _state.update { it.copy(typing = TypingIndicatorState()) }
            return false
        }
        if (_state.value.typing.cancelling) {
            return false
        }
        val seqAtCancel = typingSeq.incrementAndGet()
        _state.update {
            it.copy(
                typing = TypingIndicatorState(
                    active = true,
                    label = "중지 중…",
                    cancelling = true,
                ),
            )
        }
        val sent = ws.send(ProtocolCodec.encodeChatCancel(reason))
        if (!sent) {
            cancelResetJob?.cancel()
            cancelResetJob = null
            _state.update { it.copy(typing = TypingIndicatorState()) }
            return false
        }
        cancelResetJob?.cancel()
        cancelResetJob = scope.launch {
            delay(8_000L)
            if (typingSeq.get() == seqAtCancel) {
                _state.update { cur ->
                    if (cur.typing.cancelling) {
                        cur.copy(typing = TypingIndicatorState())
                    } else {
                        cur
                    }
                }
            }
        }
        return true
    }

    fun requestDaemonPrefs(): Boolean {
        val ws = activeSocket ?: return false
        if (!handshakeComplete) return false
        return ws.send(ProtocolCodec.encodeDaemonPrefsGet())
    }

    fun updateDaemonQuietHours(
        enabled: Boolean,
        start: String,
        end: String,
        mode: String,
    ): Boolean {
        val ws = activeSocket
        if (ws == null || !handshakeComplete) {
            _state.update {
                it.copy(
                    quietHours = it.quietHours.copy(
                        saving = false,
                        lastError = "데몬과 연결되어 있지 않아 설정을 변경할 수 없습니다.",
                    ),
                )
            }
            return false
        }
        _state.update {
            it.copy(
                quietHours = it.quietHours.copy(
                    enabled = enabled,
                    start = start,
                    end = end,
                    mode = mode,
                    saving = true,
                    lastError = "",
                ),
            )
        }
        val sent = ws.send(
            ProtocolCodec.encodeDaemonPrefsSet(
                enabled = enabled,
                start = start,
                end = end,
                mode = mode,
            ),
        )
        if (!sent) {
            _state.update {
                it.copy(
                    quietHours = it.quietHours.copy(
                        saving = false,
                        lastError = "데몬으로 방해 금지 설정을 전송하지 못했습니다.",
                    ),
                )
            }
        }
        return sent
    }

    fun pushContext(snapshot: DeviceContextSnapshot) {
        val ws = activeSocket ?: return
        if (!handshakeComplete) return
        val deviceId = settingsRepository.current.deviceId
        val frame = ProtocolCodec.encodeContext(
            deviceId = deviceId,
            timestampMs = System.currentTimeMillis(),
            context = snapshot,
        )
        ws.send(frame)
    }

    fun flushQueueAsync() {
        scope.launch {
            flushQueue()
            flushChatOutbox()
        }
    }

    suspend fun testHealthCheck(settings: BridgeSettings): Result<String> = withContext(Dispatchers.IO) {
        runCatching {
            val url = settings.healthCheckUrl()
            val req = Request.Builder()
                .url(url)
                .get()
                .build()
            okHttpClient.newCall(req).execute().use { resp ->
                val body = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    error("HTTP ${resp.code}: $body")
                }
                "HTTP ${resp.code} OK ($url) — $body"
            }
        }
    }

    private fun openConnection() {
        if (!running.get()) return
        val cfg = settingsRepository.current
        val wsUrl = cfg.normalizedWebSocketUrl()
        if (wsUrl.isBlank()) {
            _state.update {
                it.copy(
                    status = ConnectionStatus.ERROR,
                    lastError = "서버 WebSocket URL이 비어 있습니다.",
                )
            }
            return
        }

        _state.update {
            it.copy(
                status = if (reconnectAttempt == 0) ConnectionStatus.CONNECTING else ConnectionStatus.RECONNECTING,
                reconnectAttempt = reconnectAttempt,
            )
        }

        val reqBuilder = Request.Builder().url(wsUrl)
        if (cfg.authToken.isNotBlank()) {
            reqBuilder.header("Authorization", "Bearer ${cfg.authToken.trim()}")
        }

        val req = try {
            reqBuilder.build()
        } catch (e: Exception) {
            _state.update {
                it.copy(
                    status = ConnectionStatus.ERROR,
                    lastError = "잘못된 URL: ${e.message}",
                )
            }
            return
        }

        activeSocket = okHttpClient.newWebSocket(
            req,
            object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    if (webSocket !== activeSocket) {
                        webSocket.close(1000, "Stale socket")
                        return
                    }
                    sendHello(webSocket)
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    if (webSocket !== activeSocket) return
                    handleIncomingText(webSocket, text)
                }

                override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                    webSocket.close(code, reason)
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    if (webSocket !== activeSocket) return
                    onDisconnected("연결 종료 ($code ${reason.ifBlank { "" }})".trim())
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    if (webSocket !== activeSocket) return
                    val httpInfo = response?.let { "HTTP ${it.code} " }.orEmpty()
                    onDisconnected("$httpInfo${t.message ?: t::class.java.simpleName}".trim())
                }
            },
        )
    }

    private fun sendHello(webSocket: WebSocket) {
        val cfg = settingsRepository.current
        val frame = ProtocolCodec.encodeHello(
            deviceId = cfg.deviceId,
            deviceName = cfg.deviceName,
            model = Build.MODEL ?: "",
            androidVersion = Build.VERSION.RELEASE ?: "",
            sdkInt = Build.VERSION.SDK_INT,
            appVersion = BuildConfig.VERSION_NAME,
            sensors = listOf("notification", "device_state", "chat", "accessibility"),
            capabilities = actionRegistry.capabilities(),
            receiveProactive = cfg.receiveProactiveAlerts,
        )
        webSocket.send(frame)
    }

    private fun handleIncomingText(webSocket: WebSocket, raw: String) {
        val frame = runCatching { ProtocolCodec.decodeServerFrame(raw) }.getOrNull() ?: return
        when (frame) {
            is IncomingServerFrame.HelloAck -> {
                handshakeComplete = true
                reconnectAttempt = 0
                val now = System.currentTimeMillis()
                _state.update { cur ->
                    val nextQh = frame.quietHours?.let { qh ->
                        DaemonQuietHoursState(
                            synced = true,
                            enabled = qh.enabled,
                            start = qh.start,
                            end = qh.end,
                            mode = qh.mode,
                            timezone = qh.timezone,
                            activeNow = qh.activeNow,
                            saving = false,
                            lastError = "",
                        )
                    } ?: cur.quietHours.copy(saving = false)
                    cur.copy(
                        status = ConnectionStatus.CONNECTED,
                        sessionId = frame.sessionId,
                        serverVersion = frame.serverVersion,
                        lastError = "",
                        lastConnectedAtMs = now,
                        lastChatSyncRequestedAtMs = now,
                        reconnectAttempt = 0,
                        quietHours = nextQh,
                    )
                }
                startHeartbeat(webSocket, frame.heartbeatIntervalSec.coerceIn(10, 120))
                val cfg = settingsRepository.current
                webSocket.send(
                    ProtocolCodec.encodeChatSync(
                        afterSeq = cfg.lastSyncedChatSeq,
                        includeProactive = cfg.receiveProactiveAlerts,
                    ),
                )
                scope.launch {
                    val ctxSnap = actionContextProvider().deviceStatusProvider.currentSnapshot()
                    pushContext(ctxSnap)
                    flushQueue()
                    flushChatOutbox()
                }
            }

            is IncomingServerFrame.DaemonPrefs -> {
                _state.update { cur ->
                    val qh = frame.quietHours
                    val nextQh = if (qh != null) {
                        DaemonQuietHoursState(
                            synced = true,
                            enabled = qh.enabled,
                            start = qh.start,
                            end = qh.end,
                            mode = qh.mode,
                            timezone = qh.timezone,
                            activeNow = qh.activeNow,
                            saving = false,
                            lastError = if (frame.ok) "" else frame.error.ifBlank { "설정 반영 실패" },
                        )
                    } else {
                        cur.quietHours.copy(
                            saving = false,
                            lastError = if (frame.ok) "" else frame.error.ifBlank { "설정 반영 실패" },
                        )
                    }
                    cur.copy(quietHours = nextQh)
                }
            }

            is IncomingServerFrame.EventAck -> {
                scope.launch {
                    inFlightEventIds.remove(frame.eventId)
                    queuedEventDao.deleteByEventId(frame.eventId)
                    activityLogDao.updateStatusByEventId("notification.posted", frame.eventId, frame.status)
                    activityLogDao.updateStatusByEventId("device.battery", frame.eventId, frame.status)
                    flushQueue()
                }
            }

            is IncomingServerFrame.ChatAck -> {
                scope.launch {
                    inFlightChatIds.remove(frame.clientMsgId)
                    chatOutboxDao.deleteByClientMsgId(frame.clientMsgId)
                    val newStatus = if (frame.status == "rejected") "failed" else "sent"
                    chatMessageDao.markAcked(frame.clientMsgId, newStatus, frame.seq)
                    if (frame.seq > 0L) {
                        settingsRepository.advanceLastSyncedChatSeq(frame.seq)
                    }
                    if (frame.status == "rejected" && frame.error.isNotBlank()) {
                        chatMessageDao.insertIgnore(
                            ChatMessageEntity(
                                localKey = "err_${frame.clientMsgId}",
                                role = "system",
                                source = "system",
                                text = "⚠️ 전송 실패: ${frame.error}",
                                status = "delivered",
                                timestampMs = System.currentTimeMillis(),
                            ),
                        )
                    }
                    flushChatOutbox()
                }
            }

            is IncomingServerFrame.ChatMessage -> {
                scope.launch {
                    val key = frame.clientMsgId?.takeIf { it.isNotBlank() } ?: frame.messageId.ifBlank {
                        "smsg_${frame.seq}_${frame.timestampMs}"
                    }
                    val inserted = chatMessageDao.insertIgnore(
                        ChatMessageEntity(
                            localKey = key,
                            serverSeq = frame.seq,
                            role = if (frame.isProactive) "proactive" else frame.role,
                            source = frame.source,
                            title = frame.title,
                            text = frame.text,
                            status = "delivered",
                            timestampMs = frame.timestampMs,
                        ),
                    )
                    if (frame.seq > 0L) {
                        settingsRepository.advanceLastSyncedChatSeq(frame.seq)
                    }
                    chatMessageDao.trimToMax(500)

                    if (inserted != -1L && frame.role != "user" && !frame.silent && !appInForeground.get()) {
                        val notifTitle = when {
                            frame.title.isNotBlank() -> frame.title
                            frame.isProactive -> "agy-pulse 알림 (${frame.source})"
                            else -> "agy-pulse 응답"
                        }
                        onChatNotification(notifTitle, frame.text.take(240))
                    }
                }
            }

            is IncomingServerFrame.ChatTyping -> {
                cancelResetJob?.cancel()
                cancelResetJob = null
                typingSeq.incrementAndGet()
                _state.update {
                    it.copy(
                        typing = TypingIndicatorState(
                            active = frame.active,
                            label = frame.label.ifBlank { if (frame.active) "생각 중…" else "" },
                            cancelling = false,
                        ),
                    )
                }
            }

            is IncomingServerFrame.ApprovalRequestFrame -> {
                scope.launch {
                    val inserted = chatMessageDao.insertIgnore(
                        ChatMessageEntity(
                            localKey = "approval:${frame.approvalId}",
                            role = "approval",
                            source = frame.turnSource.ifBlank { "system" },
                            title = "도구 실행 승인 요청 (${frame.toolName})",
                            text = frame.summary,
                            status = "approval_pending",
                            approvalId = frame.approvalId,
                            approvalTool = frame.toolName,
                            approvalReason = frame.effectivePolicyReason,
                            approvalRequestReason = frame.requestReason,
                            approvalRuleLabel = if (frame.canAlwaysAllow) frame.allowRuleLabel else "",
                            approvalRuleScope = if (frame.canAlwaysAllow) frame.allowRuleScope else "",
                            timestampMs = frame.timestampMs,
                        ),
                    )
                    if (inserted != -1L && !appInForeground.get()) {
                        onApprovalNotification(frame)
                    }
                }
            }

            is IncomingServerFrame.ApprovalResolvedFrame -> {
                val seqAtEvent = typingSeq.get()
                scope.launch {
                    chatMessageDao.resolveApproval(
                        approvalId = frame.approvalId,
                        status = if (frame.approved) "approved" else "rejected",
                        reason = frame.reason,
                    )
                    onCancelApprovalNotification(frame.approvalId)
                    if (typingSeq.get() == seqAtEvent && chatMessageDao.pendingApprovalCount() == 0) {
                        _state.update {
                            if (it.typing.active && it.typing.label.contains("승인")) {
                                it.copy(typing = TypingIndicatorState())
                            } else {
                                it
                            }
                        }
                    }
                }
            }

            is IncomingServerFrame.Command -> {
                handleCommand(webSocket, frame.command)
            }

            is IncomingServerFrame.Ping -> {
                webSocket.send(ProtocolCodec.encodePong(frame.tsMs))
            }

            is IncomingServerFrame.Pong -> Unit
            is IncomingServerFrame.Unknown -> Unit
        }
    }

    private fun handleCommand(webSocket: WebSocket, command: IncomingCommand) {
        scope.launch {
            val result = actionRegistry.dispatch(command, actionContextProvider())
            val encoded = when (result) {
                is ActionResult.Success -> ProtocolCodec.encodeCommandResult(
                    commandId = command.commandId,
                    ok = true,
                    data = result.data,
                )

                is ActionResult.Failure -> ProtocolCodec.encodeCommandResult(
                    commandId = command.commandId,
                    ok = false,
                    error = result.message,
                    errorCode = result.errorCode,
                )
            }
            webSocket.send(encoded)

            val safeParams = if (command.action == "ui.input_text" && "text" in command.params) {
                JsonObject(command.params.mapValues { (k, v) ->
                    if (k == "text") kotlinx.serialization.json.JsonPrimitive("••••") else v
                })
            } else {
                command.params
            }
            val (status, detail) = when (result) {
                is ActionResult.Success -> "ok" to "params=${safeParams.toString().take(120)}"
                is ActionResult.Failure -> "error" to "${result.errorCode}: ${result.message}"
            }
            activityLogDao.insert(
                ActivityLogEntity(
                    timestampMs = System.currentTimeMillis(),
                    direction = "inbound",
                    kind = "command.${command.action}",
                    title = "원격 명령: ${command.action}",
                    detail = detail.take(220),
                    status = status,
                ),
            )
            activityLogDao.trimToMax(300)
        }
    }

    private suspend fun flushQueue() {
        val ws = activeSocket ?: return
        if (!handshakeComplete) return
        flushMutex.withLock {
            val batch = queuedEventDao.peekBatch(limit = 25)
            val deviceId = settingsRepository.current.deviceId
            for (item in batch) {
                if (!handshakeComplete || activeSocket !== ws) break
                if (!inFlightEventIds.add(item.eventId)) continue
                val dataObj = runCatching { PulseJson.parseToJsonElement(item.dataJson).jsonObject }
                    .getOrNull()
                    ?: JsonObject(emptyMap())
                val frame = ProtocolCodec.encodeEvent(
                    eventId = item.eventId,
                    deviceId = deviceId,
                    timestampMs = item.createdAtMs,
                    kind = item.kind,
                    dedupeKey = item.dedupeKey,
                    priority = item.priority,
                    data = dataObj,
                )
                val sent = ws.send(frame)
                if (!sent) {
                    inFlightEventIds.remove(item.eventId)
                    queuedEventDao.incrementRetry(item.eventId)
                    break
                }
            }
        }
    }

    private suspend fun flushChatOutbox() {
        val ws = activeSocket ?: return
        if (!handshakeComplete) return
        chatFlushMutex.withLock {
            val batch = chatOutboxDao.peekBatch(limit = 15)
            val deviceId = settingsRepository.current.deviceId
            for (item in batch) {
                if (!handshakeComplete || activeSocket !== ws) break
                if (!inFlightChatIds.add(item.clientMsgId)) continue
                val attachments = runCatching {
                    PulseJson.decodeFromString(
                        ListSerializer(ChatAttachmentPayload.serializer()),
                        item.attachmentsJson,
                    )
                }.getOrDefault(emptyList())
                val frame = ProtocolCodec.encodeChatSend(
                    clientMsgId = item.clientMsgId,
                    deviceId = deviceId,
                    text = item.text,
                    attachments = attachments,
                    timestampMs = item.createdAtMs,
                )
                val sent = ws.send(frame)
                if (!sent) {
                    inFlightChatIds.remove(item.clientMsgId)
                    break
                }
            }
        }
    }

    private fun startHeartbeat(webSocket: WebSocket, intervalSec: Int) {
        heartbeatJob?.cancel()
        heartbeatJob = scope.launch {
            while (running.get() && activeSocket === webSocket && handshakeComplete) {
                delay(intervalSec * 1000L)
                if (activeSocket === webSocket && handshakeComplete) {
                    webSocket.send(ProtocolCodec.encodePing(System.currentTimeMillis()))
                }
            }
        }
    }

    private fun onDisconnected(reason: String) {
        handshakeComplete = false
        heartbeatJob?.cancel()
        heartbeatJob = null
        cancelResetJob?.cancel()
        cancelResetJob = null
        inFlightEventIds.clear()
        inFlightChatIds.clear()
        activeSocket = null

        if (!running.get()) {
            _state.update {
                it.copy(
                    status = ConnectionStatus.STOPPED,
                    sessionId = "",
                    typing = TypingIndicatorState(),
                    quietHours = it.quietHours.copy(saving = false),
                )
            }
            return
        }

        reconnectAttempt += 1
        val delaySec = minOf(60L, 1L shl minOf(reconnectAttempt - 1, 6))
        _state.update {
            it.copy(
                status = ConnectionStatus.RECONNECTING,
                sessionId = "",
                lastError = reason,
                reconnectAttempt = reconnectAttempt,
                typing = TypingIndicatorState(),
                quietHours = it.quietHours.copy(saving = false),
            )
        }

        reconnectJob?.cancel()
        reconnectJob = scope.launch {
            delay(delaySec * 1000L)
            if (running.get()) {
                openConnection()
            }
        }
    }
}
