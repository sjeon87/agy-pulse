package com.agypulse.companion

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import com.agypulse.companion.action.ActionExecutionContext
import com.agypulse.companion.action.ActionRegistry
import com.agypulse.companion.bridge.ApprovalNotificationHelper
import com.agypulse.companion.bridge.PulseBridgeCoordinator
import com.agypulse.companion.data.SettingsRepository
import com.agypulse.companion.data.db.PulseDatabase
import com.agypulse.companion.sensor.DeviceStateMonitor
import com.agypulse.companion.sensor.PulseAccessibilityService
import com.agypulse.companion.sensor.PulseNotificationListener
import com.agypulse.companion.ui.MainActivity
import java.util.concurrent.atomic.AtomicInteger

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

    private val chatNotifSeq = AtomicInteger(2000)

    override fun onCreate() {
        super.onCreate()
        createNotificationChannels()

        settingsRepository = SettingsRepository(this)
        database = PulseDatabase.build(this)
        actionRegistry = ActionRegistry.defaultRegistry()

        val screenController = PulseAccessibilityService.createLiveController(this)

        bridgeCoordinator = PulseBridgeCoordinator(
            settingsRepository = settingsRepository,
            queuedEventDao = database.queuedEventDao(),
            activityLogDao = database.activityLogDao(),
            chatMessageDao = database.chatMessageDao(),
            chatOutboxDao = database.chatOutboxDao(),
            actionRegistry = actionRegistry,
            actionContextProvider = {
                ActionExecutionContext(
                    settingsProvider = { settingsRepository.current },
                    deviceStatusProvider = deviceStateMonitor,
                    notifications = PulseNotificationListener.liveController,
                    screen = screenController,
                )
            },
            onChatNotification = { title, body ->
                postChatNotification(title, body)
            },
            onApprovalNotification = { frame ->
                ApprovalNotificationHelper.showApprovalNotification(this, frame)
            },
            onCancelApprovalNotification = { approvalId ->
                ApprovalNotificationHelper.cancelApprovalNotification(this, approvalId)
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
        bridgeCoordinator.updateAccessibilityState(PulseAccessibilityService.isConnected())
    }

    fun onNotificationListenerStateChanged(connected: Boolean) {
        bridgeCoordinator.updateListenerState(connected)
        deviceStateMonitor.refresh(forcePush = true)
    }

    fun onAccessibilityServiceStateChanged(connected: Boolean) {
        bridgeCoordinator.updateAccessibilityState(connected)
        deviceStateMonitor.refresh(forcePush = true)
    }

    private fun postChatNotification(title: String, body: String) {
        if (!ApprovalNotificationHelper.hasNotificationPermission(this)) {
            return
        }
        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(MainActivity.EXTRA_OPEN_TAB, MainActivity.TAB_CHAT)
        }
        val pending = PendingIntent.getActivity(
            this,
            200,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notif = NotificationCompat.Builder(this, CHAT_ALERTS_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_pulse_status)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(pending)
            .build()
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(chatNotifSeq.incrementAndGet(), notif)
    }

    private fun createNotificationChannels() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val bridgeChannel = NotificationChannel(
            BRIDGE_CHANNEL_ID,
            getString(R.string.bridge_channel_name),
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = getString(R.string.bridge_channel_desc)
            setShowBadge(false)
        }
        val chatChannel = NotificationChannel(
            CHAT_ALERTS_CHANNEL_ID,
            getString(R.string.chat_channel_name),
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = getString(R.string.chat_channel_desc)
        }
        val approvalChannel = NotificationChannel(
            APPROVAL_ALERTS_CHANNEL_ID,
            getString(R.string.approval_channel_name),
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = getString(R.string.approval_channel_desc)
        }
        nm.createNotificationChannel(bridgeChannel)
        nm.createNotificationChannel(chatChannel)
        nm.createNotificationChannel(approvalChannel)
    }

    companion object {
        const val BRIDGE_CHANNEL_ID = "agy_pulse_bridge"
        const val CHAT_ALERTS_CHANNEL_ID = "agy_pulse_chat_alerts"
        const val APPROVAL_ALERTS_CHANNEL_ID = "agy_pulse_approvals"
    }
}
