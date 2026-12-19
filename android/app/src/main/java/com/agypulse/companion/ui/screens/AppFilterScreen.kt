package com.agypulse.companion.ui.screens

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.data.PackageFilterMode
import com.agypulse.companion.ui.InstalledAppInfo

@Composable
fun AppFilterScreen(
    settings: BridgeSettings,
    installedApps: List<InstalledAppInfo>,
    loadingApps: Boolean,
    onSetFilterMode: (PackageFilterMode) -> Unit,
    onTogglePackage: (String) -> Unit,
    onUpdateSettings: ((BridgeSettings) -> BridgeSettings) -> Unit,
) {
    var query by remember { mutableStateOf("") }
    var showSystemApps by remember { mutableStateOf(false) }

    val filtered = remember(installedApps, query, showSystemApps, settings.filteredPackages) {
        val q = query.trim().lowercase()
        installedApps.filter { app ->
            val includeSys = showSystemApps || !app.isSystemApp || app.packageName in settings.filteredPackages
            val matchesQuery = q.isEmpty() ||
                app.label.lowercase().contains(q) ||
                app.packageName.lowercase().contains(q)
            includeSys && matchesQuery
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 16.dp),
    ) {
        Spacer(Modifier.height(4.dp))

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("알림 필터링 모드", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    FilterChip(
                        selected = settings.filterMode == PackageFilterMode.BLOCKLIST,
                        onClick = { onSetFilterMode(PackageFilterMode.BLOCKLIST) },
                        label = { Text("차단 목록 (체크한 앱 제외)") },
                    )
                    FilterChip(
                        selected = settings.filterMode == PackageFilterMode.ALLOWLIST,
                        onClick = { onSetFilterMode(PackageFilterMode.ALLOWLIST) },
                        label = { Text("허용 목록 (체크한 앱만)") },
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("진행 중(Ongoing) 알림 무시", style = MaterialTheme.typography.bodyMedium)
                    Switch(
                        checked = settings.ignoreOngoing,
                        onCheckedChange = { checked -> onUpdateSettings { it.copy(ignoreOngoing = checked) } },
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("그룹 요약(Summary) 알림 무시", style = MaterialTheme.typography.bodyMedium)
                    Switch(
                        checked = settings.ignoreGroupSummary,
                        onCheckedChange = { checked -> onUpdateSettings { it.copy(ignoreGroupSummary = checked) } },
                    )
                }
            }
        }

        Spacer(Modifier.height(10.dp))

        OutlinedTextField(
            value = query,
            onValueChange = { query = it },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            leadingIcon = { Icon(Icons.Default.Search, contentDescription = null) },
            placeholder = { Text("앱 이름 또는 패키지 검색") },
        )

        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(vertical = 4.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "선택됨 ${settings.filteredPackages.size}개 / 표시 ${filtered.size}개",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            FilterChip(
                selected = showSystemApps,
                onClick = { showSystemApps = !showSystemApps },
                label = { Text("시스템 앱 표시") },
            )
        }

        if (loadingApps) {
            LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
        }

        LazyColumn(modifier = Modifier.weight(1f)) {
            items(filtered, key = { it.packageName }) { app ->
                val checked = app.packageName in settings.filteredPackages
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { onTogglePackage(app.packageName) }
                        .padding(vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Checkbox(
                        checked = checked,
                        onCheckedChange = { onTogglePackage(app.packageName) },
                    )
                    Column(modifier = Modifier.weight(1f)) {
                        Text(app.label, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                        Text(
                            app.packageName,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                HorizontalDivider()
            }
        }
    }
}
