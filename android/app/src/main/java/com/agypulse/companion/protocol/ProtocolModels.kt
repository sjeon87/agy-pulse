package com.agypulse.companion.protocol

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

object ProtocolConstants {
    const val VERSION = 1
}

object QuietHoursModes {
    const val DIGEST = "digest"
    const val SILENT = "silent"
}

data class QuietHoursPrefs(
    val enabled: Boolean = false,
    val start: String = "23:00",
    val end: String = "07:30",
    val mode: String = QuietHoursModes.DIGEST,
    val timezone: String = "Asia/Seoul",
    val activeNow: Boolean = false,
)

val PulseJson: Json = Json {
    ignoreUnknownKeys = true
    encodeDefaults = true
    explicitNulls = true
}

@Serializable
data class CapabilitySpec(
    val name: String,
    val kind: String, // "read" | "action"
    val description: String,
    @SerialName("params_schema") val paramsSchema: Map<String, String> = emptyMap(),
)

@Serializable
data class NotificationMessageItem(
    val sender: String = "",
    val text: String = "",
    @SerialName("timestamp_ms") val timestampMs: Long = 0L,
)

@Serializable
data class NotificationActionItem(
    val index: Int,
    val title: String,
    @SerialName("has_remote_input") val hasRemoteInput: Boolean = false,
    @SerialName("requires_auth") val requiresAuth: Boolean = false,
    @SerialName("semantic_action") val semanticAction: String = "",
)

@Serializable
data class NotificationPayload(
    val key: String,
    @SerialName("package_name") val packageName: String,
    @SerialName("app_name") val appName: String,
    @SerialName("channel_id") val channelId: String = "",
    val category: String = "",
    val title: String = "",
    val text: String = "",
    @SerialName("big_text") val bigText: String = "",
    @SerialName("sub_text") val subText: String = "",
    @SerialName("conversation_title") val conversationTitle: String = "",
    val messages: List<NotificationMessageItem> = emptyList(),
    @SerialName("post_time_ms") val postTimeMs: Long = 0L,
    @SerialName("is_ongoing") val isOngoing: Boolean = false,
    @SerialName("is_clearable") val isClearable: Boolean = true,
    @SerialName("is_group_summary") val isGroupSummary: Boolean = false,
    @SerialName("can_reply") val canReply: Boolean = false,
    @SerialName("reply_action_title") val replyActionTitle: String = "",
    val actions: List<String> = emptyList(),
    @SerialName("action_items") val actionItems: List<NotificationActionItem> = emptyList(),
)

@Serializable
data class DeviceContextSnapshot(
    @SerialName("battery_pct") val batteryPct: Int = -1,
    @SerialName("is_charging") val isCharging: Boolean = false,
    @SerialName("charge_source") val chargeSource: String = "none",
    @SerialName("network_type") val networkType: String = "none",
    @SerialName("screen_on") val screenOn: Boolean = true,
    @SerialName("device_locked") val deviceLocked: Boolean = false,
    @SerialName("ringer_mode") val ringerMode: String = "unknown",
    @SerialName("notification_listener_connected") val notificationListenerConnected: Boolean = false,
    @SerialName("accessibility_service_connected") val accessibilityServiceConnected: Boolean = false,
    @SerialName("foreground_package") val foregroundPackage: String = "",
    @SerialName("actions_enabled") val actionsEnabled: Boolean = false,
    @SerialName("active_notification_count") val activeNotificationCount: Int = 0,
)

@Serializable
data class ChatAttachmentPayload(
    val filename: String,
    @SerialName("mime_type") val mimeType: String,
    @SerialName("data_base64") val dataBase64: String,
    @SerialName("size_bytes") val sizeBytes: Long = 0L,
)

data class IncomingCommand(
    val commandId: String,
    val action: String,
    val params: JsonObject,
    val timeoutMs: Long,
)

sealed interface IncomingServerFrame {
    data class HelloAck(
        val sessionId: String,
        val serverVersion: String,
        val heartbeatIntervalSec: Int,
        val quietHours: QuietHoursPrefs? = null,
    ) : IncomingServerFrame

    data class DaemonPrefs(
        val quietHours: QuietHoursPrefs? = null,
        val ok: Boolean = true,
        val error: String = "",
    ) : IncomingServerFrame

    data class EventAck(
        val eventId: String,
        val status: String,
    ) : IncomingServerFrame

    data class Command(val command: IncomingCommand) : IncomingServerFrame

    data class ChatAck(
        val clientMsgId: String,
        val serverMsgId: String,
        val seq: Long,
        val status: String,
        val error: String = "",
    ) : IncomingServerFrame

    data class ChatMessage(
        val seq: Long,
        val messageId: String,
        val clientMsgId: String?,
        val role: String,
        val source: String,
        val kind: String,
        val title: String,
        val text: String,
        val replyToClientMsgId: String?,
        val isProactive: Boolean,
        val silent: Boolean = false,
        val timestampMs: Long,
    ) : IncomingServerFrame

    data class ChatTyping(
        val active: Boolean,
        val label: String,
    ) : IncomingServerFrame

    data class ApprovalRequestFrame(
        val approvalId: String,
        val lane: String,
        val toolName: String,
        val summary: String,
        val reason: String,
        val turnSource: String,
        val turnTrust: String,
        val requestReason: String = "",
        val policyReason: String = "",
        val canAlwaysAllow: Boolean = false,
        val allowRuleLabel: String = "",
        val allowRuleScope: String = "",
        val timestampMs: Long,
    ) : IncomingServerFrame {
        val effectivePolicyReason: String
            get() {
                val p = policyReason.trim()
                if (p.isNotEmpty()) return p
                val r = reason.trim()
                val req = requestReason.trim()
                if (req.isNotEmpty() && r == req) return ""
                return r
            }
    }

    data class ApprovalResolvedFrame(
        val approvalId: String,
        val approved: Boolean,
        val reason: String,
    ) : IncomingServerFrame

    data class Ping(val tsMs: Long) : IncomingServerFrame
    data class Pong(val tsMs: Long) : IncomingServerFrame
    data class Unknown(val type: String) : IncomingServerFrame
}

object ProtocolCodec {

    fun encodeHello(
        deviceId: String,
        deviceName: String,
        model: String,
        androidVersion: String,
        sdkInt: Int,
        appVersion: String,
        sensors: List<String>,
        capabilities: List<CapabilitySpec>,
        receiveProactive: Boolean = true,
    ): String {
        val obj = buildJsonObject {
            put("v", ProtocolConstants.VERSION)
            put("type", "hello")
            put("device_id", deviceId)
            put("device_name", deviceName)
            put("model", model)
            put("android_version", androidVersion)
            put("sdk_int", sdkInt)
            put("app_version", appVersion)
            put("receive_proactive", receiveProactive)
            put("sensors", buildJsonArray { sensors.forEach { add(JsonPrimitive(it)) } })
            put(
                "capabilities",
                buildJsonArray {
                    capabilities.forEach { cap ->
                        add(
                            buildJsonObject {
                                put("name", cap.name)
                                put("kind", cap.kind)
                                put("description", cap.description)
                                put(
                                    "params_schema",
                                    buildJsonObject {
                                        cap.paramsSchema.forEach { (k, v) -> put(k, v) }
                                    },
                                )
                            },
                        )
                    }
                },
            )
        }
        return obj.toString()
    }

    fun encodeEvent(
        eventId: String,
        deviceId: String,
        timestampMs: Long,
        kind: String,
        dedupeKey: String,
        priority: String,
        data: JsonObject,
    ): String {
        val obj = buildJsonObject {
            put("v", ProtocolConstants.VERSION)
            put("type", "event")
            put("event_id", eventId)
            put("device_id", deviceId)
            put("timestamp_ms", timestampMs)
            put("kind", kind)
            put("dedupe_key", dedupeKey)
            put("priority", priority)
            put("data", data)
        }
        return obj.toString()
    }

    fun encodeContext(
        deviceId: String,
        timestampMs: Long,
        context: DeviceContextSnapshot,
    ): String {
        val dataObj = PulseJson.encodeToJsonElement(DeviceContextSnapshot.serializer(), context).jsonObject
        val obj = buildJsonObject {
            put("v", ProtocolConstants.VERSION)
            put("type", "context")
            put("device_id", deviceId)
            put("timestamp_ms", timestampMs)
            put("data", dataObj)
        }
        return obj.toString()
    }

    fun encodeCommandResult(
        commandId: String,
        ok: Boolean,
        data: JsonElement? = null,
        error: String? = null,
        errorCode: String? = null,
    ): String {
        val obj = buildJsonObject {
            put("v", ProtocolConstants.VERSION)
            put("type", "command_result")
            put("command_id", commandId)
            put("ok", ok)
            put("data", data ?: JsonNull)
            put("error", error?.let { JsonPrimitive(it) } ?: JsonNull)
            put("error_code", errorCode?.let { JsonPrimitive(it) } ?: JsonNull)
        }
        return obj.toString()
    }

    fun encodeChatSend(
        clientMsgId: String,
        deviceId: String,
        text: String,
        attachments: List<ChatAttachmentPayload>,
        timestampMs: Long,
    ): String {
        val obj = buildJsonObject {
            put("v", ProtocolConstants.VERSION)
            put("type", "chat_send")
            put("client_msg_id", clientMsgId)
            put("device_id", deviceId)
            put("text", text)
            put("timestamp_ms", timestampMs)
            if (attachments.isNotEmpty()) {
                put(
                    "attachments",
                    buildJsonArray {
                        attachments.forEach { att ->
                            add(
                                buildJsonObject {
                                    put("filename", att.filename)
                                    put("mime_type", att.mimeType)
                                    put("data_base64", att.dataBase64)
                                },
                            )
                        }
                    },
                )
            }
        }
        return obj.toString()
    }

    fun encodeChatSync(afterSeq: Long, includeProactive: Boolean, limit: Int = 100): String = buildJsonObject {
        put("v", ProtocolConstants.VERSION)
        put("type", "chat_sync")
        put("after_seq", afterSeq)
        put("include_proactive", includeProactive)
        put("limit", limit)
    }.toString()

    fun encodeChatCancel(reason: String = "user_requested"): String = buildJsonObject {
        put("v", ProtocolConstants.VERSION)
        put("type", "chat_cancel")
        put("reason", reason)
    }.toString()

    fun encodeChatPrefs(receiveProactive: Boolean): String = buildJsonObject {
        put("v", ProtocolConstants.VERSION)
        put("type", "chat_prefs")
        put("receive_proactive", receiveProactive)
    }.toString()

    fun encodeDaemonPrefsGet(): String = buildJsonObject {
        put("v", ProtocolConstants.VERSION)
        put("type", "daemon_prefs_get")
    }.toString()

    fun encodeDaemonPrefsSet(
        enabled: Boolean,
        start: String,
        end: String,
        mode: String,
    ): String = buildJsonObject {
        put("v", ProtocolConstants.VERSION)
        put("type", "daemon_prefs_set")
        put(
            "quiet_hours",
            buildJsonObject {
                put("enabled", enabled)
                put("start", start)
                put("end", end)
                put("mode", mode)
            },
        )
    }.toString()

    fun encodeApprovalDecision(approvalId: String, approved: Boolean, always: Boolean = false): String = buildJsonObject {
        put("v", ProtocolConstants.VERSION)
        put("type", "approval_decision")
        put("approval_id", approvalId)
        put("approved", approved)
        put("always", always)
    }.toString()

    fun encodePing(tsMs: Long): String = buildJsonObject {
        put("v", ProtocolConstants.VERSION)
        put("type", "ping")
        put("ts_ms", tsMs)
    }.toString()

    fun encodePong(tsMs: Long): String = buildJsonObject {
        put("v", ProtocolConstants.VERSION)
        put("type", "pong")
        put("ts_ms", tsMs)
    }.toString()

    private fun parseQuietHours(obj: JsonObject?): QuietHoursPrefs? {
        if (obj == null) return null
        val start = obj["start"]?.jsonPrimitive?.contentOrNull?.takeIf { it.isNotBlank() } ?: "23:00"
        val end = obj["end"]?.jsonPrimitive?.contentOrNull?.takeIf { it.isNotBlank() } ?: "07:30"
        val rawMode = obj["mode"]?.jsonPrimitive?.contentOrNull?.lowercase().orEmpty()
        val mode = if (rawMode == QuietHoursModes.SILENT) QuietHoursModes.SILENT else QuietHoursModes.DIGEST
        return QuietHoursPrefs(
            enabled = obj["enabled"]?.jsonPrimitive?.booleanOrNull ?: false,
            start = start,
            end = end,
            mode = mode,
            timezone = obj["timezone"]?.jsonPrimitive?.contentOrNull?.takeIf { it.isNotBlank() } ?: "Asia/Seoul",
            activeNow = obj["active_now"]?.jsonPrimitive?.booleanOrNull ?: false,
        )
    }

    fun decodeServerFrame(raw: String): IncomingServerFrame {
        val obj = PulseJson.parseToJsonElement(raw).jsonObject
        val type = obj["type"]?.jsonPrimitive?.contentOrNull?.lowercase().orEmpty()
        return when (type) {
            "hello_ack" -> {
                val prefsObj = obj["daemon_prefs"] as? JsonObject
                val qhObj = prefsObj?.get("quiet_hours") as? JsonObject
                IncomingServerFrame.HelloAck(
                    sessionId = obj["session_id"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                    serverVersion = obj["server_version"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                    heartbeatIntervalSec = obj["heartbeat_interval_sec"]?.jsonPrimitive?.intOrNull ?: 30,
                    quietHours = parseQuietHours(qhObj),
                )
            }

            "daemon_prefs" -> IncomingServerFrame.DaemonPrefs(
                quietHours = parseQuietHours(obj["quiet_hours"] as? JsonObject),
                ok = obj["ok"]?.jsonPrimitive?.booleanOrNull ?: true,
                error = obj["error"]?.jsonPrimitive?.contentOrNull.orEmpty(),
            )

            "event_ack" -> IncomingServerFrame.EventAck(
                eventId = obj["event_id"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                status = obj["status"]?.jsonPrimitive?.contentOrNull ?: "accepted",
            )

            "command" -> IncomingServerFrame.Command(
                IncomingCommand(
                    commandId = obj["command_id"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                    action = obj["action"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                    params = obj["params"] as? JsonObject ?: buildJsonObject {},
                    timeoutMs = obj["timeout_ms"]?.jsonPrimitive?.longOrNull ?: 15_000L,
                ),
            )

            "chat_ack" -> IncomingServerFrame.ChatAck(
                clientMsgId = obj["client_msg_id"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                serverMsgId = obj["server_msg_id"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                seq = obj["seq"]?.jsonPrimitive?.longOrNull ?: 0L,
                status = obj["status"]?.jsonPrimitive?.contentOrNull ?: "accepted",
                error = obj["error"]?.jsonPrimitive?.contentOrNull.orEmpty(),
            )

            "chat_message" -> IncomingServerFrame.ChatMessage(
                seq = obj["seq"]?.jsonPrimitive?.longOrNull ?: 0L,
                messageId = obj["message_id"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                clientMsgId = obj["client_msg_id"]?.jsonPrimitive?.contentOrNull,
                role = obj["role"]?.jsonPrimitive?.contentOrNull ?: "assistant",
                source = obj["source"]?.jsonPrimitive?.contentOrNull ?: "android_chat",
                kind = obj["kind"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                title = obj["title"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                text = obj["text"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                replyToClientMsgId = obj["reply_to_client_msg_id"]?.jsonPrimitive?.contentOrNull,
                isProactive = obj["is_proactive"]?.jsonPrimitive?.booleanOrNull ?: false,
                silent = obj["silent"]?.jsonPrimitive?.booleanOrNull ?: false,
                timestampMs = obj["timestamp_ms"]?.jsonPrimitive?.longOrNull ?: System.currentTimeMillis(),
            )

            "chat_typing" -> IncomingServerFrame.ChatTyping(
                active = obj["active"]?.jsonPrimitive?.booleanOrNull ?: false,
                label = obj["label"]?.jsonPrimitive?.contentOrNull.orEmpty(),
            )

            "approval_request" -> IncomingServerFrame.ApprovalRequestFrame(
                approvalId = obj["approval_id"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                lane = obj["lane"]?.jsonPrimitive?.contentOrNull ?: "main",
                toolName = obj["tool_name"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                summary = obj["summary"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                reason = obj["reason"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                turnSource = obj["turn_source"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                turnTrust = obj["turn_trust"]?.jsonPrimitive?.contentOrNull ?: "untrusted",
                requestReason = obj["request_reason"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                policyReason = obj["policy_reason"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                canAlwaysAllow = obj["can_always_allow"]?.jsonPrimitive?.booleanOrNull ?: false,
                allowRuleLabel = obj["allow_rule_label"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                allowRuleScope = obj["allow_rule_scope"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                timestampMs = obj["timestamp_ms"]?.jsonPrimitive?.longOrNull ?: System.currentTimeMillis(),
            )

            "approval_resolved" -> IncomingServerFrame.ApprovalResolvedFrame(
                approvalId = obj["approval_id"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                approved = obj["approved"]?.jsonPrimitive?.booleanOrNull ?: false,
                reason = obj["reason"]?.jsonPrimitive?.contentOrNull.orEmpty(),
            )

            "ping" -> IncomingServerFrame.Ping(
                tsMs = obj["ts_ms"]?.jsonPrimitive?.longOrNull ?: System.currentTimeMillis(),
            )

            "pong" -> IncomingServerFrame.Pong(
                tsMs = obj["ts_ms"]?.jsonPrimitive?.longOrNull ?: System.currentTimeMillis(),
            )

            else -> IncomingServerFrame.Unknown(type)
        }
    }
}
