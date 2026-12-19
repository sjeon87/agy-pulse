package com.agypulse.companion.action

import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.protocol.CapabilitySpec
import com.agypulse.companion.protocol.NotificationPayload
import com.agypulse.companion.protocol.PulseJson
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put

class NotificationsListAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = "notifications.list",
        kind = "read",
        description = "List currently active status bar notifications on the device",
        paramsSchema = mapOf(
            "package_name" to "string?",
            "include_ongoing" to "boolean?",
        ),
    )

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.notifications.isListenerConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Notification listener permission is not granted or service is disconnected",
            )
        }
        val pkgFilter = params["package_name"]?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        val includeOngoing = params["include_ongoing"]?.jsonPrimitive?.booleanOrNull ?: false
        val items = ctx.notifications.listActiveNotifications(pkgFilter, includeOngoing)
        val data = buildJsonObject {
            put("count", items.size)
            put(
                "notifications",
                buildJsonArray {
                    items.forEach { item ->
                        add(PulseJson.encodeToJsonElement(NotificationPayload.serializer(), item))
                    }
                },
            )
        }
        return ActionResult.Success(data)
    }
}

class NotificationReplyAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = ActionPermissionKeys.REPLY,
        kind = "action",
        description = "Send an inline reply to an active notification exposing RemoteInput",
        paramsSchema = mapOf(
            "key" to "string",
            "text" to "string",
        ),
    )

    override val supportsPerAppPolicy: Boolean = true

    override fun resolveTargetPackage(params: JsonObject, ctx: ActionExecutionContext): String? {
        val key = params["key"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        if (key.isEmpty() || !ctx.notifications.isListenerConnected()) return null
        return ctx.notifications.resolvePackageForKey(key)
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.notifications.isListenerConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Notification listener service is not connected",
            )
        }
        val key = params["key"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        val text = params["text"]?.jsonPrimitive?.contentOrNull.orEmpty()
        if (key.isEmpty() || text.isBlank()) {
            return ActionResult.Failure(
                errorCode = "INVALID_PARAMS",
                message = "Both 'key' and non-blank 'text' are required",
            )
        }
        return ctx.notifications.replyToNotification(key, text)
    }
}

class NotificationDismissAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = ActionPermissionKeys.DISMISS,
        kind = "action",
        description = "Dismiss a clearable status bar notification by key",
        paramsSchema = mapOf("key" to "string"),
    )

    override val supportsPerAppPolicy: Boolean = true

    override fun resolveTargetPackage(params: JsonObject, ctx: ActionExecutionContext): String? {
        val key = params["key"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        if (key.isEmpty() || !ctx.notifications.isListenerConnected()) return null
        return ctx.notifications.resolvePackageForKey(key)
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.notifications.isListenerConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Notification listener service is not connected",
            )
        }
        val key = params["key"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        if (key.isEmpty()) {
            return ActionResult.Failure("INVALID_PARAMS", "Missing required parameter 'key'")
        }
        return ctx.notifications.dismissNotification(key)
    }
}

class NotificationOpenAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = ActionPermissionKeys.OPEN,
        kind = "action",
        description = "Trigger an active notification's contentIntent on the device",
        paramsSchema = mapOf("key" to "string"),
    )

    override val supportsPerAppPolicy: Boolean = true

    override fun resolveTargetPackage(params: JsonObject, ctx: ActionExecutionContext): String? {
        val key = params["key"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        if (key.isEmpty() || !ctx.notifications.isListenerConnected()) return null
        return ctx.notifications.resolvePackageForKey(key)
    }

    override suspend fun execute(params: JsonObject, ctx: ActionExecutionContext): ActionResult {
        if (!ctx.notifications.isListenerConnected()) {
            return ActionResult.Failure(
                errorCode = "PERMISSION_DENIED",
                message = "Notification listener service is not connected",
            )
        }
        val key = params["key"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        if (key.isEmpty()) {
            return ActionResult.Failure("INVALID_PARAMS", "Missing required parameter 'key'")
        }
        return ctx.notifications.openNotification(key)
    }
}
