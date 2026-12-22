package com.agypulse.companion.bridge

import android.Manifest
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.agypulse.companion.AgyPulseApp
import com.agypulse.companion.R
import com.agypulse.companion.protocol.IncomingServerFrame
import com.agypulse.companion.ui.MainActivity
import java.net.URLEncoder
import java.nio.charset.StandardCharsets

data class ApprovalNotificationContent(
    val title: String,
    val collapsedText: String,
    val expandedText: String,
    val subText: String?,
    val publicTitle: String,
    val publicText: String,
)

data class ParsedApprovalAction(
    val approved: Boolean,
    val always: Boolean,
)

object ApprovalNotificationHelper {
    const val APPROVAL_NOTIFICATION_ID = 3001

    const val ACTION_APPROVE = "com.agypulse.companion.action.APPROVAL_APPROVE"
    const val ACTION_APPROVE_ALWAYS = "com.agypulse.companion.action.APPROVAL_APPROVE_ALWAYS"
    const val ACTION_REJECT = "com.agypulse.companion.action.APPROVAL_REJECT"

    const val EXTRA_APPROVAL_ID = "extra_approval_id"
    const val EXTRA_LANE = "extra_lane"
    const val EXTRA_TOOL_NAME = "extra_tool_name"
    const val EXTRA_SUMMARY = "extra_summary"
    const val EXTRA_REASON = "extra_reason"
    const val EXTRA_REQUEST_REASON = "extra_request_reason"
    const val EXTRA_POLICY_REASON = "extra_policy_reason"
    const val EXTRA_TURN_SOURCE = "extra_turn_source"
    const val EXTRA_TURN_TRUST = "extra_turn_trust"
    const val EXTRA_CAN_ALWAYS_ALLOW = "extra_can_always_allow"
    const val EXTRA_ALLOW_RULE_LABEL = "extra_allow_rule_label"
    const val EXTRA_ALLOW_RULE_SCOPE = "extra_allow_rule_scope"
    const val EXTRA_TIMESTAMP_MS = "extra_timestamp_ms"

    internal const val SLOT_OPEN = 0
    internal const val SLOT_APPROVE = 1
    internal const val SLOT_REJECT = 2
    internal const val SLOT_APPROVE_ALWAYS = 3

    fun approvalNotificationTag(approvalId: String): String = "approval:${approvalId.trim()}"

    fun actionUriString(approvalId: String, verb: String): String {
        val encodedId = URLEncoder.encode(approvalId.trim(), StandardCharsets.UTF_8.name())
        val encodedVerb = URLEncoder.encode(verb.trim(), StandardCharsets.UTF_8.name())
        return "agypulse://approval/$encodedId/$encodedVerb"
    }

    fun requestCodeFor(approvalId: String, slot: Int): Int {
        val base = approvalId.trim().hashCode() and 0x0FFFFFFF
        return (base * 4) + (slot and 0x3)
    }

    fun parseApprovalAction(action: String?): ParsedApprovalAction? = when (action) {
        ACTION_APPROVE -> ParsedApprovalAction(approved = true, always = false)
        ACTION_APPROVE_ALWAYS -> ParsedApprovalAction(approved = true, always = true)
        ACTION_REJECT -> ParsedApprovalAction(approved = false, always = false)
        else -> null
    }

    fun parseActionDecision(action: String?): Boolean? = parseApprovalAction(action)?.approved

    fun formatApprovalContent(
        frame: IncomingServerFrame.ApprovalRequestFrame,
        errorBanner: String? = null,
    ): ApprovalNotificationContent {
        val tool = frame.toolName.trim().ifBlank { "tool" }
        val source = frame.turnSource.trim().ifBlank { "system" }
        val isUntrusted = frame.turnTrust.trim().equals("untrusted", ignoreCase = true)
        val trustLabel = if (isUntrusted) "⚠️ 외부/비신뢰" else "신뢰"
        val cleanSummary = frame.summary.trim().ifBlank { "(세부 내용 없음)" }
        val singleLineSummary = cleanSummary.replace(Regex("\\s+"), " ").take(160)
        val cleanRequestReason = frame.requestReason.trim()
        val singleLineRequestReason = cleanRequestReason.replace(Regex("\\s+"), " ").take(100)
        val cleanPolicyReason = frame.effectivePolicyReason.trim()

        val title = "🔐 도구 실행 승인 ($tool)"
        val collapsedText = when {
            !errorBanner.isNullOrBlank() -> "⚠️ ${errorBanner.trim()}"
            singleLineRequestReason.isNotBlank() -> "$singleLineRequestReason · $singleLineSummary".take(160)
            else -> singleLineSummary
        }
        val subText = if (isUntrusted) "⚠️ 비신뢰 · $source" else source

        val expandedLines = buildList {
            if (!errorBanner.isNullOrBlank()) {
                add("⚠️ ${errorBanner.trim()}")
                add("")
            }
            if (cleanRequestReason.isNotBlank()) {
                add("요청 이유: ${cleanRequestReason.take(220)}")
                add("")
            }
            add(cleanSummary.take(800))
            add("")
            if (cleanPolicyReason.isNotBlank()) {
                add("사유: ${cleanPolicyReason.take(200)}")
            }
            if (frame.canAlwaysAllow && frame.allowRuleLabel.isNotBlank()) {
                val scopeLabel = if (frame.allowRuleScope.equals("any", ignoreCase = true)) {
                    "비신뢰 포함"
                } else {
                    "신뢰 턴"
                }
                add("항상 허용 시: ${frame.allowRuleLabel.trim().take(120)} ($scopeLabel)")
            }
            add("출처: $source ($trustLabel)")
            if (frame.approvalId.isNotBlank()) {
                add("ID: ${frame.approvalId.trim()}")
            }
        }

        return ApprovalNotificationContent(
            title = title,
            collapsedText = collapsedText,
            expandedText = expandedLines.joinToString("\n"),
            subText = subText,
            publicTitle = "🔐 도구 실행 승인 요청",
            publicText = "잠금을 해제하여 도구 실행 내용을 확인하고 승인하세요.",
        )
    }

    fun formatSendingContent(
        frame: IncomingServerFrame.ApprovalRequestFrame,
        approved: Boolean,
        always: Boolean = false,
    ): Pair<String, String> {
        val tool = frame.toolName.trim().ifBlank { "tool" }
        val title = when {
            approved && always -> "항상 허용 전송 중… ($tool)"
            approved -> "승인 전송 중… ($tool)"
            else -> "거절 전송 중… ($tool)"
        }
        val body = "agy-pulse 데몬에 연결하여 응답을 전송하는 중입니다…"
        return title to body
    }

    fun hasNotificationPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        return ContextCompat.checkSelfPermission(
            context,
            Manifest.permission.POST_NOTIFICATIONS,
        ) == PackageManager.PERMISSION_GRANTED
    }

    fun showApprovalNotification(
        context: Context,
        frame: IncomingServerFrame.ApprovalRequestFrame,
        errorBanner: String? = null,
        silentUpdate: Boolean = false,
    ) {
        val approvalId = frame.approvalId.trim()
        if (approvalId.isEmpty() || !hasNotificationPermission(context)) return

        val content = formatApprovalContent(frame, errorBanner = errorBanner)
        val openPending = buildOpenChatPendingIntent(context, approvalId)
        val approvePending = buildDecisionPendingIntent(context, frame, approved = true, always = false)
        val rejectPending = buildDecisionPendingIntent(context, frame, approved = false, always = false)

        val approveAction = NotificationCompat.Action.Builder(
            R.drawable.ic_action_approve,
            "✅ 승인",
            approvePending,
        )
            .setShowsUserInterface(false)
            .setAuthenticationRequired(true)
            .build()

        val alwaysAction = if (frame.canAlwaysAllow) {
            val alwaysPending = buildDecisionPendingIntent(context, frame, approved = true, always = true)
            NotificationCompat.Action.Builder(
                R.drawable.ic_action_approve,
                "🔓 항상 허용",
                alwaysPending,
            )
                .setShowsUserInterface(false)
                .setAuthenticationRequired(true)
                .build()
        } else {
            null
        }

        val rejectAction = NotificationCompat.Action.Builder(
            R.drawable.ic_action_reject,
            "❌ 거절",
            rejectPending,
        )
            .setShowsUserInterface(false)
            .setAuthenticationRequired(true)
            .build()

        val publicVersion = NotificationCompat.Builder(context, AgyPulseApp.APPROVAL_ALERTS_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_pulse_status)
            .setContentTitle(content.publicTitle)
            .setContentText(content.publicText)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .build()

        val builder = NotificationCompat.Builder(context, AgyPulseApp.APPROVAL_ALERTS_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_pulse_status)
            .setContentTitle(content.title)
            .setContentText(content.collapsedText)
            .setStyle(
                NotificationCompat.BigTextStyle()
                    .setBigContentTitle(content.title)
                    .bigText(content.expandedText),
            )
            .setWhen(frame.timestampMs)
            .setShowWhen(true)
            .setAutoCancel(true)
            .setOnlyAlertOnce(silentUpdate)
            .setSilent(silentUpdate)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_STATUS)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(publicVersion)
            .setContentIntent(openPending)
            .addAction(approveAction)

        if (alwaysAction != null) {
            builder.addAction(alwaysAction)
        }
        builder.addAction(rejectAction)

        if (!content.subText.isNullOrBlank()) {
            builder.setSubText(content.subText)
        }

        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(approvalNotificationTag(approvalId), APPROVAL_NOTIFICATION_ID, builder.build())
    }

    fun showApprovalSendingNotification(
        context: Context,
        frame: IncomingServerFrame.ApprovalRequestFrame,
        approved: Boolean,
        always: Boolean = false,
    ) {
        val approvalId = frame.approvalId.trim()
        if (approvalId.isEmpty() || !hasNotificationPermission(context)) return

        val (title, body) = formatSendingContent(frame, approved, always)
        val openPending = buildOpenChatPendingIntent(context, approvalId)
        val notif = NotificationCompat.Builder(context, AgyPulseApp.APPROVAL_ALERTS_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_pulse_status)
            .setContentTitle(title)
            .setContentText(body)
            .setProgress(0, 0, true)
            .setOngoing(false)
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(openPending)
            .build()

        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(approvalNotificationTag(approvalId), APPROVAL_NOTIFICATION_ID, notif)
    }

    fun cancelApprovalNotification(context: Context, approvalId: String) {
        val cleanId = approvalId.trim()
        if (cleanId.isEmpty()) return
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.cancel(approvalNotificationTag(cleanId), APPROVAL_NOTIFICATION_ID)
    }

    fun extractFrameFromIntent(intent: Intent): IncomingServerFrame.ApprovalRequestFrame? {
        val approvalId = intent.getStringExtra(EXTRA_APPROVAL_ID)?.trim().orEmpty()
        if (approvalId.isEmpty()) return null
        return IncomingServerFrame.ApprovalRequestFrame(
            approvalId = approvalId,
            lane = intent.getStringExtra(EXTRA_LANE).orEmpty().ifBlank { "main" },
            toolName = intent.getStringExtra(EXTRA_TOOL_NAME).orEmpty(),
            summary = intent.getStringExtra(EXTRA_SUMMARY).orEmpty(),
            reason = intent.getStringExtra(EXTRA_REASON).orEmpty(),
            turnSource = intent.getStringExtra(EXTRA_TURN_SOURCE).orEmpty(),
            turnTrust = intent.getStringExtra(EXTRA_TURN_TRUST).orEmpty().ifBlank { "untrusted" },
            requestReason = intent.getStringExtra(EXTRA_REQUEST_REASON).orEmpty(),
            policyReason = intent.getStringExtra(EXTRA_POLICY_REASON).orEmpty(),
            canAlwaysAllow = intent.getBooleanExtra(EXTRA_CAN_ALWAYS_ALLOW, false),
            allowRuleLabel = intent.getStringExtra(EXTRA_ALLOW_RULE_LABEL).orEmpty(),
            allowRuleScope = intent.getStringExtra(EXTRA_ALLOW_RULE_SCOPE).orEmpty(),
            timestampMs = intent.getLongExtra(EXTRA_TIMESTAMP_MS, System.currentTimeMillis()),
        )
    }

    private fun buildOpenChatPendingIntent(context: Context, approvalId: String): PendingIntent {
        val intent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            data = Uri.parse(actionUriString(approvalId, "open"))
            putExtra(MainActivity.EXTRA_OPEN_TAB, MainActivity.TAB_CHAT)
            putExtra(EXTRA_APPROVAL_ID, approvalId)
        }
        return PendingIntent.getActivity(
            context,
            requestCodeFor(approvalId, SLOT_OPEN),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun buildDecisionPendingIntent(
        context: Context,
        frame: IncomingServerFrame.ApprovalRequestFrame,
        approved: Boolean,
        always: Boolean,
    ): PendingIntent {
        val approvalId = frame.approvalId.trim()
        val (actionName, verb, slot) = when {
            approved && always -> Triple(ACTION_APPROVE_ALWAYS, "approve_always", SLOT_APPROVE_ALWAYS)
            approved -> Triple(ACTION_APPROVE, "approve", SLOT_APPROVE)
            else -> Triple(ACTION_REJECT, "reject", SLOT_REJECT)
        }
        val intent = Intent(context, ApprovalActionReceiver::class.java).apply {
            action = actionName
            data = Uri.parse(actionUriString(approvalId, verb))
            putExtra(EXTRA_APPROVAL_ID, approvalId)
            putExtra(EXTRA_LANE, frame.lane)
            putExtra(EXTRA_TOOL_NAME, frame.toolName)
            putExtra(EXTRA_SUMMARY, frame.summary.take(1200))
            putExtra(EXTRA_REASON, frame.reason.take(300))
            putExtra(EXTRA_REQUEST_REASON, frame.requestReason.take(260))
            putExtra(EXTRA_POLICY_REASON, frame.policyReason.take(220))
            putExtra(EXTRA_TURN_SOURCE, frame.turnSource)
            putExtra(EXTRA_TURN_TRUST, frame.turnTrust)
            putExtra(EXTRA_CAN_ALWAYS_ALLOW, frame.canAlwaysAllow)
            putExtra(EXTRA_ALLOW_RULE_LABEL, frame.allowRuleLabel.take(160))
            putExtra(EXTRA_ALLOW_RULE_SCOPE, frame.allowRuleScope)
            putExtra(EXTRA_TIMESTAMP_MS, frame.timestampMs)
        }
        return PendingIntent.getBroadcast(
            context,
            requestCodeFor(approvalId, slot),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }
}
