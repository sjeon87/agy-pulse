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
    fun replyToNotification(key: String, text: String): ActionResult
    fun dismissNotification(key: String): ActionResult
    fun openNotification(key: String): ActionResult
}

data class ActionExecutionContext(
    val settingsProvider: () -> BridgeSettings,
    val deviceStatusProvider: DeviceStatusProvider,
    val notifications: NotificationController,
    val allowRemoteActionsProvider: () -> Boolean = { settingsProvider().allowRemoteActions },
)

/**
 * Extensible tool/action interface.
 * Future Android actions (app.launch, clipboard.read/write, media.control, intent.send,
 * accessibility.tap, etc.) only need to implement this interface and register in ActionRegistry.
 */
interface ActionHandler {
    val capability: CapabilitySpec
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

        if (handler.capability.kind != "read" && !ctx.allowRemoteActionsProvider()) {
            return ActionResult.Failure(
                errorCode = "ACTION_DISABLED",
                message = "Remote actions are disabled in agy-pulse Companion settings (read-only mode)",
            )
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
