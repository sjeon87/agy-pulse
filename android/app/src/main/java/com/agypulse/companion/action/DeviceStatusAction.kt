package com.agypulse.companion.action

import android.os.Build
import com.agypulse.companion.BuildConfig
import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.protocol.CapabilitySpec
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

class DeviceStatusAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "device.status",
        kind = "read",
        description = "Read battery, charging, network, screen, ringer, and listener state",
        paramsSchema = emptyMap(),
    )

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        val snap = ctx.deviceStatusProvider.currentSnapshot()
        val s = ctx.settingsProvider()
        val metrics = ctx.screen.screenMetrics()
        val fgPkg = snap.foregroundPackage.ifBlank { ctx.screen.activeForegroundPackage().orEmpty() }
        val data = buildJsonObject {
            put("device_id", s.deviceId)
            put("device_name", s.deviceName)
            put("model", Build.MODEL ?: "")
            put("android_version", Build.VERSION.RELEASE ?: "")
            put("sdk_int", Build.VERSION.SDK_INT)
            put("app_version", BuildConfig.VERSION_NAME)
            put("battery_pct", snap.batteryPct)
            put("is_charging", snap.isCharging)
            put("charge_source", snap.chargeSource)
            put("network_type", snap.networkType)
            put("screen_on", snap.screenOn)
            put("device_locked", snap.deviceLocked)
            put("screen_width", metrics.width)
            put("screen_height", metrics.height)
            put("rotation", metrics.rotationDegrees)
            put("ringer_mode", snap.ringerMode)
            put("notification_listener_connected", snap.notificationListenerConnected)
            put("accessibility_service_connected", snap.accessibilityServiceConnected || ctx.screen.isAccessibilityConnected())
            put("foreground_package", fgPkg)
            put("actions_enabled", snap.actionsEnabled)
            put(
                "action_policies",
                buildJsonObject {
                    put("reply", s.isGlobalActionAllowed(ActionPermissionKeys.REPLY))
                    put("action", s.isGlobalActionAllowed(ActionPermissionKeys.ACTION))
                    put("dismiss", s.isGlobalActionAllowed(ActionPermissionKeys.DISMISS))
                    put("open", s.isGlobalActionAllowed(ActionPermissionKeys.OPEN))
                    put("screen_read", s.isGlobalActionAllowed(ActionPermissionKeys.SCREEN_READ))
                    put("ui_control", s.isGlobalActionAllowed(ActionPermissionKeys.UI_CONTROL))
                    put("per_app_overrides", s.customOverrideAppCount())
                },
            )
            put(
                "notification_filter",
                buildJsonObject {
                    put("mode", s.filterMode.name.lowercase())
                    put("package_count", s.filteredPackages.size)
                    put("ignore_ongoing", s.ignoreOngoing)
                    put("ignore_group_summary", s.ignoreGroupSummary)
                    put(
                        "packages",
                        buildJsonArray {
                            s.filteredPackages.sorted().take(100).forEach { add(JsonPrimitive(it)) }
                        },
                    )
                },
            )
            put("active_notification_count", snap.activeNotificationCount)
        }
        return ActionResult.Success(data)
    }
}
