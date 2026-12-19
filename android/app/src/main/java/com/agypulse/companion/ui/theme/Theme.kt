package com.agypulse.companion.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

@Immutable
data class PulseColors(
    val isDark: Boolean,
    val bg: Color,
    val surface: Color,
    val surfaceElevated: Color,
    val surfaceSubtle: Color,
    val border: Color,
    val borderStrong: Color,
    val textPrimary: Color,
    val textSecondary: Color,
    val textMuted: Color,
    val accent: Color,
    val accentEnd: Color,
    val accentSoft: Color,
    val accentBorder: Color,
    val emerald: Color,
    val emeraldSoft: Color,
    val emeraldBorder: Color,
    val amber: Color,
    val amberSoft: Color,
    val amberBorder: Color,
    val crimson: Color,
    val crimsonSoft: Color,
    val crimsonBorder: Color,
    val codeBg: Color,
)

private val DarkPulseColors = PulseColors(
    isDark = true,
    bg = Color(0xFF0A0C10),
    surface = Color(0xFF121620),
    surfaceElevated = Color(0xFF191F2E),
    surfaceSubtle = Color(0xFF0F131C),
    border = Color(0xFF22293A),
    borderStrong = Color(0xFF313B52),
    textPrimary = Color(0xFFF3F6FC),
    textSecondary = Color(0xFFA2AEC4),
    textMuted = Color(0xFF6B778F),
    accent = Color(0xFF6B8BFF),
    accentEnd = Color(0xFF38BDF8),
    accentSoft = Color(0xFF18223D),
    accentBorder = Color(0xFF2D4175),
    emerald = Color(0xFF34D399),
    emeraldSoft = Color(0xFF0E2920),
    emeraldBorder = Color(0xFF1B5741),
    amber = Color(0xFFFBBF24),
    amberSoft = Color(0xFF2A210D),
    amberBorder = Color(0xFF5E4718),
    crimson = Color(0xFFFB7185),
    crimsonSoft = Color(0xFF2C131B),
    crimsonBorder = Color(0xFF612436),
    codeBg = Color(0xFF090B10),
)

private val LightPulseColors = PulseColors(
    isDark = false,
    bg = Color(0xFFF4F6FA),
    surface = Color(0xFFFFFFFF),
    surfaceElevated = Color(0xFFEEF2F9),
    surfaceSubtle = Color(0xFFF8FAFD),
    border = Color(0xFFE2E8F2),
    borderStrong = Color(0xFFCBD5E6),
    textPrimary = Color(0xFF0F172A),
    textSecondary = Color(0xFF475569),
    textMuted = Color(0xFF94A3B8),
    accent = Color(0xFF3B5BDB),
    accentEnd = Color(0xFF0EA5E9),
    accentSoft = Color(0xFFEEF2FF),
    accentBorder = Color(0xFFC7D4FE),
    emerald = Color(0xFF059669),
    emeraldSoft = Color(0xFFECFDF5),
    emeraldBorder = Color(0xFFA7F3D0),
    amber = Color(0xFFD97706),
    amberSoft = Color(0xFFFFFBEB),
    amberBorder = Color(0xFFFDE68A),
    crimson = Color(0xFFE11D48),
    crimsonSoft = Color(0xFFFFF1F2),
    crimsonBorder = Color(0xFFFECDD3),
    codeBg = Color(0xFFF1F5F9),
)

val LocalPulseColors = staticCompositionLocalOf { DarkPulseColors }

val PulseThemeColors: PulseColors
    @Composable
    get() = LocalPulseColors.current

private val DarkMaterialScheme = darkColorScheme(
    primary = DarkPulseColors.accent,
    onPrimary = Color(0xFF07122B),
    primaryContainer = DarkPulseColors.accentSoft,
    onPrimaryContainer = Color(0xFFDCE6FF),
    secondary = DarkPulseColors.emerald,
    onSecondary = Color(0xFF042117),
    secondaryContainer = DarkPulseColors.emeraldSoft,
    onSecondaryContainer = Color(0xFFB7F7DE),
    background = DarkPulseColors.bg,
    onBackground = DarkPulseColors.textPrimary,
    surface = DarkPulseColors.surface,
    onSurface = DarkPulseColors.textPrimary,
    surfaceVariant = DarkPulseColors.surfaceElevated,
    onSurfaceVariant = DarkPulseColors.textSecondary,
    outline = DarkPulseColors.borderStrong,
    outlineVariant = DarkPulseColors.border,
    error = DarkPulseColors.crimson,
    onError = Color.White,
    errorContainer = DarkPulseColors.crimsonSoft,
    onErrorContainer = Color(0xFFFFD6DC),
)

private val LightMaterialScheme = lightColorScheme(
    primary = LightPulseColors.accent,
    onPrimary = Color.White,
    primaryContainer = LightPulseColors.accentSoft,
    onPrimaryContainer = Color(0xFF1E3A8A),
    secondary = LightPulseColors.emerald,
    onSecondary = Color.White,
    secondaryContainer = LightPulseColors.emeraldSoft,
    onSecondaryContainer = Color(0xFF065F46),
    background = LightPulseColors.bg,
    onBackground = LightPulseColors.textPrimary,
    surface = LightPulseColors.surface,
    onSurface = LightPulseColors.textPrimary,
    surfaceVariant = LightPulseColors.surfaceElevated,
    onSurfaceVariant = LightPulseColors.textSecondary,
    outline = LightPulseColors.borderStrong,
    outlineVariant = LightPulseColors.border,
    error = LightPulseColors.crimson,
    onError = Color.White,
    errorContainer = LightPulseColors.crimsonSoft,
    onErrorContainer = Color(0xFF9F1239),
)

private val PulseTypography = Typography(
    headlineSmall = TextStyle(
        fontSize = 21.sp,
        lineHeight = 28.sp,
        fontWeight = FontWeight.Bold,
        letterSpacing = (-0.4).sp,
    ),
    titleLarge = TextStyle(
        fontSize = 18.sp,
        lineHeight = 24.sp,
        fontWeight = FontWeight.Bold,
        letterSpacing = (-0.3).sp,
    ),
    titleMedium = TextStyle(
        fontSize = 15.5.sp,
        lineHeight = 22.sp,
        fontWeight = FontWeight.SemiBold,
        letterSpacing = (-0.2).sp,
    ),
    titleSmall = TextStyle(
        fontSize = 14.sp,
        lineHeight = 20.sp,
        fontWeight = FontWeight.SemiBold,
        letterSpacing = (-0.1).sp,
    ),
    bodyMedium = TextStyle(
        fontSize = 14.5.sp,
        lineHeight = 21.sp,
        fontWeight = FontWeight.Normal,
    ),
    bodySmall = TextStyle(
        fontSize = 12.5.sp,
        lineHeight = 18.sp,
        fontWeight = FontWeight.Normal,
    ),
    labelLarge = TextStyle(
        fontSize = 13.sp,
        lineHeight = 18.sp,
        fontWeight = FontWeight.SemiBold,
    ),
    labelMedium = TextStyle(
        fontSize = 11.5.sp,
        lineHeight = 16.sp,
        fontWeight = FontWeight.Medium,
    ),
    labelSmall = TextStyle(
        fontSize = 10.5.sp,
        lineHeight = 14.sp,
        fontWeight = FontWeight.Medium,
    ),
)

@Composable
fun AgyPulseTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    content: @Composable () -> Unit,
) {
    val palette = if (darkTheme) DarkPulseColors else LightPulseColors
    val scheme = if (darkTheme) DarkMaterialScheme else LightMaterialScheme

    CompositionLocalProvider(LocalPulseColors provides palette) {
        MaterialTheme(
            colorScheme = scheme,
            typography = PulseTypography,
            content = content,
        )
    }
}
