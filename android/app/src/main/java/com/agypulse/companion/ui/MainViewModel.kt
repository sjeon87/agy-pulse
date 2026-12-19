package com.agypulse.companion.ui

import android.app.Application
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.os.Build
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.agypulse.companion.AgyPulseApp
import com.agypulse.companion.bridge.BridgeRuntimeState
import com.agypulse.companion.bridge.PulseBridgeService
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.data.PackageFilterMode
import com.agypulse.companion.data.db.ActivityLogEntity
import com.agypulse.companion.protocol.CapabilitySpec
import com.agypulse.companion.protocol.DeviceContextSnapshot
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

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

    val capabilities: List<CapabilitySpec> = app.actionRegistry.capabilities()

    private val _installedApps = MutableStateFlow<List<InstalledAppInfo>>(emptyList())
    val installedApps: StateFlow<List<InstalledAppInfo>> = _installedApps.asStateFlow()

    private val _loadingApps = MutableStateFlow(false)
    val loadingApps: StateFlow<Boolean> = _loadingApps.asStateFlow()

    private val _healthTestStatus = MutableStateFlow<String?>(null)
    val healthTestStatus: StateFlow<String?> = _healthTestStatus.asStateFlow()

    init {
        loadInstalledApps()
        app.deviceStateMonitor.refresh(forcePush = false)
    }

    fun refreshDeviceContext() {
        app.deviceStateMonitor.refresh(forcePush = false)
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
}
