package com.agypulse.companion.ui.screens

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.exclude
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.DeleteOutline
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.LockOpen
import androidx.compose.material.icons.filled.Security
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.Terminal
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.onPreInterceptKeyBeforeSoftKeyboard
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.agypulse.companion.bridge.BridgeRuntimeState
import com.agypulse.companion.bridge.ConnectionStatus
import com.agypulse.companion.data.ChatReadPosition
import com.agypulse.companion.data.ChatReadPositionLogic
import com.agypulse.companion.data.VisibleChatItem
import com.agypulse.companion.data.db.ChatMessageEntity
import com.agypulse.companion.protocol.ChatAttachmentPayload
import com.agypulse.companion.ui.components.LiveStatusDot
import com.agypulse.companion.ui.components.PulseBadge
import com.agypulse.companion.ui.components.PulseCard
import com.agypulse.companion.ui.theme.PulseThemeColors
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private data class QuickSlashCommand(
    val label: String,
    val command: String,
    val sendImmediately: Boolean = true,
)

private val QUICK_COMMANDS = listOf(
    QuickSlashCommand("/status", "/status"),
    QuickSlashCommand("/allowlist", "/allowlist"),
    QuickSlashCommand("/digest", "/digest"),
    QuickSlashCommand("/android status", "/android status"),
    QuickSlashCommand("/android notifs", "/android notifs"),
    QuickSlashCommand("/model", "/model ", sendImmediately = false),
    QuickSlashCommand("/backend", "/backend ", sendImmediately = false),
    QuickSlashCommand("/new", "/new"),
    QuickSlashCommand("/rotate", "/rotate"),
    QuickSlashCommand("/cancel", "/cancel"),
    QuickSlashCommand("/stop", "/stop"),
    QuickSlashCommand("/resume", "/resume"),
    QuickSlashCommand("/help", "/help"),
)

private data class PendingChatScroll(
    val targetIndex: Int,
    val targetOffsetPx: Int = 0,
    val animate: Boolean = true,
    val scrollToBottomOfTarget: Boolean = false,
    val minExpectedItemCount: Int = 0,
    val token: Long = System.nanoTime(),
)

private data class ScrollViewportSnapshot(
    val firstIndex: Int,
    val firstOffset: Int,
    val isScrollInProgress: Boolean,
    val canScrollForward: Boolean,
    val viewportStart: Int,
    val viewportEnd: Int,
    val afterPadding: Int,
    val visibleItems: List<VisibleChatItem>,
)

private class ChatTimelineTracker(
    var latestSavedPos: ChatReadPosition,
    var hadPriorSavedPositionOnOpen: Boolean,
    var prevLastMessageId: Long,
    var prevTypingActive: Boolean,
    var prevSendScrollSignal: Int,
    var activeSessionStartMs: Long,
    var readPositionAtBackground: ChatReadPosition? = null,
    var pendingUserScrollToBottom: Boolean = false,
    var userInteractedInSession: Boolean = false,
    var activeBackfillDividerId: Long? = null,
)

@Composable
fun ChatScreen(
    messages: List<ChatMessageEntity>?,
    getSavedReadPosition: () -> ChatReadPosition,
    onSaveReadPosition: (ChatReadPosition) -> Unit,
    bridgeState: BridgeRuntimeState,
    pendingAttachments: List<ChatAttachmentPayload>,
    attachmentError: String?,
    onSendMessage: (String) -> Unit,
    onCancelTurn: () -> Unit,
    onAttachUris: (List<Uri>) -> Unit,
    onRemoveAttachment: (Int) -> Unit,
    onDismissAttachmentError: () -> Unit,
    onDecideApproval: (approvalId: String, approved: Boolean, always: Boolean) -> Unit,
    onClearChat: () -> Unit,
) {
    val c = PulseThemeColors
    var draft by rememberSaveable { mutableStateOf("") }
    var showCommands by rememberSaveable { mutableStateOf(false) }
    var sendScrollSignal by remember { mutableIntStateOf(0) }

    val sendWithScroll: (String) -> Unit = { text ->
        sendScrollSignal += 1
        onSendMessage(text)
    }

    val currentPendingAttachments by rememberUpdatedState(pendingAttachments)
    val currentSendWithScroll by rememberUpdatedState(sendWithScroll)
    val canSend = draft.isNotBlank() || pendingAttachments.isNotEmpty()
    val submitDraft: () -> Unit = {
        val toSend = draft
        if (toSend.isNotBlank() || currentPendingAttachments.isNotEmpty()) {
            draft = ""
            showCommands = false
            currentSendWithScroll(toSend)
        }
    }
    val ctrlEnterTracker = remember { CtrlEnterSendTracker() }
    val handleComposerKeyEvent: (KeyEvent) -> Boolean = remember(ctrlEnterTracker) {
        { event ->
            val canSendNow = draft.isNotBlank() || currentPendingAttachments.isNotEmpty()
            when (ctrlEnterTracker.onComposeKeyEvent(event, canSend = canSendNow)) {
                ComposerKeyAction.SEND_AND_CONSUME -> {
                    submitDraft()
                    true
                }
                ComposerKeyAction.CONSUME -> true
                ComposerKeyAction.NONE -> false
            }
        }
    }

    val docPicker = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenMultipleDocuments(),
    ) { uris ->
        if (uris.isNotEmpty()) {
            onAttachUris(uris)
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(c.bg)
            .windowInsetsPadding(WindowInsets.ime.exclude(WindowInsets.navigationBars)),
    ) {
        // 1. Frameless Sleek Chat Header
        ChatHeader(
            bridgeState = bridgeState,
            messageCount = messages?.size ?: 0,
            onClearChat = onClearChat,
        )

        // 2. Message Timeline (mounted only once initial DB load completes so LazyListState starts at saved position)
        if (messages == null) {
            Box(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth(),
            )
        } else {
            ChatMessageTimeline(
                messages = messages,
                getSavedReadPosition = getSavedReadPosition,
                onSaveReadPosition = onSaveReadPosition,
                bridgeState = bridgeState,
                sendScrollSignal = sendScrollSignal,
                onQuickPrompt = sendWithScroll,
                onCancelTurn = onCancelTurn,
                onDecideApproval = onDecideApproval,
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth(),
            )
        }

        // 3. Collapsible Slash Command Strip
        AnimatedVisibility(visible = showCommands) {
            LazyRow(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(c.surfaceSubtle)
                    .padding(vertical = 8.dp),
                contentPadding = PaddingValues(horizontal = 14.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(QUICK_COMMANDS) { qc ->
                    Surface(
                        color = c.surface,
                        shape = RoundedCornerShape(999.dp),
                        border = BorderStroke(1.dp, c.border),
                        modifier = Modifier
                            .clip(RoundedCornerShape(999.dp))
                            .clickable {
                                if (qc.sendImmediately) {
                                    sendWithScroll(qc.command)
                                    showCommands = false
                                } else {
                                    draft = qc.command
                                    showCommands = false
                                }
                            },
                    ) {
                        Text(
                            text = qc.label,
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                            style = MaterialTheme.typography.labelMedium,
                            color = c.textPrimary,
                            fontFamily = FontFamily.Monospace,
                        )
                    }
                }
            }
        }

        // 4. Attachment Error / Preview
        if (!attachmentError.isNullOrBlank()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(c.crimsonSoft)
                    .padding(horizontal = 14.dp, vertical = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = attachmentError,
                    style = MaterialTheme.typography.bodySmall,
                    color = c.crimson,
                    modifier = Modifier.weight(1f),
                )
                IconButton(onClick = onDismissAttachmentError, modifier = Modifier.size(24.dp)) {
                    Icon(Icons.Default.Close, contentDescription = "닫기", tint = c.crimson, modifier = Modifier.size(16.dp))
                }
            }
        }

        if (pendingAttachments.isNotEmpty()) {
            LazyRow(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(top = 6.dp),
                contentPadding = PaddingValues(horizontal = 14.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                itemsIndexed(pendingAttachments) { idx, att ->
                    val kb = ((att.sizeBytes + 1023L) / 1024L).coerceAtLeast(1L)
                    Surface(
                        color = c.accentSoft,
                        shape = RoundedCornerShape(999.dp),
                        border = BorderStroke(1.dp, c.accentBorder),
                        modifier = Modifier
                            .clip(RoundedCornerShape(999.dp))
                            .clickable { onRemoveAttachment(idx) },
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(5.dp),
                        ) {
                            Text(
                                text = "${att.filename.take(18)} · ${kb}KB",
                                style = MaterialTheme.typography.labelSmall,
                                color = c.accent,
                            )
                            Icon(Icons.Default.Close, contentDescription = "제거", tint = c.accent, modifier = Modifier.size(13.dp))
                        }
                    }
                }
            }
        }

        // 5. Floating Pill Composer
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 10.dp),
        ) {
            Surface(
                color = c.surface,
                shape = RoundedCornerShape(26.dp),
                border = BorderStroke(1.dp, c.borderStrong),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 6.dp, vertical = 5.dp),
                    verticalAlignment = Alignment.Bottom,
                ) {
                    IconButton(
                        onClick = { docPicker.launch(arrayOf("*/*")) },
                        modifier = Modifier.size(40.dp),
                    ) {
                        Icon(
                            Icons.Default.Add,
                            contentDescription = "첨부",
                            tint = c.textSecondary,
                            modifier = Modifier.size(21.dp),
                        )
                    }

                    IconButton(
                        onClick = { showCommands = !showCommands },
                        modifier = Modifier.size(40.dp),
                    ) {
                        Icon(
                            Icons.Default.Terminal,
                            contentDescription = "슬래시 명령",
                            tint = if (showCommands) c.accent else c.textSecondary,
                            modifier = Modifier.size(19.dp),
                        )
                    }

                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .padding(horizontal = 4.dp, vertical = 10.dp),
                        contentAlignment = Alignment.CenterStart,
                    ) {
                        if (draft.isEmpty()) {
                            Text(
                                text = "메시지 또는 /명령 입력…",
                                style = MaterialTheme.typography.bodyMedium,
                                color = c.textMuted,
                            )
                        }
                        BasicTextField(
                            value = draft,
                            onValueChange = { draft = it },
                            textStyle = MaterialTheme.typography.bodyMedium.copy(color = c.textPrimary),
                            cursorBrush = SolidColor(c.accent),
                            maxLines = 5,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onFocusChanged { if (!it.isFocused) ctrlEnterTracker.reset() }
                                .onPreInterceptKeyBeforeSoftKeyboard(handleComposerKeyEvent)
                                .onPreviewKeyEvent(handleComposerKeyEvent),
                        )
                    }

                    Spacer(Modifier.width(4.dp))

                    val isThinking = bridgeState.typing.active
                    val isCancelling = bridgeState.typing.cancelling

                    if (isThinking && canSend) {
                        CancelThinkingButton(
                            size = 38.dp,
                            cancelling = isCancelling,
                            onClick = onCancelTurn,
                        )
                        Spacer(Modifier.width(5.dp))
                    }

                    if (isThinking && !canSend) {
                        CancelThinkingButton(
                            size = 40.dp,
                            cancelling = isCancelling,
                            onClick = onCancelTurn,
                        )
                    } else {
                        Box(
                            modifier = Modifier
                                .size(40.dp)
                                .clip(CircleShape)
                                .background(
                                    if (canSend) {
                                        Brush.linearGradient(listOf(c.accent, c.accentEnd))
                                    } else {
                                        SolidColor(c.surfaceElevated)
                                    },
                                )
                                .clickable(enabled = canSend) { submitDraft() },
                            contentAlignment = Alignment.Center,
                        ) {
                            Icon(
                                Icons.AutoMirrored.Filled.Send,
                                contentDescription = "전송",
                                tint = if (canSend) Color.White else c.textMuted,
                                modifier = Modifier.size(18.dp),
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ChatMessageTimeline(
    messages: List<ChatMessageEntity>,
    getSavedReadPosition: () -> ChatReadPosition,
    onSaveReadPosition: (ChatReadPosition) -> Unit,
    bridgeState: BridgeRuntimeState,
    sendScrollSignal: Int,
    onQuickPrompt: (String) -> Unit,
    onCancelTurn: () -> Unit,
    onDecideApproval: (approvalId: String, approved: Boolean, always: Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val c = PulseThemeColors
    val context = LocalContext.current
    val density = LocalDensity.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val timeFmt = remember { SimpleDateFormat("HH:mm", Locale.getDefault()) }
    val bottomTolerancePx = remember(density) { with(density) { 24.dp.roundToPx() } }
    val minReadVisiblePx = remember(density) { with(density) { 48.dp.roundToPx() } }

    val initialSaved = remember { getSavedReadPosition() }
    val initialPlan = remember {
        ChatReadPositionLogic.resolveRestorePlan(
            messageIds = messages.map { it.id },
            saved = initialSaved,
        )
    }
    val listState = remember {
        LazyListState(
            firstVisibleItemIndex = initialPlan.scrollTargetIndex,
            firstVisibleItemScrollOffset = initialPlan.scrollTargetOffsetPx,
        )
    }

    var unreadDividerBeforeMessageId by remember { mutableStateOf(initialPlan.unreadDividerBeforeMessageId) }
    var pendingScroll by remember { mutableStateOf<PendingChatScroll?>(null) }
    var wasBackgrounded by remember { mutableStateOf(false) }
    var isLifecycleResumed by remember {
        mutableStateOf(lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED))
    }

    val tracker = remember {
        ChatTimelineTracker(
            latestSavedPos = initialSaved,
            hadPriorSavedPositionOnOpen = initialSaved.hasSavedPosition,
            prevLastMessageId = messages.lastOrNull()?.id ?: 0L,
            prevTypingActive = bridgeState.typing.active,
            prevSendScrollSignal = sendScrollSignal,
            activeSessionStartMs = System.currentTimeMillis(),
        )
    }

    var liveIsAtBottom by remember {
        mutableStateOf(
            if (messages.isEmpty()) true else initialSaved.wasAtBottom && initialPlan.unreadCount == 0,
        )
    }
    var liveLastReadMessageId by remember {
        mutableLongStateOf(
            if (messages.isNotEmpty() && initialSaved.lastReadMessageId <= messages.last().id) {
                initialSaved.lastReadMessageId
            } else {
                0L
            },
        )
    }

    val currentMessages by rememberUpdatedState(messages)
    val currentDividerId by rememberUpdatedState(unreadDividerBeforeMessageId)
    val currentOnSave by rememberUpdatedState(onSaveReadPosition)

    fun captureAndPersistFromCurrentLayout() {
        val msgs = currentMessages
        if (msgs.isEmpty()) return
        val layoutInfo = listState.layoutInfo
        val visibleItems = layoutInfo.visibleItemsInfo.map { item ->
            VisibleChatItem(
                messageId = item.key as? Long,
                listIndex = item.index,
                offsetPx = item.offset,
                sizePx = item.size,
            )
        }
        val messageIds = msgs.map { it.id }
        val lastMsgListIdx = ChatReadPositionLogic.lastMessageListIndex(
            messageIds = messageIds,
            unreadDividerBeforeMessageId = currentDividerId,
        )
        val captured = ChatReadPositionLogic.captureReadPosition(
            visibleItems = visibleItems,
            firstVisibleItemIndex = listState.firstVisibleItemIndex,
            firstVisibleItemScrollOffset = listState.firstVisibleItemScrollOffset,
            viewportStartOffset = layoutInfo.viewportStartOffset,
            viewportEndOffset = layoutInfo.viewportEndOffset,
            afterContentPadding = layoutInfo.afterContentPadding,
            canScrollForward = listState.canScrollForward,
            lastMessageListIndex = lastMsgListIdx,
            previous = tracker.latestSavedPos,
            maxMessageId = msgs.last().id,
            bottomTolerancePx = bottomTolerancePx,
            minReadVisiblePx = minReadVisiblePx,
        )
        if (captured != null) {
            tracker.latestSavedPos = captured
            currentOnSave(captured)
        } else if (tracker.latestSavedPos.hasSavedPosition) {
            currentOnSave(tracker.latestSavedPos)
        }
    }

    // Lifecycle & dispose persistence (handles tab switches, backgrounding, rotation, and exit)
    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_RESUME -> {
                    tracker.activeSessionStartMs = System.currentTimeMillis()
                    isLifecycleResumed = true
                }
                Lifecycle.Event.ON_PAUSE -> {
                    if (!wasBackgrounded) {
                        captureAndPersistFromCurrentLayout()
                    }
                    isLifecycleResumed = false
                }
                Lifecycle.Event.ON_STOP -> {
                    if (!wasBackgrounded) {
                        tracker.readPositionAtBackground = tracker.latestSavedPos
                        wasBackgrounded = true
                    }
                }
                else -> Unit
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            if (!wasBackgrounded && currentMessages.isNotEmpty()) {
                captureAndPersistFromCurrentLayout()
            }
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }

    val messageIds = remember(messages) { messages.map { it.id } }
    val dividerMsgIdx = remember(messageIds, unreadDividerBeforeMessageId) {
        ChatReadPositionLogic.dividerListIndex(messageIds, unreadDividerBeforeMessageId)
    }
    val dividerUnreadCount = if (dividerMsgIdx >= 0) messages.size - dividerMsgIdx else 0
    val totalListItems = messages.size +
        (if (dividerMsgIdx >= 0) 1 else 0) +
        (if (bridgeState.typing.active) 1 else 0)

    // Execute programmatic scroll after LazyColumn composition includes any updated items/divider.
    LaunchedEffect(pendingScroll) {
        val req = pendingScroll ?: return@LaunchedEffect
        try {
            if (listState.layoutInfo.totalItemsCount < req.minExpectedItemCount) {
                withFrameNanos { }
            }
            val itemCount = maxOf(listState.layoutInfo.totalItemsCount, req.minExpectedItemCount)
            if (itemCount > 0) {
                val safeIndex = req.targetIndex.coerceIn(0, itemCount - 1)
                val safeOffset = req.targetOffsetPx.coerceAtLeast(0)
                if (req.animate) {
                    listState.animateScrollToItem(safeIndex, safeOffset)
                } else {
                    listState.scrollToItem(safeIndex, safeOffset)
                }
                if (req.scrollToBottomOfTarget) {
                    if (listState.layoutInfo.visibleItemsInfo.none { it.index == safeIndex }) {
                        withFrameNanos { }
                    }
                    val lastInfo = listState.layoutInfo.visibleItemsInfo.lastOrNull { it.index == safeIndex }
                    if (lastInfo != null) {
                        val contentEnd = listState.layoutInfo.viewportEndOffset - listState.layoutInfo.afterContentPadding
                        val remaining = (lastInfo.offset + lastInfo.size) - contentEnd
                        if (remaining > 0) {
                            if (req.animate) {
                                listState.animateScrollBy(remaining.toFloat())
                            } else {
                                listState.scrollBy(remaining.toFloat())
                            }
                        }
                    }
                }
            }
        } finally {
            if (pendingScroll?.token == req.token) {
                pendingScroll = null
            }
        }
    }

    // Track visible messages & persist read position whenever scrolling settles.
    val isProgrammaticScrollPending = pendingScroll != null
    LaunchedEffect(
        listState,
        messages,
        unreadDividerBeforeMessageId,
        isLifecycleResumed,
        wasBackgrounded,
        isProgrammaticScrollPending,
    ) {
        if (!isLifecycleResumed || wasBackgrounded || isProgrammaticScrollPending || messages.isEmpty()) {
            return@LaunchedEffect
        }
        val lastMsgListIdx = ChatReadPositionLogic.lastMessageListIndex(
            messageIds = messageIds,
            unreadDividerBeforeMessageId = unreadDividerBeforeMessageId,
        )
        snapshotFlow {
            val layoutInfo = listState.layoutInfo
            ScrollViewportSnapshot(
                firstIndex = listState.firstVisibleItemIndex,
                firstOffset = listState.firstVisibleItemScrollOffset,
                isScrollInProgress = listState.isScrollInProgress,
                canScrollForward = listState.canScrollForward,
                viewportStart = layoutInfo.viewportStartOffset,
                viewportEnd = layoutInfo.viewportEndOffset,
                afterPadding = layoutInfo.afterContentPadding,
                visibleItems = layoutInfo.visibleItemsInfo.map { item ->
                    VisibleChatItem(
                        messageId = item.key as? Long,
                        listIndex = item.index,
                        offsetPx = item.offset,
                        sizePx = item.size,
                    )
                },
            )
        }.collect { snap ->
            if (snap.isScrollInProgress) {
                tracker.userInteractedInSession = true
                tracker.activeBackfillDividerId = null
            }
            val captured = ChatReadPositionLogic.captureReadPosition(
                visibleItems = snap.visibleItems,
                firstVisibleItemIndex = snap.firstIndex,
                firstVisibleItemScrollOffset = snap.firstOffset,
                viewportStartOffset = snap.viewportStart,
                viewportEndOffset = snap.viewportEnd,
                afterContentPadding = snap.afterPadding,
                canScrollForward = snap.canScrollForward,
                lastMessageListIndex = lastMsgListIdx,
                previous = tracker.latestSavedPos,
                maxMessageId = messages.last().id,
                bottomTolerancePx = bottomTolerancePx,
                minReadVisiblePx = minReadVisiblePx,
            )
            if (captured != null) {
                tracker.latestSavedPos = captured
                liveLastReadMessageId = captured.lastReadMessageId
                liveIsAtBottom = captured.wasAtBottom
                if (!snap.isScrollInProgress) {
                    currentOnSave(captured)
                }
            }
        }
    }

    // Reconcile returning from background, live incoming messages, user sends, and typing indicator.
    LaunchedEffect(messages, bridgeState.typing.active, sendScrollSignal, isLifecycleResumed) {
        if (!isLifecycleResumed) return@LaunchedEffect

        if (messages.isEmpty()) {
            tracker.prevLastMessageId = 0L
            tracker.prevTypingActive = bridgeState.typing.active
            tracker.prevSendScrollSignal = sendScrollSignal
            tracker.latestSavedPos = ChatReadPosition()
            tracker.hadPriorSavedPositionOnOpen = false
            tracker.readPositionAtBackground = null
            tracker.pendingUserScrollToBottom = false
            tracker.activeBackfillDividerId = null
            wasBackgrounded = false
            unreadDividerBeforeMessageId = null
            liveLastReadMessageId = 0L
            liveIsAtBottom = true
            return@LaunchedEffect
        }

        if (wasBackgrounded) {
            val bgPos = tracker.readPositionAtBackground ?: tracker.latestSavedPos
            wasBackgrounded = false
            tracker.readPositionAtBackground = null
            tracker.userInteractedInSession = false
            tracker.activeBackfillDividerId = null
            tracker.hadPriorSavedPositionOnOpen = bgPos.hasSavedPosition
            tracker.prevLastMessageId = messages.last().id
            tracker.prevTypingActive = bridgeState.typing.active

            val firstUnreadIdx = if (bgPos.lastReadMessageId > 0L) {
                messageIds.indexOfFirst { it > bgPos.lastReadMessageId }
            } else {
                -1
            }
            if (firstUnreadIdx >= 0) {
                val targetDividerId = messages[firstUnreadIdx].id
                unreadDividerBeforeMessageId = targetDividerId
                if (bgPos.wasAtBottom) {
                    val divIdx = ChatReadPositionLogic.dividerListIndex(messageIds, targetDividerId)
                    if (divIdx >= 0) {
                        val expectedItems = messages.size + 1 + if (bridgeState.typing.active) 1 else 0
                        pendingScroll = PendingChatScroll(
                            targetIndex = divIdx,
                            targetOffsetPx = 0,
                            animate = false,
                            scrollToBottomOfTarget = false,
                            minExpectedItemCount = expectedItems,
                        )
                    }
                }
            } else {
                unreadDividerBeforeMessageId = null
            }
            return@LaunchedEffect
        }

        if (sendScrollSignal != tracker.prevSendScrollSignal) {
            tracker.prevSendScrollSignal = sendScrollSignal
            tracker.pendingUserScrollToBottom = true
            tracker.userInteractedInSession = true
            tracker.activeBackfillDividerId = null
        }

        val latestMsgId = messages.last().id
        val prevLastId = tracker.prevLastMessageId
        val hasNewMessages = latestMsgId > prevLastId
        val typingJustActivated = bridgeState.typing.active && !tracker.prevTypingActive
        tracker.prevTypingActive = bridgeState.typing.active

        if (hasNewMessages) {
            val newMessages = if (prevLastId > 0L) {
                messages.filter { it.id > prevLastId }
            } else {
                messages
            }
            tracker.prevLastMessageId = latestMsgId

            val includesLocalUserSend = tracker.pendingUserScrollToBottom ||
                newMessages.any { it.role == "user" && it.status == "pending" }

            if (includesLocalUserSend) {
                tracker.pendingUserScrollToBottom = false
                tracker.activeBackfillDividerId = null
                unreadDividerBeforeMessageId = null
                val targetTotal = messages.size + if (bridgeState.typing.active) 1 else 0
                pendingScroll = PendingChatScroll(
                    targetIndex = (targetTotal - 1).coerceAtLeast(0),
                    targetOffsetPx = 0,
                    animate = true,
                    scrollToBottomOfTarget = true,
                    minExpectedItemCount = targetTotal,
                )
                return@LaunchedEffect
            }

            val wasAtBottomBefore = tracker.latestSavedPos.wasAtBottom
            if (!wasAtBottomBefore) {
                if (unreadDividerBeforeMessageId == null && tracker.latestSavedPos.lastReadMessageId > 0L) {
                    val firstUnread = messages.firstOrNull { it.id > tracker.latestSavedPos.lastReadMessageId }
                    if (firstUnread != null) {
                        unreadDividerBeforeMessageId = firstUnread.id
                    }
                }
                return@LaunchedEffect
            }

            val isBackfill = ChatReadPositionLogic.isBackfillArrival(
                newMessageCount = newMessages.size,
                firstNewTimestampMs = newMessages.first().timestampMs,
                activeSessionStartMs = tracker.activeSessionStartMs,
                lastChatSyncRequestedAtMs = bridgeState.lastChatSyncRequestedAtMs,
                nowMs = System.currentTimeMillis(),
                userInteractedInSession = tracker.userInteractedInSession,
                hadPriorSavedPosition = tracker.hadPriorSavedPositionOnOpen,
            )

            if (isBackfill) {
                if (tracker.activeBackfillDividerId == null) {
                    val divId = newMessages.first().id
                    tracker.activeBackfillDividerId = divId
                    unreadDividerBeforeMessageId = divId
                    val divIdx = ChatReadPositionLogic.dividerListIndex(messageIds, divId)
                    if (divIdx >= 0) {
                        val expectedItems = messages.size + 1 + if (bridgeState.typing.active) 1 else 0
                        pendingScroll = PendingChatScroll(
                            targetIndex = divIdx,
                            targetOffsetPx = 0,
                            animate = false,
                            scrollToBottomOfTarget = false,
                            minExpectedItemCount = expectedItems,
                        )
                    }
                }
                return@LaunchedEffect
            }

            if (!tracker.hadPriorSavedPositionOnOpen && newMessages.size > 1) {
                pendingScroll = PendingChatScroll(
                    targetIndex = (totalListItems - 1).coerceAtLeast(0),
                    targetOffsetPx = 0,
                    animate = false,
                    scrollToBottomOfTarget = true,
                    minExpectedItemCount = totalListItems,
                )
                return@LaunchedEffect
            }

            val firstNewIdx = messages.indexOfFirst { it.id == newMessages.first().id }
            val targetListIdx = ChatReadPositionLogic.messageListIndex(
                messageIds = messageIds,
                messageIndex = firstNewIdx,
                unreadDividerBeforeMessageId = unreadDividerBeforeMessageId,
            )
            if (targetListIdx >= 0) {
                pendingScroll = PendingChatScroll(
                    targetIndex = targetListIdx,
                    targetOffsetPx = 0,
                    animate = true,
                    scrollToBottomOfTarget = false,
                    minExpectedItemCount = totalListItems,
                )
            }
            return@LaunchedEffect
        }

        val unreadRemaining = ChatReadPositionLogic.countUnreadAfter(
            messageIds = messageIds,
            lastReadMessageId = tracker.latestSavedPos.lastReadMessageId,
        )
        if (typingJustActivated && tracker.latestSavedPos.wasAtBottom && unreadRemaining == 0) {
            pendingScroll = PendingChatScroll(
                targetIndex = (totalListItems - 1).coerceAtLeast(0),
                targetOffsetPx = 0,
                animate = true,
                scrollToBottomOfTarget = true,
                minExpectedItemCount = totalListItems,
            )
        }
    }

    val unreadBelowCount = remember(messageIds, liveLastReadMessageId) {
        ChatReadPositionLogic.countUnreadAfter(messageIds, liveLastReadMessageId)
    }

    Box(modifier = modifier) {
        LazyColumn(
            state = listState,
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (messages.isEmpty()) {
                item(key = "empty_welcome") {
                    EmptyChatWelcome(onQuickPrompt = onQuickPrompt)
                }
            } else if (dividerMsgIdx >= 0) {
                items(
                    items = messages.subList(0, dividerMsgIdx),
                    key = { it.id },
                ) { msg ->
                    ChatMessageItem(
                        msg = msg,
                        timeFmt = timeFmt,
                        context = context,
                        onDecideApproval = onDecideApproval,
                    )
                }
                item(key = "unread_divider") {
                    UnreadMessagesDivider(unreadCount = dividerUnreadCount)
                }
                items(
                    items = messages.subList(dividerMsgIdx, messages.size),
                    key = { it.id },
                ) { msg ->
                    ChatMessageItem(
                        msg = msg,
                        timeFmt = timeFmt,
                        context = context,
                        onDecideApproval = onDecideApproval,
                    )
                }
            } else {
                items(messages, key = { it.id }) { msg ->
                    ChatMessageItem(
                        msg = msg,
                        timeFmt = timeFmt,
                        context = context,
                        onDecideApproval = onDecideApproval,
                    )
                }
            }

            if (bridgeState.typing.active) {
                item(key = "typing_indicator") {
                    TypingBubble(
                        label = bridgeState.typing.label.ifBlank { "생각 중…" },
                        cancelling = bridgeState.typing.cancelling,
                        onCancel = onCancelTurn,
                    )
                }
            }
        }

        // Floating scroll-to-bottom / unread pill when user is not at the latest message
        AnimatedVisibility(
            visible = messages.isNotEmpty() && !liveIsAtBottom,
            enter = fadeIn() + scaleIn(initialScale = 0.85f),
            exit = fadeOut() + scaleOut(targetScale = 0.85f),
            modifier = Modifier
                .align(Alignment.BottomEnd)
                .padding(end = 14.dp, bottom = 12.dp),
        ) {
            JumpToBottomButton(
                unreadCount = unreadBelowCount,
                onClick = {
                    tracker.userInteractedInSession = true
                    tracker.activeBackfillDividerId = null
                    pendingScroll = PendingChatScroll(
                        targetIndex = (totalListItems - 1).coerceAtLeast(0),
                        targetOffsetPx = 0,
                        animate = true,
                        scrollToBottomOfTarget = true,
                        minExpectedItemCount = totalListItems,
                    )
                },
            )
        }
    }
}

@Composable
private fun ChatMessageItem(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    context: Context,
    onDecideApproval: (approvalId: String, approved: Boolean, always: Boolean) -> Unit,
) {
    when (msg.role) {
        "user" -> UserMessageBubble(msg, timeFmt)
        "approval" -> ApprovalCardItem(
            msg = msg,
            timeFmt = timeFmt,
            onApprove = { onDecideApproval(msg.approvalId, true, false) },
            onApproveAlways = { onDecideApproval(msg.approvalId, true, true) },
            onReject = { onDecideApproval(msg.approvalId, false, false) },
        )
        "proactive" -> ProactiveMessageCard(
            msg = msg,
            timeFmt = timeFmt,
            onCopy = { copyToClipboard(context, msg.text) },
        )
        "system" -> SystemMessageCard(
            msg = msg,
            timeFmt = timeFmt,
            onCopy = { copyToClipboard(context, msg.text) },
        )
        else -> AssistantMessageBubble(
            msg = msg,
            timeFmt = timeFmt,
            onCopy = { copyToClipboard(context, msg.text) },
        )
    }
}

@Composable
private fun UnreadMessagesDivider(unreadCount: Int) {
    val c = PulseThemeColors
    val label = if (unreadCount > 0) {
        "여기까지 읽었습니다 · 새 메시지 ${unreadCount}개"
    } else {
        "여기까지 읽었습니다"
    }
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        HorizontalDivider(
            modifier = Modifier.weight(1f),
            color = c.accentBorder,
            thickness = 1.dp,
        )
        Surface(
            color = c.accentSoft,
            shape = RoundedCornerShape(999.dp),
            border = BorderStroke(1.dp, c.accentBorder),
        ) {
            Text(
                text = label,
                modifier = Modifier.padding(horizontal = 11.dp, vertical = 4.dp),
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.SemiBold,
                color = c.accent,
            )
        }
        HorizontalDivider(
            modifier = Modifier.weight(1f),
            color = c.accentBorder,
            thickness = 1.dp,
        )
    }
}

@Composable
private fun JumpToBottomButton(
    unreadCount: Int,
    onClick: () -> Unit,
) {
    val c = PulseThemeColors
    if (unreadCount > 0) {
        Surface(
            onClick = onClick,
            color = c.accent,
            shape = RoundedCornerShape(999.dp),
            shadowElevation = 4.dp,
        ) {
            Row(
                modifier = Modifier.padding(start = 12.dp, end = 8.dp, top = 7.dp, bottom = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    text = "새 메시지 $unreadCount",
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = Color.White,
                )
                Icon(
                    Icons.Default.KeyboardArrowDown,
                    contentDescription = "맨 아래로 이동",
                    tint = Color.White,
                    modifier = Modifier.size(18.dp),
                )
            }
        }
    } else {
        Surface(
            onClick = onClick,
            color = c.surfaceElevated,
            shape = CircleShape,
            border = BorderStroke(1.dp, c.borderStrong),
            shadowElevation = 4.dp,
            modifier = Modifier.size(40.dp),
        ) {
            Box(contentAlignment = Alignment.Center) {
                Icon(
                    Icons.Default.KeyboardArrowDown,
                    contentDescription = "맨 아래로 이동",
                    tint = c.textPrimary,
                    modifier = Modifier.size(22.dp),
                )
            }
        }
    }
}

@Composable
private fun ChatHeader(
    bridgeState: BridgeRuntimeState,
    messageCount: Int,
    onClearChat: () -> Unit,
) {
    val c = PulseThemeColors
    val subtitle = when (bridgeState.status) {
        ConnectionStatus.CONNECTED -> "실시간 연결됨"
        ConnectionStatus.CONNECTING -> "연결 중…"
        ConnectionStatus.RECONNECTING -> "재연결 대기 (#${bridgeState.reconnectAttempt})"
        ConnectionStatus.ERROR -> "연결 오류"
        ConnectionStatus.STOPPED -> "오프라인"
    }

    Column(modifier = Modifier.fillMaxWidth().background(c.bg)) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    modifier = Modifier
                        .size(36.dp)
                        .clip(RoundedCornerShape(12.dp))
                        .background(Brush.linearGradient(listOf(c.accent, c.accentEnd))),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        Icons.Default.AutoAwesome,
                        contentDescription = null,
                        tint = Color.White,
                        modifier = Modifier.size(18.dp),
                    )
                }
                Spacer(Modifier.width(11.dp))
                Column {
                    Text(
                        text = "agy-pulse",
                        style = MaterialTheme.typography.titleLarge,
                        color = c.textPrimary,
                    )
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        LiveStatusDot(bridgeState.status, size = 6.dp)
                        Spacer(Modifier.width(4.dp))
                        Text(
                            text = subtitle,
                            style = MaterialTheme.typography.labelMedium,
                            color = c.textSecondary,
                        )
                    }
                }
            }
            if (messageCount > 0) {
                IconButton(onClick = onClearChat) {
                    Icon(
                        Icons.Default.DeleteOutline,
                        contentDescription = "대화 기록 지우기",
                        tint = c.textMuted,
                        modifier = Modifier.size(20.dp),
                    )
                }
            }
        }
        HorizontalDivider(color = c.border, thickness = 1.dp)
    }
}

@Composable
private fun EmptyChatWelcome(onQuickPrompt: (String) -> Unit) {
    val c = PulseThemeColors
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(top = 36.dp, bottom = 12.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Box(
            modifier = Modifier
                .size(56.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(Brush.linearGradient(listOf(c.accentSoft, c.surfaceElevated)))
                .border(1.dp, c.accentBorder, RoundedCornerShape(18.dp)),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                Icons.Default.AutoAwesome,
                contentDescription = null,
                tint = c.accent,
                modifier = Modifier.size(26.dp),
            )
        }
        Text(
            text = "무엇을 도와드릴까요?",
            style = MaterialTheme.typography.headlineSmall,
            color = c.textPrimary,
        )
        Text(
            text = "텔레그램과 같은 메인 세션에 대화하고,\n도구 승인 카드와 알림 브리핑도 여기서 바로 처리합니다.",
            style = MaterialTheme.typography.bodySmall,
            color = c.textSecondary,
        )

        Spacer(Modifier.height(4.dp))

        val starters = listOf(
            "오늘 일정과 중요한 알림 요약해줘",
            "/status",
            "/android status",
            "/digest",
        )
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            starters.chunked(2).forEach { pair ->
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    pair.forEach { prompt ->
                        PulseCard(
                            modifier = Modifier.weight(1f),
                            containerColor = c.surface,
                            borderColor = c.border,
                            cornerRadius = 14.dp,
                            contentPadding = 12.dp,
                            onClick = { onQuickPrompt(prompt) },
                        ) {
                            Text(
                                text = prompt,
                                style = MaterialTheme.typography.labelLarge,
                                color = c.textPrimary,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun UserMessageBubble(msg: ChatMessageEntity, timeFmt: SimpleDateFormat) {
    val c = PulseThemeColors
    Column(
        modifier = Modifier.fillMaxWidth(),
        horizontalAlignment = Alignment.End,
    ) {
        Box(
            modifier = Modifier
                .widthIn(max = 296.dp)
                .clip(RoundedCornerShape(20.dp, 20.dp, 6.dp, 20.dp))
                .background(Brush.linearGradient(listOf(c.accent, c.accentEnd))),
        ) {
            Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp)) {
                if (msg.attachmentSummary.isNotBlank()) {
                    Surface(
                        color = Color.Black.copy(alpha = 0.2f),
                        shape = RoundedCornerShape(8.dp),
                    ) {
                        Text(
                            text = msg.attachmentSummary,
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp),
                            style = MaterialTheme.typography.labelSmall,
                            color = Color.White,
                        )
                    }
                    Spacer(Modifier.height(6.dp))
                }
                SelectionContainer {
                    Text(
                        text = msg.text,
                        style = MaterialTheme.typography.bodyMedium,
                        color = Color.White,
                    )
                }
            }
        }
        Spacer(Modifier.height(3.dp))
        val statusMark = when (msg.status) {
            "pending" -> "전송 대기"
            "failed" -> "실패"
            else -> "전송됨"
        }
        Text(
            text = "${timeFmt.format(Date(msg.timestampMs))} · $statusMark",
            style = MaterialTheme.typography.labelSmall,
            color = if (msg.status == "failed") c.crimson else c.textMuted,
            modifier = Modifier.padding(end = 4.dp),
        )
    }
}

@Composable
private fun AssistantMessageBubble(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    onCopy: () -> Unit,
) {
    val c = PulseThemeColors
    Column(
        modifier = Modifier.fillMaxWidth(),
        horizontalAlignment = Alignment.Start,
    ) {
        Surface(
            color = c.surface,
            shape = RoundedCornerShape(6.dp, 20.dp, 20.dp, 20.dp),
            border = BorderStroke(1.dp, c.border),
            modifier = Modifier.widthIn(max = 340.dp),
        ) {
            Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 11.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = msg.title.ifBlank { "agy-pulse" },
                        style = MaterialTheme.typography.labelMedium,
                        fontWeight = FontWeight.Bold,
                        color = c.accent,
                    )
                    IconButton(onClick = onCopy, modifier = Modifier.size(22.dp)) {
                        Icon(
                            Icons.Default.ContentCopy,
                            contentDescription = "복사",
                            tint = c.textMuted,
                            modifier = Modifier.size(14.dp),
                        )
                    }
                }
                Spacer(Modifier.height(5.dp))
                SelectionContainer {
                    MarkdownLiteText(text = msg.text)
                }
            }
        }
        Spacer(Modifier.height(3.dp))
        Text(
            text = timeFmt.format(Date(msg.timestampMs)),
            style = MaterialTheme.typography.labelSmall,
            color = c.textMuted,
            modifier = Modifier.padding(start = 6.dp),
        )
    }
}

@Composable
private fun ProactiveMessageCard(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    onCopy: () -> Unit,
) {
    val c = PulseThemeColors
    val (sourceLabel, badgeColor, badgeBg) = when (msg.source) {
        "email" -> Triple("이메일", c.accent, c.accentSoft)
        "calendar" -> Triple("캘린더", c.emerald, c.emeraldSoft)
        "android" -> Triple("안드로이드 알림", c.amber, c.amberSoft)
        "schedule" -> Triple("예약 브리핑", c.emerald, c.emeraldSoft)
        else -> Triple(msg.source.ifBlank { "알림" }, c.accent, c.accentSoft)
    }

    PulseCard(
        containerColor = c.surface,
        borderColor = c.borderStrong,
        cornerRadius = 18.dp,
        contentPadding = 14.dp,
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            PulseBadge(text = sourceLabel, textColor = badgeColor, bgColor = badgeBg)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = timeFmt.format(Date(msg.timestampMs)),
                    style = MaterialTheme.typography.labelSmall,
                    color = c.textMuted,
                )
                Spacer(Modifier.width(4.dp))
                IconButton(onClick = onCopy, modifier = Modifier.size(22.dp)) {
                    Icon(Icons.Default.ContentCopy, contentDescription = "복사", tint = c.textMuted, modifier = Modifier.size(14.dp))
                }
            }
        }
        if (msg.title.isNotBlank()) {
            Spacer(Modifier.height(6.dp))
            Text(
                text = msg.title,
                style = MaterialTheme.typography.titleSmall,
                color = c.textPrimary,
            )
        }
        Spacer(Modifier.height(5.dp))
        SelectionContainer {
            MarkdownLiteText(text = msg.text)
        }
    }
}

@Composable
private fun SystemMessageCard(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    onCopy: () -> Unit,
) {
    val c = PulseThemeColors
    PulseCard(
        containerColor = c.surfaceSubtle,
        borderColor = c.border,
        cornerRadius = 16.dp,
        contentPadding = 12.dp,
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            PulseBadge(
                text = msg.title.ifBlank { "명령 응답" },
                textColor = c.textSecondary,
                bgColor = c.surfaceElevated,
            )
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = timeFmt.format(Date(msg.timestampMs)),
                    style = MaterialTheme.typography.labelSmall,
                    color = c.textMuted,
                )
                Spacer(Modifier.width(4.dp))
                IconButton(onClick = onCopy, modifier = Modifier.size(20.dp)) {
                    Icon(Icons.Default.ContentCopy, contentDescription = "복사", tint = c.textMuted, modifier = Modifier.size(13.dp))
                }
            }
        }
        Spacer(Modifier.height(6.dp))
        SelectionContainer {
            MarkdownLiteText(text = msg.text)
        }
    }
}

@Composable
private fun ApprovalCardItem(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    onApprove: () -> Unit,
    onApproveAlways: () -> Unit,
    onReject: () -> Unit,
) {
    val c = PulseThemeColors
    val isPending = msg.status == "approval_pending"
    val (bg, border, iconTint) = when (msg.status) {
        "approved" -> Triple(c.emeraldSoft, c.emeraldBorder, c.emerald)
        "rejected" -> Triple(c.surfaceSubtle, c.border, c.textMuted)
        else -> Triple(c.amberSoft, c.amberBorder, c.amber)
    }

    PulseCard(
        containerColor = bg,
        borderColor = border,
        cornerRadius = 18.dp,
        contentPadding = 14.dp,
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.Security, contentDescription = null, tint = iconTint, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(7.dp))
                Text(
                    text = "도구 실행 승인 · ${msg.approvalTool.ifBlank { "tool" }}",
                    style = MaterialTheme.typography.titleSmall,
                    color = c.textPrimary,
                )
            }
            Text(
                text = timeFmt.format(Date(msg.timestampMs)),
                style = MaterialTheme.typography.labelSmall,
                color = c.textMuted,
            )
        }

        if (msg.approvalRequestReason.isNotBlank()) {
            Spacer(Modifier.height(6.dp))
            Text(
                text = "이유: ${msg.approvalRequestReason}",
                style = MaterialTheme.typography.bodySmall,
                color = c.textPrimary,
            )
        }

        Spacer(Modifier.height(8.dp))

        Surface(
            color = c.codeBg,
            shape = RoundedCornerShape(10.dp),
            border = BorderStroke(1.dp, c.border),
            modifier = Modifier.fillMaxWidth(),
        ) {
            SelectionContainer {
                Text(
                    text = msg.text,
                    modifier = Modifier.padding(10.dp),
                    style = MaterialTheme.typography.bodySmall.copy(
                        fontFamily = FontFamily.Monospace,
                        color = c.textPrimary,
                    ),
                )
            }
        }

        if (isPending) {
            if (msg.approvalReason.isNotBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(
                    text = "${msg.approvalReason} · 출처 ${msg.source}",
                    style = MaterialTheme.typography.labelMedium,
                    color = c.textSecondary,
                )
            } else if (msg.source.isNotBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(
                    text = "출처 ${msg.source}",
                    style = MaterialTheme.typography.labelMedium,
                    color = c.textSecondary,
                )
            }
        } else if (msg.approvalReason.isNotBlank()) {
            Spacer(Modifier.height(6.dp))
            Text(
                text = msg.approvalReason,
                style = MaterialTheme.typography.labelMedium,
                color = c.textSecondary,
            )
        }

        if (isPending && msg.approvalRuleLabel.isNotBlank()) {
            Spacer(Modifier.height(4.dp))
            val scopeText = if (msg.approvalRuleScope == "any") "비신뢰 포함" else "신뢰 턴"
            Text(
                text = "항상 허용 시: ${msg.approvalRuleLabel} ($scopeText)",
                style = MaterialTheme.typography.labelSmall,
                color = c.textMuted,
            )
        }

        Spacer(Modifier.height(10.dp))

        if (isPending) {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Button(
                        onClick = onApprove,
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                        colors = ButtonDefaults.buttonColors(
                            containerColor = c.emerald,
                            contentColor = Color(0xFF042117),
                        ),
                    ) {
                        Icon(Icons.Default.Check, contentDescription = null, modifier = Modifier.size(17.dp))
                        Spacer(Modifier.width(5.dp))
                        Text("승인", fontWeight = FontWeight.Bold)
                    }
                    OutlinedButton(
                        onClick = onReject,
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                        border = BorderStroke(1.dp, c.crimsonBorder),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = c.crimson),
                    ) {
                        Icon(Icons.Default.Close, contentDescription = null, modifier = Modifier.size(17.dp))
                        Spacer(Modifier.width(5.dp))
                        Text("거절", fontWeight = FontWeight.Bold)
                    }
                }
                if (msg.approvalRuleLabel.isNotBlank()) {
                    OutlinedButton(
                        onClick = onApproveAlways,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(12.dp),
                        border = BorderStroke(1.dp, c.emeraldBorder),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = c.emerald),
                    ) {
                        Icon(Icons.Default.LockOpen, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("승인하고 더 이상 묻지 않기", fontWeight = FontWeight.SemiBold)
                    }
                }
            }
        } else {
            val statusText = if (msg.status == "approved") "승인됨" else "거절됨"
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                PulseBadge(
                    text = statusText,
                    textColor = if (msg.status == "approved") c.emerald else c.textSecondary,
                    bgColor = if (msg.status == "approved") c.emeraldSoft else c.surfaceElevated,
                    borderColor = if (msg.status == "approved") c.emeraldBorder else c.border,
                )
                if (msg.source.isNotBlank()) {
                    Text(
                        text = "출처 ${msg.source}",
                        style = MaterialTheme.typography.labelSmall,
                        color = c.textMuted,
                    )
                }
            }
        }
    }
}

@Composable
private fun CancelThinkingButton(
    size: Dp,
    cancelling: Boolean,
    onClick: () -> Unit,
) {
    val c = PulseThemeColors
    Box(
        modifier = Modifier
            .size(size)
            .clip(CircleShape)
            .background(if (cancelling) c.crimsonSoft else c.crimson)
            .border(1.dp, c.crimsonBorder, CircleShape)
            .clickable(enabled = !cancelling, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        if (cancelling) {
            CircularProgressIndicator(
                modifier = Modifier.size(16.dp),
                strokeWidth = 2.dp,
                color = c.crimson,
            )
        } else {
            Icon(
                Icons.Default.Stop,
                contentDescription = "생각 중지",
                tint = Color.White,
                modifier = Modifier.size(20.dp),
            )
        }
    }
}

@Composable
private fun TypingBubble(
    label: String,
    cancelling: Boolean,
    onCancel: () -> Unit,
) {
    val c = PulseThemeColors
    Surface(
        color = c.surface,
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, if (cancelling) c.crimsonBorder else c.border),
    ) {
        Row(
            modifier = Modifier.padding(
                start = 14.dp,
                end = if (cancelling) 14.dp else 8.dp,
                top = if (cancelling) 9.dp else 7.dp,
                bottom = if (cancelling) 9.dp else 7.dp,
            ),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(9.dp),
        ) {
            CircularProgressIndicator(
                modifier = Modifier.size(14.dp),
                strokeWidth = 2.dp,
                color = if (cancelling) c.crimson else c.accent,
            )
            Text(
                text = label,
                style = MaterialTheme.typography.bodySmall,
                color = if (cancelling) c.crimson else c.textSecondary,
            )
            if (!cancelling) {
                Surface(
                    color = c.crimsonSoft,
                    shape = RoundedCornerShape(999.dp),
                    border = BorderStroke(1.dp, c.crimsonBorder),
                    modifier = Modifier
                        .clip(RoundedCornerShape(999.dp))
                        .clickable(onClick = onCancel),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(3.dp),
                    ) {
                        Icon(
                            Icons.Default.Stop,
                            contentDescription = "생각 중지",
                            tint = c.crimson,
                            modifier = Modifier.size(13.dp),
                        )
                        Text(
                            text = "중지",
                            style = MaterialTheme.typography.labelSmall,
                            fontWeight = FontWeight.SemiBold,
                            color = c.crimson,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun MarkdownLiteText(text: String) {
    val c = PulseThemeColors
    val parts = remember(text) { splitCodeFences(text) }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        parts.forEach { (isCode, content) ->
            if (isCode) {
                Surface(
                    color = c.codeBg,
                    shape = RoundedCornerShape(10.dp),
                    border = BorderStroke(1.dp, c.border),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        text = content,
                        modifier = Modifier.padding(10.dp),
                        style = MaterialTheme.typography.bodySmall.copy(
                            fontFamily = FontFamily.Monospace,
                            lineHeight = 18.sp,
                            color = c.textPrimary,
                        ),
                    )
                }
            } else if (content.isNotBlank()) {
                val annotated = remember(content, c.surfaceElevated, c.accent) {
                    formatInlineMarkdown(content, c.surfaceElevated, c.accent)
                }
                Text(
                    text = annotated,
                    style = MaterialTheme.typography.bodyMedium.copy(
                        lineHeight = 22.sp,
                        color = c.textPrimary,
                    ),
                )
            }
        }
    }
}

private fun splitCodeFences(input: String): List<Pair<Boolean, String>> {
    val result = mutableListOf<Pair<Boolean, String>>()
    val regex = Regex("```(?:[a-zA-Z0-9_+-]+)?\\n?([\\s\\S]*?)```")
    var last = 0
    for (match in regex.findAll(input)) {
        if (match.range.first > last) {
            result.add(false to input.substring(last, match.range.first).trimEnd('\n'))
        }
        result.add(true to match.groupValues[1].trimEnd('\n'))
        last = match.range.last + 1
    }
    if (last < input.length) {
        result.add(false to input.substring(last).trimStart('\n'))
    }
    if (result.isEmpty()) {
        result.add(false to input)
    }
    return result
}

private fun formatInlineMarkdown(text: String, codeBg: Color, codeFg: Color): AnnotatedString {
    val tokenRegex = Regex("(`[^`]+`|\\*\\*[^*]+\\*\\*)")
    return buildAnnotatedString {
        var idx = 0
        for (m in tokenRegex.findAll(text)) {
            if (m.range.first > idx) {
                append(text.substring(idx, m.range.first))
            }
            val token = m.value
            if (token.startsWith("`") && token.endsWith("`") && token.length >= 2) {
                withStyle(
                    SpanStyle(
                        fontFamily = FontFamily.Monospace,
                        background = codeBg,
                        color = codeFg,
                    ),
                ) {
                    append(" ${token.substring(1, token.length - 1)} ")
                }
            } else if (token.startsWith("**") && token.endsWith("**") && token.length >= 4) {
                withStyle(SpanStyle(fontWeight = FontWeight.Bold)) {
                    append(token.substring(2, token.length - 2))
                }
            } else {
                append(token)
            }
            idx = m.range.last + 1
        }
        if (idx < text.length) {
            append(text.substring(idx))
        }
    }
}

private fun copyToClipboard(context: Context, text: String) {
    val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return
    cm.setPrimaryClip(ClipData.newPlainText("agy-pulse", text))
}
