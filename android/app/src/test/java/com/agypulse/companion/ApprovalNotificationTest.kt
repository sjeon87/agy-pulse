package com.agypulse.companion

import com.agypulse.companion.bridge.ApprovalNotificationHelper
import com.agypulse.companion.bridge.ParsedApprovalAction
import com.agypulse.companion.protocol.IncomingServerFrame
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ApprovalNotificationTest {

    @Test
    fun parsesQuickActionBroadcastIntentActions() {
        assertEquals(
            ParsedApprovalAction(approved = true, always = false),
            ApprovalNotificationHelper.parseApprovalAction(ApprovalNotificationHelper.ACTION_APPROVE),
        )
        assertEquals(
            ParsedApprovalAction(approved = true, always = true),
            ApprovalNotificationHelper.parseApprovalAction(ApprovalNotificationHelper.ACTION_APPROVE_ALWAYS),
        )
        assertEquals(
            ParsedApprovalAction(approved = false, always = false),
            ApprovalNotificationHelper.parseApprovalAction(ApprovalNotificationHelper.ACTION_REJECT),
        )
        assertNull(ApprovalNotificationHelper.parseApprovalAction("com.agypulse.companion.action.OTHER"))
        assertNull(ApprovalNotificationHelper.parseApprovalAction(null))
        assertEquals(true, ApprovalNotificationHelper.parseActionDecision(ApprovalNotificationHelper.ACTION_APPROVE_ALWAYS))
    }

    @Test
    fun producesDeterministicAndDistinctNotificationIdentifiers() {
        assertEquals("approval:apr_1111", ApprovalNotificationHelper.approvalNotificationTag("apr_1111"))
        assertNotEquals(
            ApprovalNotificationHelper.approvalNotificationTag("apr_1111"),
            ApprovalNotificationHelper.approvalNotificationTag("apr_2222"),
        )

        val uriApprove1 = ApprovalNotificationHelper.actionUriString("apr_1111", "approve")
        val uriAlways1 = ApprovalNotificationHelper.actionUriString("apr_1111", "approve_always")
        val uriReject1 = ApprovalNotificationHelper.actionUriString("apr_1111", "reject")
        val uriOpen1 = ApprovalNotificationHelper.actionUriString("apr_1111", "open")
        val uriApprove2 = ApprovalNotificationHelper.actionUriString("apr_2222", "approve")

        assertEquals(setOf(uriApprove1, uriAlways1, uriReject1, uriOpen1, uriApprove2).size, 5)
        assertTrue(uriApprove1.startsWith("agypulse://approval/"))

        val encodedSpecial = ApprovalNotificationHelper.actionUriString("apr/a b", "approve")
        assertFalse(encodedSpecial.contains(" "))

        val rcOpen = ApprovalNotificationHelper.requestCodeFor("apr_1111", ApprovalNotificationHelper.SLOT_OPEN)
        val rcApprove = ApprovalNotificationHelper.requestCodeFor("apr_1111", ApprovalNotificationHelper.SLOT_APPROVE)
        val rcReject = ApprovalNotificationHelper.requestCodeFor("apr_1111", ApprovalNotificationHelper.SLOT_REJECT)
        val rcAlways = ApprovalNotificationHelper.requestCodeFor("apr_1111", ApprovalNotificationHelper.SLOT_APPROVE_ALWAYS)
        assertEquals(setOf(rcOpen, rcApprove, rcReject, rcAlways).size, 4)
    }

    @Test
    fun formatsUntrustedAndTrustedApprovalNotificationContent() {
        val untrustedFrame = IncomingServerFrame.ApprovalRequestFrame(
            approvalId = "apr_abcd1234",
            lane = "main",
            toolName = "run_command",
            summary = "agy-pulse android call ui.tap --params '{\"text\":\"보내기\"}'",
            reason = "사용자 답장 전송 버튼 탭 · 외부 이벤트 턴에서 화면 조작 도구 실행",
            requestReason = "사용자 답장 전송 버튼 탭",
            policyReason = "외부 이벤트 턴에서 화면 조작 도구 실행",
            turnSource = "android",
            turnTrust = "untrusted",
            canAlwaysAllow = true,
            allowRuleLabel = "안드로이드 ui.tap",
            allowRuleScope = "any",
            timestampMs = 1797663006000L,
        )
        val untrusted = ApprovalNotificationHelper.formatApprovalContent(untrustedFrame)
        assertEquals("🔐 도구 실행 승인 (run_command)", untrusted.title)
        assertEquals("⚠️ 비신뢰 · android", untrusted.subText)
        assertTrue(untrusted.collapsedText.startsWith("사용자 답장 전송 버튼 탭 · "))
        assertTrue(untrusted.collapsedText.contains("ui.tap"))
        assertTrue(untrusted.expandedText.startsWith("요청 이유: 사용자 답장 전송 버튼 탭"))
        assertTrue(untrusted.expandedText.contains("사유: 외부 이벤트 턴에서 화면 조작 도구 실행"))
        assertTrue(untrusted.expandedText.contains("항상 허용 시: 안드로이드 ui.tap (비신뢰 포함)"))
        assertTrue(untrusted.expandedText.contains("출처: android (⚠️ 외부/비신뢰)"))
        assertTrue(untrusted.expandedText.contains("ID: apr_abcd1234"))
        assertFalse(untrusted.publicText.contains("ui.tap"))

        val trustedFrame = untrustedFrame.copy(
            approvalId = "apr_ef567890",
            turnSource = "android_chat",
            turnTrust = "trusted",
            reason = "",
            requestReason = "",
            policyReason = "",
            canAlwaysAllow = false,
            allowRuleLabel = "",
            allowRuleScope = "",
        )
        val trusted = ApprovalNotificationHelper.formatApprovalContent(trustedFrame)
        assertEquals("android_chat", trusted.subText)
        assertTrue(trusted.expandedText.contains("출처: android_chat (신뢰)"))
        assertFalse(trusted.expandedText.contains("요청 이유:"))
        assertFalse(trusted.expandedText.contains("사유:"))
        assertFalse(trusted.expandedText.contains("항상 허용 시:"))
    }

    @Test
    fun formatsOfflineErrorBannerAndSendingStatus() {
        val frame = IncomingServerFrame.ApprovalRequestFrame(
            approvalId = "apr_retry1",
            lane = "main",
            toolName = "run_command",
            summary = "rm -rf /tmp/test",
            reason = "destructive shell command",
            turnSource = "telegram",
            turnTrust = "trusted",
            timestampMs = 1797663006000L,
        )
        val withError = ApprovalNotificationHelper.formatApprovalContent(
            frame = frame,
            errorBanner = "데몬과 연결되지 않아 전송하지 못했습니다.",
        )
        assertEquals("⚠️ 데몬과 연결되지 않아 전송하지 못했습니다.", withError.collapsedText)
        assertTrue(withError.expandedText.startsWith("⚠️ 데몬과 연결되지 않아 전송하지 못했습니다."))
        assertTrue(withError.expandedText.contains("rm -rf /tmp/test"))

        val (approveTitle, approveBody) = ApprovalNotificationHelper.formatSendingContent(frame, approved = true, always = false)
        val (alwaysTitle, _) = ApprovalNotificationHelper.formatSendingContent(frame, approved = true, always = true)
        val (rejectTitle, _) = ApprovalNotificationHelper.formatSendingContent(frame, approved = false, always = false)
        assertTrue(approveTitle.contains("승인 전송 중"))
        assertTrue(alwaysTitle.contains("항상 허용 전송 중"))
        assertTrue(rejectTitle.contains("거절 전송 중"))
        assertTrue(approveBody.isNotBlank())
    }
}
