package com.agypulse.companion.ui.components

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.drawable.BitmapDrawable
import android.util.LruCache
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.automirrored.filled.Reply
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.DeleteSweep
import androidx.compose.material.icons.filled.Screenshot
import androidx.compose.material.icons.filled.Security
import androidx.compose.material.icons.filled.TouchApp
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.agypulse.companion.bridge.ConnectionStatus
import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.data.ActionPolicyMode
import com.agypulse.companion.ui.theme.PulseThemeColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Composable
fun PulseCard(
    modifier: Modifier = Modifier,
    containerColor: Color = PulseThemeColors.surface,
    borderColor: Color = PulseThemeColors.border,
    cornerRadius: Dp = 20.dp,
    onClick: (() -> Unit)? = null,
    contentPadding: Dp = 16.dp,
    content: @Composable ColumnScope.() -> Unit,
) {
    val shape = RoundedCornerShape(cornerRadius)
    Surface(
        modifier = modifier
            .fillMaxWidth()
            .then(if (onClick != null) Modifier.clip(shape).clickable(onClick = onClick) else Modifier),
        color = containerColor,
        shape = shape,
        border = BorderStroke(1.dp, borderColor),
    ) {
        Column(modifier = Modifier.padding(contentPadding), content = content)
    }
}

@Composable
fun PulseBadge(
    text: String,
    textColor: Color,
    bgColor: Color,
    borderColor: Color = Color.Transparent,
    modifier: Modifier = Modifier,
) {
    Surface(
        modifier = modifier,
        color = bgColor,
        shape = RoundedCornerShape(999.dp),
        border = if (borderColor != Color.Transparent) BorderStroke(1.dp, borderColor) else null,
    ) {
        Text(
            text = text,
            modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp),
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            color = textColor,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
fun LiveStatusDot(status: ConnectionStatus, size: Dp = 9.dp) {
    val c = PulseThemeColors
    val dotColor = when (status) {
        ConnectionStatus.CONNECTED -> c.emerald
        ConnectionStatus.CONNECTING, ConnectionStatus.RECONNECTING -> c.amber
        ConnectionStatus.ERROR -> c.crimson
        ConnectionStatus.STOPPED -> c.textMuted
    }

    val pulse = status == ConnectionStatus.CONNECTED ||
        status == ConnectionStatus.CONNECTING ||
        status == ConnectionStatus.RECONNECTING

    Box(modifier = Modifier.size(size * 2), contentAlignment = Alignment.Center) {
        if (pulse) {
            val inf = rememberInfiniteTransition(label = "status_pulse")
            val scale by inf.animateFloat(
                initialValue = 1.0f,
                targetValue = 1.95f,
                animationSpec = infiniteRepeatable(
                    animation = tween(1400),
                    repeatMode = RepeatMode.Restart,
                ),
                label = "halo_scale",
            )
            val alpha by inf.animateFloat(
                initialValue = 0.45f,
                targetValue = 0.0f,
                animationSpec = infiniteRepeatable(
                    animation = tween(1400),
                    repeatMode = RepeatMode.Restart,
                ),
                label = "halo_alpha",
            )
            Box(
                modifier = Modifier
                    .size(size)
                    .scale(scale)
                    .clip(CircleShape)
                    .background(dotColor.copy(alpha = alpha)),
            )
        }
        Box(
            modifier = Modifier
                .size(size)
                .clip(CircleShape)
                .background(dotColor),
        )
    }
}

@Composable
fun PulseSwitch(
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    accentColor: Color = PulseThemeColors.accent,
    enabled: Boolean = true,
) {
    val c = PulseThemeColors
    Switch(
        checked = checked,
        onCheckedChange = onCheckedChange,
        enabled = enabled,
        colors = SwitchDefaults.colors(
            checkedThumbColor = Color.White,
            checkedTrackColor = accentColor,
            checkedBorderColor = accentColor,
            uncheckedThumbColor = c.textSecondary,
            uncheckedTrackColor = c.surfaceElevated,
            uncheckedBorderColor = c.borderStrong,
            disabledCheckedThumbColor = Color.White.copy(alpha = 0.6f),
            disabledCheckedTrackColor = accentColor.copy(alpha = 0.35f),
            disabledCheckedBorderColor = accentColor.copy(alpha = 0.35f),
            disabledUncheckedThumbColor = c.textMuted.copy(alpha = 0.6f),
            disabledUncheckedTrackColor = c.surfaceSubtle,
            disabledUncheckedBorderColor = c.border,
        ),
    )
}

@Composable
fun PulseSectionHeader(
    title: String,
    subtitle: String? = null,
    trailing: (@Composable () -> Unit)? = null,
) {
    val c = PulseThemeColors
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 2.dp, vertical = 2.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = title,
                style = MaterialTheme.typography.titleSmall,
                color = c.textPrimary,
            )
            if (!subtitle.isNullOrBlank()) {
                Text(
                    text = subtitle,
                    style = MaterialTheme.typography.labelMedium,
                    color = c.textMuted,
                )
            }
        }
        trailing?.invoke()
    }
}

fun actionIconFor(actionName: String): ImageVector = when (actionName) {
    ActionPermissionKeys.REPLY -> Icons.AutoMirrored.Filled.Reply
    ActionPermissionKeys.ACTION -> Icons.Default.Bolt
    ActionPermissionKeys.DISMISS -> Icons.Default.DeleteSweep
    ActionPermissionKeys.OPEN -> Icons.AutoMirrored.Filled.OpenInNew
    ActionPermissionKeys.SCREEN_READ -> Icons.Default.Screenshot
    ActionPermissionKeys.UI_CONTROL -> Icons.Default.TouchApp
    else -> Icons.Default.Security
}

@Composable
fun GlobalActionToggleRow(
    actionName: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    compact: Boolean = false,
) {
    val c = PulseThemeColors
    val iconTint = if (checked) c.emerald else c.textMuted
    val iconBg = if (checked) c.emeraldSoft else c.surfaceElevated

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = if (compact) 4.dp else 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Row(
            modifier = Modifier.weight(1f),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                modifier = Modifier
                    .size(if (compact) 34.dp else 38.dp)
                    .clip(RoundedCornerShape(11.dp))
                    .background(iconBg)
                    .border(1.dp, if (checked) c.emeraldBorder else c.border, RoundedCornerShape(11.dp)),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    imageVector = actionIconFor(actionName),
                    contentDescription = null,
                    tint = iconTint,
                    modifier = Modifier.size(18.dp),
                )
            }
            Spacer(Modifier.width(12.dp))
            Column {
                Text(
                    text = ActionPermissionKeys.fullTitle(actionName),
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = c.textPrimary,
                )
                if (!compact) {
                    Text(
                        text = ActionPermissionKeys.description(actionName),
                        style = MaterialTheme.typography.bodySmall,
                        color = c.textSecondary,
                    )
                }
            }
        }
        Spacer(Modifier.width(10.dp))
        PulseSwitch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            accentColor = c.emerald,
        )
    }
}

@Composable
fun TriStatePolicySelector(
    selected: ActionPolicyMode,
    globalAllowed: Boolean,
    onSelect: (ActionPolicyMode) -> Unit,
    modifier: Modifier = Modifier,
) {
    val c = PulseThemeColors
    val options = listOf(
        Triple(ActionPolicyMode.INHERIT, if (globalAllowed) "전역(허용)" else "전역(차단)", c.accent),
        Triple(ActionPolicyMode.ALLOW, "허용", c.emerald),
        Triple(ActionPolicyMode.DENY, "차단", c.crimson),
    )

    Row(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(c.surfaceSubtle)
            .border(1.dp, c.border, RoundedCornerShape(12.dp))
            .padding(3.dp),
        horizontalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        options.forEach { (mode, label, activeTint) ->
            val isSelected = mode == selected
            val bg = when {
                !isSelected -> Color.Transparent
                mode == ActionPolicyMode.ALLOW -> c.emeraldSoft
                mode == ActionPolicyMode.DENY -> c.crimsonSoft
                else -> c.surfaceElevated
            }
            val border = when {
                !isSelected -> Color.Transparent
                mode == ActionPolicyMode.ALLOW -> c.emeraldBorder
                mode == ActionPolicyMode.DENY -> c.crimsonBorder
                else -> c.borderStrong
            }
            val textColor = when {
                !isSelected -> c.textMuted
                mode == ActionPolicyMode.ALLOW -> c.emerald
                mode == ActionPolicyMode.DENY -> c.crimson
                else -> c.textPrimary
            }

            Box(
                modifier = Modifier
                    .weight(1f)
                    .clip(RoundedCornerShape(9.dp))
                    .background(bg)
                    .then(
                        if (border != Color.Transparent) {
                            Modifier.border(1.dp, border, RoundedCornerShape(9.dp))
                        } else {
                            Modifier
                        },
                    )
                    .clickable { onSelect(mode) }
                    .padding(vertical = 8.dp, horizontal = 4.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = label,
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = if (isSelected) FontWeight.Bold else FontWeight.Medium,
                    color = textColor,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

private object AppIconMemoryCache {
    private val cache = LruCache<String, ImageBitmap>(180)
    fun get(pkg: String): ImageBitmap? = cache.get(pkg)
    fun put(pkg: String, bmp: ImageBitmap) {
        cache.put(pkg, bmp)
    }
}

@Composable
fun AppIconAvatar(
    packageName: String,
    label: String,
    size: Dp = 40.dp,
) {
    val context = LocalContext.current
    val c = PulseThemeColors
    var bitmap by remember(packageName) { mutableStateOf(AppIconMemoryCache.get(packageName)) }

    LaunchedEffect(packageName) {
        if (bitmap == null) {
            val loaded = withContext(Dispatchers.IO) {
                runCatching {
                    val drawable = context.packageManager.getApplicationIcon(packageName)
                    val px = 96
                    val rawBmp = if (drawable is BitmapDrawable && drawable.bitmap != null) {
                        Bitmap.createScaledBitmap(drawable.bitmap, px, px, true)
                    } else {
                        val b = Bitmap.createBitmap(px, px, Bitmap.Config.ARGB_8888)
                        val canvas = Canvas(b)
                        drawable.setBounds(0, 0, canvas.width, canvas.height)
                        drawable.draw(canvas)
                        b
                    }
                    rawBmp.asImageBitmap()
                }.getOrNull()
            }
            if (loaded != null) {
                AppIconMemoryCache.put(packageName, loaded)
                bitmap = loaded
            }
        }
    }

    val shape = RoundedCornerShape(12.dp)
    if (bitmap != null) {
        Image(
            bitmap = bitmap!!,
            contentDescription = label,
            modifier = Modifier
                .size(size)
                .clip(shape),
        )
    } else {
        Box(
            modifier = Modifier
                .size(size)
                .clip(shape)
                .background(
                    Brush.linearGradient(
                        listOf(c.accentSoft, c.surfaceElevated),
                    ),
                )
                .border(1.dp, c.border, shape),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                text = label.take(1).uppercase(),
                style = MaterialTheme.typography.titleSmall,
                color = c.accent,
                fontWeight = FontWeight.Bold,
            )
        }
    }
}
