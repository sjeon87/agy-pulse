package com.agypulse.companion.ui

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Chat
import androidx.compose.material.icons.filled.Dashboard
import androidx.compose.material.icons.filled.FilterList
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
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

private enum class MainTab(val label: String, val icon: ImageVector) {
    CHAT("채팅", Icons.AutoMirrored.Filled.Chat),
    DASHBOARD("대시보드", Icons.Default.Dashboard),
    FILTERS("앱 필터", Icons.Default.FilterList),
    LOGS("로그", Icons.Default.History),
    SETTINGS("설정", Icons.Default.Settings),
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            AgyPulseTheme {
                AgyPulseCompanionRoot()
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AgyPulseCompanionRoot(vm: MainViewModel = viewModel()) {
    var selectedTab by rememberSaveable { mutableStateOf(MainTab.CHAT) }
    val lifecycleOwner = LocalLifecycleOwner.current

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

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("agy-pulse · ${selectedTab.label}") },
            )
        },
        bottomBar = {
            NavigationBar {
                MainTab.entries.forEach { tab ->
                    NavigationBarItem(
                        selected = selectedTab == tab,
                        onClick = { selectedTab = tab },
                        icon = {
                            if (tab == MainTab.CHAT && pendingApprovals > 0) {
                                BadgedBox(badge = { Badge { Text("$pendingApprovals") } }) {
                                    Icon(tab.icon, contentDescription = tab.label)
                                }
                            } else {
                                Icon(tab.icon, contentDescription = tab.label)
                            }
                        },
                        label = { Text(tab.label) },
                    )
                }
            }
        },
    ) { innerPadding ->
        Box(modifier = Modifier.padding(innerPadding)) {
            when (selectedTab) {
                MainTab.CHAT -> ChatScreen(
                    messages = chatMessages,
                    bridgeState = bridgeState,
                    pendingAttachments = pendingAttachments,
                    attachmentError = attachmentError,
                    onSendMessage = vm::sendChatMessage,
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
                )

                MainTab.FILTERS -> AppFilterScreen(
                    settings = settings,
                    installedApps = installedApps,
                    loadingApps = loadingApps,
                    onSetFilterMode = vm::setFilterMode,
                    onTogglePackage = vm::togglePackage,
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
                    onToggleProactiveAlerts = vm::setReceiveProactiveAlerts,
                    onUpdateSettings = { transform -> vm.updateSettings(transform) },
                )
            }
        }
    }
}
