package com.agypulse.companion.bridge

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.agypulse.companion.AgyPulseApp

class ApprovalActionReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent?) {
        if (intent == null) return
        val parsed = ApprovalNotificationHelper.parseApprovalAction(intent.action) ?: return
        val frame = ApprovalNotificationHelper.extractFrameFromIntent(intent) ?: return
        val app = context.applicationContext as? AgyPulseApp ?: return

        val pendingResult = goAsync()
        app.bridgeCoordinator.launchAsyncTask(
            onFinally = { pendingResult.finish() },
        ) {
            val outcome = app.bridgeCoordinator.submitApprovalDecision(
                approvalId = frame.approvalId,
                approved = parsed.approved,
                always = parsed.always,
                waitForReconnectMs = RECONNECT_WAIT_MS,
                onWaitingForReconnect = {
                    ApprovalNotificationHelper.showApprovalSendingNotification(
                        context = app,
                        frame = frame,
                        approved = parsed.approved,
                        always = parsed.always,
                    )
                },
            )
            if (outcome == ApprovalSendOutcome.OFFLINE) {
                ApprovalNotificationHelper.showApprovalNotification(
                    context = app,
                    frame = frame,
                    errorBanner = "데몬과 연결되지 않아 전송하지 못했습니다. 다시 시도해 주세요.",
                    silentUpdate = true,
                )
            }
        }
    }

    companion object {
        private const val RECONNECT_WAIT_MS = 5_000L
    }
}
