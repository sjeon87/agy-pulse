package com.agypulse.companion.ui.screens

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.data.ActionPolicyMode
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.data.PackageFilterMode
import com.agypulse.companion.ui.InstalledAppInfo
import com.agypulse.companion.ui.components.AppIconAvatar
import com.agypulse.companion.ui.components.PulseBadge
import com.agypulse.companion.ui.components.PulseCard
import com.agypulse.companion.ui.components.PulseSwitch
import com.agypulse.companion.ui.components.TriStatePolicySelector
import com.agypulse.companion.ui.components.actionIconFor
import com.agypulse.companion.ui.theme.PulseThemeColors

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun AppFilterScreen(
    settings: BridgeSettings,
    installedApps: List<InstalledAppInfo>,
    loadingApps: Boolean,
    onSetFilterMode: (PackageFilterMode) -> Unit,
    onTogglePackage: (String) -> Unit,
    onSetPerAppAction: (packageName: String, actionName: String, mode: ActionPolicyMode) -> Unit,
    onClearPerAppActions: (packageName: String) -> Unit,
    onUpdateSettings: ((BridgeSettings) -> BridgeSettings) -> Unit,
) {
    val c = PulseThemeColors
    var query by rememberSaveable { mutableStateOf("") }
    var showSystemApps by rememberSaveable { mutableStateOf(false) }
    var onlySelected by rememberSaveable { mutableStateOf(false) }
    var onlyBlocked by rememberSaveable { mutableStateOf(false) }
    var onlyOverrides by rememberSaveable { mutableStateOf(false) }
    var showFilterOptions by rememberSaveable { mutableStateOf(false) }
    var selectedApp by remember { mutableStateOf<InstalledAppInfo?>(null) }

    val overrideCount = settings.customOverrideAppCount()

    val basePool = remember(installedApps, showSystemApps, settings.filteredPackages, settings.perAppActionPolicies) {
        installedApps.filter { app ->
            val hasOverride = settings.hasCustomAppOverrides(app.packageName)
            showSystemApps || !app.isSystemApp || hasOverride || app.packageName in settings.filteredPackages
        }
    }

    val selectedCount = remember(basePool, settings.filterMode, settings.filteredPackages) {
        basePool.count { settings.shouldForwardPackage(it.packageName) }
    }
    val blockedCount = basePool.size - selectedCount

    val filtered = remember(
        basePool,
        query,
        onlySelected,
        onlyBlocked,
        onlyOverrides,
        settings.filterMode,
        settings.filteredPackages,
        settings.perAppActionPolicies,
    ) {
        val q = query.trim().lowercase()
        basePool
            .filter { app ->
                val forwarding = settings.shouldForwardPackage(app.packageName)
                val hasOverride = settings.hasCustomAppOverrides(app.packageName)
                val matchesSelected = !onlySelected || forwarding
                val matchesBlocked = !onlyBlocked || !forwarding
                val matchesOverride = !onlyOverrides || hasOverride
                val matchesQuery = q.isEmpty() ||
                    app.label.lowercase().contains(q) ||
                    app.packageName.lowercase().contains(q)
                matchesSelected && matchesBlocked && matchesOverride && matchesQuery
            }
            .sortedWith(
                compareByDescending<InstalledAppInfo> { settings.hasCustomAppOverrides(it.packageName) }
                    .thenByDescending {
                        settings.filterMode == PackageFilterMode.ALLOWLIST && settings.shouldForwardPackage(it.packageName)
                    }
                    .thenBy { it.isSystemApp }
                    .thenBy { it.label.lowercase() },
            )
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(c.bg)
            .padding(horizontal = 16.dp),
    ) {
        Spacer(Modifier.height(14.dp))

        // Header
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column {
                Text(
                    text = "앱 권한 · 필터",
                    style = MaterialTheme.typography.headlineSmall,
                    color = c.textPrimary,
                )
                Text(
                    text = "앱을 탭해 알림·화면 읽기·화면 조작 개별 보안 설정",
                    style = MaterialTheme.typography.labelMedium,
                    color = c.textMuted,
                )
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (overrideCount > 0) {
                    PulseBadge(
                        text = "예외 ${overrideCount}개",
                        textColor = c.accent,
                        bgColor = c.accentSoft,
                        borderColor = c.accentBorder,
                    )
                }
                Surface(
                    color = if (showFilterOptions) c.accentSoft else c.surface,
                    shape = RoundedCornerShape(12.dp),
                    border = BorderStroke(1.dp, if (showFilterOptions) c.accentBorder else c.border),
                    modifier = Modifier
                        .size(36.dp)
                        .clip(RoundedCornerShape(12.dp))
                        .clickable { showFilterOptions = !showFilterOptions },
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        Icon(
                            Icons.Default.Tune,
                            contentDescription = "필터 규칙",
                            tint = if (showFilterOptions) c.accent else c.textSecondary,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(12.dp))

        // Collapsible Notification Filter Rules
        AnimatedVisibility(visible = showFilterOptions) {
            Column {
                PulseCard(cornerRadius = 18.dp, contentPadding = 14.dp) {
                    Text(
                        text = "알림 수집 필터 방식",
                        style = MaterialTheme.typography.labelLarge,
                        color = c.textPrimary,
                    )
                    Spacer(Modifier.height(8.dp))
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(c.surfaceSubtle)
                            .border(1.dp, c.border, RoundedCornerShape(12.dp))
                            .padding(3.dp),
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        listOf(
                            PackageFilterMode.BLOCKLIST to "차단 목록 (기본 전체 허용)",
                            PackageFilterMode.ALLOWLIST to "허용 목록 (선택 앱만)",
                        ).forEach { (mode, label) ->
                            val active = settings.filterMode == mode
                            Box(
                                modifier = Modifier
                                    .weight(1f)
                                    .clip(RoundedCornerShape(9.dp))
                                    .background(if (active) c.accentSoft else c.surfaceSubtle)
                                    .then(
                                        if (active) Modifier.border(1.dp, c.accentBorder, RoundedCornerShape(9.dp))
                                        else Modifier,
                                    )
                                    .clickable { onSetFilterMode(mode) }
                                    .padding(vertical = 8.dp),
                                contentAlignment = Alignment.Center,
                            ) {
                                Text(
                                    text = label,
                                    style = MaterialTheme.typography.labelMedium,
                                    color = if (active) c.accent else c.textMuted,
                                    fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
                                )
                            }
                        }
                    }

                    Spacer(Modifier.height(10.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text("진행 중(Ongoing) 알림 무시", style = MaterialTheme.typography.bodySmall, color = c.textPrimary)
                        PulseSwitch(
                            checked = settings.ignoreOngoing,
                            onCheckedChange = { checked -> onUpdateSettings { it.copy(ignoreOngoing = checked) } },
                        )
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text("그룹 요약(Summary) 알림 무시", style = MaterialTheme.typography.bodySmall, color = c.textPrimary)
                        PulseSwitch(
                            checked = settings.ignoreGroupSummary,
                            onCheckedChange = { checked -> onUpdateSettings { it.copy(ignoreGroupSummary = checked) } },
                        )
                    }
                }
                Spacer(Modifier.height(10.dp))
            }
        }

        // Sleek Search Bar
        Surface(
            color = c.surface,
            shape = RoundedCornerShape(14.dp),
            border = BorderStroke(1.dp, c.border),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(Icons.Default.Search, contentDescription = null, tint = c.textMuted, modifier = Modifier.size(19.dp))
                Spacer(Modifier.width(8.dp))
                Box(modifier = Modifier.weight(1f)) {
                    if (query.isEmpty()) {
                        Text("앱 이름 또는 패키지 검색", style = MaterialTheme.typography.bodyMedium, color = c.textMuted)
                    }
                    BasicTextField(
                        value = query,
                        onValueChange = { query = it },
                        singleLine = true,
                        textStyle = MaterialTheme.typography.bodyMedium.copy(color = c.textPrimary),
                        cursorBrush = SolidColor(c.accent),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                if (query.isNotEmpty()) {
                    IconButton(onClick = { query = "" }, modifier = Modifier.size(22.dp)) {
                        Icon(Icons.Default.Close, contentDescription = "지우기", tint = c.textMuted, modifier = Modifier.size(16.dp))
                    }
                }
            }
        }

        Spacer(Modifier.height(10.dp))

        // Filter Chips Row (horizontally scrollable)
        LazyRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            item {
                SelectablePill(
                    label = "선택 앱만 ($selectedCount)",
                    selected = onlySelected,
                    onClick = {
                        onlySelected = !onlySelected
                        if (onlySelected) onlyBlocked = false
                    },
                )
            }
            if (settings.filterMode == PackageFilterMode.BLOCKLIST && blockedCount > 0) {
                item {
                    SelectablePill(
                        label = "차단됨 ($blockedCount)",
                        selected = onlyBlocked,
                        onClick = {
                            onlyBlocked = !onlyBlocked
                            if (onlyBlocked) onlySelected = false
                        },
                    )
                }
            }
            item {
                SelectablePill(
                    label = "행동 예외 ($overrideCount)",
                    selected = onlyOverrides,
                    onClick = { onlyOverrides = !onlyOverrides },
                )
            }
            item {
                SelectablePill(
                    label = "시스템 앱",
                    selected = showSystemApps,
                    onClick = { showSystemApps = !showSystemApps },
                )
            }
        }

        Spacer(Modifier.height(10.dp))

        if (loadingApps) {
            LinearProgressIndicator(
                modifier = Modifier.fillMaxWidth(),
                color = c.accent,
                trackColor = c.surfaceElevated,
            )
            Spacer(Modifier.height(8.dp))
        }

        // Installed Apps List
        if (filtered.isEmpty() && !loadingApps) {
            PulseCard(contentPadding = 18.dp) {
                Text(
                    text = "조건에 맞는 앱이 없습니다",
                    style = MaterialTheme.typography.titleSmall,
                    color = c.textPrimary,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    text = "필터를 해제하거나 검색어를 지워 전체 앱 목록을 확인하세요.",
                    style = MaterialTheme.typography.bodySmall,
                    color = c.textSecondary,
                )
                if (onlySelected || onlyBlocked || onlyOverrides || query.isNotBlank()) {
                    Spacer(Modifier.height(10.dp))
                    OutlinedButton(
                        onClick = {
                            onlySelected = false
                            onlyBlocked = false
                            onlyOverrides = false
                            query = ""
                        },
                        shape = RoundedCornerShape(12.dp),
                        border = BorderStroke(1.dp, c.borderStrong),
                    ) {
                        Text("필터 초기화", color = c.textPrimary)
                    }
                }
            }
            Spacer(Modifier.weight(1f))
        } else {
            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(8.dp),
                contentPadding = PaddingValues(bottom = 14.dp),
            ) {
            items(filtered, key = { it.packageName }) { app ->
                val forwardingEnabled = settings.shouldForwardPackage(app.packageName)
                val overrides = settings.perAppActionPolicies[app.packageName].orEmpty()

                PulseCard(
                    cornerRadius = 16.dp,
                    contentPadding = 12.dp,
                    borderColor = if (overrides.isNotEmpty()) c.accentBorder else c.border,
                    onClick = { selectedApp = app },
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        AppIconAvatar(packageName = app.packageName, label = app.label, size = 40.dp)
                        Spacer(Modifier.width(12.dp))
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = app.label,
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = FontWeight.SemiBold,
                                color = c.textPrimary,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                text = app.packageName,
                                style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                                color = c.textMuted,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            if (overrides.isNotEmpty()) {
                                Spacer(Modifier.height(6.dp))
                                FlowRow(
                                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                                    verticalArrangement = Arrangement.spacedBy(4.dp),
                                ) {
                                    ActionPermissionKeys.ALL.forEach { act ->
                                        val mode = overrides[act]
                                        if (mode == ActionPolicyMode.ALLOW || mode == ActionPolicyMode.DENY) {
                                            val lbl = ActionPermissionKeys.displayLabel(act)
                                            val isAllow = mode == ActionPolicyMode.ALLOW
                                            PulseBadge(
                                                text = if (isAllow) "$lbl 허용" else "$lbl 차단",
                                                textColor = if (isAllow) c.emerald else c.crimson,
                                                bgColor = if (isAllow) c.emeraldSoft else c.crimsonSoft,
                                                borderColor = if (isAllow) c.emeraldBorder else c.crimsonBorder,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                        Spacer(Modifier.width(8.dp))
                        PulseSwitch(
                            checked = forwardingEnabled,
                            onCheckedChange = { onTogglePackage(app.packageName) },
                            accentColor = c.accent,
                        )
                    }
                }
            }
        }
        }
    }

    // Per-App Action Security Bottom Sheet
    val targetApp = selectedApp
    if (targetApp != null) {
        ModalBottomSheet(
            onDismissRequest = { selectedApp = null },
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
            containerColor = c.surface,
            contentColor = c.textPrimary,
            shape = RoundedCornerShape(topStart = 24.dp, topEnd = 24.dp),
        ) {
            val forwarding = settings.shouldForwardPackage(targetApp.packageName)
            val hasOverrides = settings.hasCustomAppOverrides(targetApp.packageName)

            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .navigationBarsPadding()
                    .padding(horizontal = 20.dp, vertical = 6.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    AppIconAvatar(packageName = targetApp.packageName, label = targetApp.label, size = 46.dp)
                    Spacer(Modifier.width(12.dp))
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = targetApp.label,
                            style = MaterialTheme.typography.titleLarge,
                            color = c.textPrimary,
                        )
                        Text(
                            text = targetApp.packageName,
                            style = MaterialTheme.typography.labelMedium.copy(fontFamily = FontFamily.Monospace),
                            color = c.textMuted,
                        )
                    }
                }

                // Notification Forwarding toggle
                PulseCard(containerColor = c.surfaceSubtle, cornerRadius = 16.dp, contentPadding = 12.dp) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("알림 센서 전달", style = MaterialTheme.typography.titleSmall, color = c.textPrimary)
                            Text(
                                text = if (forwarding) "이 앱의 알림을 agy-pulse로 전달합니다" else "이 앱의 알림을 무시합니다",
                                style = MaterialTheme.typography.labelSmall,
                                color = c.textSecondary,
                            )
                        }
                        PulseSwitch(
                            checked = forwarding,
                            onCheckedChange = { onTogglePackage(targetApp.packageName) },
                            accentColor = c.accent,
                        )
                    }
                }

                HorizontalDivider(color = c.border)

                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(
                        text = "앱별 행동 · 도구 지시 보안",
                        style = MaterialTheme.typography.titleSmall,
                        color = c.textPrimary,
                    )
                    ActionPermissionKeys.ALL.forEach { actionKey ->
                        val mode = settings.perAppPolicy(targetApp.packageName, actionKey)
                        val globalAllowed = settings.isGlobalActionAllowed(actionKey)
                        val decision = settings.evaluateActionPolicy(actionKey, targetApp.packageName)

                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(
                                        imageVector = actionIconFor(actionKey),
                                        contentDescription = null,
                                        tint = if (decision.allowed) c.emerald else c.textMuted,
                                        modifier = Modifier.size(17.dp),
                                    )
                                    Spacer(Modifier.width(7.dp))
                                    Text(
                                        text = ActionPermissionKeys.fullTitle(actionKey),
                                        style = MaterialTheme.typography.bodyMedium,
                                        fontWeight = FontWeight.SemiBold,
                                        color = c.textPrimary,
                                    )
                                }
                                PulseBadge(
                                    text = if (decision.allowed) "실행 가능" else "차단됨",
                                    textColor = if (decision.allowed) c.emerald else c.crimson,
                                    bgColor = if (decision.allowed) c.emeraldSoft else c.crimsonSoft,
                                )
                            }
                            TriStatePolicySelector(
                                selected = mode,
                                globalAllowed = globalAllowed,
                                onSelect = { nextMode ->
                                    onSetPerAppAction(targetApp.packageName, actionKey, nextMode)
                                },
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                    }
                }

                if (hasOverrides) {
                    OutlinedButton(
                        onClick = { onClearPerAppActions(targetApp.packageName) },
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(13.dp),
                        border = BorderStroke(1.dp, c.borderStrong),
                    ) {
                        Text("이 앱의 모든 예외 초기화 (전역 따름)", color = c.textSecondary)
                    }
                }

                Spacer(Modifier.height(10.dp))
            }
        }
    }
}

@Composable
private fun SelectablePill(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    val c = PulseThemeColors
    Surface(
        color = if (selected) c.accentSoft else c.surface,
        shape = RoundedCornerShape(999.dp),
        border = BorderStroke(1.dp, if (selected) c.accentBorder else c.border),
        modifier = Modifier
            .clip(RoundedCornerShape(999.dp))
            .clickable(onClick = onClick),
    ) {
        Text(
            text = label,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
            style = MaterialTheme.typography.labelMedium,
            color = if (selected) c.accent else c.textSecondary,
            fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
        )
    }
}
