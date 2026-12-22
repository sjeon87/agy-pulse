package com.agypulse.companion.data

import android.content.Context
import android.os.Build
import com.agypulse.companion.protocol.PulseJson
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer
import java.util.UUID

enum class PackageFilterMode {
    BLOCKLIST,
    ALLOWLIST,
}

@Serializable
enum class ActionPolicyMode {
    INHERIT,
    ALLOW,
    DENY,
}

object ActionPermissionKeys {
    const val REPLY = "notification.reply"
    const val ACTION = "notification.action"
    const val DISMISS = "notification.dismiss"
    const val OPEN = "notification.open"
    const val SCREEN_READ = "screen.read"
    const val UI_CONTROL = "ui.control"

    val ALL: List<String> = listOf(REPLY, ACTION, DISMISS, OPEN, SCREEN_READ, UI_CONTROL)

    fun policyKeyForCapability(capabilityName: String): String? = when (capabilityName) {
        "device.status", "notifications.list" -> null
        REPLY -> REPLY
        ACTION -> ACTION
        DISMISS -> DISMISS
        OPEN -> OPEN
        "screen.capture", "ui.tree" -> SCREEN_READ
        "ui.tap", "ui.swipe", "ui.input_text", "device.key", "app.launch" -> UI_CONTROL
        else -> capabilityName
    }

    fun displayLabel(action: String): String = when (action) {
        REPLY -> "답장"
        ACTION -> "빠른 액션"
        DISMISS -> "삭제"
        OPEN -> "열기"
        SCREEN_READ -> "화면 읽기"
        UI_CONTROL -> "화면 조작"
        else -> action
    }

    fun fullTitle(action: String): String = when (action) {
        REPLY -> "알림 인라인 답장"
        ACTION -> "알림 빠른 액션 버튼"
        DISMISS -> "알림 닫기 · 삭제"
        OPEN -> "알림 · 앱 열기"
        SCREEN_READ -> "화면 캡쳐 · UI 트리 조회"
        UI_CONTROL -> "터치 · 드래그 · 입력 · 앱 실행"
        else -> action
    }

    fun description(action: String): String = when (action) {
        REPLY -> "카카오톡·슬랙·문자 등 답장 가능한 알림에 원격으로 답장 전송"
        ACTION -> "알림의 '읽음 표시'·'보관'·'삭제' 등 빠른 액션 버튼을 원격 실행"
        DISMISS -> "상태바의 일반 알림을 원격으로 닫거나 정리"
        OPEN -> "알림을 탭한 것처럼 해당 앱/화면으로 이동"
        SCREEN_READ -> "접근성 서비스로 현재 화면 스크린샷 캡쳐 및 UI 계층·좌표 조회"
        UI_CONTROL -> "접근성 제스처로 화면 탭·롱프레스·드래그·텍스트 입력·시스템 키·앱 실행"
        else -> "원격 행동 실행"
    }
}

data class ActionPolicyDecision(
    val allowed: Boolean,
    val source: String, // "global" | "app:<pkg>"
    val reason: String,
)

data class BridgeSettings(
    val serverUrl: String = "ws://100.64.0.1:8766/ws",
    val authToken: String = "",
    val deviceId: String = "",
    val deviceName: String = "",
    val bridgeEnabled: Boolean = false,
    val globalActionPolicies: Map<String, Boolean> = DEFAULT_GLOBAL_ACTION_POLICIES,
    val perAppActionPolicies: Map<String, Map<String, ActionPolicyMode>> = emptyMap(),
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
    /** True if any mutating action is enabled globally or via a per-app ALLOW override. */
    val allowRemoteActions: Boolean
        get() = globalActionPolicies.values.any { it } ||
            perAppActionPolicies.values.any { m -> m.values.any { it == ActionPolicyMode.ALLOW } }

    fun isGlobalActionAllowed(actionName: String): Boolean =
        globalActionPolicies[actionName] == true

    fun hasAnyPerAppAllow(actionName: String): Boolean =
        perAppActionPolicies.values.any { it[actionName] == ActionPolicyMode.ALLOW }

    fun perAppPolicy(packageName: String, actionName: String): ActionPolicyMode =
        perAppActionPolicies[packageName]?.get(actionName) ?: ActionPolicyMode.INHERIT

    fun hasCustomAppOverrides(packageName: String): Boolean =
        perAppActionPolicies[packageName]?.values?.any { it != ActionPolicyMode.INHERIT } == true

    fun customOverrideAppCount(): Int =
        perAppActionPolicies.count { (_, actions) -> actions.values.any { it != ActionPolicyMode.INHERIT } }

    fun evaluateActionPolicy(actionName: String, targetPackageName: String? = null): ActionPolicyDecision {
        val label = ActionPermissionKeys.fullTitle(actionName)
        if (!targetPackageName.isNullOrBlank()) {
            when (perAppPolicy(targetPackageName, actionName)) {
                ActionPolicyMode.ALLOW -> return ActionPolicyDecision(
                    allowed = true,
                    source = "app:$targetPackageName",
                    reason = "앱($targetPackageName) 개별 정책으로 '$label' 허용됨",
                )

                ActionPolicyMode.DENY -> return ActionPolicyDecision(
                    allowed = false,
                    source = "app:$targetPackageName",
                    reason = "앱($targetPackageName) 개별 보안 설정에서 '$label' 행동이 차단되었습니다.",
                )

                ActionPolicyMode.INHERIT -> Unit
            }
        }

        return if (isGlobalActionAllowed(actionName)) {
            ActionPolicyDecision(
                allowed = true,
                source = "global",
                reason = "전역 보안 설정으로 '$label' 허용됨",
            )
        } else {
            ActionPolicyDecision(
                allowed = false,
                source = "global",
                reason = "전역 보안 설정에서 '$label' ($actionName) 행동이 비활성화되어 있습니다.",
            )
        }
    }

    fun withGlobalAction(actionName: String, allowed: Boolean): BridgeSettings {
        val next = globalActionPolicies.toMutableMap()
        next[actionName] = allowed
        return copy(globalActionPolicies = next)
    }

    fun withPerAppAction(packageName: String, actionName: String, mode: ActionPolicyMode): BridgeSettings {
        val outer = perAppActionPolicies.mapValues { it.value.toMutableMap() }.toMutableMap()
        val inner = outer.getOrPut(packageName) { mutableMapOf() }
        if (mode == ActionPolicyMode.INHERIT) {
            inner.remove(actionName)
            if (inner.isEmpty()) outer.remove(packageName)
        } else {
            inner[actionName] = mode
        }
        return copy(perAppActionPolicies = outer)
    }

    fun clearPerAppActions(packageName: String): BridgeSettings {
        if (packageName !in perAppActionPolicies) return this
        val outer = perAppActionPolicies.toMutableMap()
        outer.remove(packageName)
        return copy(perAppActionPolicies = outer)
    }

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

        val DEFAULT_GLOBAL_ACTION_POLICIES: Map<String, Boolean> = mapOf(
            ActionPermissionKeys.REPLY to false,
            ActionPermissionKeys.ACTION to false,
            ActionPermissionKeys.DISMISS to false,
            ActionPermissionKeys.OPEN to false,
            ActionPermissionKeys.SCREEN_READ to false,
            ActionPermissionKeys.UI_CONTROL to false,
        )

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

    private val _chatReadPosition = MutableStateFlow(loadChatReadPosition())
    val chatReadPosition: StateFlow<ChatReadPosition> = _chatReadPosition.asStateFlow()

    val current: BridgeSettings
        get() = _settings.value

    val currentChatReadPosition: ChatReadPosition
        get() = _chatReadPosition.value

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

        val legacyAllowAll = prefs.getBoolean(KEY_LEGACY_ALLOW_REMOTE_ACTIONS, false)
        val globalPoliciesJson = prefs.getString(KEY_GLOBAL_ACTION_POLICIES, null)
        val globalPolicies: Map<String, Boolean> = if (globalPoliciesJson != null) {
            val decoded = runCatching {
                PulseJson.decodeFromString(
                    MapSerializer(String.serializer(), Boolean.serializer()),
                    globalPoliciesJson,
                )
            }.getOrDefault(emptyMap())
            BridgeSettings.DEFAULT_GLOBAL_ACTION_POLICIES + decoded
        } else {
            mapOf(
                ActionPermissionKeys.REPLY to legacyAllowAll,
                ActionPermissionKeys.ACTION to false,
                ActionPermissionKeys.DISMISS to legacyAllowAll,
                ActionPermissionKeys.OPEN to legacyAllowAll,
                ActionPermissionKeys.SCREEN_READ to false,
                ActionPermissionKeys.UI_CONTROL to false,
            )
        }

        val perAppJson = prefs.getString(KEY_PER_APP_ACTION_POLICIES, null)
        val perAppPolicies: Map<String, Map<String, ActionPolicyMode>> = if (perAppJson != null) {
            runCatching {
                PulseJson.decodeFromString(
                    MapSerializer(
                        String.serializer(),
                        MapSerializer(String.serializer(), ActionPolicyMode.serializer()),
                    ),
                    perAppJson,
                )
            }.getOrDefault(emptyMap())
        } else {
            emptyMap()
        }

        return BridgeSettings(
            serverUrl = prefs.getString(KEY_SERVER_URL, "ws://100.64.0.1:8766/ws").orEmpty(),
            authToken = prefs.getString(KEY_AUTH_TOKEN, "").orEmpty(),
            deviceId = deviceId,
            deviceName = prefs.getString(KEY_DEVICE_NAME, defaultName).orEmpty().ifBlank { defaultName },
            bridgeEnabled = prefs.getBoolean(KEY_BRIDGE_ENABLED, false),
            globalActionPolicies = globalPolicies,
            perAppActionPolicies = perAppPolicies,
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

    private fun loadChatReadPosition(): ChatReadPosition = ChatReadPosition(
        anchorMessageId = prefs.getLong(KEY_CHAT_READ_ANCHOR_MSG_ID, 0L).coerceAtLeast(0L),
        anchorScrollOffsetPx = prefs.getInt(KEY_CHAT_READ_ANCHOR_OFFSET_PX, 0).coerceAtLeast(0),
        lastReadMessageId = prefs.getLong(KEY_CHAT_LAST_READ_MSG_ID, 0L).coerceAtLeast(0L),
        wasAtBottom = prefs.getBoolean(KEY_CHAT_READ_WAS_AT_BOTTOM, true),
    )

    fun saveChatReadPosition(position: ChatReadPosition) {
        val sanitized = ChatReadPosition(
            anchorMessageId = position.anchorMessageId.coerceAtLeast(0L),
            anchorScrollOffsetPx = position.anchorScrollOffsetPx.coerceAtLeast(0),
            lastReadMessageId = position.lastReadMessageId.coerceAtLeast(0L),
            wasAtBottom = position.wasAtBottom,
        )
        if (sanitized == _chatReadPosition.value) return
        _chatReadPosition.value = sanitized
        prefs.edit()
            .putLong(KEY_CHAT_READ_ANCHOR_MSG_ID, sanitized.anchorMessageId)
            .putInt(KEY_CHAT_READ_ANCHOR_OFFSET_PX, sanitized.anchorScrollOffsetPx)
            .putLong(KEY_CHAT_LAST_READ_MSG_ID, sanitized.lastReadMessageId)
            .putBoolean(KEY_CHAT_READ_WAS_AT_BOTTOM, sanitized.wasAtBottom)
            .apply()
    }

    fun clearChatReadPosition() {
        val reset = ChatReadPosition()
        _chatReadPosition.value = reset
        prefs.edit()
            .remove(KEY_CHAT_READ_ANCHOR_MSG_ID)
            .remove(KEY_CHAT_READ_ANCHOR_OFFSET_PX)
            .remove(KEY_CHAT_LAST_READ_MSG_ID)
            .remove(KEY_CHAT_READ_WAS_AT_BOTTOM)
            .apply()
    }

    fun update(transform: (BridgeSettings) -> BridgeSettings) {
        val next = transform(_settings.value)
        save(next)
        _settings.value = next
    }

    private fun save(s: BridgeSettings) {
        val globalJson = PulseJson.encodeToString(
            MapSerializer(String.serializer(), Boolean.serializer()),
            s.globalActionPolicies,
        )
        val perAppJson = PulseJson.encodeToString(
            MapSerializer(
                String.serializer(),
                MapSerializer(String.serializer(), ActionPolicyMode.serializer()),
            ),
            s.perAppActionPolicies,
        )
        prefs.edit()
            .putString(KEY_SERVER_URL, s.serverUrl.trim())
            .putString(KEY_AUTH_TOKEN, s.authToken.trim())
            .putString(KEY_DEVICE_ID, s.deviceId.trim())
            .putString(KEY_DEVICE_NAME, s.deviceName.trim())
            .putBoolean(KEY_BRIDGE_ENABLED, s.bridgeEnabled)
            .putBoolean(KEY_LEGACY_ALLOW_REMOTE_ACTIONS, s.allowRemoteActions)
            .putString(KEY_GLOBAL_ACTION_POLICIES, globalJson)
            .putString(KEY_PER_APP_ACTION_POLICIES, perAppJson)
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
        private const val KEY_LEGACY_ALLOW_REMOTE_ACTIONS = "allow_remote_actions"
        private const val KEY_GLOBAL_ACTION_POLICIES = "global_action_policies_json"
        private const val KEY_PER_APP_ACTION_POLICIES = "per_app_action_policies_json"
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
        private const val KEY_CHAT_READ_ANCHOR_MSG_ID = "chat_read_anchor_msg_id"
        private const val KEY_CHAT_READ_ANCHOR_OFFSET_PX = "chat_read_anchor_offset_px"
        private const val KEY_CHAT_LAST_READ_MSG_ID = "chat_last_read_msg_id"
        private const val KEY_CHAT_READ_WAS_AT_BOTTOM = "chat_read_was_at_bottom"
    }
}
