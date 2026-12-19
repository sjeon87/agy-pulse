package com.agypulse.companion.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDownward
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.DeleteOutline
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.agypulse.companion.data.db.ActivityLogEntity
import com.agypulse.companion.ui.components.PulseBadge
import com.agypulse.companion.ui.components.PulseCard
import com.agypulse.companion.ui.theme.PulseThemeColors
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private enum class LogFilter(val label: String) {
    ALL("전체"),
    OUTBOUND("알림 발신"),
    INBOUND("원격 명령"),
}

@Composable
fun ActivityLogScreen(
    logs: List<ActivityLogEntity>,
    queuedCount: Int,
    onClearLogs: () -> Unit,
    onClearQueue: () -> Unit,
) {
    val c = PulseThemeColors
    val timeFmt = remember { SimpleDateFormat("HH:mm:ss", Locale.getDefault()) }
    var filter by remember { mutableStateOf(LogFilter.ALL) }

    val visible = remember(logs, filter) {
        when (filter) {
            LogFilter.ALL -> logs
            LogFilter.OUTBOUND -> logs.filter { it.direction == "outbound" }
            LogFilter.INBOUND -> logs.filter { it.direction == "inbound" }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(c.bg)
            .padding(horizontal = 16.dp),
    ) {
        Spacer(Modifier.height(14.dp))

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column {
                Text("활동 로그", style = MaterialTheme.typography.headlineSmall, color = c.textPrimary)
                Text(
                    text = "최근 ${logs.size}건 · 오프라인 대기 ${queuedCount}건",
                    style = MaterialTheme.typography.labelMedium,
                    color = c.textMuted,
                )
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                if (queuedCount > 0) {
                    Surface(
                        color = c.amberSoft,
                        shape = RoundedCornerShape(10.dp),
                        border = BorderStroke(1.dp, c.amberBorder),
                        modifier = Modifier
                            .clip(RoundedCornerShape(10.dp))
                            .clickable(onClick = onClearQueue),
                    ) {
                        Text(
                            text = "큐 비우기 ($queuedCount)",
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                            style = MaterialTheme.typography.labelSmall,
                            color = c.amber,
                        )
                    }
                }
                if (logs.isNotEmpty()) {
                    IconButton(onClick = onClearLogs) {
                        Icon(
                            Icons.Default.DeleteOutline,
                            contentDescription = "로그 비우기",
                            tint = c.textMuted,
                            modifier = Modifier.size(20.dp),
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(12.dp))

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            LogFilter.entries.forEach { tab ->
                val selected = filter == tab
                Surface(
                    color = if (selected) c.accentSoft else c.surface,
                    shape = RoundedCornerShape(999.dp),
                    border = BorderStroke(1.dp, if (selected) c.accentBorder else c.border),
                    modifier = Modifier
                        .clip(RoundedCornerShape(999.dp))
                        .clickable { filter = tab },
                ) {
                    Text(
                        text = tab.label,
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                        style = MaterialTheme.typography.labelMedium,
                        color = if (selected) c.accent else c.textSecondary,
                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                    )
                }
            }
        }

        Spacer(Modifier.height(12.dp))

        if (visible.isEmpty()) {
            PulseCard(contentPadding = 20.dp) {
                Text(
                    text = "기록된 활동이 없습니다",
                    style = MaterialTheme.typography.titleSmall,
                    color = c.textPrimary,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    text = "알림이 전달되거나 원격 명령이 실행되면 이곳에 실시간으로 표시됩니다.",
                    style = MaterialTheme.typography.bodySmall,
                    color = c.textSecondary,
                )
            }
        } else {
            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(8.dp),
                contentPadding = PaddingValues(bottom = 14.dp),
            ) {
                items(visible, key = { it.id }) { item ->
                    val isInbound = item.direction == "inbound"
                    val (stFg, stBg, stBorder) = when (item.status) {
                        "accepted", "ok" -> Triple(c.emerald, c.emeraldSoft, c.emeraldBorder)
                        "error" -> Triple(c.crimson, c.crimsonSoft, c.crimsonBorder)
                        "queued" -> Triple(c.amber, c.amberSoft, c.amberBorder)
                        else -> Triple(c.textSecondary, c.surfaceElevated, c.border)
                    }

                    PulseCard(cornerRadius = 16.dp, contentPadding = 13.dp) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                modifier = Modifier.weight(1f),
                            ) {
                                Icon(
                                    imageVector = if (isInbound) Icons.Default.ArrowDownward else Icons.Default.ArrowUpward,
                                    contentDescription = null,
                                    tint = if (isInbound) c.accent else c.emerald,
                                    modifier = Modifier.size(16.dp),
                                )
                                Spacer(Modifier.width(7.dp))
                                Text(
                                    text = item.title,
                                    style = MaterialTheme.typography.bodyMedium,
                                    fontWeight = FontWeight.SemiBold,
                                    color = c.textPrimary,
                                )
                            }
                            Spacer(Modifier.width(8.dp))
                            PulseBadge(
                                text = item.status,
                                textColor = stFg,
                                bgColor = stBg,
                                borderColor = stBorder,
                            )
                        }
                        if (item.detail.isNotBlank()) {
                            Spacer(Modifier.height(5.dp))
                            Text(
                                text = item.detail,
                                style = MaterialTheme.typography.bodySmall,
                                color = c.textSecondary,
                            )
                        }
                        Spacer(Modifier.height(6.dp))
                        Text(
                            text = "${timeFmt.format(Date(item.timestampMs))} · ${item.kind}",
                            style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                            color = c.textMuted,
                        )
                    }
                }
            }
        }
    }
}
