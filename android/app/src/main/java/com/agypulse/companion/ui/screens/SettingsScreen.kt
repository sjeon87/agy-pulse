package com.agypulse.companion.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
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
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.ui.components.GlobalActionToggleRow
import com.agypulse.companion.ui.components.PulseCard
import com.agypulse.companion.ui.components.PulseSectionHeader
import com.agypulse.companion.ui.components.PulseSwitch
import com.agypulse.companion.ui.theme.PulseThemeColors
import kotlin.math.roundToInt

@Composable
fun SettingsScreen(
    settings: BridgeSettings,
    healthTestStatus: String?,
    onSaveConnection: (url: String, token: String, deviceName: String) -> Unit,
    onTestHealth: (url: String, token: String) -> Unit,
    onToggleGlobalAction: (actionName: String, allowed: Boolean) -> Unit,
    onOpenAppPermissions: () -> Unit,
    onToggleProactiveAlerts: (Boolean) -> Unit,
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
                    text = "연결 · 전역/앱별 행동 보안 · 센서 동작",
                    style = MaterialTheme.typography.labelMedium,
                    color = c.textMuted,
                )
            }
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
}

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
