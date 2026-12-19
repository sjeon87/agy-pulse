package com.agypulse.companion.ui.screens

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.BatteryChargingFull
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.CloudDone
import androidx.compose.material.icons.filled.CloudOff
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.agypulse.companion.bridge.BridgeRuntimeState
import com.agypulse.companion.bridge.ConnectionStatus
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.protocol.CapabilitySpec
import com.agypulse.companion.protocol.DeviceContextSnapshot

@Composable
fun DashboardScreen(
    settings: BridgeSettings,
    bridgeState: BridgeRuntimeState,
    deviceContext: DeviceContextSnapshot,
    queuedCount: Int,
    capabilities: List<CapabilitySpec>,
    onToggleBridge: (Boolean) -> Unit,
    onReconnect: () -> Unit,
    onFlushQueue: () -> Unit,
    onSendTestEvent: () -> Unit,
    onRefreshContext: () -> Unit,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current

    var notifAccessGranted by remember { mutableStateOf(isNotificationListenerEnabled(context)) }
    var postNotifGranted by remember { mutableStateOf(isPostNotificationsGranted(context)) }
    var batteryOptIgnored by remember { mutableStateOf(isIgnoringBatteryOptimizations(context)) }

    val postNotifLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission(),
    ) { granted ->
        postNotifGranted = granted
    }

    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                notifAccessGranted = isNotificationListenerEnabled(context)
                postNotifGranted = isPostNotificationsGranted(context)
                batteryOptIgnored = isIgnoringBatteryOptimizations(context)
                onRefreshContext()
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item { Spacer(Modifier.height(4.dp)) }

        // 1. Connection Hero Card
        item {
            val isConnected = bridgeState.status == ConnectionStatus.CONNECTED
            val containerColor = when (bridgeState.status) {
                ConnectionStatus.CONNECTED -> MaterialTheme.colorScheme.secondaryContainer
                ConnectionStatus.ERROR -> MaterialTheme.colorScheme.errorContainer
                else -> MaterialTheme.colorScheme.surfaceVariant
            }
            Card(
                modifier = Modifier.fillMaxWidth(),
                colors = CardDefaults.cardColors(containerColor = containerColor),
            ) {
                Column(modifier = Modifier.padding(16.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(
                                imageVector = if (isConnected) Icons.Default.CloudDone else Icons.Default.CloudOff,
                                contentDescription = null,
                                modifier = Modifier.size(28.dp),
                            )
                            Spacer(Modifier.width(12.dp))
                            Column {
                                Text(
                                    text = when (bridgeState.status) {
                                        ConnectionStatus.CONNECTED -> "agy-pulse 연결됨"
                                        ConnectionStatus.CONNECTING -> "연결 중…"
                                        ConnectionStatus.RECONNECTING -> "재연결 대기 (#${bridgeState.reconnectAttempt})"
                                        ConnectionStatus.ERROR -> "연결 오류"
                                        ConnectionStatus.STOPPED -> "브리지 중지됨"
                                    },
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.Bold,
                                )
                                Text(
                                    text = settings.normalizedWebSocketUrl().ifBlank { "서버 URL 미설정" },
                                    style = MaterialTheme.typography.bodySmall,
                                )
                            }
                        }
                        Switch(
                            checked = settings.bridgeEnabled,
                            onCheckedChange = onToggleBridge,
                        )
                    }

                    if (bridgeState.sessionId.isNotBlank()) {
                        Spacer(Modifier.height(8.dp))
                        Text(
                            text = "세션: ${bridgeState.sessionId}  |  기기 ID: ${settings.deviceId}",
                            style = MaterialTheme.typography.labelMedium,
                        )
                    }
                    if (bridgeState.lastError.isNotBlank() && !isConnected) {
                        Spacer(Modifier.height(6.dp))
                        Text(
                            text = bridgeState.lastError,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.error,
                        )
                    }

                    Spacer(Modifier.height(12.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        FilledTonalButton(onClick = onReconnect) {
                            Icon(Icons.Default.Refresh, contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(6.dp))
                            Text("재연결")
                        }
                        OutlinedButton(onClick = onSendTestEvent) {
                            Icon(Icons.AutoMirrored.Filled.Send, contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(6.dp))
                            Text("테스트 알림 전송")
                        }
                    }
                }
            }
        }

        // 2. Permissions Checklist
        item {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(
                        text = "필수 권한 점검",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )

                    PermissionRow(
                        title = "알림 접근 권한 (NotificationListener)",
                        subtitle = if (notifAccessGranted) {
                            if (bridgeState.listenerConnected) "권한 허용 및 리스너 연결됨" else "권한 허용됨 (바인딩 대기)"
                        } else {
                            "알림 수집 및 빠른 답장에 필수"
                        },
                        granted = notifAccessGranted,
                        actionLabel = "권한 설정",
                        onAction = {
                            context.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                        },
                    )

                    HorizontalDivider()

                    PermissionRow(
                        title = "포그라운드 알림 표시 (Android 13+)",
                        subtitle = if (postNotifGranted) "허용됨" else "상시 브리지 상태 알림 표시에 필요",
                        granted = postNotifGranted,
                        actionLabel = "허용",
                        onAction = {
                            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                                postNotifLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                            }
                        },
                    )

                    HorizontalDivider()

                    PermissionRow(
                        title = "배터리 최적화 제외 (백그라운드 유지)",
                        subtitle = if (batteryOptIgnored) "제외됨 (절전 시 연결 유지)" else "삼성/안드로이드 절전으로 연결이 끊길 수 있음",
                        granted = batteryOptIgnored,
                        actionLabel = "제외 설정",
                        onAction = {
                            val intent = Intent(
                                Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                Uri.parse("package:${context.packageName}"),
                            )
                            runCatching { context.startActivity(intent) }.onFailure {
                                context.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                            }
                        },
                    )
                }
            }
        }

        // 3. Device Context & Offline Queue
        item {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Default.BatteryChargingFull, contentDescription = null)
                            Spacer(Modifier.width(8.dp))
                            Text(
                                text = "기기 상태 & 오프라인 큐",
                                style = MaterialTheme.typography.titleMedium,
                                fontWeight = FontWeight.SemiBold,
                            )
                        }
                        if (queuedCount > 0) {
                            AssistChip(onClick = onFlushQueue, label = { Text("대기 ${queuedCount}건 전송") })
                        }
                    }

                    Text(
                        text = "배터리: ${deviceContext.batteryPct}% (${if (deviceContext.isCharging) "충전 중: ${deviceContext.chargeSource}" else "배터리 사용"})",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        text = "네트워크: ${deviceContext.networkType}  |  벨소리: ${deviceContext.ringerMode}  |  활성 알림: ${deviceContext.activeNotificationCount}건",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        text = "오프라인 대기 큐: ${queuedCount}건 (Room 영구 저장 · ACK 수신 시 자동 삭제)",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }

        // 4. Registered Capabilities (Bidirectional Extensibility)
        item {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = "등록된 원격 도구/행동 (${capabilities.size})",
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Text(
                            text = if (settings.allowRemoteActions) "행동 허용" else "읽기 전용",
                            style = MaterialTheme.typography.labelLarge,
                            color = if (settings.allowRemoteActions) {
                                MaterialTheme.colorScheme.secondary
                            } else {
                                MaterialTheme.colorScheme.onSurfaceVariant
                            },
                        )
                    }
                    capabilities.forEach { cap ->
                        val active = cap.kind == "read" || settings.allowRemoteActions
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "${cap.name} [${cap.kind}]",
                                    style = MaterialTheme.typography.bodyMedium,
                                    fontWeight = FontWeight.Medium,
                                )
                                Text(
                                    text = cap.description,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            Text(
                                text = if (active) "활성" else "차단",
                                style = MaterialTheme.typography.labelSmall,
                                color = if (active) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.error,
                            )
                        }
                    }
                }
            }
        }

        item { Spacer(Modifier.height(16.dp)) }
    }
}

@Composable
private fun PermissionRow(
    title: String,
    subtitle: String,
    granted: Boolean,
    actionLabel: String,
    onAction: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Row(modifier = Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically) {
            Icon(
                imageVector = if (granted) Icons.Default.CheckCircle else Icons.Default.Warning,
                contentDescription = null,
                tint = if (granted) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.error,
                modifier = Modifier.size(22.dp),
            )
            Spacer(Modifier.width(10.dp))
            Column {
                Text(title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                Text(
                    subtitle,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        if (!granted) {
            Spacer(Modifier.width(8.dp))
            Button(onClick = onAction) {
                Text(actionLabel)
            }
        }
    }
}

private fun isNotificationListenerEnabled(context: Context): Boolean {
    return NotificationManagerCompat.getEnabledListenerPackages(context).contains(context.packageName)
}

private fun isPostNotificationsGranted(context: Context): Boolean {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
    return ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
        PackageManager.PERMISSION_GRANTED
}

private fun isIgnoringBatteryOptimizations(context: Context): Boolean {
    val pm = context.getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return false
    return pm.isIgnoringBatteryOptimizations(context.packageName)
}
