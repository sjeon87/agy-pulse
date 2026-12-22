package com.agypulse.companion.ui

import android.app.Application
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import android.util.Base64
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.agypulse.companion.AgyPulseApp
import com.agypulse.companion.bridge.BridgeRuntimeState
import com.agypulse.companion.bridge.PulseBridgeService
import com.agypulse.companion.data.ActionPolicyMode
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.data.ChatReadPosition
import com.agypulse.companion.data.PackageFilterMode
import com.agypulse.companion.data.db.ActivityLogEntity
import com.agypulse.companion.data.db.ChatMessageEntity
import com.agypulse.companion.protocol.CapabilitySpec
import com.agypulse.companion.protocol.ChatAttachmentPayload
import com.agypulse.companion.protocol.DeviceContextSnapshot
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.io.ByteArrayOutputStream
import kotlin.math.max

data class InstalledAppInfo(
    val packageName: String,
    val label: String,
    val isSystemApp: Boolean,
)

class MainViewModel(application: Application) : AndroidViewModel(application) {
    private val app: AgyPulseApp = application as AgyPulseApp

    val settings: StateFlow<BridgeSettings> = app.settingsRepository.settings
    val bridgeState: StateFlow<BridgeRuntimeState> = app.bridgeCoordinator.state
    val deviceContext: StateFlow<DeviceContextSnapshot> = app.deviceStateMonitor.snapshot

    val queuedCount: StateFlow<Int> = app.database.queuedEventDao()
        .countFlow()
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), 0)

    val activityLogs: StateFlow<List<ActivityLogEntity>> = app.database.activityLogDao()
        .recentFlow(120)
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    val chatMessages: StateFlow<List<ChatMessageEntity>?> = app.database.chatMessageDao()
        .allFlow()
        .stateIn(viewModelScope, SharingStarted.Eagerly, null)

    val pendingApprovalsCount: StateFlow<Int> = app.database.chatMessageDao()
        .pendingApprovalCountFlow()
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), 0)

    val capabilities: List<CapabilitySpec> = app.actionRegistry.capabilities()

    private val _installedApps = MutableStateFlow<List<InstalledAppInfo>>(emptyList())
    val installedApps: StateFlow<List<InstalledAppInfo>> = _installedApps.asStateFlow()

    private val _loadingApps = MutableStateFlow(false)
    val loadingApps: StateFlow<Boolean> = _loadingApps.asStateFlow()

    private val _healthTestStatus = MutableStateFlow<String?>(null)
    val healthTestStatus: StateFlow<String?> = _healthTestStatus.asStateFlow()

    private val _pendingAttachments = MutableStateFlow<List<ChatAttachmentPayload>>(emptyList())
    val pendingAttachments: StateFlow<List<ChatAttachmentPayload>> = _pendingAttachments.asStateFlow()

    private val _attachmentError = MutableStateFlow<String?>(null)
    val attachmentError: StateFlow<String?> = _attachmentError.asStateFlow()

    init {
        loadInstalledApps()
        app.deviceStateMonitor.refresh(forcePush = false)
    }

    fun setAppForeground(inForeground: Boolean) {
        app.bridgeCoordinator.setAppForeground(inForeground)
    }

    fun refreshDeviceContext() {
        app.deviceStateMonitor.refresh(forcePush = false)
    }

    fun sendChatMessage(text: String) {
        val attachments = _pendingAttachments.value
        if (text.trim().isEmpty() && attachments.isEmpty()) return
        _pendingAttachments.value = emptyList()
        _attachmentError.value = null
        app.bridgeCoordinator.sendChatMessage(text, attachments)
    }

    fun cancelActiveTurn() {
        app.bridgeCoordinator.cancelActiveTurn()
    }

    fun decideApproval(approvalId: String, approved: Boolean, always: Boolean = false) {
        app.bridgeCoordinator.sendApprovalDecision(approvalId, approved, always)
    }

    fun currentChatReadPosition(): ChatReadPosition = app.settingsRepository.currentChatReadPosition

    fun saveChatReadPosition(position: ChatReadPosition) {
        app.settingsRepository.saveChatReadPosition(position)
    }

    fun clearChatHistory() {
        app.settingsRepository.clearChatReadPosition()
        viewModelScope.launch(Dispatchers.IO) {
            app.database.chatMessageDao().clearAll()
            app.database.chatOutboxDao().clearAll()
        }
    }

    fun removeAttachment(index: Int) {
        _pendingAttachments.update { list ->
            list.filterIndexed { i, _ -> i != index }
        }
    }

    fun clearAttachmentError() {
        _attachmentError.value = null
    }

    fun addAttachmentsFromUris(uris: List<Uri>) {
        if (uris.isEmpty()) return
        viewModelScope.launch {
            _attachmentError.value = null
            val loaded = withContext(Dispatchers.IO) {
                val results = mutableListOf<ChatAttachmentPayload>()
                for (uri in uris.take(4)) {
                    val item = readAttachmentUri(uri)
                    if (item != null) {
                        results.add(item)
                    }
                }
                results
            }
            if (loaded.isNotEmpty()) {
                _pendingAttachments.update { (it + loaded).take(4) }
            }
        }
    }

    private fun readAttachmentUri(uri: Uri): ChatAttachmentPayload? {
        val resolver = app.contentResolver
        val mime = resolver.getType(uri) ?: "application/octet-stream"
        val filename = queryDisplayName(uri) ?: "attachment_${System.currentTimeMillis()}"
        val rawBytes = runCatching {
            resolver.openInputStream(uri)?.use { it.readBytes() }
        }.getOrNull() ?: run {
            _attachmentError.value = "파일을 읽을 수 없습니다: $filename"
            return null
        }

        val finalBytes: ByteArray
        val finalMime: String
        val finalName: String
        if (mime.startsWith("image/") && rawBytes.size > 700_000) {
            val compressed = compressImageIfLarge(rawBytes)
            if (compressed != null) {
                finalBytes = compressed
                finalMime = "image/jpeg"
                finalName = if (filename.endsWith(".jpg", true) || filename.endsWith(".jpeg", true)) {
                    filename
                } else {
                    "${filename.substringBeforeLast('.')}.jpg"
                }
            } else {
                finalBytes = rawBytes
                finalMime = mime
                finalName = filename
            }
        } else {
            finalBytes = rawBytes
            finalMime = mime
            finalName = filename
        }

        if (finalBytes.size > MAX_ATTACHMENT_BYTES) {
            _attachmentError.value = "$filename 크기가 8MB를 초과합니다."
            return null
        }

        return ChatAttachmentPayload(
            filename = finalName,
            mimeType = finalMime,
            dataBase64 = Base64.encodeToString(finalBytes, Base64.NO_WRAP),
            sizeBytes = finalBytes.size.toLong(),
        )
    }

    private fun compressImageIfLarge(rawBytes: ByteArray): ByteArray? = runCatching {
        val bitmap = BitmapFactory.decodeByteArray(rawBytes, 0, rawBytes.size) ?: return null
        val maxDim = 1600
        val largest = max(bitmap.width, bitmap.height)
        val scaled = if (largest > maxDim) {
            val ratio = maxDim.toFloat() / largest.toFloat()
            Bitmap.createScaledBitmap(
                bitmap,
                (bitmap.width * ratio).toInt().coerceAtLeast(1),
                (bitmap.height * ratio).toInt().coerceAtLeast(1),
                true,
            )
        } else {
            bitmap
        }
        val out = ByteArrayOutputStream()
        scaled.compress(Bitmap.CompressFormat.JPEG, 82, out)
        if (scaled !== bitmap) scaled.recycle()
        bitmap.recycle()
        out.toByteArray()
    }.getOrNull()

    private fun queryDisplayName(uri: Uri): String? = runCatching {
        app.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0) else null
        }
    }.getOrNull()

    fun setReceiveProactiveAlerts(enabled: Boolean) {
        app.settingsRepository.update { it.copy(receiveProactiveAlerts = enabled) }
        app.bridgeCoordinator.pushProactivePreference(enabled)
    }

    fun updateDaemonQuietHours(enabled: Boolean, start: String, end: String, mode: String) {
        app.bridgeCoordinator.updateDaemonQuietHours(
            enabled = enabled,
            start = start,
            end = end,
            mode = mode,
        )
    }

    fun refreshDaemonPrefs() {
        app.bridgeCoordinator.requestDaemonPrefs()
    }

    fun setGlobalActionAllowed(actionName: String, allowed: Boolean) {
        app.settingsRepository.update { it.withGlobalAction(actionName, allowed) }
        app.deviceStateMonitor.refresh(forcePush = true)
    }

    fun setPerAppActionMode(packageName: String, actionName: String, mode: ActionPolicyMode) {
        app.settingsRepository.update { it.withPerAppAction(packageName, actionName, mode) }
        app.deviceStateMonitor.refresh(forcePush = true)
    }

    fun clearPerAppActionOverrides(packageName: String) {
        app.settingsRepository.update { it.clearPerAppActions(packageName) }
        app.deviceStateMonitor.refresh(forcePush = true)
    }

    fun setBridgeEnabled(enabled: Boolean) {
        app.settingsRepository.update { it.copy(bridgeEnabled = enabled) }
        if (enabled) {
            PulseBridgeService.start(app)
        } else {
            PulseBridgeService.stop(app)
        }
    }

    fun reconnectNow() {
        if (!app.settingsRepository.current.bridgeEnabled) {
            app.settingsRepository.update { it.copy(bridgeEnabled = true) }
        }
        PulseBridgeService.reconnect(app)
    }

    fun flushOfflineQueue() {
        app.bridgeCoordinator.flushQueueAsync()
    }

    fun clearOfflineQueue() {
        viewModelScope.launch(Dispatchers.IO) {
            app.database.queuedEventDao().clearAll()
        }
    }

    fun clearActivityLogs() {
        viewModelScope.launch(Dispatchers.IO) {
            app.database.activityLogDao().clearAll()
        }
    }

    fun sendTestEvent() {
        val now = System.currentTimeMillis()
        app.bridgeCoordinator.enqueueEvent(
            kind = "notification.posted",
            dedupeKey = "manual-test-$now",
            priority = "normal",
            data = buildJsonObject {
                put("key", "manual|test|$now")
                put("package_name", "com.agypulse.test")
                put("app_name", "agy-pulse 테스트")
                put("title", "안드로이드 브리지 테스트 알림")
                put("text", "이 알림이 agy-pulse 데몬에 도달하면 센서 연결이 정상입니다.")
                put("post_time_ms", now)
                put("is_ongoing", false)
                put("is_clearable", true)
                put("is_group_summary", false)
                put("can_reply", false)
            },
            logTitle = "[테스트] 브리지 테스트 알림",
            logDetail = "수동 연결 확인 이벤트",
        )
    }

    fun updateSettings(transform: (BridgeSettings) -> BridgeSettings, reconnectIfRunning: Boolean = false) {
        app.settingsRepository.update(transform)
        app.deviceStateMonitor.refresh(forcePush = true)
        if (reconnectIfRunning && app.settingsRepository.current.bridgeEnabled) {
            PulseBridgeService.reconnect(app)
        }
    }

    fun togglePackage(packageName: String) {
        app.settingsRepository.update { cur ->
            val updated = cur.filteredPackages.toMutableSet()
            if (packageName in updated) updated.remove(packageName) else updated.add(packageName)
            cur.copy(filteredPackages = updated)
        }
    }

    fun setFilterMode(mode: PackageFilterMode) {
        app.settingsRepository.update { cur ->
            if (cur.filterMode == mode) {
                cur
            } else {
                val defaults = if (mode == PackageFilterMode.BLOCKLIST) {
                    BridgeSettings.DEFAULT_BLOCKED_PACKAGES
                } else {
                    emptySet()
                }
                cur.copy(filterMode = mode, filteredPackages = defaults)
            }
        }
    }

    fun testHealthCheck(candidateUrl: String, candidateToken: String) {
        viewModelScope.launch {
            _healthTestStatus.value = "연결 확인 중…"
            val probe = app.settingsRepository.current.copy(
                serverUrl = candidateUrl,
                authToken = candidateToken,
            )
            val result = app.bridgeCoordinator.testHealthCheck(probe)
            _healthTestStatus.value = result.fold(
                onSuccess = { "✅ $it" },
                onFailure = { "❌ 실패: ${it.message}" },
            )
        }
    }

    fun loadInstalledApps() {
        if (_loadingApps.value) return
        viewModelScope.launch {
            _loadingApps.value = true
            val list = withContext(Dispatchers.IO) {
                val pm = app.packageManager
                val apps = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    pm.getInstalledApplications(PackageManager.ApplicationInfoFlags.of(0))
                } else {
                    @Suppress("DEPRECATION")
                    pm.getInstalledApplications(0)
                }
                apps.asSequence()
                    .filter { it.packageName != app.packageName }
                    .map { info ->
                        val isSys = (info.flags and ApplicationInfo.FLAG_SYSTEM) != 0 &&
                            (info.flags and ApplicationInfo.FLAG_UPDATED_SYSTEM_APP) == 0
                        InstalledAppInfo(
                            packageName = info.packageName,
                            label = runCatching { pm.getApplicationLabel(info).toString() }
                                .getOrDefault(info.packageName),
                            isSystemApp = isSys,
                        )
                    }
                    .sortedWith(compareBy<InstalledAppInfo> { it.isSystemApp }.thenBy { it.label.lowercase() })
                    .toList()
            }
            _installedApps.value = list
            _loadingApps.value = false
        }
    }

    companion object {
        private const val MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
    }
}
