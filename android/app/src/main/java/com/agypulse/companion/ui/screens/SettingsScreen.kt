package com.agypulse.companion.ui.screens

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
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Bedtime
import androidx.compose.material.icons.filled.Schedule
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TimePicker
import androidx.compose.material3.TimePickerDefaults
import androidx.compose.material3.rememberTimePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import com.agypulse.companion.bridge.BridgeRuntimeState
import com.agypulse.companion.bridge.ConnectionStatus
import com.agypulse.companion.bridge.DaemonQuietHoursState
import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.protocol.QuietHoursModes
import com.agypulse.companion.ui.components.GlobalActionToggleRow
import com.agypulse.companion.ui.components.PulseBadge
import com.agypulse.companion.ui.components.PulseCard
import com.agypulse.companion.ui.components.PulseSectionHeader
import com.agypulse.companion.ui.components.PulseSwitch
import com.agypulse.companion.ui.theme.PulseThemeColors
import java.util.Locale
import kotlin.math.roundToInt

private enum class QuietTimeTarget {
    START,
    END,
}

@Composable
fun SettingsScreen(
    settings: BridgeSettings,
    bridgeState: BridgeRuntimeState,
    healthTestStatus: String?,
    onSaveConnection: (url: String, token: String, deviceName: String) -> Unit,
    onTestHealth: (url: String, token: String) -> Unit,
    onToggleGlobalAction: (actionName: String, allowed: Boolean) -> Unit,
    onOpenAppPermissions: () -> Unit,
    onToggleProactiveAlerts: (Boolean) -> Unit,
    onUpdateQuietHours: (enabled: Boolean, start: String, end: String, mode: String) -> Unit,
    onRefreshDaemonPrefs: () -> Unit,
    onUpdateSettings: ((BridgeSettings) -> BridgeSettings) -> Unit,
) {
    val c = PulseThemeColors
    var serverUrl by remember(settings.serverUrl) { mutableStateOf(settings.serverUrl) }
    var authToken by remember(settings.authToken) { mutableStateOf(settings.authToken) }
    var deviceName by remember(settings.deviceName) { mutableStateOf(settings.deviceName) }
    var showToken by remember { mutableStateOf(false) }
    var savedBanner by remember { mutableStateOf(false) }
    var batteryThreshold by remember(settings.lowBatteryThreshold) {
        mutableIntStateOf(settings.lowBatteryThreshold)
    }
    var pickingQuietTime by remember { mutableStateOf<QuietTimeTarget?>(null) }

    val isConnected = bridgeState.status == ConnectionStatus.CONNECTED
    val quietHours = bridgeState.quietHours

    LaunchedEffect(isConnected, quietHours.synced) {
        if (isConnected && !quietHours.synced) {
            onRefreshDaemonPrefs()
        }
    }

    val overrideCount = settings.customOverrideAppCount()

    val fieldColors = OutlinedTextFieldDefaults.colors(
        focusedBorderColor = c.accent,
        unfocusedBorderColor = c.border,
        focusedContainerColor = c.surfaceSubtle,
        unfocusedContainerColor = c.surfaceSubtle,
        focusedTextColor = c.textPrimary,
        unfocusedTextColor = c.textPrimary,
        focusedLabelColor = c.accent,
        unfocusedLabelColor = c.textMuted,
    )

    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .background(c.bg),
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        item {
            Column {
                Text("설정", style = MaterialTheme.typography.headlineSmall, color = c.textPrimary)
                Text(
                    text = "방해 금지 · 연결 · 전역/앱별 행동 보안 · 센서 동작",
                    style = MaterialTheme.typography.labelMedium,
                    color = c.textMuted,
                )
            }
        }

        // 1. Daemon Quiet Hours (real-time bidirectional sync)
        item {
            QuietHoursSection(
                quietHours = quietHours,
                isConnected = isConnected,
                onToggleEnabled = { enabled ->
                    onUpdateQuietHours(enabled, quietHours.start, quietHours.end, quietHours.mode)
                },
                onPickStart = { pickingQuietTime = QuietTimeTarget.START },
                onPickEnd = { pickingQuietTime = QuietTimeTarget.END },
                onSelectMode = { mode ->
                    if (mode != quietHours.mode) {
                        onUpdateQuietHours(quietHours.enabled, quietHours.start, quietHours.end, mode)
                    }
                },
            )
        }

        // 1. Granular Global Action Security (separate switches for Reply / Dismiss / Open)
        item {
            PulseSectionHeader(
                title = "전역 행동 · 도구 지시 보안",
                subtitle = "각 행동을 독립적으로 켜고 끌 수 있습니다 (화면 읽기·조작은 접근성 서비스 필요)",
            )
            Spacer(Modifier.height(8.dp))
            PulseCard(contentPadding = 16.dp) {
                ActionPermissionKeys.ALL.forEachIndexed { idx, actionKey ->
                    GlobalActionToggleRow(
                        actionName = actionKey,
                        checked = settings.isGlobalActionAllowed(actionKey),
                        onCheckedChange = { allowed -> onToggleGlobalAction(actionKey, allowed) },
                        compact = false,
                    )
                    if (idx < ActionPermissionKeys.ALL.lastIndex) {
                        HorizontalDivider(color = c.border, modifier = Modifier.padding(vertical = 6.dp))
                    }
                }

                HorizontalDivider(color = c.border, modifier = Modifier.padding(vertical = 10.dp))

                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(12.dp))
                        .background(c.surfaceSubtle)
                        .border(1.dp, c.border, RoundedCornerShape(12.dp))
                        .clickable(onClick = onOpenAppPermissions)
                        .padding(horizontal = 12.dp, vertical = 11.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.weight(1f)) {
                        Icon(Icons.Default.Shield, contentDescription = null, tint = c.accent, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(10.dp))
                        Column {
                            Text(
                                text = "앱별 행동 · 도구 지시 보안",
                                style = MaterialTheme.typography.labelLarge,
                                color = c.textPrimary,
                            )
                            Text(
                                text = if (overrideCount > 0) {
                                    "현재 ${overrideCount}개 앱에 개별 정책 설정됨"
                                } else {
                                    "앱 권한 탭에서 앱별로 허용·차단 예외 지정"
                                },
                                style = MaterialTheme.typography.labelSmall,
                                color = c.textSecondary,
                            )
                        }
                    }
                    Icon(
                        Icons.AutoMirrored.Filled.KeyboardArrowRight,
                        contentDescription = null,
                        tint = c.textMuted,
                    )
                }
            }
        }

        // 2. Server Connection
        item {
            PulseSectionHeader(
                title = "agy-pulse 서버 연결",
                subtitle = "Tailscale IP (ws://100.x.x.x:8766/ws) 또는 리버스 프록시 (wss://)",
            )
            Spacer(Modifier.height(8.dp))
            PulseCard(contentPadding = 16.dp) {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    OutlinedTextField(
                        value = serverUrl,
                        onValueChange = {
                            serverUrl = it
                            savedBanner = false
                        },
                        modifier = Modifier.fillMaxWidth(),
                        label = { Text("WebSocket URL") },
                        placeholder = { Text("ws://100.65.97.57:8766/ws") },
                        singleLine = true,
                        shape = RoundedCornerShape(14.dp),
                        colors = fieldColors,
                    )

                    OutlinedTextField(
                        value = authToken,
                        onValueChange = {
                            authToken = it
                            savedBanner = false
                        },
                        modifier = Modifier.fillMaxWidth(),
                        label = { Text("Bearer 토큰 (PULSE_ANDROID_TOKEN)") },
                        singleLine = true,
                        shape = RoundedCornerShape(14.dp),
                        colors = fieldColors,
                        visualTransformation = if (showToken) {
                            VisualTransformation.None
                        } else {
                            PasswordVisualTransformation()
                        },
                        trailingIcon = {
                            IconButton(onClick = { showToken = !showToken }) {
                                Icon(
                                    imageVector = if (showToken) Icons.Default.VisibilityOff else Icons.Default.Visibility,
                                    contentDescription = null,
                                    tint = c.textMuted,
                                )
                            }
                        },
                    )

                    OutlinedTextField(
                        value = deviceName,
                        onValueChange = {
                            deviceName = it
                            savedBanner = false
                        },
                        modifier = Modifier.fillMaxWidth(),
                        label = { Text("기기 표시 이름") },
                        singleLine = true,
                        shape = RoundedCornerShape(14.dp),
                        colors = fieldColors,
                    )

                    Text(
                        text = "고유 기기 ID · ${settings.deviceId}",
                        style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                        color = c.textMuted,
                    )

                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            onClick = {
                                onSaveConnection(serverUrl, authToken, deviceName)
                                savedBanner = true
                            },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(12.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = c.accent, contentColor = Color.White),
                        ) {
                            Text("저장 · 재연결", fontWeight = FontWeight.SemiBold)
                        }
                        OutlinedButton(
                            onClick = { onTestHealth(serverUrl, authToken) },
                            shape = RoundedCornerShape(12.dp),
                            border = BorderStroke(1.dp, c.borderStrong),
                        ) {
                            Text("헬스체크", color = c.textPrimary)
                        }
                    }

                    if (savedBanner) {
                        Text(
                            text = "설정을 저장하고 재연결을 요청했습니다.",
                            style = MaterialTheme.typography.bodySmall,
                            color = c.emerald,
                        )
                    }
                    if (!healthTestStatus.isNullOrBlank()) {
                        Text(
                            text = healthTestStatus,
                            style = MaterialTheme.typography.bodySmall,
                            color = c.textSecondary,
                        )
                    }
                }
            }
        }

        // 3. Chat & Sensor Lifecycle
        item {
            PulseSectionHeader(title = "채팅 · 센서 동작")
            Spacer(Modifier.height(8.dp))
            PulseCard(contentPadding = 16.dp) {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    SettingsToggleRow(
                        title = "채팅에서 프로액티브 알림 수신",
                        subtitle = "이메일·캘린더·예약 브리핑을 앱 채팅에도 함께 표시",
                        checked = settings.receiveProactiveAlerts,
                        onCheckedChange = onToggleProactiveAlerts,
                    )
                    HorizontalDivider(color = c.border)
                    SettingsToggleRow(
                        title = "재부팅 시 자동 시작",
                        subtitle = "브리지 스위치가 켜져 있으면 부팅 직후 자동 연결",
                        checked = settings.startOnBoot,
                        onCheckedChange = { checked -> onUpdateSettings { it.copy(startOnBoot = checked) } },
                    )
                    HorizontalDivider(color = c.border)
                    SettingsToggleRow(
                        title = "알림 제거 이벤트 전달",
                        subtitle = "알림이 지워졌을 때도 데몬에 보고 (기본 꺼짐)",
                        checked = settings.forwardNotificationRemoved,
                        onCheckedChange = { checked -> onUpdateSettings { it.copy(forwardNotificationRemoved = checked) } },
                    )
                    HorizontalDivider(color = c.border)
                    SettingsToggleRow(
                        title = "저배터리 경보 (${batteryThreshold}% 이하)",
                        subtitle = "충전 중이 아닐 때 임계치 도달 시 1회 경보 전송",
                        checked = settings.batteryAlertEnabled,
                        onCheckedChange = { checked -> onUpdateSettings { it.copy(batteryAlertEnabled = checked) } },
                    )

                    if (settings.batteryAlertEnabled) {
                        Slider(
                            value = batteryThreshold.toFloat(),
                            onValueChange = { batteryThreshold = it.roundToInt() },
                            onValueChangeFinished = {
                                onUpdateSettings { it.copy(lowBatteryThreshold = batteryThreshold) }
                            },
                            valueRange = 5f..40f,
                            steps = 6,
                            colors = SliderDefaults.colors(
                                thumbColor = c.accent,
                                activeTrackColor = c.accent,
                                inactiveTrackColor = c.surfaceElevated,
                            ),
                        )
                    }
                }
            }
        }

        item { Spacer(Modifier.height(10.dp)) }
    }

    pickingQuietTime?.let { target ->
        val (initHour, initMin) = when (target) {
            QuietTimeTarget.START -> parseHhMm(quietHours.start, 23, 0)
            QuietTimeTarget.END -> parseHhMm(quietHours.end, 7, 30)
        }
        QuietTimePickerDialog(
            title = if (target == QuietTimeTarget.START) "방해 금지 시작 시각" else "방해 금지 종료 시각",
            initialHour = initHour,
            initialMinute = initMin,
            onDismiss = { pickingQuietTime = null },
            onConfirm = { h, m ->
                val formatted = formatHhMm(h, m)
                val nextStart = if (target == QuietTimeTarget.START) formatted else quietHours.start
                val nextEnd = if (target == QuietTimeTarget.END) formatted else quietHours.end
                pickingQuietTime = null
                onUpdateQuietHours(quietHours.enabled, nextStart, nextEnd, quietHours.mode)
            },
        )
    }
}

private data class QuietBadgeStyle(
    val text: String,
    val textColor: Color,
    val bgColor: Color,
    val borderColor: Color,
)

@Composable
private fun QuietHoursSection(
    quietHours: DaemonQuietHoursState,
    isConnected: Boolean,
    onToggleEnabled: (Boolean) -> Unit,
    onPickStart: () -> Unit,
    onPickEnd: () -> Unit,
    onSelectMode: (String) -> Unit,
) {
    val c = PulseThemeColors
    val canEdit = isConnected && !quietHours.saving

    val badge = when {
        !isConnected -> QuietBadgeStyle("데몬 미연결", c.textMuted, c.surfaceElevated, c.border)
        quietHours.saving -> QuietBadgeStyle("동기화 중…", c.amber, c.amberSoft, c.amberBorder)
        !quietHours.synced -> QuietBadgeStyle("불러오는 중", c.textSecondary, c.surfaceElevated, c.border)
        quietHours.enabled && quietHours.activeNow -> QuietBadgeStyle("적용 중", c.accent, c.accentSoft, c.accentBorder)
        quietHours.enabled -> QuietBadgeStyle("활성", c.emerald, c.emeraldSoft, c.emeraldBorder)
        else -> QuietBadgeStyle("꺼짐", c.textMuted, c.surfaceElevated, c.border)
    }

    PulseSectionHeader(
        title = "방해 금지 시간 (Quiet Hours)",
        subtitle = "지정 시간대 프로액티브 보고를 보류하거나 무음으로 기록합니다",
        trailing = {
            PulseBadge(
                text = badge.text,
                textColor = badge.textColor,
                bgColor = badge.bgColor,
                borderColor = badge.borderColor,
            )
        },
    )
    Spacer(Modifier.height(8.dp))
    PulseCard(contentPadding = 16.dp) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    modifier = Modifier.weight(1f),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(
                        modifier = Modifier
                            .size(38.dp)
                            .clip(RoundedCornerShape(11.dp))
                            .background(if (quietHours.enabled) c.accentSoft else c.surfaceElevated)
                            .border(
                                1.dp,
                                if (quietHours.enabled) c.accentBorder else c.border,
                                RoundedCornerShape(11.dp),
                            ),
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(
                            imageVector = Icons.Default.Bedtime,
                            contentDescription = null,
                            tint = if (quietHours.enabled) c.accent else c.textMuted,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                    Spacer(Modifier.width(12.dp))
                    Column {
                        Text(
                            text = "방해 금지 시간 사용",
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = c.textPrimary,
                        )
                        Text(
                            text = if (quietHours.synced) {
                                "${quietHours.start} ~ ${quietHours.end} · ${quietHours.timezone}"
                            } else if (isConnected) {
                                "데몬 설정 동기화 중…"
                            } else {
                                "데몬 연결 시 현재 설정이 동기화됩니다"
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = c.textSecondary,
                        )
                    }
                }
                Spacer(Modifier.width(10.dp))
                PulseSwitch(
                    checked = quietHours.enabled,
                    onCheckedChange = onToggleEnabled,
                    accentColor = c.accent,
                    enabled = canEdit,
                )
            }

            HorizontalDivider(color = c.border)

            // Start / End time pickers
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .alpha(if (canEdit) 1f else 0.55f),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                QuietTimeChip(
                    label = "시작 시각",
                    value = quietHours.start,
                    enabled = canEdit,
                    onClick = onPickStart,
                    modifier = Modifier.weight(1f),
                )
                QuietTimeChip(
                    label = "종료 시각",
                    value = quietHours.end,
                    enabled = canEdit,
                    onClick = onPickEnd,
                    modifier = Modifier.weight(1f),
                )
            }

            HorizontalDivider(color = c.border)

            // Mode selector: digest (버퍼 보류) vs silent (무음 기록)
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .alpha(if (canEdit) 1f else 0.55f),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = "방해 금지 중 프로액티브 보고 처리",
                    style = MaterialTheme.typography.labelLarge,
                    color = c.textPrimary,
                )
                QuietHoursModeSelector(
                    selectedMode = quietHours.mode,
                    enabled = canEdit,
                    onSelect = onSelectMode,
                )
                Text(
                    text = if (quietHours.mode == QuietHoursModes.SILENT) {
                        "무음 기록: 보고를 채팅 기록에 즉시 남기되 안드로이드 푸시 알림(소리·진동·팝업)과 텔레그램 알림음만 억제합니다."
                    } else {
                        "버퍼 보류: 보고를 다이제스트 버퍼에 모아두고 /digest 또는 예약 브리핑 시 한 번에 전달합니다. 긴급(critical) 알림과 직접 채팅 응답은 즉시 전달됩니다."
                    },
                    style = MaterialTheme.typography.bodySmall,
                    color = c.textSecondary,
                )
            }

            if (quietHours.lastError.isNotBlank()) {
                Text(
                    text = "⚠️ ${quietHours.lastError}",
                    style = MaterialTheme.typography.bodySmall,
                    color = c.crimson,
                )
            } else if (!isConnected) {
                Text(
                    text = "데몬과 연결되어 있을 때 방해 금지 설정을 실시간으로 변경할 수 있습니다.",
                    style = MaterialTheme.typography.labelSmall,
                    color = c.textMuted,
                )
            }
        }
    }
}

@Composable
private fun QuietTimeChip(
    label: String,
    value: String,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val c = PulseThemeColors
    Row(
        modifier = modifier
            .clip(RoundedCornerShape(14.dp))
            .background(c.surfaceSubtle)
            .border(1.dp, c.border, RoundedCornerShape(14.dp))
            .then(if (enabled) Modifier.clickable(onClick = onClick) else Modifier)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Column {
            Text(
                text = label,
                style = MaterialTheme.typography.labelSmall,
                color = c.textMuted,
            )
            Spacer(Modifier.height(2.dp))
            Text(
                text = value,
                style = MaterialTheme.typography.titleMedium.copy(fontFamily = FontFamily.Monospace),
                fontWeight = FontWeight.Bold,
                color = c.textPrimary,
            )
        }
        Icon(
            imageVector = Icons.Default.Schedule,
            contentDescription = label,
            tint = if (enabled) c.accent else c.textMuted,
            modifier = Modifier.size(18.dp),
        )
    }
}

@Composable
private fun QuietHoursModeSelector(
    selectedMode: String,
    enabled: Boolean,
    onSelect: (String) -> Unit,
) {
    val c = PulseThemeColors
    val options = listOf(
        QuietHoursModes.DIGEST to "버퍼 보류",
        QuietHoursModes.SILENT to "무음 기록",
    )

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(c.surfaceSubtle)
            .border(1.dp, c.border, RoundedCornerShape(12.dp))
            .padding(3.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        options.forEach { (mode, label) ->
            val selected = selectedMode == mode
            Box(
                modifier = Modifier
                    .weight(1f)
                    .clip(RoundedCornerShape(9.dp))
                    .background(if (selected) c.accentSoft else Color.Transparent)
                    .then(
                        if (selected) {
                            Modifier.border(1.dp, c.accentBorder, RoundedCornerShape(9.dp))
                        } else {
                            Modifier
                        },
                    )
                    .then(if (enabled) Modifier.clickable { onSelect(mode) } else Modifier)
                    .padding(vertical = 9.dp, horizontal = 8.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = label,
                    style = MaterialTheme.typography.labelLarge,
                    fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                    color = if (selected) c.accent else c.textMuted,
                )
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun QuietTimePickerDialog(
    title: String,
    initialHour: Int,
    initialMinute: Int,
    onDismiss: () -> Unit,
    onConfirm: (hour: Int, minute: Int) -> Unit,
) {
    val c = PulseThemeColors
    val state = rememberTimePickerState(
        initialHour = initialHour,
        initialMinute = initialMinute,
        is24Hour = true,
    )
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = c.surface,
        titleContentColor = c.textPrimary,
        textContentColor = c.textPrimary,
        title = {
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
        },
        text = {
            Box(modifier = Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                TimePicker(
                    state = state,
                    colors = TimePickerDefaults.colors(
                        clockDialColor = c.surfaceSubtle,
                        selectorColor = c.accent,
                        containerColor = c.surface,
                        timeSelectorSelectedContainerColor = c.accentSoft,
                        timeSelectorUnselectedContainerColor = c.surfaceSubtle,
                        timeSelectorSelectedContentColor = c.accent,
                        timeSelectorUnselectedContentColor = c.textPrimary,
                        clockDialSelectedContentColor = Color.White,
                        clockDialUnselectedContentColor = c.textPrimary,
                    ),
                )
            }
        },
        confirmButton = {
            Button(
                onClick = { onConfirm(state.hour, state.minute) },
                colors = ButtonDefaults.buttonColors(containerColor = c.accent, contentColor = Color.White),
                shape = RoundedCornerShape(10.dp),
            ) {
                Text("적용", fontWeight = FontWeight.SemiBold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text("취소", color = c.textSecondary)
            }
        },
    )
}

private fun parseHhMm(raw: String, fallbackHour: Int, fallbackMinute: Int): Pair<Int, Int> {
    val parts = raw.trim().split(":")
    if (parts.size != 2) return fallbackHour to fallbackMinute
    val h = parts[0].toIntOrNull()?.takeIf { it in 0..23 } ?: return fallbackHour to fallbackMinute
    val m = parts[1].toIntOrNull()?.takeIf { it in 0..59 } ?: return fallbackHour to fallbackMinute
    return h to m
}

private fun formatHhMm(hour: Int, minute: Int): String =
    String.format(Locale.US, "%02d:%02d", hour.coerceIn(0, 23), minute.coerceIn(0, 59))

@Composable
private fun SettingsToggleRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
) {
    val c = PulseThemeColors
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold, color = c.textPrimary)
            Text(subtitle, style = MaterialTheme.typography.bodySmall, color = c.textSecondary)
        }
        Spacer(Modifier.width(10.dp))
        PulseSwitch(checked = checked, onCheckedChange = onCheckedChange)
    }
}
