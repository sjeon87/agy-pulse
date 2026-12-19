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
    fun dismissNotification(key: String): ActionResult
    fun openNotification(key: String): ActionResult
}

data class ActionExecutionContext(
    val settingsProvider: () -> BridgeSettings,
    val deviceStatusProvider: DeviceStatusProvider,
    val notifications: NotificationController,
)

/**
 * Extensible tool/action interface with centralized global + per-app policy enforcement.
 * Future Android actions (app.launch, clipboard.write, accessibility.tap, etc.) only need
 * to implement this interface and optionally override `resolveTargetPackage`.
 */
interface ActionHandler {
    val capability: CapabilitySpec
    val supportsPerAppPolicy: Boolean
        get() = false

    fun resolveTargetPackage(params: JsonObject, ctx: ActionExecutionContext): String? = null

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

        if (handler.capability.kind != "read") {
            val settings = ctx.settingsProvider()
            val targetPkg = runCatching { handler.resolveTargetPackage(command.params, ctx) }.getOrNull()

            if (targetPkg != null) {
                val decision = settings.evaluateActionPolicy(command.action, targetPkg)
                if (!decision.allowed) {
                    return ActionResult.Failure("ACTION_DISABLED", decision.reason)
                }
            } else if (!handler.supportsPerAppPolicy) {
                val decision = settings.evaluateActionPolicy(command.action, null)
                if (!decision.allowed) {
                    return ActionResult.Failure("ACTION_DISABLED", decision.reason)
                }
            } else {
                // Per-app-capable handler couldn't resolve targetPkg (e.g. missing key, disconnected listener,
                // or notification already cleared). Fail fast if neither global nor any per-app override enables it;
                // otherwise let handler return accurate PERMISSION_DENIED / INVALID_PARAMS / NOT_FOUND.
                if (!settings.isGlobalActionAllowed(command.action) && !settings.hasAnyPerAppAllow(command.action)) {
                    val decision = settings.evaluateActionPolicy(command.action, null)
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
        fun defaultRegistry(): ActionRegistry = ActionRegistry(
            listOf(
                DeviceStatusAction(),
                NotificationsListAction(),
                NotificationReplyAction(),
                NotificationDismissAction(),
                NotificationOpenAction(),
            ),
        )
    }
}
