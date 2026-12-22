package com.agypulse.companion.protocol

import android.app.Notification
import android.os.Build
import android.service.notification.StatusBarNotification
import androidx.core.app.NotificationCompat
import java.security.MessageDigest

object NotificationExtractor {

    fun extract(sbn: StatusBarNotification, appName: String): NotificationPayload {
        val notif = sbn.notification
        val extras = notif.extras

        val title = extras?.getCharSequence(Notification.EXTRA_TITLE)?.toString()?.trim().orEmpty()
        val text = extras?.getCharSequence(Notification.EXTRA_TEXT)?.toString()?.trim().orEmpty()
        val bigText = extras?.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString()?.trim().orEmpty()
        val subText = extras?.getCharSequence(Notification.EXTRA_SUB_TEXT)?.toString()?.trim().orEmpty()
        var convTitle = extras?.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE)?.toString()?.trim().orEmpty()

        val messages = mutableListOf<NotificationMessageItem>()
        runCatching {
            val style = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(notif)
            if (style != null) {
                if (convTitle.isBlank()) {
                    convTitle = style.conversationTitle?.toString()?.trim().orEmpty()
                }
                style.messages.takeLast(10).forEach { msg ->
                    val sender = msg.person?.name?.toString()?.trim().orEmpty()
                    val msgText = msg.text?.toString()?.trim().orEmpty()
                    if (msgText.isNotEmpty()) {
                        messages.add(
                            NotificationMessageItem(
                                sender = sender,
                                text = msgText,
                                timestampMs = msg.timestamp,
                            ),
                        )
                    }
                }
            }
        }

        val actionTitles = mutableListOf<String>()
        val actionItems = mutableListOf<NotificationActionItem>()
        var canReply = false
        var replyTitle = ""
        notif.actions?.forEachIndexed { idx, action ->
            val label = action.title?.toString()?.trim().orEmpty()
            val hasRemoteInput = !action.remoteInputs.isNullOrEmpty()
            if (label.isNotEmpty()) {
                actionTitles.add(label)
            }
            if (action.actionIntent != null && actionItems.size < 8) {
                val requiresAuth = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    action.isAuthenticationRequired
                } else {
                    false
                }
                val semantic = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    semanticActionName(action.semanticAction)
                } else {
                    ""
                }
                actionItems.add(
                    NotificationActionItem(
                        index = idx,
                        title = label.ifBlank { if (hasRemoteInput) "답장" else "액션 #$idx" },
                        hasRemoteInput = hasRemoteInput,
                        requiresAuth = requiresAuth,
                        semanticAction = semantic,
                    ),
                )
            }
            if (!canReply && hasRemoteInput && action.actionIntent != null) {
                canReply = true
                replyTitle = label.ifBlank { "답장" }
            }
        }

        val isGroupSummary = (notif.flags and Notification.FLAG_GROUP_SUMMARY) != 0

        return NotificationPayload(
            key = sbn.key,
            packageName = sbn.packageName,
            appName = appName.ifBlank { sbn.packageName },
            channelId = notif.channelId.orEmpty(),
            category = notif.category.orEmpty(),
            title = title,
            text = text,
            bigText = bigText,
            subText = subText,
            conversationTitle = convTitle,
            messages = messages,
            postTimeMs = sbn.postTime,
            isOngoing = sbn.isOngoing,
            isClearable = sbn.isClearable,
            isGroupSummary = isGroupSummary,
            canReply = canReply,
            replyActionTitle = replyTitle,
            actions = actionTitles.take(8),
            actionItems = actionItems,
        )
    }

    private fun semanticActionName(code: Int): String = when (code) {
        Notification.Action.SEMANTIC_ACTION_REPLY -> "reply"
        Notification.Action.SEMANTIC_ACTION_MARK_AS_READ -> "mark_as_read"
        Notification.Action.SEMANTIC_ACTION_MARK_AS_UNREAD -> "mark_as_unread"
        Notification.Action.SEMANTIC_ACTION_DELETE -> "delete"
        Notification.Action.SEMANTIC_ACTION_ARCHIVE -> "archive"
        Notification.Action.SEMANTIC_ACTION_MUTE -> "mute"
        Notification.Action.SEMANTIC_ACTION_UNMUTE -> "unmute"
        Notification.Action.SEMANTIC_ACTION_THUMBS_UP -> "thumbs_up"
        Notification.Action.SEMANTIC_ACTION_THUMBS_DOWN -> "thumbs_down"
        Notification.Action.SEMANTIC_ACTION_CALL -> "call"
        else -> ""
    }

    /**
     * Deterministic content-aware dedupe key:
     * Same notification key with a NEW message (e.g. KakaoTalk chat room) produces a new hash,
     * while identical re-posts or offline queue replays produce the same dedupe key.
     */
    fun buildDedupeKey(payload: NotificationPayload, kind: String = "notification.posted"): String {
        val lastMsg = payload.messages.lastOrNull()
        val raw = listOf(
            kind,
            payload.packageName,
            payload.key,
            payload.conversationTitle,
            payload.title,
            payload.text,
            payload.bigText,
            lastMsg?.sender.orEmpty(),
            lastMsg?.text.orEmpty(),
            (lastMsg?.timestampMs ?: 0L).toString(),
            (payload.postTimeMs / 1000L).toString(),
        ).joinToString("|")
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        val hex = digest.take(12).joinToString("") { "%02x".format(it) }
        return "notif:${payload.packageName}:$hex"
    }

    fun hasMeaningfulContent(payload: NotificationPayload): Boolean {
        return payload.title.isNotBlank() ||
            payload.text.isNotBlank() ||
            payload.bigText.isNotBlank() ||
            payload.messages.isNotEmpty()
    }
}
