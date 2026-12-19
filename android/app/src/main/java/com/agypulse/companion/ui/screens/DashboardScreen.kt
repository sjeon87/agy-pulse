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
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.BatteryChargingFull
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.CloudQueue
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material.icons.filled.Wifi
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.agypulse.companion.bridge.BridgeRuntimeState
import com.agypulse.companion.bridge.ConnectionStatus
import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.protocol.CapabilitySpec
import com.agypulse.companion.protocol.DeviceContextSnapshot
import com.agypulse.companion.sensor.PulseAccessibilityService
import com.agypulse.companion.ui.components.GlobalActionToggleRow
import com.agypulse.companion.ui.components.LiveStatusDot
import com.agypulse.companion.ui.components.PulseBadge
import com.agypulse.companion.ui.components.PulseCard
import com.agypulse.companion.ui.components.PulseSectionHeader
import com.agypulse.companion.ui.components.PulseSwitch
import com.agypulse.companion.ui.theme.PulseThemeColors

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
    onToggleGlobalAction: (String, Boolean) -> Unit,
    onOpenAppPermissions: () -> Unit,
) {
    val c = PulseThemeColors
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current

    var notifAccessGranted by remember { mutableStateOf(isNotificationListenerEnabled(context)) }
    var postNotifGranted by remember { mutableStateOf(isPostNotificationsGranted(context)) }
    var batteryOptIgnored by remember { mutableStateOf(isIgnoringBatteryOptimizations(context)) }
    var accessibilityGranted by remember { mutableStateOf(PulseAccessibilityService.isEnabledInSettings(context)) }
    var expandPermissions by remember { mutableStateOf(false) }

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
                accessibilityGranted = PulseAccessibilityService.isEnabledInSettings(context)
                onRefreshContext()
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    val accessibilityEnabled = bridgeState.accessibilityConnected || accessibilityGranted
    val accessibilityRequested =
        settings.isGlobalActionAllowed(ActionPermissionKeys.SCREEN_READ) ||
            settings.hasAnyPerAppAllow(ActionPermissionKeys.SCREEN_READ) ||
            settings.isGlobalActionAllowed(ActionPermissionKeys.UI_CONTROL) ||
            settings.hasAnyPerAppAllow(ActionPermissionKeys.UI_CONTROL)
    val allPermsReady = notifAccessGranted && postNotifGranted && batteryOptIgnored &&
        (!accessibilityRequested || accessibilityEnabled)
    val overrideCount = settings.customOverrideAppCount()

    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .background(c.bg),
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        // Header
        item {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column {
                    Text(
                        text = "대시보드",
                        style = MaterialTheme.typography.headlineSmall,
                        color = c.textPrimary,
                    )
                    Text(
                        text = settings.deviceName.ifBlank { settings.deviceId },
                        style = MaterialTheme.typography.labelMedium,
                        color = c.textMuted,
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    if (accessibilityEnabled) {
                        PulseBadge(
                            text = "접근성 활성",
                            textColor = c.accent,
                            bgColor = c.accentSoft,
                            borderColor = c.accentBorder,
                        )
                    }
                    PulseBadge(
                        text = if (bridgeState.listenerConnected) "알림 센서 활성" else "리스너 대기",
                        textColor = if (bridgeState.listenerConnected) c.emerald else c.amber,
                        bgColor = if (bridgeState.listenerConnected) c.emeraldSoft else c.amberSoft,
                        borderColor = if (bridgeState.listenerConnected) c.emeraldBorder else c.amberBorder,
                    )
                }
            }
        }

        // 1. Hero Connection Card
        item {
            val isConnected = bridgeState.status == ConnectionStatus.CONNECTED
            val heroGradient = when (bridgeState.status) {
                ConnectionStatus.CONNECTED -> listOf(c.emeraldSoft, c.surface)
                ConnectionStatus.ERROR -> listOf(c.crimsonSoft, c.surface)
                ConnectionStatus.CONNECTING, ConnectionStatus.RECONNECTING -> listOf(c.amberSoft, c.surface)
                ConnectionStatus.STOPPED -> listOf(c.surfaceElevated, c.surface)
            }
            val heroBorder = when (bridgeState.status) {
                ConnectionStatus.CONNECTED -> c.emeraldBorder
                ConnectionStatus.ERROR -> c.crimsonBorder
                ConnectionStatus.CONNECTING, ConnectionStatus.RECONNECTING -> c.amberBorder
                ConnectionStatus.STOPPED -> c.border
            }

            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(22.dp))
                    .background(Brush.verticalGradient(heroGradient))
                    .border(1.dp, heroBorder, RoundedCornerShape(22.dp))
                    .padding(18.dp),
            ) {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.weight(1f)) {
                            LiveStatusDot(bridgeState.status, size = 10.dp)
                            Spacer(Modifier.width(10.dp))
                            Column {
                                Text(
                                    text = when (bridgeState.status) {
                                        ConnectionStatus.CONNECTED -> "agy-pulse 연결됨"
                                        ConnectionStatus.CONNECTING -> "데몬 연결 중…"
                                        ConnectionStatus.RECONNECTING -> "재연결 대기 (#${bridgeState.reconnectAttempt})"
                                        ConnectionStatus.ERROR -> "연결 오류"
                                        ConnectionStatus.STOPPED -> "브리지 꺼짐"
                                    },
                                    style = MaterialTheme.typography.titleLarge,
                                    color = c.textPrimary,
                                )
                                Text(
                                    text = settings.normalizedWebSocketUrl().ifBlank { "설정에서 서버 URL 입력" },
                                    style = MaterialTheme.typography.labelMedium.copy(fontFamily = FontFamily.Monospace),
                                    color = c.textSecondary,
                                )
                            }
                        }
                        PulseSwitch(
                            checked = settings.bridgeEnabled,
                            onCheckedChange = onToggleBridge,
                            accentColor = c.emerald,
                        )
                    }

                    if (bridgeState.sessionId.isNotBlank()) {
                        Text(
                            text = "세션 ${bridgeState.sessionId} · ID ${settings.deviceId}",
                            style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                            color = c.textMuted,
                        )
                    }
                    if (bridgeState.lastError.isNotBlank() && !isConnected) {
                        Text(
                            text = bridgeState.lastError,
                            style = MaterialTheme.typography.bodySmall,
                            color = c.crimson,
                        )
                    }

                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        HeroActionPill(
                            icon = Icons.Default.Refresh,
                            label = "재연결",
                            onClick = onReconnect,
                            modifier = Modifier.weight(1f),
                        )
                        HeroActionPill(
                            icon = Icons.AutoMirrored.Filled.Send,
                            label = "테스트 알림",
                            onClick = onSendTestEvent,
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            }
        }

        // 2. Compact 3-Column Live Telemetry
        item {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                TelemetryTile(
                    icon = Icons.Default.BatteryChargingFull,
                    label = if (deviceContext.isCharging) "충전 중" else "배터리",
                    value = if (deviceContext.batteryPct >= 0) "${deviceContext.batteryPct}%" else "-",
                    tint = if (deviceContext.batteryPct in 1..20 && !deviceContext.isCharging) c.crimson else c.emerald,
                    modifier = Modifier.weight(1f),
                )
                TelemetryTile(
                    icon = Icons.Default.Wifi,
                    label = "네트워크",
                    value = deviceContext.networkType.replace("+vpn", " VPN"),
                    tint = c.accent,
                    modifier = Modifier.weight(1f),
                )
                TelemetryTile(
                    icon = Icons.Default.CloudQueue,
                    label = if (queuedCount > 0) "전송 대기" else "활성 알림",
                    value = if (queuedCount > 0) "${queuedCount}건" else "${deviceContext.activeNotificationCount}건",
                    tint = if (queuedCount > 0) c.amber else c.textSecondary,
                    onClick = if (queuedCount > 0) onFlushQueue else null,
                    modifier = Modifier.weight(1f),
                )
            }
        }

        // 3. Smart Permissions Card (compact when all granted)
        item {
            PulseCard(
                containerColor = if (allPermsReady) c.emeraldSoft else c.amberSoft,
                borderColor = if (allPermsReady) c.emeraldBorder else c.amberBorder,
                cornerRadius = 18.dp,
                contentPadding = 14.dp,
                onClick = if (allPermsReady) {
                    { expandPermissions = !expandPermissions }
                } else {
                    null
                },
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(
                            imageVector = if (allPermsReady) Icons.Default.CheckCircle else Icons.Default.Warning,
                            contentDescription = null,
                            tint = if (allPermsReady) c.emerald else c.amber,
                            modifier = Modifier.size(20.dp),
                        )
                        Spacer(Modifier.width(10.dp))
                        Column {
                            Text(
                                text = if (allPermsReady) "모든 시스템 권한 준비 완료" else "필수 권한 설정 필요",
                                style = MaterialTheme.typography.titleSmall,
                                color = c.textPrimary,
                            )
                            Text(
                                text = if (allPermsReady) {
                                    if (accessibilityEnabled) {
                                        "알림 접근 · 접근성 · 포그라운드 알림 · 배터리 최적화 제외"
                                    } else {
                                        "기본 권한 완료 · 탭해 접근성(화면 캡쳐/조작) 설정 가능"
                                    }
                                } else {
                                    "상시 알림 전달과 활성화된 원격 도구에 필요합니다"
                                },
                                style = MaterialTheme.typography.labelMedium,
                                color = c.textSecondary,
                            )
                        }
                    }
                    if (allPermsReady) {
                        Icon(
                            imageVector = if (expandPermissions) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                            contentDescription = null,
                            tint = c.textSecondary,
                        )
                    }
                }

                AnimatedVisibility(visible = !allPermsReady || expandPermissions) {
                    Column(
                        modifier = Modifier.padding(top = 12.dp),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        HorizontalDivider(color = c.border)
                        PermissionCheckItem(
                            title = "알림 접근 권한",
                            subtitle = if (notifAccessGranted) "허용됨" else "알림 수집·답장에 필수",
                            granted = notifAccessGranted,
                            onFix = { context.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)) },
                        )
                        PermissionCheckItem(
                            title = "알림 표시 권한",
                            subtitle = if (postNotifGranted) "허용됨" else "포그라운드 및 채팅 알림 표시",
                            granted = postNotifGranted,
                            onFix = {
                                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                                    postNotifLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                                }
                            },
                        )
                        PermissionCheckItem(
                            title = "배터리 최적화 제외",
                            subtitle = if (batteryOptIgnored) "제외됨" else "절전 시 연결 끊김 방지",
                            granted = batteryOptIgnored,
                            onFix = {
                                val intent = Intent(
                                    Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                    Uri.parse("package:${context.packageName}"),
                                )
                                runCatching { context.startActivity(intent) }.onFailure {
                                    context.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                                }
                            },
                        )
                        PermissionCheckItem(
                            title = "접근성 서비스 (화면 캡쳐 · 터치 조작)",
                            subtitle = if (accessibilityEnabled) {
                                "활성화됨 · 화면 캡쳐/UI 트리/제스처 사용 가능"
                            } else {
                                "화면 캡쳐·터치·드래그에 필요 (Android 13+ 사이드로드 앱은 앱 정보→제한된 설정 허용 후 활성화)"
                            },
                            granted = accessibilityEnabled,
                            onFix = {
                                context.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                            },
                        )
                    }
                }
            }
        }

        // 4. Granular Global Action Security Matrix
        item {
            PulseSectionHeader(
                title = "전역 행동 · 도구 지시 보안",
                subtitle = "상태·알림 조회는 항상 허용 · 화면 읽기/조작과 알림 행동은 아래 개별 스위치 + 앱별 예외로 이중 제어",
            )
            Spacer(Modifier.height(8.dp))
            PulseCard(contentPadding = 16.dp) {
                ActionPermissionKeys.ALL.forEachIndexed { index, actionKey ->
                    GlobalActionToggleRow(
                        actionName = actionKey,
                        checked = settings.isGlobalActionAllowed(actionKey),
                        onCheckedChange = { allowed -> onToggleGlobalAction(actionKey, allowed) },
                        compact = true,
                    )
                    if (index < ActionPermissionKeys.ALL.lastIndex) {
                        HorizontalDivider(color = c.border, modifier = Modifier.padding(vertical = 4.dp))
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
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(
                            Icons.Default.Shield,
                            contentDescription = null,
                            tint = c.accent,
                            modifier = Modifier.size(18.dp),
                        )
                        Spacer(Modifier.width(9.dp))
                        Column {
                            Text(
                                text = "앱별 행동 보안 예외 관리",
                                style = MaterialTheme.typography.labelLarge,
                                color = c.textPrimary,
                            )
                            Text(
                                text = if (overrideCount > 0) {
                                    "${overrideCount}개 앱에 개별 허용/차단 정책 적용 중"
                                } else {
                                    "특정 앱만 답장 허용 또는 금융 앱 전면 차단 설정"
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

        // 5. Compact Advertised Capabilities Summary
        item {
            PulseSectionHeader(
                title = "에이전트에 공개된 도구 (${capabilities.size})",
            )
            Spacer(Modifier.height(8.dp))
            PulseCard(contentPadding = 14.dp) {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    capabilities.forEach { cap ->
                        val permKey = ActionPermissionKeys.policyKeyForCapability(cap.name)
                        val ungated = permKey == null
                        val globalOn = ungated || settings.isGlobalActionAllowed(permKey!!)
                        val hasAppAllow = !ungated && settings.hasAnyPerAppAllow(permKey!!)
                        val needsAccessibility = permKey == ActionPermissionKeys.SCREEN_READ ||
                            (permKey == ActionPermissionKeys.UI_CONTROL && cap.name != "app.launch")
                        val (badgeText, fg, bg) = when {
                            ungated -> Triple("읽기 · 활성", c.accent, c.accentSoft)
                            needsAccessibility && (globalOn || hasAppAllow) && !accessibilityEnabled ->
                                Triple("접근성 필요", c.amber, c.amberSoft)
                            globalOn -> Triple("전역 허용", c.emerald, c.emeraldSoft)
                            hasAppAllow -> Triple("앱별 허용", c.amber, c.amberSoft)
                            else -> Triple("차단됨", c.textMuted, c.surfaceElevated)
                        }
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = cap.name,
                                    style = MaterialTheme.typography.bodySmall.copy(
                                        fontFamily = FontFamily.Monospace,
                                        fontWeight = FontWeight.SemiBold,
                                    ),
                                    color = c.textPrimary,
                                )
                                Text(
                                    text = cap.description,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = c.textMuted,
                                )
                            }
                            Spacer(Modifier.width(8.dp))
                            PulseBadge(text = badgeText, textColor = fg, bgColor = bg)
                        }
                    }
                }
            }
        }

        item { Spacer(Modifier.height(8.dp)) }
    }
}

@Composable
private fun HeroActionPill(
    icon: ImageVector,
    label: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val c = PulseThemeColors
    Surface(
        modifier = modifier
            .clip(RoundedCornerShape(13.dp))
            .clickable(onClick = onClick),
        color = c.surfaceElevated,
        shape = RoundedCornerShape(13.dp),
        border = BorderStroke(1.dp, c.borderStrong),
    ) {
        Row(
            modifier = Modifier.padding(vertical = 10.dp, horizontal = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center,
        ) {
            Icon(icon, contentDescription = null, tint = c.textPrimary, modifier = Modifier.size(16.dp))
            Spacer(Modifier.width(6.dp))
            Text(
                text = label,
                style = MaterialTheme.typography.labelLarge,
                color = c.textPrimary,
            )
        }
    }
}

@Composable
private fun TelemetryTile(
    icon: ImageVector,
    label: String,
    value: String,
    tint: Color,
    onClick: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val c = PulseThemeColors
    PulseCard(
        modifier = modifier,
        cornerRadius = 16.dp,
        contentPadding = 12.dp,
        onClick = onClick,
    ) {
        Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.size(18.dp))
        Spacer(Modifier.height(8.dp))
        Text(
            text = value,
            style = MaterialTheme.typography.titleMedium,
            color = c.textPrimary,
            maxLines = 1,
        )
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = c.textMuted,
            maxLines = 1,
        )
    }
}

@Composable
private fun PermissionCheckItem(
    title: String,
    subtitle: String,
    granted: Boolean,
    onFix: () -> Unit,
) {
    val c = PulseThemeColors
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.weight(1f)) {
            Icon(
                imageVector = if (granted) Icons.Default.CheckCircle else Icons.Default.Notifications,
                contentDescription = null,
                tint = if (granted) c.emerald else c.amber,
                modifier = Modifier.size(18.dp),
            )
            Spacer(Modifier.width(10.dp))
            Column {
                Text(title, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.SemiBold, color = c.textPrimary)
                Text(subtitle, style = MaterialTheme.typography.labelSmall, color = c.textSecondary)
            }
        }
        if (!granted) {
            Button(
                onClick = onFix,
                shape = RoundedCornerShape(10.dp),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                colors = ButtonDefaults.buttonColors(containerColor = c.accent, contentColor = Color.White),
            ) {
                Text("허용", style = MaterialTheme.typography.labelMedium)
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
