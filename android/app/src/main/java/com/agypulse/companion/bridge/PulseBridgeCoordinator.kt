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
import com.agypulse.companion.data.db.QueuedEventDao
import com.agypulse.companion.data.db.QueuedEventEntity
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
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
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

class PulseBridgeCoordinator(
    private val settingsRepository: SettingsRepository,
    private val queuedEventDao: QueuedEventDao,
    private val activityLogDao: ActivityLogDao,
    val actionRegistry: ActionRegistry,
    private val actionContextProvider: () -> ActionExecutionContext,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val flushMutex = Mutex()
    private val running = AtomicBoolean(false)
    private val inFlightEventIds = ConcurrentHashMap.newKeySet<String>()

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
    private var reconnectAttempt: Int = 0

    private val _state = MutableStateFlow(BridgeRuntimeState())
    val state: StateFlow<BridgeRuntimeState> = _state.asStateFlow()

    fun updateListenerState(connected: Boolean) {
        _state.update { it.copy(listenerConnected = connected) }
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
        handshakeComplete = false
        inFlightEventIds.clear()
        val ws = activeSocket
        activeSocket = null
        ws?.close(1000, "Stopped by user")
        _state.update {
            it.copy(
                status = ConnectionStatus.STOPPED,
                sessionId = "",
                reconnectAttempt = 0,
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
        handshakeComplete = false
        inFlightEventIds.clear()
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
                return@launch // already queued with identical dedupeKey
            }
            // Keep offline queue bounded (max 500 events, max 24h)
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
        scope.launch { flushQueue() }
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
            sensors = listOf("notification", "device_state"),
            capabilities = actionRegistry.capabilities(),
        )
        webSocket.send(frame)
    }

    private fun handleIncomingText(webSocket: WebSocket, raw: String) {
        val frame = runCatching { ProtocolCodec.decodeServerFrame(raw) }.getOrNull() ?: return
        when (frame) {
            is IncomingServerFrame.HelloAck -> {
                handshakeComplete = true
                reconnectAttempt = 0
                _state.update {
                    it.copy(
                        status = ConnectionStatus.CONNECTED,
                        sessionId = frame.sessionId,
                        serverVersion = frame.serverVersion,
                        lastError = "",
                        lastConnectedAtMs = System.currentTimeMillis(),
                        reconnectAttempt = 0,
                    )
                }
                startHeartbeat(webSocket, frame.heartbeatIntervalSec.coerceIn(10, 120))
                scope.launch {
                    val ctxSnap = actionContextProvider().deviceStatusProvider.currentSnapshot()
                    pushContext(ctxSnap)
                    flushQueue()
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

            val (status, detail) = when (result) {
                is ActionResult.Success -> "ok" to "params=${command.params.toString().take(120)}"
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
        inFlightEventIds.clear()
        activeSocket = null

        if (!running.get()) {
            _state.update { it.copy(status = ConnectionStatus.STOPPED, sessionId = "") }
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
