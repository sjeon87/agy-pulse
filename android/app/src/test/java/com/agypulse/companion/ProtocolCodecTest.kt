package com.agypulse.companion

import com.agypulse.companion.bridge.TypingIndicatorState
import com.agypulse.companion.protocol.CapabilitySpec
import com.agypulse.companion.protocol.ChatAttachmentPayload
import com.agypulse.companion.protocol.DeviceContextSnapshot
import com.agypulse.companion.protocol.IncomingServerFrame
import com.agypulse.companion.protocol.ProtocolCodec
import com.agypulse.companion.protocol.PulseJson
import com.agypulse.companion.protocol.QuietHoursModes
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ProtocolCodecTest {

    @Test
    fun encodesHelloWithCapabilitiesAndVersion() {
        val raw = ProtocolCodec.encodeHello(
            deviceId = "s25u-1",
            deviceName = "Galaxy S25 Ultra",
            model = "SM-S938N",
            androidVersion = "15",
            sdkInt = 35,
            appVersion = "0.1.0",
            sensors = listOf("notification", "device_state"),
            capabilities = listOf(
                CapabilitySpec(
                    name = "notification.reply",
                    kind = "action",
                    description = "Reply inline",
                    paramsSchema = mapOf("key" to "string", "text" to "string"),
                ),
            ),
        )
        val obj = PulseJson.parseToJsonElement(raw).jsonObject
        assertEquals(1, obj["v"]!!.jsonPrimitive.int)
        assertEquals("hello", obj["type"]!!.jsonPrimitive.content)
        assertEquals("s25u-1", obj["device_id"]!!.jsonPrimitive.content)
        assertEquals(1, obj["capabilities"]!!.jsonArray.size)
        assertEquals(
            "notification.reply",
            obj["capabilities"]!!.jsonArray[0].jsonObject["name"]!!.jsonPrimitive.content,
        )
    }

    @Test
    fun encodesEventContextAndCommandResult() {
        val evRaw = ProtocolCodec.encodeEvent(
            eventId = "and_1",
            deviceId = "s25u-1",
            timestampMs = 1797660000000L,
            kind = "notification.posted",
            dedupeKey = "notif:com.kakao.talk:abc",
            priority = "normal",
            data = buildJsonObject { put("title", "홍길동") },
        )
        val evObj = PulseJson.parseToJsonElement(evRaw).jsonObject
        assertEquals("event", evObj["type"]!!.jsonPrimitive.content)
        assertEquals("홍길동", evObj["data"]!!.jsonObject["title"]!!.jsonPrimitive.content)

        val ctxRaw = ProtocolCodec.encodeContext(
            deviceId = "s25u-1",
            timestampMs = 1797660000000L,
            context = DeviceContextSnapshot(batteryPct = 88, isCharging = true, networkType = "wifi"),
        )
        val ctxObj = PulseJson.parseToJsonElement(ctxRaw).jsonObject
        assertEquals("context", ctxObj["type"]!!.jsonPrimitive.content)
        assertEquals(88, ctxObj["data"]!!.jsonObject["battery_pct"]!!.jsonPrimitive.int)

        val resRaw = ProtocolCodec.encodeCommandResult(
            commandId = "cmd_1",
            ok = true,
            data = buildJsonObject { put("replied", true) },
        )
        val resObj = PulseJson.parseToJsonElement(resRaw).jsonObject
        assertEquals("command_result", resObj["type"]!!.jsonPrimitive.content)
        assertTrue(resObj["ok"]!!.jsonPrimitive.boolean)
    }

    @Test
    fun decodesServerFramesAccurately() {
        val helloAck = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"hello_ack","session_id":"asess_1","server_version":"0.1.0","heartbeat_interval_sec":30}""",
        ) as IncomingServerFrame.HelloAck
        assertEquals("asess_1", helloAck.sessionId)
        assertEquals(30, helloAck.heartbeatIntervalSec)

        val evAck = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"event_ack","event_id":"and_1","status":"accepted"}""",
        ) as IncomingServerFrame.EventAck
        assertEquals("and_1", evAck.eventId)
        assertEquals("accepted", evAck.status)

        val cmd = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"command","command_id":"cmd_42","action":"notification.reply","params":{"key":"k1","text":"hi"},"timeout_ms":10000}""",
        ) as IncomingServerFrame.Command
        assertEquals("cmd_42", cmd.command.commandId)
        assertEquals("notification.reply", cmd.command.action)
        assertEquals("hi", cmd.command.params["text"]!!.jsonPrimitive.content)
    }

    @Test
    fun encodesAndDecodesChatAndApprovalFrames() {
        val sendRaw = ProtocolCodec.encodeChatSend(
            clientMsgId = "cmsg_1",
            deviceId = "s25u-1",
            text = "오늘 일정 알려줘",
            attachments = listOf(ChatAttachmentPayload("pic.jpg", "image/jpeg", "YWJj", 3L)),
            timestampMs = 1797663000000L,
        )
        val sendObj = PulseJson.parseToJsonElement(sendRaw).jsonObject
        assertEquals("chat_send", sendObj["type"]!!.jsonPrimitive.content)
        assertEquals("cmsg_1", sendObj["client_msg_id"]!!.jsonPrimitive.content)
        assertEquals(1, sendObj["attachments"]!!.jsonArray.size)

        val syncRaw = ProtocolCodec.encodeChatSync(afterSeq = 12L, includeProactive = false)
        val syncObj = PulseJson.parseToJsonElement(syncRaw).jsonObject
        assertEquals("chat_sync", syncObj["type"]!!.jsonPrimitive.content)
        assertEquals(12, syncObj["after_seq"]!!.jsonPrimitive.int)
        assertFalse(syncObj["include_proactive"]!!.jsonPrimitive.boolean)

        val cancelRaw = ProtocolCodec.encodeChatCancel()
        val cancelObj = PulseJson.parseToJsonElement(cancelRaw).jsonObject
        assertEquals(1, cancelObj["v"]!!.jsonPrimitive.int)
        assertEquals("chat_cancel", cancelObj["type"]!!.jsonPrimitive.content)
        assertEquals("user_requested", cancelObj["reason"]!!.jsonPrimitive.content)

        val defaultTyping = TypingIndicatorState()
        assertFalse(defaultTyping.active)
        assertFalse(defaultTyping.cancelling)
        val cancellingTyping = TypingIndicatorState(active = true, label = "중지 중…", cancelling = true)
        assertTrue(cancellingTyping.active)
        assertTrue(cancellingTyping.cancelling)

        val decRaw = ProtocolCodec.encodeApprovalDecision("apr_9", true, always = true)
        val decObj = PulseJson.parseToJsonElement(decRaw).jsonObject
        assertEquals("approval_decision", decObj["type"]!!.jsonPrimitive.content)
        assertEquals("apr_9", decObj["approval_id"]!!.jsonPrimitive.content)
        assertTrue(decObj["approved"]!!.jsonPrimitive.boolean)
        assertTrue(decObj["always"]!!.jsonPrimitive.boolean)

        val chatAck = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"chat_ack","client_msg_id":"cmsg_1","server_msg_id":"smsg_1","seq":13,"status":"accepted"}""",
        ) as IncomingServerFrame.ChatAck
        assertEquals(13L, chatAck.seq)
        assertEquals("accepted", chatAck.status)

        val chatMsg = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"chat_message","seq":14,"message_id":"smsg_2","role":"assistant","source":"android_chat","kind":"chat.reply","title":"","text":"일정이 2건 있습니다","is_proactive":false,"timestamp_ms":1797663005000}""",
        ) as IncomingServerFrame.ChatMessage
        assertEquals("assistant", chatMsg.role)
        assertEquals(14L, chatMsg.seq)

        val typing = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"chat_typing","active":true,"label":"생각 중…"}""",
        ) as IncomingServerFrame.ChatTyping
        assertTrue(typing.active)
        assertEquals("생각 중…", typing.label)

        val apprReq = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"approval_request","approval_id":"apr_9","lane":"main","tool_name":"run_command","summary":"agy-pulse android call ui.tap","reason":"보내기 버튼 탭 · 읽기 전용 허용 목록 외 셸 명령","request_reason":"보내기 버튼 탭","policy_reason":"읽기 전용 허용 목록 외 셸 명령","turn_source":"android_chat","turn_trust":"trusted","can_always_allow":true,"allow_rule_label":"안드로이드 ui.tap","allow_rule_scope":"trusted","timestamp_ms":1797663006000}""",
        ) as IncomingServerFrame.ApprovalRequestFrame
        assertEquals("apr_9", apprReq.approvalId)
        assertEquals("run_command", apprReq.toolName)
        assertEquals("보내기 버튼 탭", apprReq.requestReason)
        assertEquals("읽기 전용 허용 목록 외 셸 명령", apprReq.policyReason)
        assertEquals("읽기 전용 허용 목록 외 셸 명령", apprReq.effectivePolicyReason)
        assertTrue(apprReq.canAlwaysAllow)
        assertEquals("안드로이드 ui.tap", apprReq.allowRuleLabel)
        assertEquals("trusted", apprReq.allowRuleScope)

        val legacyApprReq = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"approval_request","approval_id":"apr_old","lane":"main","tool_name":"run_command","summary":"agy usage","reason":"approval needed","turn_source":"telegram","turn_trust":"trusted","timestamp_ms":1797663006000}""",
        ) as IncomingServerFrame.ApprovalRequestFrame
        assertEquals("", legacyApprReq.requestReason)
        assertEquals("approval needed", legacyApprReq.effectivePolicyReason)

        val apprRes = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"approval_resolved","approval_id":"apr_9","approved":true,"reason":"telegram"}""",
        ) as IncomingServerFrame.ApprovalResolvedFrame
        assertTrue(apprRes.approved)
        assertEquals("telegram", apprRes.reason)
    }

    @Test
    fun encodesAndDecodesDaemonQuietHoursAndSilentChatMessage() {
        val getRaw = ProtocolCodec.encodeDaemonPrefsGet()
        val getObj = PulseJson.parseToJsonElement(getRaw).jsonObject
        assertEquals("daemon_prefs_get", getObj["type"]!!.jsonPrimitive.content)

        val setRaw = ProtocolCodec.encodeDaemonPrefsSet(
            enabled = true,
            start = "23:30",
            end = "07:00",
            mode = QuietHoursModes.SILENT,
        )
        val setObj = PulseJson.parseToJsonElement(setRaw).jsonObject
        assertEquals("daemon_prefs_set", setObj["type"]!!.jsonPrimitive.content)
        val qhObj = setObj["quiet_hours"]!!.jsonObject
        assertTrue(qhObj["enabled"]!!.jsonPrimitive.boolean)
        assertEquals("23:30", qhObj["start"]!!.jsonPrimitive.content)
        assertEquals("07:00", qhObj["end"]!!.jsonPrimitive.content)
        assertEquals("silent", qhObj["mode"]!!.jsonPrimitive.content)

        val helloAck = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"hello_ack","session_id":"asess_2","server_version":"0.1.0","heartbeat_interval_sec":30,"daemon_prefs":{"quiet_hours":{"enabled":true,"start":"23:30","end":"07:30","mode":"silent","timezone":"Asia/Seoul","active_now":true}}}""",
        ) as IncomingServerFrame.HelloAck
        val ackQh = helloAck.quietHours!!
        assertTrue(ackQh.enabled)
        assertEquals("23:30", ackQh.start)
        assertEquals("07:30", ackQh.end)
        assertEquals(QuietHoursModes.SILENT, ackQh.mode)
        assertEquals("Asia/Seoul", ackQh.timezone)
        assertTrue(ackQh.activeNow)

        val prefsErr = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"daemon_prefs","quiet_hours":{"enabled":false,"start":"23:00","end":"07:30","mode":"digest","timezone":"Asia/Seoul","active_now":false},"ok":false,"error":"Invalid HH:MM time"}""",
        ) as IncomingServerFrame.DaemonPrefs
        assertFalse(prefsErr.ok)
        assertEquals("Invalid HH:MM time", prefsErr.error)
        assertEquals(QuietHoursModes.DIGEST, prefsErr.quietHours!!.mode)

        val silentMsg = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"chat_message","seq":20,"message_id":"smsg_20","role":"proactive","source":"email","kind":"email.received","title":"3GPP","text":"삭제 완료","is_proactive":true,"silent":true,"timestamp_ms":1797663010000}""",
        ) as IncomingServerFrame.ChatMessage
        assertTrue(silentMsg.isProactive)
        assertTrue(silentMsg.silent)

        val loudMsg = ProtocolCodec.decodeServerFrame(
            """{"v":1,"type":"chat_message","seq":21,"message_id":"smsg_21","role":"proactive","source":"email","kind":"email.received","title":"Alert","text":"알림","is_proactive":true,"timestamp_ms":1797663011000}""",
        ) as IncomingServerFrame.ChatMessage
        assertFalse(loudMsg.silent)
    }
}
