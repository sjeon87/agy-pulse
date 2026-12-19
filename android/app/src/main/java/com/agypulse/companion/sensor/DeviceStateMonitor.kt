package com.agypulse.companion.sensor

import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import com.agypulse.companion.action.DeviceStatusProvider
import com.agypulse.companion.data.SettingsRepository
import com.agypulse.companion.protocol.DeviceContextSnapshot
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.util.concurrent.atomic.AtomicBoolean

class DeviceStateMonitor(
    private val context: Context,
    private val settingsRepository: SettingsRepository,
    private val onContextChanged: (DeviceContextSnapshot) -> Unit,
    private val onLowBatteryAlert: (batteryPct: Int, payload: kotlinx.serialization.json.JsonObject) -> Unit,
) : DeviceStatusProvider {

    private val appContext = context.applicationContext
    private val started = AtomicBoolean(false)
    private var lowBatteryAlertSent = false
    private var lastPushedSnapshot: DeviceContextSnapshot? = null
    private var lastPushTimeMs: Long = 0L

    private val _snapshot = MutableStateFlow(collectSnapshot())
    val snapshot: StateFlow<DeviceContextSnapshot> = _snapshot.asStateFlow()

    private val stateReceiver = object : BroadcastReceiver() {
        override fun onReceive(ctx: Context?, intent: Intent?) {
            refresh(forcePush = false)
        }
    }

    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            refresh(forcePush = true)
        }

        override fun onLost(network: Network) {
            refresh(forcePush = true)
        }

        override fun onCapabilitiesChanged(network: Network, capabilities: NetworkCapabilities) {
            refresh(forcePush = false)
        }
    }

    fun start() {
        if (!started.compareAndSet(false, true)) return
        val filter = IntentFilter().apply {
            addAction(Intent.ACTION_BATTERY_CHANGED)
            addAction(Intent.ACTION_POWER_CONNECTED)
            addAction(Intent.ACTION_POWER_DISCONNECTED)
            addAction(Intent.ACTION_SCREEN_ON)
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_USER_PRESENT)
            addAction(AudioManager.RINGER_MODE_CHANGED_ACTION)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            appContext.registerReceiver(stateReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("DEPRECATION")
            appContext.registerReceiver(stateReceiver, filter)
        }

        runCatching {
            val cm = appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            cm?.registerDefaultNetworkCallback(networkCallback)
        }
        refresh(forcePush = true)
    }

    fun stop() {
        if (!started.compareAndSet(true, false)) return
        runCatching { appContext.unregisterReceiver(stateReceiver) }
        runCatching {
            val cm = appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            cm?.unregisterNetworkCallback(networkCallback)
        }
    }

    override fun currentSnapshot(): DeviceContextSnapshot {
        val snap = collectSnapshot()
        _snapshot.value = snap
        return snap
    }

    fun refresh(forcePush: Boolean = false) {
        val snap = collectSnapshot()
        _snapshot.value = snap

        // Low battery alert (fires once per discharge cycle)
        val cfg = settingsRepository.current
        if (cfg.batteryAlertEnabled && snap.batteryPct in 1..100) {
            if (!snap.isCharging && snap.batteryPct <= cfg.lowBatteryThreshold) {
                if (!lowBatteryAlertSent) {
                    lowBatteryAlertSent = true
                    onLowBatteryAlert(
                        snap.batteryPct,
                        buildJsonObject {
                            put("title", "배터리 부족 (${snap.batteryPct}%)")
                            put("summary", "배터리가 ${snap.batteryPct}% 남았습니다 (충전 안 됨, 네트워크: ${snap.networkType}).")
                            put("battery_pct", snap.batteryPct)
                            put("is_charging", snap.isCharging)
                            put("network_type", snap.networkType)
                        },
                    )
                }
            } else if (snap.isCharging || snap.batteryPct >= cfg.lowBatteryThreshold + 5) {
                lowBatteryAlertSent = false
            }
        }

        val now = System.currentTimeMillis()
        val prev = lastPushedSnapshot
        val meaningfulChange = prev == null ||
            prev.isCharging != snap.isCharging ||
            prev.networkType != snap.networkType ||
            prev.screenOn != snap.screenOn ||
            prev.ringerMode != snap.ringerMode ||
            prev.notificationListenerConnected != snap.notificationListenerConnected ||
            prev.accessibilityServiceConnected != snap.accessibilityServiceConnected ||
            prev.actionsEnabled != snap.actionsEnabled ||
            kotlin.math.abs(prev.batteryPct - snap.batteryPct) >= 2

        if (forcePush || (meaningfulChange && now - lastPushTimeMs >= 3_000L)) {
            lastPushedSnapshot = snap
            lastPushTimeMs = now
            onContextChanged(snap)
        }
    }

    private fun collectSnapshot(): DeviceContextSnapshot {
        val batteryIntent = runCatching {
            appContext.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        }.getOrNull()

        val level = batteryIntent?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = batteryIntent?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        val pct = if (level >= 0 && scale > 0) ((level * 100f) / scale).toInt().coerceIn(0, 100) else -1
        val status = batteryIntent?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        val isCharging = status == BatteryManager.BATTERY_STATUS_CHARGING ||
            status == BatteryManager.BATTERY_STATUS_FULL
        val plugged = batteryIntent?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0
        val chargeSource = when {
            (plugged and BatteryManager.BATTERY_PLUGGED_AC) != 0 -> "ac"
            (plugged and BatteryManager.BATTERY_PLUGGED_USB) != 0 -> "usb"
            (plugged and BatteryManager.BATTERY_PLUGGED_WIRELESS) != 0 -> "wireless"
            else -> "none"
        }

        val networkType = detectNetworkType()
        val pm = appContext.getSystemService(Context.POWER_SERVICE) as? PowerManager
        val km = appContext.getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
        val am = appContext.getSystemService(Context.AUDIO_SERVICE) as? AudioManager

        val ringerMode = when (am?.ringerMode) {
            AudioManager.RINGER_MODE_NORMAL -> "normal"
            AudioManager.RINGER_MODE_VIBRATE -> "vibrate"
            AudioManager.RINGER_MODE_SILENT -> "silent"
            else -> "unknown"
        }

        return DeviceContextSnapshot(
            batteryPct = pct,
            isCharging = isCharging,
            chargeSource = chargeSource,
            networkType = networkType,
            screenOn = pm?.isInteractive ?: true,
            deviceLocked = km?.isKeyguardLocked ?: false,
            ringerMode = ringerMode,
            notificationListenerConnected = PulseNotificationListener.isConnected(),
            accessibilityServiceConnected = PulseAccessibilityService.isConnected(),
            foregroundPackage = PulseAccessibilityService.activeForegroundPackage().orEmpty(),
            actionsEnabled = settingsRepository.current.allowRemoteActions,
            activeNotificationCount = PulseNotificationListener.activeNotificationCount(),
        )
    }

    private fun detectNetworkType(): String {
        val cm = appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return "none"
        val active = cm.activeNetwork ?: return "none"
        val caps = cm.getNetworkCapabilities(active) ?: return "none"
        val base = when {
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
            else -> "other"
        }
        return if (caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) "$base+vpn" else base
    }
}
