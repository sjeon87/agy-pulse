package com.agypulse.companion.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import com.agypulse.companion.data.BridgeSettings
import kotlin.math.roundToInt

@Composable
fun SettingsScreen(
    settings: BridgeSettings,
    healthTestStatus: String?,
    onSaveConnection: (url: String, token: String, deviceName: String) -> Unit,
    onTestHealth: (url: String, token: String) -> Unit,
    onToggleProactiveAlerts: (Boolean) -> Unit,
    onUpdateSettings: ((BridgeSettings) -> BridgeSettings) -> Unit,
) {
    var serverUrl by remember(settings.serverUrl) { mutableStateOf(settings.serverUrl) }
    var authToken by remember(settings.authToken) { mutableStateOf(settings.authToken) }
    var deviceName by remember(settings.deviceName) { mutableStateOf(settings.deviceName) }
    var showToken by remember { mutableStateOf(false) }
    var savedBanner by remember { mutableStateOf(false) }
    var batteryThreshold by remember(settings.lowBatteryThreshold) {
        mutableIntStateOf(settings.lowBatteryThreshold)
    }

    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item { Spacer(Modifier.height(4.dp)) }

        // 1. Connection Config
        item {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        text = "agy-pulse 서버 연결",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Text(
                        text = "Tailscale IP(ws://100.x.x.x:8766/ws) 또는 리버스 프록시(wss://.../ws)를 입력하세요.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )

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
                    )

                    Text(
                        text = "고유 기기 ID: ${settings.deviceId}",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )

                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            onClick = {
                                onSaveConnection(serverUrl, authToken, deviceName)
                                savedBanner = true
                            },
                        ) {
                            Text("저장 및 재연결")
                        }
                        OutlinedButton(onClick = { onTestHealth(serverUrl, authToken) }) {
                            Text("헬스체크 테스트")
                        }
                    }

                    if (savedBanner) {
                        Text(
                            text = "✅ 설정을 저장했습니다.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.secondary,
                        )
                    }
                    if (!healthTestStatus.isNullOrBlank()) {
                        Text(
                            text = healthTestStatus,
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            }
        }

        // 2. Remote Action Safety Switch
        item {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = "원격 도구 · 행동 지시 보안",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("원격 쓰기 행동 허용", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                            Text(
                                text = "끄면 기기 상태·알림 목록 조회(read)만 허용하고, 알림 답장·닫기·열기 등 쓰기 행동은 기기에서 즉시 차단합니다.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Switch(
                            checked = settings.allowRemoteActions,
                            onCheckedChange = { checked ->
                                onUpdateSettings { it.copy(allowRemoteActions = checked) }
                            },
                        )
                    }
                }
            }
        }

        // 3. Sensor & Lifecycle Options
        item {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        text = "센서 및 자동 시작",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("채팅에서 프로액티브 알림 수신", style = MaterialTheme.typography.bodyMedium)
                            Text(
                                "이메일·캘린더·알림 브리핑을 앱 채팅 타임라인에서도 함께 수신",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Switch(
                            checked = settings.receiveProactiveAlerts,
                            onCheckedChange = onToggleProactiveAlerts,
                        )
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("재부팅 시 자동 시작", style = MaterialTheme.typography.bodyMedium)
                            Text(
                                "브리지 스위치가 켜져 있으면 부팅 직후 자동 연결",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Switch(
                            checked = settings.startOnBoot,
                            onCheckedChange = { checked -> onUpdateSettings { it.copy(startOnBoot = checked) } },
                        )
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("알림 제거 이벤트 전달", style = MaterialTheme.typography.bodyMedium)
                            Text(
                                "기본 꺼짐 (노이즈 절감)",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Switch(
                            checked = settings.forwardNotificationRemoved,
                            onCheckedChange = { checked ->
                                onUpdateSettings { it.copy(forwardNotificationRemoved = checked) }
                            },
                        )
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text("저배터리 알림 전송 (${batteryThreshold}% 이하)", style = MaterialTheme.typography.bodyMedium)
                        Switch(
                            checked = settings.batteryAlertEnabled,
                            onCheckedChange = { checked ->
                                onUpdateSettings { it.copy(batteryAlertEnabled = checked) }
                            },
                        )
                    }

                    if (settings.batteryAlertEnabled) {
                        Slider(
                            value = batteryThreshold.toFloat(),
                            onValueChange = { batteryThreshold = it.roundToInt() },
                            onValueChangeFinished = {
                                onUpdateSettings { it.copy(lowBatteryThreshold = batteryThreshold) }
                            },
                            valueRange = 5f..40f,
                            steps = 6,
                        )
                    }
                }
            }
        }

        item { Spacer(Modifier.height(16.dp)) }
    }
}
