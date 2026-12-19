package com.agypulse.companion

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import com.agypulse.companion.action.ActionExecutionContext
import com.agypulse.companion.action.ActionRegistry
import com.agypulse.companion.bridge.PulseBridgeCoordinator
import com.agypulse.companion.data.SettingsRepository
import com.agypulse.companion.data.db.PulseDatabase
import com.agypulse.companion.sensor.DeviceStateMonitor
import com.agypulse.companion.sensor.PulseNotificationListener

class AgyPulseApp : Application() {

    lateinit var settingsRepository: SettingsRepository
        private set

    lateinit var database: PulseDatabase
        private set

    lateinit var actionRegistry: ActionRegistry
        private set

    lateinit var deviceStateMonitor: DeviceStateMonitor
        private set

    lateinit var bridgeCoordinator: PulseBridgeCoordinator
        private set

    override fun onCreate() {
        super.onCreate()
        createNotificationChannels()

        settingsRepository = SettingsRepository(this)
        database = PulseDatabase.build(this)
        actionRegistry = ActionRegistry.defaultRegistry()

        bridgeCoordinator = PulseBridgeCoordinator(
            settingsRepository = settingsRepository,
            queuedEventDao = database.queuedEventDao(),
            activityLogDao = database.activityLogDao(),
            actionRegistry = actionRegistry,
            actionContextProvider = {
                ActionExecutionContext(
                    settingsProvider = { settingsRepository.current },
                    deviceStatusProvider = deviceStateMonitor,
                    notifications = PulseNotificationListener.liveController,
                )
            },
        )

        deviceStateMonitor = DeviceStateMonitor(
            context = this,
            settingsRepository = settingsRepository,
            onContextChanged = { snap -> bridgeCoordinator.pushContext(snap) },
            onLowBatteryAlert = { pct, payload ->
                bridgeCoordinator.enqueueEvent(
                    kind = "device.battery",
                    dedupeKey = "battery:low:$pct:${System.currentTimeMillis() / 1_800_000L}",
                    priority = "high",
                    data = payload,
                    logTitle = "배터리 부족 ($pct%)",
                    logDetail = "충전 안 됨",
                )
            },
        )

        bridgeCoordinator.updateListenerState(PulseNotificationListener.isConnected())
    }

    fun onNotificationListenerStateChanged(connected: Boolean) {
        bridgeCoordinator.updateListenerState(connected)
        deviceStateMonitor.refresh(forcePush = true)
    }

    private fun createNotificationChannels() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = NotificationChannel(
            BRIDGE_CHANNEL_ID,
            getString(R.string.bridge_channel_name),
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = getString(R.string.bridge_channel_desc)
            setShowBadge(false)
        }
        nm.createNotificationChannel(channel)
    }

    companion object {
        const val BRIDGE_CHANNEL_ID = "agy_pulse_bridge"
    }
}
