package com.agypulse.companion.ui

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Chat
import androidx.compose.material.icons.filled.Dashboard
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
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
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.agypulse.companion.ui.screens.ActivityLogScreen
import com.agypulse.companion.ui.screens.AppFilterScreen
import com.agypulse.companion.ui.screens.ChatScreen
import com.agypulse.companion.ui.screens.DashboardScreen
import com.agypulse.companion.ui.screens.SettingsScreen
import com.agypulse.companion.ui.theme.AgyPulseTheme
import com.agypulse.companion.ui.theme.PulseThemeColors

private enum class MainTab(val label: String, val icon: ImageVector) {
    CHAT("채팅", Icons.AutoMirrored.Filled.Chat),
    DASHBOARD("대시보드", Icons.Default.Dashboard),
    APPS("앱 권한", Icons.Default.Shield),
    LOGS("로그", Icons.Default.History),
    SETTINGS("설정", Icons.Default.Settings),
}

class MainActivity : ComponentActivity() {
    private val navigationRequest = mutableStateOf<Pair<MainTab, Long>?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        handleNavigationIntent(intent)
        enableEdgeToEdge()
        setContent {
            AgyPulseTheme {
                AgyPulseCompanionRoot(navigationRequest = navigationRequest.value)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleNavigationIntent(intent)
    }

    private fun handleNavigationIntent(intent: Intent?) {
        val tabKey = intent?.getStringExtra(EXTRA_OPEN_TAB)?.trim()?.lowercase().orEmpty()
        val tab = when (tabKey) {
            TAB_CHAT -> MainTab.CHAT
            TAB_DASHBOARD -> MainTab.DASHBOARD
            TAB_APPS -> MainTab.APPS
            TAB_LOGS -> MainTab.LOGS
            TAB_SETTINGS -> MainTab.SETTINGS
            else -> null
        }
        if (tab != null) {
            navigationRequest.value = tab to System.nanoTime()
        }
    }

    companion object {
        const val EXTRA_OPEN_TAB = "extra_open_tab"
        const val TAB_CHAT = "chat"
        const val TAB_DASHBOARD = "dashboard"
        const val TAB_APPS = "apps"
        const val TAB_LOGS = "logs"
        const val TAB_SETTINGS = "settings"
    }
}

@Composable
private fun AgyPulseCompanionRoot(
    navigationRequest: Pair<MainTab, Long>?,
    vm: MainViewModel = viewModel(),
) {
    val c = PulseThemeColors
    var selectedTab by rememberSaveable { mutableStateOf(MainTab.CHAT) }
    val lifecycleOwner = LocalLifecycleOwner.current

    LaunchedEffect(navigationRequest) {
        if (navigationRequest != null) {
            selectedTab = navigationRequest.first
        }
    }

    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_RESUME -> vm.setAppForeground(true)
                Lifecycle.Event.ON_PAUSE -> vm.setAppForeground(false)
                else -> Unit
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            vm.setAppForeground(false)
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }

    val settings by vm.settings.collectAsStateWithLifecycle()
    val bridgeState by vm.bridgeState.collectAsStateWithLifecycle()
    val deviceContext by vm.deviceContext.collectAsStateWithLifecycle()
    val queuedCount by vm.queuedCount.collectAsStateWithLifecycle()
    val logs by vm.activityLogs.collectAsStateWithLifecycle()
    val chatMessages by vm.chatMessages.collectAsStateWithLifecycle()
    val pendingApprovals by vm.pendingApprovalsCount.collectAsStateWithLifecycle()
    val pendingAttachments by vm.pendingAttachments.collectAsStateWithLifecycle()
    val attachmentError by vm.attachmentError.collectAsStateWithLifecycle()
    val installedApps by vm.installedApps.collectAsStateWithLifecycle()
    val loadingApps by vm.loadingApps.collectAsStateWithLifecycle()
    val healthTestStatus by vm.healthTestStatus.collectAsStateWithLifecycle()

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(c.bg)
            .statusBarsPadding(),
    ) {
        Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
            when (selectedTab) {
                MainTab.CHAT -> ChatScreen(
                    messages = chatMessages,
                    getSavedReadPosition = vm::currentChatReadPosition,
                    onSaveReadPosition = vm::saveChatReadPosition,
                    bridgeState = bridgeState,
                    pendingAttachments = pendingAttachments,
                    attachmentError = attachmentError,
                    onSendMessage = vm::sendChatMessage,
                    onCancelTurn = vm::cancelActiveTurn,
                    onAttachUris = vm::addAttachmentsFromUris,
                    onRemoveAttachment = vm::removeAttachment,
                    onDismissAttachmentError = vm::clearAttachmentError,
                    onDecideApproval = vm::decideApproval,
                    onClearChat = vm::clearChatHistory,
                )

                MainTab.DASHBOARD -> DashboardScreen(
                    settings = settings,
                    bridgeState = bridgeState,
                    deviceContext = deviceContext,
                    queuedCount = queuedCount,
                    capabilities = vm.capabilities,
                    onToggleBridge = vm::setBridgeEnabled,
                    onReconnect = vm::reconnectNow,
                    onFlushQueue = vm::flushOfflineQueue,
                    onSendTestEvent = vm::sendTestEvent,
                    onRefreshContext = vm::refreshDeviceContext,
                    onToggleGlobalAction = vm::setGlobalActionAllowed,
                    onOpenAppPermissions = { selectedTab = MainTab.APPS },
                )

                MainTab.APPS -> AppFilterScreen(
                    settings = settings,
                    installedApps = installedApps,
                    loadingApps = loadingApps,
                    onSetFilterMode = vm::setFilterMode,
                    onTogglePackage = vm::togglePackage,
                    onSetPerAppAction = vm::setPerAppActionMode,
                    onClearPerAppActions = vm::clearPerAppActionOverrides,
                    onUpdateSettings = { transform -> vm.updateSettings(transform) },
                )

                MainTab.LOGS -> ActivityLogScreen(
                    logs = logs,
                    queuedCount = queuedCount,
                    onClearLogs = vm::clearActivityLogs,
                    onClearQueue = vm::clearOfflineQueue,
                )

                MainTab.SETTINGS -> SettingsScreen(
                    settings = settings,
                    bridgeState = bridgeState,
                    healthTestStatus = healthTestStatus,
                    onSaveConnection = { url, token, name ->
                        vm.updateSettings(
                            transform = {
                                it.copy(
                                    serverUrl = url.trim(),
                                    authToken = token.trim(),
                                    deviceName = name.trim().ifBlank { it.deviceName },
                                )
                            },
                            reconnectIfRunning = true,
                        )
                    },
                    onTestHealth = vm::testHealthCheck,
                    onToggleGlobalAction = vm::setGlobalActionAllowed,
                    onOpenAppPermissions = { selectedTab = MainTab.APPS },
                    onToggleProactiveAlerts = vm::setReceiveProactiveAlerts,
                    onUpdateQuietHours = vm::updateDaemonQuietHours,
                    onRefreshDaemonPrefs = vm::refreshDaemonPrefs,
                    onUpdateSettings = { transform -> vm.updateSettings(transform) },
                )
            }
        }

        // Sleek Docked Bottom Navigation Bar
        Surface(color = c.surface, modifier = Modifier.fillMaxWidth()) {
            Column {
                HorizontalDivider(color = c.border, thickness = 1.dp)
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .navigationBarsPadding()
                        .padding(horizontal = 6.dp, vertical = 6.dp),
                    horizontalArrangement = Arrangement.SpaceAround,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    MainTab.entries.forEach { tab ->
                        val selected = selectedTab == tab
                        val interaction = remember { MutableInteractionSource() }
                        Column(
                            modifier = Modifier
                                .weight(1f)
                                .clip(RoundedCornerShape(14.dp))
                                .clickable(
                                    interactionSource = interaction,
                                    indication = null,
                                ) { selectedTab = tab }
                                .padding(vertical = 5.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                        ) {
                            Box(
                                modifier = Modifier
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(if (selected) c.accentSoft else Color.Transparent)
                                    .padding(horizontal = 14.dp, vertical = 4.dp),
                                contentAlignment = Alignment.Center,
                            ) {
                                if (tab == MainTab.CHAT && pendingApprovals > 0) {
                                    BadgedBox(
                                        badge = {
                                            Badge(containerColor = c.amber, contentColor = Color(0xFF1F1600)) {
                                                Text("$pendingApprovals")
                                            }
                                        },
                                    ) {
                                        Icon(
                                            tab.icon,
                                            contentDescription = tab.label,
                                            tint = if (selected) c.accent else c.textMuted,
                                            modifier = Modifier.size(20.dp),
                                        )
                                    }
                                } else {
                                    Icon(
                                        tab.icon,
                                        contentDescription = tab.label,
                                        tint = if (selected) c.accent else c.textMuted,
                                        modifier = Modifier.size(20.dp),
                                    )
                                }
                            }
                            Spacer(Modifier.height(2.dp))
                            Text(
                                text = tab.label,
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                                color = if (selected) c.accent else c.textMuted,
                            )
                        }
                    }
                }
            }
        }
    }
}
