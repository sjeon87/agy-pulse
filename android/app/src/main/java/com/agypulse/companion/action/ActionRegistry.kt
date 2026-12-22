package com.agypulse.companion.action

import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.protocol.CapabilitySpec
import com.agypulse.companion.protocol.DeviceContextSnapshot
import com.agypulse.companion.protocol.IncomingCommand
import com.agypulse.companion.protocol.NotificationPayload
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

sealed interface ActionResult {
    data class Success(val data: JsonElement) : ActionResult
    data class Failure(val errorCode: String, val message: String) : ActionResult
}

interface DeviceStatusProvider {
    fun currentSnapshot(): DeviceContextSnapshot
}

interface NotificationController {
    fun isListenerConnected(): Boolean
    fun listActiveNotifications(packageFilter: String?, includeOngoing: Boolean): List<NotificationPayload>
    fun resolvePackageForKey(key: String): String?
    fun replyToNotification(key: String, text: String): ActionResult
    fun invokeNotificationAction(
        key: String,
        actionTitle: String?,
        actionIndex: Int?,
        text: String?,
    ): ActionResult
    fun dismissNotification(key: String): ActionResult
    fun openNotification(key: String): ActionResult
}

data class ActionExecutionContext(
    val settingsProvider: () -> BridgeSettings,
    val deviceStatusProvider: DeviceStatusProvider,
    val notifications: NotificationController,
    val screen: ScreenInteractionController = NoOpScreenInteractionController,
)

/**
 * Extensible tool/action interface with centralized global + per-app policy enforcement.
 * Future Android actions (app.launch, clipboard.write, accessibility.tap, etc.) only need
 * to implement this interface and optionally override `resolveTargetPackage` / `resolveTargetPackages`.
 */
interface ActionHandler {
    val capability: CapabilitySpec

    /**
     * Device-side permission key evaluated in BridgeSettings (global + per-app), or null if
     * ungated on device (e.g., passive status/notification readouts).
     */
    val policyKey: String?
        get() = if (capability.kind == "read") null else capability.name

    val supportsPerAppPolicy: Boolean
        get() = false

    fun isServiceReady(ctx: ActionExecutionContext): Boolean = true

    fun resolveTargetPackage(params: JsonObject, ctx: ActionExecutionContext): String? = null

    fun resolveTargetPackages(params: JsonObject, ctx: ActionExecutionContext): List<String> =
        listOfNotNull(resolveTargetPackage(params, ctx))

    suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult
}

class ActionRegistry(handlers: List<ActionHandler>) {
    private val byName: LinkedHashMap<String, ActionHandler> = LinkedHashMap()

    init {
        handlers.forEach { register(it) }
    }

    fun register(handler: ActionHandler) {
        byName[handler.capability.name] = handler
    }

    fun capabilities(): List<CapabilitySpec> = byName.values.map { it.capability }

    suspend fun dispatch(command: IncomingCommand, ctx: ActionExecutionContext): ActionResult {
        val handler = byName[command.action]
            ?: return ActionResult.Failure(
                errorCode = "UNKNOWN_ACTION",
                message = "Action '${command.action}' is not registered on this device",
            )

        val permKey = handler.policyKey
        if (permKey != null) {
            val settings = ctx.settingsProvider()
            val targetPkgs = runCatching { handler.resolveTargetPackages(command.params, ctx) }
                .getOrDefault(emptyList())
                .filter { it.isNotBlank() }
                .distinct()

            if (targetPkgs.isNotEmpty()) {
                // Fail-closed across all visible windows (e.g., split-screen banking app):
                // if ANY visible target app explicitly denies this permission, block immediately.
                for (pkg in targetPkgs) {
                    val decision = settings.evaluateActionPolicy(permKey, pkg)
                    if (!decision.allowed && decision.source == "app:$pkg") {
                        return ActionResult.Failure("ACTION_DISABLED", decision.reason)
                    }
                }
                val primaryDecision = settings.evaluateActionPolicy(permKey, targetPkgs.first())
                if (!primaryDecision.allowed) {
                    return ActionResult.Failure("ACTION_DISABLED", primaryDecision.reason)
                }
            } else if (!handler.supportsPerAppPolicy) {
                val decision = settings.evaluateActionPolicy(permKey, null)
                if (!decision.allowed) {
                    return ActionResult.Failure("ACTION_DISABLED", decision.reason)
                }
            } else {
                // Per-app-capable handler couldn't resolve a target package.
                // 1) If neither global nor any per-app override enables it -> fail fast with ACTION_DISABLED.
                if (!settings.isGlobalActionAllowed(permKey) && !settings.hasAnyPerAppAllow(permKey)) {
                    val decision = settings.evaluateActionPolicy(permKey, null)
                    return ActionResult.Failure("ACTION_DISABLED", decision.reason)
                }
                // 2) If required system service IS ready yet foreground/target is unknown (e.g., lock screen
                //    when only a specific app was allowed via per-app ALLOW), deny unless global is ON
                //    (for param-based targets like notification key / app launch, let handler validate params/NOT_FOUND).
                if (handler.isServiceReady(ctx) &&
                    !settings.isGlobalActionAllowed(permKey) &&
                    command.action in SCREEN_FOREGROUND_ACTIONS
                ) {
                    val decision = settings.evaluateActionPolicy(permKey, null)
                    return ActionResult.Failure("ACTION_DISABLED", decision.reason)
                }
            }
        }

        return try {
            handler.execute(command.params, ctx)
        } catch (e: SecurityException) {
            ActionResult.Failure("PERMISSION_DENIED", e.message ?: "Android permission denied")
        } catch (e: Exception) {
            ActionResult.Failure("EXECUTION_FAILED", e.message ?: e::class.java.simpleName)
        }
    }

    companion object {
        private val SCREEN_FOREGROUND_ACTIONS: Set<String> = setOf(
            "screen.capture",
            "ui.tree",
            "ui.tap",
            "ui.swipe",
            "ui.input_text",
            "device.key",
        )

        fun defaultRegistry(): ActionRegistry = ActionRegistry(
            listOf(
                DeviceStatusAction(),
                NotificationsListAction(),
                NotificationReplyAction(),
                NotificationInvokeAction(),
                NotificationDismissAction(),
                NotificationOpenAction(),
                ScreenCaptureAction(),
                UiTreeAction(),
                UiTapAction(),
                UiSwipeAction(),
                UiInputTextAction(),
                DeviceKeyAction(),
                AppLaunchAction(),
            ),
        )
    }
}
