package com.agypulse.companion

import com.agypulse.companion.action.ActionExecutionContext
import com.agypulse.companion.action.ActionRegistry
import com.agypulse.companion.action.ActionResult
import com.agypulse.companion.action.DeviceStatusProvider
import com.agypulse.companion.action.NotificationController
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.protocol.DeviceContextSnapshot
import com.agypulse.companion.protocol.IncomingCommand
import com.agypulse.companion.protocol.NotificationPayload
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ActionRegistryTest {

    private class FakeNotifications(var connected: Boolean = true) : NotificationController {
        val replied = mutableListOf<Pair<String, String>>()
        val dismissed = mutableListOf<String>()

        override fun isListenerConnected(): Boolean = connected

        override fun listActiveNotifications(
            packageFilter: String?,
            includeOngoing: Boolean,
        ): List<NotificationPayload> = listOf(
            NotificationPayload(
                key = "k1",
                packageName = "com.kakao.talk",
                appName = "카카오톡",
                title = "홍길동",
                text = "안녕",
                canReply = true,
            ),
        ).filter { packageFilter == null || it.packageName == packageFilter }

        override fun replyToNotification(key: String, text: String): ActionResult {
            replied.add(key to text)
            return ActionResult.Success(buildJsonObject { put("replied", true) })
        }

        override fun dismissNotification(key: String): ActionResult {
            dismissed.add(key)
            return ActionResult.Success(buildJsonObject { put("dismissed", true) })
        }

        override fun openNotification(key: String): ActionResult =
            ActionResult.Success(buildJsonObject { put("opened", true) })
    }

    private fun makeContext(allowActions: Boolean, listenerConnected: Boolean = true): Pair<ActionExecutionContext, FakeNotifications> {
        val fakeNotifs = FakeNotifications(connected = listenerConnected)
        val ctx = ActionExecutionContext(
            settingsProvider = {
                BridgeSettings(
                    deviceId = "s25u-test",
                    deviceName = "Test Phone",
                    allowRemoteActions = allowActions,
                )
            },
            deviceStatusProvider = object : DeviceStatusProvider {
                override fun currentSnapshot() = DeviceContextSnapshot(
                    batteryPct = 73,
                    isCharging = false,
                    networkType = "wifi",
                    notificationListenerConnected = listenerConnected,
                    actionsEnabled = allowActions,
                )
            },
            notifications = fakeNotifs,
        )
        return ctx to fakeNotifs
    }

    @Test
    fun readActionsWorkEvenWhenRemoteActionsDisabled() = runTest {
        val registry = ActionRegistry.defaultRegistry()
        val (ctx, _) = makeContext(allowActions = false)

        val statusRes = registry.dispatch(
            IncomingCommand("c1", "device.status", buildJsonObject {}, 5000),
            ctx,
        )
        assertTrue(statusRes is ActionResult.Success)
        assertEquals(73, (statusRes as ActionResult.Success).data.jsonObject["battery_pct"]!!.jsonPrimitive.int)

        val listRes = registry.dispatch(
            IncomingCommand("c2", "notifications.list", buildJsonObject {}, 5000),
            ctx,
        )
        assertTrue(listRes is ActionResult.Success)
        assertEquals(1, (listRes as ActionResult.Success).data.jsonObject["count"]!!.jsonPrimitive.int)
    }

    @Test
    fun mutatingActionsBlockedWhenRemoteActionsDisabledAndAllowedWhenEnabled() = runTest {
        val registry = ActionRegistry.defaultRegistry()
        val (disabledCtx, _) = makeContext(allowActions = false)

        val blocked = registry.dispatch(
            IncomingCommand(
                "c3",
                "notification.reply",
                buildJsonObject {
                    put("key", "k1")
                    put("text", "확인!")
                },
                5000,
            ),
            disabledCtx,
        )
        assertTrue(blocked is ActionResult.Failure)
        assertEquals("ACTION_DISABLED", (blocked as ActionResult.Failure).errorCode)

        val (enabledCtx, fakeNotifs) = makeContext(allowActions = true)
        val ok = registry.dispatch(
            IncomingCommand(
                "c4",
                "notification.reply",
                buildJsonObject {
                    put("key", "k1")
                    put("text", "확인!")
                },
                5000,
            ),
            enabledCtx,
        )
        assertTrue(ok is ActionResult.Success)
        assertEquals(listOf("k1" to "확인!"), fakeNotifs.replied)
    }

    @Test
    fun unknownActionAndValidationErrorsReturnStandardCodes() = runTest {
        val registry = ActionRegistry.defaultRegistry()
        val (ctx, _) = makeContext(allowActions = true)

        val unknown = registry.dispatch(IncomingCommand("c5", "future.tool", buildJsonObject {}, 5000), ctx)
        assertEquals("UNKNOWN_ACTION", (unknown as ActionResult.Failure).errorCode)

        val badParams = registry.dispatch(
            IncomingCommand("c6", "notification.reply", buildJsonObject { put("key", "k1") }, 5000),
            ctx,
        )
        assertEquals("INVALID_PARAMS", (badParams as ActionResult.Failure).errorCode)

        val (disconnectedCtx, _) = makeContext(allowActions = true, listenerConnected = false)
        val noPerm = registry.dispatch(
            IncomingCommand("c7", "notifications.list", buildJsonObject {}, 5000),
            disconnectedCtx,
        )
        assertEquals("PERMISSION_DENIED", (noPerm as ActionResult.Failure).errorCode)
    }
}
