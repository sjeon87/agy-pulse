package com.agypulse.companion.ui.screens

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.AttachFile
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.DeleteOutline
import androidx.compose.material.icons.filled.Security
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.InputChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SuggestionChip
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
import androidx.compose.ui.graphics.Color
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
    onDecideApproval: (approvalId: String, approved: Boolean) -> Unit,
    onClearChat: () -> Unit,
) {
    val context = LocalContext.current
    val listState = rememberLazyListState()
    val timeFmt = remember { SimpleDateFormat("HH:mm", Locale.getDefault()) }
    var draft by rememberSaveable { mutableStateOf("") }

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
            .imePadding(),
    ) {
        // 1. Compact live connection strip
        ConnectionStrip(
            bridgeState = bridgeState,
            messageCount = messages.size,
            onClearChat = onClearChat,
        )

        // 2. Chat timeline
        LazyColumn(
            state = listState,
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (messages.isEmpty()) {
                item {
                    EmptyChatWelcomeCard(onQuickPrompt = { onSendMessage(it) })
                }
            }

            items(messages, key = { it.id }) { msg ->
                when (msg.role) {
                    "user" -> UserMessageBubble(msg, timeFmt)
                    "approval" -> ApprovalCardItem(
                        msg = msg,
                        timeFmt = timeFmt,
                        onApprove = { onDecideApproval(msg.approvalId, true) },
                        onReject = { onDecideApproval(msg.approvalId, false) },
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

        HorizontalDivider()

        // 3. Quick Slash Command chips
        LazyRow(
            modifier = Modifier.fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            items(QUICK_COMMANDS) { qc ->
                SuggestionChip(
                    onClick = {
                        if (qc.sendImmediately) {
                            onSendMessage(qc.command)
                        } else {
                            draft = qc.command
                        }
                    },
                    label = { Text(qc.label, style = MaterialTheme.typography.labelMedium) },
                )
            }
        }

        // 4. Pending attachment preview chips / error banner
        if (!attachmentError.isNullOrBlank()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.errorContainer)
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = attachmentError,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onErrorContainer,
                    modifier = Modifier.weight(1f),
                )
                IconButton(onClick = onDismissAttachmentError, modifier = Modifier.size(24.dp)) {
                    Icon(Icons.Default.Close, contentDescription = "닫기", modifier = Modifier.size(16.dp))
                }
            }
        }

        if (pendingAttachments.isNotEmpty()) {
            LazyRow(
                modifier = Modifier.fillMaxWidth(),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 2.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                itemsIndexed(pendingAttachments) { idx, att ->
                    val kb = ((att.sizeBytes + 1023L) / 1024L).coerceAtLeast(1L)
                    InputChip(
                        selected = true,
                        onClick = { onRemoveAttachment(idx) },
                        label = { Text("${att.filename.take(20)} (${kb}KB)", style = MaterialTheme.typography.labelSmall) },
                        trailingIcon = {
                            Icon(Icons.Default.Close, contentDescription = "제거", modifier = Modifier.size(14.dp))
                        },
                    )
                }
            }
        }

        // 5. Message Composer
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 8.dp, vertical = 8.dp),
            verticalAlignment = Alignment.Bottom,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            IconButton(
                onClick = { docPicker.launch(arrayOf("*/*")) },
            ) {
                Icon(Icons.Default.AttachFile, contentDescription = "파일 첨부")
            }

            OutlinedTextField(
                value = draft,
                onValueChange = { draft = it },
                modifier = Modifier.weight(1f),
                placeholder = { Text("메시지 또는 /명령 입력…") },
                maxLines = 4,
                shape = RoundedCornerShape(20.dp),
            )

            FilledIconButton(
                onClick = {
                    val toSend = draft
                    draft = ""
                    onSendMessage(toSend)
                },
                enabled = draft.isNotBlank() || pendingAttachments.isNotEmpty(),
            ) {
                Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "전송")
            }
        }
    }
}

@Composable
private fun ConnectionStrip(
    bridgeState: BridgeRuntimeState,
    messageCount: Int,
    onClearChat: () -> Unit,
) {
    val (dotColor, label) = when (bridgeState.status) {
        ConnectionStatus.CONNECTED -> Color(0xFF2E7D32) to "실시간 연결됨 · 텔레그램과 세션·승인 동기화"
        ConnectionStatus.CONNECTING -> Color(0xFFEF6C00) to "데몬 연결 중…"
        ConnectionStatus.RECONNECTING -> Color(0xFFEF6C00) to "재연결 대기 (#${bridgeState.reconnectAttempt}) · 오프라인 전송 가능"
        ConnectionStatus.ERROR -> Color(0xFFC62828) to "연결 오류 · 대시보드/설정을 확인하세요"
        ConnectionStatus.STOPPED -> Color(0xFF757575) to "브리지 꺼짐 · 대시보드에서 켜세요"
    }

    Surface(
        tonalElevation = 2.dp,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.weight(1f)) {
                Box(
                    modifier = Modifier
                        .size(8.dp)
                        .clip(CircleShape)
                        .background(dotColor),
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    text = label,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (messageCount > 0) {
                IconButton(onClick = onClearChat, modifier = Modifier.size(28.dp)) {
                    Icon(
                        Icons.Default.DeleteOutline,
                        contentDescription = "대화 기록 지우기",
                        modifier = Modifier.size(18.dp),
                    )
                }
            }
        }
    }
}

@Composable
private fun EmptyChatWelcomeCard(onQuickPrompt: (String) -> Unit) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
    ) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = "agy-pulse 채팅",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold,
            )
            Text(
                text = "텔레그램과 동일한 agy 메인 세션에 바로 대화하고, 도구 실행 승인(✅/❌)과 프로액티브 알림도 여기서 바로 받을 수 있습니다.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { onQuickPrompt("/status") }) {
                    Text("/status")
                }
                OutlinedButton(onClick = { onQuickPrompt("오늘 일정과 중요한 알림 요약해줘") }) {
                    Text("오늘 요약")
                }
            }
        }
    }
}

@Composable
private fun UserMessageBubble(msg: ChatMessageEntity, timeFmt: SimpleDateFormat) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.End,
    ) {
        Surface(
            color = MaterialTheme.colorScheme.primaryContainer,
            shape = RoundedCornerShape(16.dp, 16.dp, 4.dp, 16.dp),
            modifier = Modifier.widthIn(max = 300.dp),
        ) {
            Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp)) {
                if (msg.attachmentSummary.isNotBlank()) {
                    Text(
                        text = msg.attachmentSummary,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.primary,
                        fontWeight = FontWeight.Medium,
                    )
                    Spacer(Modifier.height(4.dp))
                }
                SelectionContainer {
                    Text(
                        text = msg.text,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onPrimaryContainer,
                    )
                }
                Spacer(Modifier.height(4.dp))
                val statusMark = when (msg.status) {
                    "pending" -> "⏳"
                    "failed" -> "⚠️"
                    else -> "✓"
                }
                Text(
                    text = "${timeFmt.format(Date(msg.timestampMs))} $statusMark",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onPrimaryContainer.copy(alpha = 0.7f),
                    modifier = Modifier.align(Alignment.End),
                )
            }
        }
    }
}

@Composable
private fun AssistantMessageBubble(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    onCopy: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.Start,
    ) {
        Surface(
            color = MaterialTheme.colorScheme.surfaceVariant,
            shape = RoundedCornerShape(4.dp, 16.dp, 16.dp, 16.dp),
            modifier = Modifier.widthIn(max = 330.dp),
        ) {
            Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = msg.title.ifBlank { "agy-pulse" },
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.Bold,
                        color = MaterialTheme.colorScheme.primary,
                    )
                    IconButton(onClick = onCopy, modifier = Modifier.size(22.dp)) {
                        Icon(Icons.Default.ContentCopy, contentDescription = "복사", modifier = Modifier.size(14.dp))
                    }
                }
                Spacer(Modifier.height(4.dp))
                SelectionContainer {
                    MarkdownLiteText(text = msg.text)
                }
                Spacer(Modifier.height(4.dp))
                Text(
                    text = timeFmt.format(Date(msg.timestampMs)),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f),
                    modifier = Modifier.align(Alignment.End),
                )
            }
        }
    }
}

@Composable
private fun ProactiveMessageCard(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    onCopy: () -> Unit,
) {
    val sourceBadge = when (msg.source) {
        "email" -> "📧 이메일"
        "calendar" -> "📅 캘린더"
        "android" -> "📱 안드로이드 알림"
        "schedule" -> "⏰ 예약 브리핑"
        "webhook" -> "🔗 웹훅"
        else -> "🔔 ${msg.source}"
    }

    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.secondaryContainer),
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = sourceBadge,
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.Bold,
                    color = MaterialTheme.colorScheme.onSecondaryContainer,
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = timeFmt.format(Date(msg.timestampMs)),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSecondaryContainer.copy(alpha = 0.75f),
                    )
                    Spacer(Modifier.width(4.dp))
                    IconButton(onClick = onCopy, modifier = Modifier.size(22.dp)) {
                        Icon(Icons.Default.ContentCopy, contentDescription = "복사", modifier = Modifier.size(14.dp))
                    }
                }
            }
            if (msg.title.isNotBlank()) {
                Text(
                    text = msg.title,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSecondaryContainer,
                )
            }
            SelectionContainer {
                MarkdownLiteText(text = msg.text)
            }
        }
    }
}

@Composable
private fun SystemMessageCard(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    onCopy: () -> Unit,
) {
    Surface(
        tonalElevation = 1.dp,
        shape = RoundedCornerShape(12.dp),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(11.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "⚡ 시스템 응답",
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.secondary,
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = timeFmt.format(Date(msg.timestampMs)),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.width(4.dp))
                    IconButton(onClick = onCopy, modifier = Modifier.size(20.dp)) {
                        Icon(Icons.Default.ContentCopy, contentDescription = "복사", modifier = Modifier.size(13.dp))
                    }
                }
            }
            SelectionContainer {
                MarkdownLiteText(text = msg.text)
            }
        }
    }
}

@Composable
private fun ApprovalCardItem(
    msg: ChatMessageEntity,
    timeFmt: SimpleDateFormat,
    onApprove: () -> Unit,
    onReject: () -> Unit,
) {
    val isPending = msg.status == "approval_pending"
    val container = when (msg.status) {
        "approved" -> MaterialTheme.colorScheme.secondaryContainer
        "rejected" -> MaterialTheme.colorScheme.surfaceVariant
        else -> MaterialTheme.colorScheme.errorContainer
    }

    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = container),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.Security, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(
                        text = "도구 실행 승인 (${msg.approvalTool.ifBlank { "tool" }})",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                    )
                }
                Text(
                    text = timeFmt.format(Date(msg.timestampMs)),
                    style = MaterialTheme.typography.labelSmall,
                )
            }

            Surface(
                color = MaterialTheme.colorScheme.surface.copy(alpha = 0.8f),
                shape = RoundedCornerShape(8.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                SelectionContainer {
                    Text(
                        text = msg.text,
                        modifier = Modifier.padding(10.dp),
                        style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    )
                }
            }

            if (msg.approvalReason.isNotBlank()) {
                Text(
                    text = "사유: ${msg.approvalReason} (출처: ${msg.source})",
                    style = MaterialTheme.typography.bodySmall,
                )
            }

            if (isPending) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Button(
                        onClick = onApprove,
                        modifier = Modifier.weight(1f),
                        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF2E7D32)),
                    ) {
                        Icon(Icons.Default.Check, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(4.dp))
                        Text("승인")
                    }
                    OutlinedButton(
                        onClick = onReject,
                        modifier = Modifier.weight(1f),
                    ) {
                        Icon(Icons.Default.Close, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(4.dp))
                        Text("거절")
                    }
                }
            } else {
                val badge = if (msg.status == "approved") "✅ 승인 완료" else "❌ 거절됨"
                Text(
                    text = "$badge${if (msg.approvalReason.isNotBlank()) " · ${msg.approvalReason}" else ""}",
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
    }
}

@Composable
private fun TypingBubble(label: String) {
    Surface(
        color = MaterialTheme.colorScheme.surfaceVariant,
        shape = RoundedCornerShape(14.dp),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            CircularProgressIndicator(modifier = Modifier.size(15.dp), strokeWidth = 2.dp)
            Text(text = label, style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
private fun MarkdownLiteText(text: String) {
    val parts = remember(text) { splitCodeFences(text) }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        parts.forEach { (isCode, content) ->
            if (isCode) {
                Surface(
                    color = MaterialTheme.colorScheme.surface.copy(alpha = 0.85f),
                    shape = RoundedCornerShape(8.dp),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        text = content,
                        modifier = Modifier.padding(10.dp),
                        style = MaterialTheme.typography.bodySmall.copy(
                            fontFamily = FontFamily.Monospace,
                            lineHeight = 18.sp,
                        ),
                    )
                }
            } else if (content.isNotBlank()) {
                val codeBg = MaterialTheme.colorScheme.surface.copy(alpha = 0.65f)
                val annotated = remember(content, codeBg) { formatInlineMarkdown(content, codeBg) }
                Text(
                    text = annotated,
                    style = MaterialTheme.typography.bodyMedium,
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

private fun formatInlineMarkdown(text: String, codeBg: Color): AnnotatedString {
    val tokenRegex = Regex("(`[^`]+`|\\*\\*[^*]+\\*\\*)")
    return buildAnnotatedString {
        var idx = 0
        for (m in tokenRegex.findAll(text)) {
            if (m.range.first > idx) {
                append(text.substring(idx, m.range.first))
            }
            val token = m.value
            if (token.startsWith("`") && token.endsWith("`") && token.length >= 2) {
                withStyle(SpanStyle(fontFamily = FontFamily.Monospace, background = codeBg)) {
                    append(token.substring(1, token.length - 1))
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
