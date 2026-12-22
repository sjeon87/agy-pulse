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
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put

data class QuickActionCandidate(
    val index: Int,
    val title: String,
    val hasIntent: Boolean = true,
)

sealed interface QuickActionMatch {
    data class Matched(val candidate: QuickActionCandidate) : QuickActionMatch
    data class Error(val errorCode: String, val message: String) : QuickActionMatch
}

object QuickActionMatcher {
    fun resolve(
        candidates: List<QuickActionCandidate>,
        actionTitle: String?,
        actionIndex: Int?,
    ): QuickActionMatch {
        if (candidates.isEmpty()) {
            return QuickActionMatch.Error("NOT_FOUND", "Notification has no quick actions")
        }
        val cleanTitle = actionTitle?.trim().orEmpty()
        if (actionIndex == null && cleanTitle.isEmpty()) {
            return QuickActionMatch.Error(
                "INVALID_PARAMS",
                "Either 'action_title' or 'action_index' is required",
            )
        }
        val available = candidates.joinToString(", ") { "[${it.index}] ${it.title.ifBlank { "(untitled)" }}" }

        if (actionIndex != null) {
            val byIdx = candidates.firstOrNull { it.index == actionIndex }
                ?: return QuickActionMatch.Error(
                    "NOT_FOUND",
                    "Action index $actionIndex not found. Available: $available",
                )
            if (cleanTitle.isNotEmpty() && !byIdx.title.trim().equals(cleanTitle, ignoreCase = true)) {
                return QuickActionMatch.Error(
                    "NOT_FOUND",
                    "Action at index $actionIndex is '${byIdx.title}', not '$cleanTitle'. Available: $available",
                )
            }
            if (!byIdx.hasIntent) {
                return QuickActionMatch.Error(
                    "NOT_FOUND",
                    "Action [${byIdx.index}] '${byIdx.title}' has no executable actionIntent",
                )
            }
            return QuickActionMatch.Matched(byIdx)
        }

        val exact = candidates.filter { it.title.trim().equals(cleanTitle, ignoreCase = true) }
        if (exact.isNotEmpty()) {
            val executable = exact.filter { it.hasIntent }
            return when {
                executable.size == 1 -> QuickActionMatch.Matched(executable[0])
                executable.size > 1 -> QuickActionMatch.Error(
                    "INVALID_PARAMS",
                    "Multiple actions match '$cleanTitle'; specify 'action_index'. Available: $available",
                )
                else -> QuickActionMatch.Error(
                    "NOT_FOUND",
                    "Matching action '$cleanTitle' has no executable actionIntent",
                )
            }
        }

        val partial = candidates.filter { it.hasIntent && it.title.contains(cleanTitle, ignoreCase = true) }
        return when {
            partial.size == 1 -> QuickActionMatch.Matched(partial[0])
            partial.size > 1 -> QuickActionMatch.Error(
                "INVALID_PARAMS",
                "Ambiguous action_title '$cleanTitle'; specify exact title or 'action_index'. Available: $available",
            )
            else -> QuickActionMatch.Error(
                "NOT_FOUND",
                "No quick action matching '$cleanTitle'. Available: $available",
            )
        }
    }
}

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

class NotificationInvokeAction : ActionHandler {
    override val capability: CapabilitySpec = CapabilitySpec(
        name = ActionPermissionKeys.ACTION,
        kind = "action",
        description = "Invoke a quick action button on an active notification by action_title or action_index",
        paramsSchema = mapOf(
            "key" to "string",
            "action_title" to "string?",
            "action_index" to "int?",
            "text" to "string?",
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
        if (key.isEmpty()) {
            return ActionResult.Failure("INVALID_PARAMS", "Missing required parameter 'key'")
        }
        val actionTitle = (params["action_title"] ?: params["title"])?.jsonPrimitive?.contentOrNull?.trim()?.ifEmpty { null }
        val indexRaw = params["action_index"] ?: params["index"]
        val actionIndex = indexRaw?.jsonPrimitive?.intOrNull
        if (indexRaw != null && actionIndex == null) {
            return ActionResult.Failure("INVALID_PARAMS", "'action_index' must be an integer")
        }
        if (actionTitle == null && actionIndex == null) {
            return ActionResult.Failure(
                "INVALID_PARAMS",
                "Either 'action_title' or 'action_index' is required",
            )
        }
        val text = params["text"]?.jsonPrimitive?.contentOrNull?.ifBlank { null }
        return ctx.notifications.invokeNotificationAction(
            key = key,
            actionTitle = actionTitle,
            actionIndex = actionIndex,
            text = text,
        )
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
