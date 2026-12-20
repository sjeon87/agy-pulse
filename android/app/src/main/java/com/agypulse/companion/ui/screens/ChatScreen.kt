package com.agypulse.companion.ui.screens

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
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
import androidx.compose.material.icons.filled.LockOpen
import androidx.compose.material.icons.filled.Security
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
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agypulse.companion.bridge.BridgeRuntimeState
import com.agypulse.companion.bridge.ConnectionStatus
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
    QuickSlashCommand("/stop", "/stop"),
    QuickSlashCommand("/resume", "/resume"),
    QuickSlashCommand("/help", "/help"),
)

@Composable
fun ChatScreen(
    messages: List<ChatMessageEntity>,
    bridgeState: BridgeRuntimeState,
    pendingAttachments: List<ChatAttachmentPayload>,
    attachmentError: String?,
    onSendMessage: (String) -> Unit,
    onAttachUris: (List<Uri>) -> Unit,
    onRemoveAttachment: (Int) -> Unit,
    onDismissAttachmentError: () -> Unit,
    onDecideApproval: (approvalId: String, approved: Boolean, always: Boolean) -> Unit,
    onClearChat: () -> Unit,
) {
    val c = PulseThemeColors
    val context = LocalContext.current
    val listState = rememberLazyListState()
    val timeFmt = remember { SimpleDateFormat("HH:mm", Locale.getDefault()) }
    var draft by rememberSaveable { mutableStateOf("") }
    var showCommands by rememberSaveable { mutableStateOf(false) }

    val docPicker = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenMultipleDocuments(),
    ) { uris ->
        if (uris.isNotEmpty()) {
            onAttachUris(uris)
        }
    }

    LaunchedEffect(messages.size, bridgeState.typing.active) {
        val total = messages.size + if (bridgeState.typing.active) 1 else 0
        if (total > 0) {
            listState.animateScrollToItem(total - 1)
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
            messageCount = messages.size,
            onClearChat = onClearChat,
        )

        // 2. Message Timeline
        LazyColumn(
            state = listState,
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (messages.isEmpty()) {
                item {
                    EmptyChatWelcome(onQuickPrompt = { onSendMessage(it) })
                }
            }

            items(messages, key = { it.id }) { msg ->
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

            if (bridgeState.typing.active) {
                item(key = "typing_indicator") {
                    TypingBubble(label = bridgeState.typing.label.ifBlank { "생각 중…" })
                }
            }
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
                                    onSendMessage(qc.command)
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
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }

                    Spacer(Modifier.width(4.dp))

                    val canSend = draft.isNotBlank() || pendingAttachments.isNotEmpty()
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
                            .clickable(enabled = canSend) {
                                val toSend = draft
                                draft = ""
                                showCommands = false
                                onSendMessage(toSend)
                            },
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
            PulseBadge(text = "명령 응답", textColor = c.textSecondary, bgColor = c.surfaceElevated)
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
private fun TypingBubble(label: String) {
    val c = PulseThemeColors
    Surface(
        color = c.surface,
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, c.border),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 9.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(9.dp),
        ) {
            CircularProgressIndicator(
                modifier = Modifier.size(14.dp),
                strokeWidth = 2.dp,
                color = c.accent,
            )
            Text(text = label, style = MaterialTheme.typography.bodySmall, color = c.textSecondary)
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
