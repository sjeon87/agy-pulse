package com.agypulse.companion.data

import android.content.Context
import android.os.Build
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.UUID

enum class PackageFilterMode {
    BLOCKLIST,
    ALLOWLIST,
}

data class BridgeSettings(
    val serverUrl: String = "ws://100.64.0.1:8766/ws",
    val authToken: String = "",
    val deviceId: String = "",
    val deviceName: String = "",
    val bridgeEnabled: Boolean = false,
    val allowRemoteActions: Boolean = false,
    val filterMode: PackageFilterMode = PackageFilterMode.BLOCKLIST,
    val filteredPackages: Set<String> = DEFAULT_BLOCKED_PACKAGES,
    val ignoreOngoing: Boolean = true,
    val ignoreGroupSummary: Boolean = true,
    val forwardNotificationRemoved: Boolean = false,
    val batteryAlertEnabled: Boolean = true,
    val lowBatteryThreshold: Int = 15,
    val startOnBoot: Boolean = true,
    val receiveProactiveAlerts: Boolean = true,
    val lastSyncedChatSeq: Long = 0L,
) {
    fun shouldForwardPackage(packageName: String): Boolean {
        if (packageName.isBlank()) return false
        if (packageName == SELF_PACKAGE) return false
        return when (filterMode) {
            PackageFilterMode.BLOCKLIST -> packageName !in filteredPackages
            PackageFilterMode.ALLOWLIST -> packageName in filteredPackages
        }
    }

    fun healthCheckUrl(): String {
        val trimmed = serverUrl.trim().removeSuffix("/")
        val httpBase = when {
            trimmed.startsWith("wss://", ignoreCase = true) -> "https://" + trimmed.substring(6)
            trimmed.startsWith("ws://", ignoreCase = true) -> "http://" + trimmed.substring(5)
            trimmed.startsWith("https://", ignoreCase = true) || trimmed.startsWith("http://", ignoreCase = true) -> trimmed
            else -> "http://$trimmed"
        }
        return if (httpBase.endsWith("/ws")) {
            httpBase.removeSuffix("/ws") + "/healthz"
        } else {
            "$httpBase/healthz"
        }
    }

    fun normalizedWebSocketUrl(): String {
        val trimmed = serverUrl.trim()
        if (trimmed.isEmpty()) return ""
        val withScheme = when {
            trimmed.startsWith("ws://", ignoreCase = true) || trimmed.startsWith("wss://", ignoreCase = true) -> trimmed
            trimmed.startsWith("https://", ignoreCase = true) -> "wss://" + trimmed.substring(8)
            trimmed.startsWith("http://", ignoreCase = true) -> "ws://" + trimmed.substring(7)
            else -> "ws://$trimmed"
        }
        return if (withScheme.endsWith("/ws")) withScheme else withScheme.removeSuffix("/") + "/ws"
    }

    companion object {
        const val SELF_PACKAGE = "com.agypulse.companion"

        val DEFAULT_BLOCKED_PACKAGES: Set<String> = setOf(
            SELF_PACKAGE,
            "android",
            "com.android.systemui",
            "com.samsung.android.incallui",
            "com.google.android.gms",
        )
    }
}

class SettingsRepository(context: Context) {
    private val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
    private val _settings = MutableStateFlow(load())
    val settings: StateFlow<BridgeSettings> = _settings.asStateFlow()

    val current: BridgeSettings
        get() = _settings.value

    private fun load(): BridgeSettings {
        var deviceId = prefs.getString(KEY_DEVICE_ID, null)?.trim().orEmpty()
        if (deviceId.isEmpty()) {
            val slug = Build.MODEL
                .lowercase()
                .replace(Regex("[^a-z0-9]+"), "-")
                .trim('-')
                .take(12)
                .ifEmpty { "android" }
            deviceId = "$slug-${UUID.randomUUID().toString().take(8)}"
            prefs.edit().putString(KEY_DEVICE_ID, deviceId).apply()
        }

        val defaultName = listOf(Build.MANUFACTURER, Build.MODEL)
            .filter { it.isNotBlank() }
            .joinToString(" ")
            .ifBlank { "Android Device" }

        val modeName = prefs.getString(KEY_FILTER_MODE, PackageFilterMode.BLOCKLIST.name)
        val filterMode = runCatching { PackageFilterMode.valueOf(modeName ?: "") }
            .getOrDefault(PackageFilterMode.BLOCKLIST)

        val storedPkgs = prefs.getStringSet(KEY_FILTERED_PACKAGES, null)
            ?.toSet()
            ?: BridgeSettings.DEFAULT_BLOCKED_PACKAGES

        return BridgeSettings(
            serverUrl = prefs.getString(KEY_SERVER_URL, "ws://100.64.0.1:8766/ws").orEmpty(),
            authToken = prefs.getString(KEY_AUTH_TOKEN, "").orEmpty(),
            deviceId = deviceId,
            deviceName = prefs.getString(KEY_DEVICE_NAME, defaultName).orEmpty().ifBlank { defaultName },
            bridgeEnabled = prefs.getBoolean(KEY_BRIDGE_ENABLED, false),
            allowRemoteActions = prefs.getBoolean(KEY_ALLOW_REMOTE_ACTIONS, false),
            filterMode = filterMode,
            filteredPackages = storedPkgs,
            ignoreOngoing = prefs.getBoolean(KEY_IGNORE_ONGOING, true),
            ignoreGroupSummary = prefs.getBoolean(KEY_IGNORE_GROUP_SUMMARY, true),
            forwardNotificationRemoved = prefs.getBoolean(KEY_FORWARD_REMOVED, false),
            batteryAlertEnabled = prefs.getBoolean(KEY_BATTERY_ALERT, true),
            lowBatteryThreshold = prefs.getInt(KEY_LOW_BATTERY_THRESHOLD, 15).coerceIn(5, 50),
            startOnBoot = prefs.getBoolean(KEY_START_ON_BOOT, true),
            receiveProactiveAlerts = prefs.getBoolean(KEY_RECEIVE_PROACTIVE, true),
            lastSyncedChatSeq = prefs.getLong(KEY_LAST_CHAT_SEQ, 0L),
        )
    }

    fun advanceLastSyncedChatSeq(seq: Long) {
        if (seq <= _settings.value.lastSyncedChatSeq) return
        update { cur -> if (seq > cur.lastSyncedChatSeq) cur.copy(lastSyncedChatSeq = seq) else cur }
    }

    fun update(transform: (BridgeSettings) -> BridgeSettings) {
        val next = transform(_settings.value)
        save(next)
        _settings.value = next
    }

    private fun save(s: BridgeSettings) {
        prefs.edit()
            .putString(KEY_SERVER_URL, s.serverUrl.trim())
            .putString(KEY_AUTH_TOKEN, s.authToken.trim())
            .putString(KEY_DEVICE_ID, s.deviceId.trim())
            .putString(KEY_DEVICE_NAME, s.deviceName.trim())
            .putBoolean(KEY_BRIDGE_ENABLED, s.bridgeEnabled)
            .putBoolean(KEY_ALLOW_REMOTE_ACTIONS, s.allowRemoteActions)
            .putString(KEY_FILTER_MODE, s.filterMode.name)
            .putStringSet(KEY_FILTERED_PACKAGES, s.filteredPackages)
            .putBoolean(KEY_IGNORE_ONGOING, s.ignoreOngoing)
            .putBoolean(KEY_IGNORE_GROUP_SUMMARY, s.ignoreGroupSummary)
            .putBoolean(KEY_FORWARD_REMOVED, s.forwardNotificationRemoved)
            .putBoolean(KEY_BATTERY_ALERT, s.batteryAlertEnabled)
            .putInt(KEY_LOW_BATTERY_THRESHOLD, s.lowBatteryThreshold.coerceIn(5, 50))
            .putBoolean(KEY_START_ON_BOOT, s.startOnBoot)
            .putBoolean(KEY_RECEIVE_PROACTIVE, s.receiveProactiveAlerts)
            .putLong(KEY_LAST_CHAT_SEQ, s.lastSyncedChatSeq)
            .apply()
    }

    companion object {
        private const val PREFS_NAME = "agy_pulse_companion_prefs"
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_AUTH_TOKEN = "auth_token"
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_DEVICE_NAME = "device_name"
        private const val KEY_BRIDGE_ENABLED = "bridge_enabled"
        private const val KEY_ALLOW_REMOTE_ACTIONS = "allow_remote_actions"
        private const val KEY_FILTER_MODE = "filter_mode"
        private const val KEY_FILTERED_PACKAGES = "filtered_packages"
        private const val KEY_IGNORE_ONGOING = "ignore_ongoing"
        private const val KEY_IGNORE_GROUP_SUMMARY = "ignore_group_summary"
        private const val KEY_FORWARD_REMOVED = "forward_removed"
        private const val KEY_BATTERY_ALERT = "battery_alert"
        private const val KEY_LOW_BATTERY_THRESHOLD = "low_battery_threshold"
        private const val KEY_START_ON_BOOT = "start_on_boot"
        private const val KEY_RECEIVE_PROACTIVE = "receive_proactive_alerts"
        private const val KEY_LAST_CHAT_SEQ = "last_synced_chat_seq"
    }
}
