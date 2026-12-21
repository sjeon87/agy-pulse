package com.agypulse.companion

import com.agypulse.companion.data.ChatReadPosition
import com.agypulse.companion.data.ChatReadPositionLogic
import com.agypulse.companion.data.VisibleChatItem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatReadPositionTest {

    @Test
    fun resolveRestorePlan_emptyList_returnsZeroTarget() {
        val plan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = emptyList(),
            saved = ChatReadPosition(anchorMessageId = 10L, anchorScrollOffsetPx = 50, lastReadMessageId = 20L, wasAtBottom = false),
        )
        assertEquals(0, plan.scrollTargetIndex)
        assertEquals(0, plan.scrollTargetOffsetPx)
        assertNull(plan.unreadDividerBeforeMessageId)
        assertEquals(0, plan.unreadCount)
    }

    @Test
    fun resolveRestorePlan_noSavedPosition_opensAtLatestMessage() {
        val ids = (1L..50L).toList()
        val plan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = ids,
            saved = ChatReadPosition(),
        )
        assertEquals(49, plan.scrollTargetIndex)
        assertEquals(0, plan.scrollTargetOffsetPx)
        assertNull(plan.unreadDividerBeforeMessageId)
        assertEquals(0, plan.unreadCount)
        assertTrue(plan.scrollToEndFallback)
    }

    @Test
    fun resolveRestorePlan_staleSavedAfterDbReset_fallsBackToLatest() {
        val ids = (1L..10L).toList()
        val plan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = ids,
            saved = ChatReadPosition(
                anchorMessageId = 490L,
                anchorScrollOffsetPx = 80,
                lastReadMessageId = 500L,
                wasAtBottom = true,
            ),
        )
        assertEquals(9, plan.scrollTargetIndex)
        assertEquals(0, plan.scrollTargetOffsetPx)
        assertNull(plan.unreadDividerBeforeMessageId)
        assertEquals(0, plan.unreadCount)
        assertTrue(plan.scrollToEndFallback)
    }

    @Test
    fun resolveRestorePlan_leftAtBottomWithNoNewMessages_restoresExactAnchor() {
        val ids = (1L..100L).toList()
        val plan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = ids,
            saved = ChatReadPosition(
                anchorMessageId = 96L,
                anchorScrollOffsetPx = 42,
                lastReadMessageId = 100L,
                wasAtBottom = true,
            ),
        )
        assertEquals(95, plan.scrollTargetIndex)
        assertEquals(42, plan.scrollTargetOffsetPx)
        assertNull(plan.unreadDividerBeforeMessageId)
        assertEquals(0, plan.unreadCount)
        assertFalse(plan.scrollToEndFallback)
    }

    @Test
    fun resolveRestorePlan_leftAtBottomWithNewUnreadMessages_opensAtUnreadDivider() {
        val ids = (1L..108L).toList()
        val plan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = ids,
            saved = ChatReadPosition(
                anchorMessageId = 96L,
                anchorScrollOffsetPx = 42,
                lastReadMessageId = 100L,
                wasAtBottom = true,
            ),
        )
        // Divider sits right before message id 101 (at index 100)
        assertEquals(100, plan.scrollTargetIndex)
        assertEquals(0, plan.scrollTargetOffsetPx)
        assertEquals(101L, plan.unreadDividerBeforeMessageId)
        assertEquals(8, plan.unreadCount)
        assertFalse(plan.scrollToEndFallback)
    }

    @Test
    fun resolveRestorePlan_leftScrolledUpWithNewUnreadMessages_preservesExactScrollAnchor() {
        val ids = (1L..105L).toList()
        val plan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = ids,
            saved = ChatReadPosition(
                anchorMessageId = 42L,
                anchorScrollOffsetPx = 128,
                lastReadMessageId = 100L,
                wasAtBottom = false,
            ),
        )
        // Message id 42 is at index 41 (before the divider at index 100)
        assertEquals(41, plan.scrollTargetIndex)
        assertEquals(128, plan.scrollTargetOffsetPx)
        assertEquals(101L, plan.unreadDividerBeforeMessageId)
        assertEquals(5, plan.unreadCount)
    }

    @Test
    fun resolveRestorePlan_leftMidwayThroughTallMessageWithNewMessages_resumesInsideTallMessage() {
        val ids = (1L..103L).toList()
        val plan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = ids,
            saved = ChatReadPosition(
                anchorMessageId = 100L,
                anchorScrollOffsetPx = 640,
                lastReadMessageId = 100L,
                wasAtBottom = false,
            ),
        )
        assertEquals(99, plan.scrollTargetIndex)
        assertEquals(640, plan.scrollTargetOffsetPx)
        assertEquals(101L, plan.unreadDividerBeforeMessageId)
        assertEquals(3, plan.unreadCount)
    }

    @Test
    fun resolveRestorePlan_anchorTrimmedFromFront_landsOnNearestSurvivingMessage() {
        val ids = (506L..1005L).toList()

        // Scrolled-up anchor #42 was trimmed away -> land on first surviving message (#506)
        // Because divider sits before #506 (index 0), message #506 is at list index 1.
        val scrolledUpPlan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = ids,
            saved = ChatReadPosition(
                anchorMessageId = 42L,
                anchorScrollOffsetPx = 90,
                lastReadMessageId = 500L,
                wasAtBottom = false,
            ),
        )
        assertEquals(1, scrolledUpPlan.scrollTargetIndex)
        assertEquals(0, scrolledUpPlan.scrollTargetOffsetPx)
        assertEquals(506L, scrolledUpPlan.unreadDividerBeforeMessageId)
        assertEquals(500, scrolledUpPlan.unreadCount)

        // Was at bottom (#500) before 505 new messages trimmed #1..#505 -> land on divider at index 0
        val atBottomPlan = ChatReadPositionLogic.resolveRestorePlan(
            messageIds = ids,
            saved = ChatReadPosition(
                anchorMessageId = 496L,
                anchorScrollOffsetPx = 10,
                lastReadMessageId = 500L,
                wasAtBottom = true,
            ),
        )
        assertEquals(0, atBottomPlan.scrollTargetIndex)
        assertEquals(0, atBottomPlan.scrollTargetOffsetPx)
        assertEquals(506L, atBottomPlan.unreadDividerBeforeMessageId)
        assertEquals(500, atBottomPlan.unreadCount)
    }

    @Test
    fun indexMapping_accountsForUnreadDividerPlacement() {
        val ids = listOf(10L, 20L, 30L, 40L)

        // No divider
        assertEquals(-1, ChatReadPositionLogic.dividerListIndex(ids, null))
        assertEquals(2, ChatReadPositionLogic.messageListIndex(ids, 2, null))
        assertEquals(3, ChatReadPositionLogic.lastMessageListIndex(ids, null))

        // Divider before 30L (at index 2)
        assertEquals(2, ChatReadPositionLogic.dividerListIndex(ids, 30L))
        assertEquals(1, ChatReadPositionLogic.messageListIndex(ids, 1, 30L)) // before divider
        assertEquals(3, ChatReadPositionLogic.messageListIndex(ids, 2, 30L)) // shifted by +1
        assertEquals(4, ChatReadPositionLogic.lastMessageListIndex(ids, 30L))

        // Divider before first item 10L (at index 0)
        assertEquals(0, ChatReadPositionLogic.dividerListIndex(ids, 10L))
        assertEquals(1, ChatReadPositionLogic.messageListIndex(ids, 0, 10L))
        assertEquals(4, ChatReadPositionLogic.lastMessageListIndex(ids, 10L))
    }

    @Test
    fun captureReadPosition_midListIgnoresPeekingBottomItemAndPreservesHighWaterMark() {
        val visible = listOf(
            VisibleChatItem(messageId = 42L, listIndex = 41, offsetPx = -60, sizePx = 220),
            VisibleChatItem(messageId = 43L, listIndex = 42, offsetPx = 172, sizePx = 240),
            VisibleChatItem(messageId = 44L, listIndex = 43, offsetPx = 424, sizePx = 300),
            // Only 20px of item 45 is peeking at the bottom edge (viewportEnd = 760)
            VisibleChatItem(messageId = 45L, listIndex = 44, offsetPx = 740, sizePx = 240),
        )

        // First capture while reading forward (previous lastRead = 40)
        val forward = ChatReadPositionLogic.captureReadPosition(
            visibleItems = visible,
            firstVisibleItemIndex = 41,
            firstVisibleItemScrollOffset = 60,
            viewportStartOffset = -36,
            viewportEndOffset = 760,
            afterContentPadding = 36,
            canScrollForward = true,
            lastMessageListIndex = 99,
            previous = ChatReadPosition(lastReadMessageId = 40L),
            maxMessageId = 100L,
            bottomTolerancePx = 48,
            minReadVisiblePx = 96,
        )!!
        assertEquals(42L, forward.anchorMessageId)
        assertEquals(60, forward.anchorScrollOffsetPx)
        assertEquals(44L, forward.lastReadMessageId) // 45L excluded because only 20px visible
        assertFalse(forward.wasAtBottom)

        // Capturing same viewport when user previously read up to 100L preserves 100L high-water mark
        val scrolledBack = ChatReadPositionLogic.captureReadPosition(
            visibleItems = visible,
            firstVisibleItemIndex = 41,
            firstVisibleItemScrollOffset = 60,
            viewportStartOffset = -36,
            viewportEndOffset = 760,
            afterContentPadding = 36,
            canScrollForward = true,
            lastMessageListIndex = 99,
            previous = ChatReadPosition(lastReadMessageId = 100L),
            maxMessageId = 100L,
        )!!
        assertEquals(42L, scrolledBack.anchorMessageId)
        assertEquals(60, scrolledBack.anchorScrollOffsetPx)
        assertEquals(100L, scrolledBack.lastReadMessageId)
        assertFalse(scrolledBack.wasAtBottom)
    }

    @Test
    fun captureReadPosition_tallLastMessageNotYetFinished_isNotAtBottom() {
        val visible = listOf(
            VisibleChatItem(messageId = 100L, listIndex = 99, offsetPx = 0, sizePx = 2400),
        )
        val captured = ChatReadPositionLogic.captureReadPosition(
            visibleItems = visible,
            firstVisibleItemIndex = 99,
            firstVisibleItemScrollOffset = 0,
            viewportStartOffset = -36,
            viewportEndOffset = 1000,
            afterContentPadding = 36,
            canScrollForward = true,
            lastMessageListIndex = 99,
            previous = ChatReadPosition(lastReadMessageId = 99L),
            maxMessageId = 100L,
        )!!
        assertEquals(100L, captured.anchorMessageId)
        assertEquals(0, captured.anchorScrollOffsetPx)
        assertFalse(captured.wasAtBottom)
    }

    @Test
    fun captureReadPosition_atBottomWithTypingIndicatorBelow_isStillAtBottom() {
        val visible = listOf(
            VisibleChatItem(messageId = 99L, listIndex = 98, offsetPx = 200, sizePx = 250),
            VisibleChatItem(messageId = 100L, listIndex = 99, offsetPx = 462, sizePx = 480),
            VisibleChatItem(messageId = null, listIndex = 100, offsetPx = 954, sizePx = 110), // typing indicator
        )
        val captured = ChatReadPositionLogic.captureReadPosition(
            visibleItems = visible,
            firstVisibleItemIndex = 98,
            firstVisibleItemScrollOffset = 0,
            viewportStartOffset = -36,
            viewportEndOffset = 1000,
            afterContentPadding = 36,
            canScrollForward = true, // typing bubble extends slightly below viewport
            lastMessageListIndex = 99,
            previous = ChatReadPosition(lastReadMessageId = 99L),
            maxMessageId = 100L,
            bottomTolerancePx = 48,
        )!!
        assertEquals(99L, captured.anchorMessageId)
        assertEquals(100L, captured.lastReadMessageId)
        assertTrue(captured.wasAtBottom)
    }

    @Test
    fun captureReadPosition_firstVisibleIsUnreadDivider_anchorsToFollowingMessage() {
        val visible = listOf(
            VisibleChatItem(messageId = null, listIndex = 100, offsetPx = 0, sizePx = 56), // unread divider
            VisibleChatItem(messageId = 101L, listIndex = 101, offsetPx = 68, sizePx = 220),
            VisibleChatItem(messageId = 102L, listIndex = 102, offsetPx = 300, sizePx = 220),
        )
        val captured = ChatReadPositionLogic.captureReadPosition(
            visibleItems = visible,
            firstVisibleItemIndex = 100,
            firstVisibleItemScrollOffset = 12,
            viewportStartOffset = -36,
            viewportEndOffset = 1000,
            afterContentPadding = 36,
            canScrollForward = true,
            lastMessageListIndex = 108,
            previous = ChatReadPosition(lastReadMessageId = 100L),
            maxMessageId = 108L,
        )!!
        assertEquals(101L, captured.anchorMessageId)
        assertEquals(0, captured.anchorScrollOffsetPx)
        assertEquals(102L, captured.lastReadMessageId)
        assertFalse(captured.wasAtBottom)
    }

    @Test
    fun isBackfillArrival_distinguishesSyncBurstsFromLiveReplies() {
        val sessionStart = 1_700_000_100_000L

        // Fresh install without prior saved position -> never treated as unread backfill
        assertFalse(
            ChatReadPositionLogic.isBackfillArrival(
                newMessageCount = 10,
                firstNewTimestampMs = sessionStart - 60_000L,
                activeSessionStartMs = sessionStart,
                lastChatSyncRequestedAtMs = sessionStart,
                nowMs = sessionStart + 500L,
                userInteractedInSession = false,
                hadPriorSavedPosition = false,
            ),
        )

        // Multiple messages arriving in one batch with prior saved position -> backfill
        assertTrue(
            ChatReadPositionLogic.isBackfillArrival(
                newMessageCount = 3,
                firstNewTimestampMs = sessionStart + 5_000L,
                activeSessionStartMs = sessionStart,
                lastChatSyncRequestedAtMs = 0L,
                nowMs = sessionStart + 5_000L,
                userInteractedInSession = true,
                hadPriorSavedPosition = true,
            ),
        )

        // Historical single message synced right after opening -> backfill
        assertTrue(
            ChatReadPositionLogic.isBackfillArrival(
                newMessageCount = 1,
                firstNewTimestampMs = sessionStart - 120_000L,
                activeSessionStartMs = sessionStart,
                lastChatSyncRequestedAtMs = sessionStart + 100L,
                nowMs = sessionStart + 400L,
                userInteractedInSession = false,
                hadPriorSavedPosition = true,
            ),
        )

        // Single live reply after user sent a message -> NOT backfill
        assertFalse(
            ChatReadPositionLogic.isBackfillArrival(
                newMessageCount = 1,
                firstNewTimestampMs = sessionStart + 1_200L,
                activeSessionStartMs = sessionStart,
                lastChatSyncRequestedAtMs = sessionStart + 100L,
                nowMs = sessionStart + 1_300L,
                userInteractedInSession = true,
                hadPriorSavedPosition = true,
            ),
        )
    }

    @Test
    fun countUnreadAfter_computesRemainingCountAccurately() {
        val ids = listOf(10L, 11L, 12L, 13L, 14L)
        assertEquals(0, ChatReadPositionLogic.countUnreadAfter(emptyList(), 10L))
        assertEquals(0, ChatReadPositionLogic.countUnreadAfter(ids, 0L))
        assertEquals(0, ChatReadPositionLogic.countUnreadAfter(ids, 14L))
        assertEquals(2, ChatReadPositionLogic.countUnreadAfter(ids, 12L))
        assertEquals(5, ChatReadPositionLogic.countUnreadAfter(ids, 5L))
    }
}
