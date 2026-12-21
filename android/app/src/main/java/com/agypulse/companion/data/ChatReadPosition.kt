package com.agypulse.companion.data

/**
 * Persisted reading position for the Android chat timeline.
 *
 * - [anchorMessageId] + [anchorScrollOffsetPx]: exact viewport top anchor (Room row ID + pixel offset).
 * - [lastReadMessageId]: read high-water mark (highest Room row ID the user has actually seen).
 * - [wasAtBottom]: whether the user was at the bottom of the chat timeline when last captured.
 */
data class ChatReadPosition(
    val anchorMessageId: Long = 0L,
    val anchorScrollOffsetPx: Int = 0,
    val lastReadMessageId: Long = 0L,
    val wasAtBottom: Boolean = true,
) {
    val hasSavedPosition: Boolean
        get() = anchorMessageId > 0L || lastReadMessageId > 0L
}

/**
 * Framework-free snapshot of a visible LazyColumn item so viewport capture math
 * can be unit-tested cleanly on the JVM.
 */
data class VisibleChatItem(
    val messageId: Long?,
    val listIndex: Int,
    val offsetPx: Int,
    val sizePx: Int,
)

/**
 * Initial scroll target and unread divider placement when opening the chat timeline.
 */
data class ChatRestorePlan(
    val scrollTargetIndex: Int,
    val scrollTargetOffsetPx: Int,
    val unreadDividerBeforeMessageId: Long?,
    val unreadCount: Int,
    val scrollToEndFallback: Boolean = false,
)

object ChatReadPositionLogic {

    /**
     * Returns the LazyColumn index of the inline unread divider (which is inserted immediately
     * before [unreadDividerBeforeMessageId]), or -1 if no divider is present.
     */
    fun dividerListIndex(
        messageIds: List<Long>,
        unreadDividerBeforeMessageId: Long?,
    ): Int {
        if (unreadDividerBeforeMessageId == null || messageIds.isEmpty()) return -1
        return messageIds.indexOfFirst { it == unreadDividerBeforeMessageId }
    }

    /**
     * Converts a 0-based index into [messageIds] to the corresponding LazyColumn item index,
     * accounting for an optional unread divider inserted before [unreadDividerBeforeMessageId].
     */
    fun messageListIndex(
        messageIds: List<Long>,
        messageIndex: Int,
        unreadDividerBeforeMessageId: Long?,
    ): Int {
        if (messageIndex < 0) return -1
        val divIdx = dividerListIndex(messageIds, unreadDividerBeforeMessageId)
        return if (divIdx >= 0 && messageIndex >= divIdx) messageIndex + 1 else messageIndex
    }

    /**
     * Returns the LazyColumn item index of the last message item, or -1 if [messageIds] is empty.
     */
    fun lastMessageListIndex(
        messageIds: List<Long>,
        unreadDividerBeforeMessageId: Long?,
    ): Int {
        if (messageIds.isEmpty()) return -1
        return messageListIndex(messageIds, messageIds.lastIndex, unreadDividerBeforeMessageId)
    }

    /**
     * Computes where the chat LazyColumn should open based on the persisted [saved] read position
     * and the currently loaded [messageIds] (ordered ascending by Room ID).
     */
    fun resolveRestorePlan(
        messageIds: List<Long>,
        saved: ChatReadPosition,
    ): ChatRestorePlan {
        if (messageIds.isEmpty()) {
            return ChatRestorePlan(
                scrollTargetIndex = 0,
                scrollTargetOffsetPx = 0,
                unreadDividerBeforeMessageId = null,
                unreadCount = 0,
                scrollToEndFallback = false,
            )
        }

        val maxId = messageIds.last()
        val hasValidSaved = saved.hasSavedPosition &&
            (saved.lastReadMessageId <= maxId || messageIds.any { it == saved.anchorMessageId })

        if (!hasValidSaved) {
            return ChatRestorePlan(
                scrollTargetIndex = messageIds.lastIndex,
                scrollTargetOffsetPx = 0,
                unreadDividerBeforeMessageId = null,
                unreadCount = 0,
                scrollToEndFallback = true,
            )
        }

        val effectiveLastReadId = saved.lastReadMessageId.coerceAtMost(maxId)
        val firstUnreadIdx = if (effectiveLastReadId > 0L) {
            messageIds.indexOfFirst { it > effectiveLastReadId }
        } else {
            -1
        }
        val unreadCount = if (firstUnreadIdx >= 0) messageIds.size - firstUnreadIdx else 0
        val dividerBeforeId = if (firstUnreadIdx >= 0) messageIds[firstUnreadIdx] else null

        // Case 1: User left at the bottom and new unread messages arrived while away.
        // Open right at the unread divider so reading resumes from the first unread message.
        if (saved.wasAtBottom && firstUnreadIdx >= 0) {
            return ChatRestorePlan(
                scrollTargetIndex = firstUnreadIdx,
                scrollTargetOffsetPx = 0,
                unreadDividerBeforeMessageId = dividerBeforeId,
                unreadCount = unreadCount,
                scrollToEndFallback = false,
            )
        }

        // Case 2: User left scrolled up OR left at bottom with 0 new messages.
        // Restore the exact saved viewport anchor (messageId + scrollOffsetPx).
        if (saved.anchorMessageId > 0L) {
            val exactAnchorIdx = messageIds.indexOfFirst { it == saved.anchorMessageId }
            if (exactAnchorIdx >= 0) {
                val targetListIdx = messageListIndex(messageIds, exactAnchorIdx, dividerBeforeId)
                return ChatRestorePlan(
                    scrollTargetIndex = targetListIdx,
                    scrollTargetOffsetPx = saved.anchorScrollOffsetPx.coerceAtLeast(0),
                    unreadDividerBeforeMessageId = dividerBeforeId,
                    unreadCount = unreadCount,
                    scrollToEndFallback = false,
                )
            }

            // Anchor message was trimmed/deleted from the front: land on the nearest surviving message.
            val nextSurvivingIdx = messageIds.indexOfFirst { it >= saved.anchorMessageId }
            if (nextSurvivingIdx >= 0) {
                val targetListIdx = messageListIndex(messageIds, nextSurvivingIdx, dividerBeforeId)
                return ChatRestorePlan(
                    scrollTargetIndex = targetListIdx,
                    scrollTargetOffsetPx = 0,
                    unreadDividerBeforeMessageId = dividerBeforeId,
                    unreadCount = unreadCount,
                    scrollToEndFallback = false,
                )
            }
        }

        // Case 3: No matching anchor; if unread messages exist, land on the unread divider.
        if (firstUnreadIdx >= 0) {
            return ChatRestorePlan(
                scrollTargetIndex = firstUnreadIdx,
                scrollTargetOffsetPx = 0,
                unreadDividerBeforeMessageId = dividerBeforeId,
                unreadCount = unreadCount,
                scrollToEndFallback = false,
            )
        }

        val lastListIdx = lastMessageListIndex(messageIds, dividerBeforeId)
        return ChatRestorePlan(
            scrollTargetIndex = lastListIdx.coerceAtLeast(0),
            scrollTargetOffsetPx = 0,
            unreadDividerBeforeMessageId = dividerBeforeId,
            unreadCount = unreadCount,
            scrollToEndFallback = true,
        )
    }

    /**
     * Captures the current viewport anchor and read high-water mark from the visible LazyColumn items.
     * Returns null when no message items are currently laid out.
     */
    fun captureReadPosition(
        visibleItems: List<VisibleChatItem>,
        firstVisibleItemIndex: Int,
        firstVisibleItemScrollOffset: Int,
        viewportStartOffset: Int,
        viewportEndOffset: Int,
        afterContentPadding: Int,
        canScrollForward: Boolean,
        lastMessageListIndex: Int,
        previous: ChatReadPosition,
        maxMessageId: Long,
        bottomTolerancePx: Int = 48,
        minReadVisiblePx: Int = 96,
    ): ChatReadPosition? {
        if (visibleItems.isEmpty() || lastMessageListIndex < 0 || maxMessageId <= 0L) {
            return null
        }

        val visibleMessages = visibleItems.filter { it.messageId != null }
        if (visibleMessages.isEmpty()) {
            return null
        }

        val firstVisibleItem = visibleItems.firstOrNull { it.listIndex == firstVisibleItemIndex }
            ?: visibleItems.first()
        val (anchorId, anchorOffset) = if (firstVisibleItem.messageId != null) {
            firstVisibleItem.messageId to firstVisibleItemScrollOffset.coerceAtLeast(0)
        } else {
            // First visible item is non-message (e.g. unread divider right above first unread message).
            visibleMessages.first().messageId!! to 0
        }

        val lastVisibleMessage = visibleMessages.last()
        val contentViewportEnd = (viewportEndOffset - afterContentPadding).coerceAtLeast(viewportStartOffset)
        val lastMsgBottom = lastVisibleMessage.offsetPx + lastVisibleMessage.sizePx
        val isAtBottom = !canScrollForward ||
            (lastVisibleMessage.listIndex >= lastMessageListIndex && lastMsgBottom <= contentViewportEnd + bottomTolerancePx)

        val maxVisibleReadId = if (isAtBottom) {
            maxMessageId
        } else {
            visibleMessages
                .filter { item ->
                    val itemTop = item.offsetPx
                    val itemBottom = item.offsetPx + item.sizePx
                    val visibleTop = maxOf(itemTop, viewportStartOffset)
                    val visibleBottom = minOf(itemBottom, viewportEndOffset)
                    val visibleHeight = (visibleBottom - visibleTop).coerceAtLeast(0)
                    val fullyWithinBottom = itemBottom <= contentViewportEnd + bottomTolerancePx
                    val requiredVisiblePx = minOf(item.sizePx.coerceAtLeast(1), minReadVisiblePx)
                    fullyWithinBottom || (item.sizePx > 0 && visibleHeight >= requiredVisiblePx)
                }
                .maxOfOrNull { it.messageId!! }
                ?: anchorId
        }

        val previousValidLastRead = if (previous.lastReadMessageId <= maxMessageId) {
            previous.lastReadMessageId
        } else {
            0L
        }
        val nextLastReadId = maxOf(previousValidLastRead, maxVisibleReadId)

        return ChatReadPosition(
            anchorMessageId = anchorId,
            anchorScrollOffsetPx = anchorOffset,
            lastReadMessageId = nextLastReadId,
            wasAtBottom = isAtBottom,
        )
    }

    /**
     * Counts how many messages remain strictly newer than [lastReadMessageId].
     */
    fun countUnreadAfter(messageIds: List<Long>, lastReadMessageId: Long): Int {
        if (messageIds.isEmpty() || lastReadMessageId <= 0L) return 0
        val firstUnread = messageIds.indexOfFirst { it > lastReadMessageId }
        return if (firstUnread < 0) 0 else messageIds.size - firstUnread
    }

    /**
     * Heuristic to distinguish backlogged/synced message arrivals (which should pin at the first
     * unread message instead of racing to the bottom) from normal live chat replies.
     */
    fun isBackfillArrival(
        newMessageCount: Int,
        firstNewTimestampMs: Long,
        activeSessionStartMs: Long,
        lastChatSyncRequestedAtMs: Long,
        nowMs: Long,
        userInteractedInSession: Boolean,
        hadPriorSavedPosition: Boolean,
    ): Boolean {
        if (!hadPriorSavedPosition || newMessageCount <= 0) return false
        if (newMessageCount > 1) return true
        if (userInteractedInSession) return false
        if (firstNewTimestampMs > 0L && firstNewTimestampMs < activeSessionStartMs - BACKFILL_TIMESTAMP_SKEW_MS) {
            return true
        }
        if (lastChatSyncRequestedAtMs > 0L && (nowMs - lastChatSyncRequestedAtMs) in 0L..SYNC_WINDOW_MS) {
            return true
        }
        return false
    }

    private const val BACKFILL_TIMESTAMP_SKEW_MS = 3_000L
    private const val SYNC_WINDOW_MS = 3_500L
}
