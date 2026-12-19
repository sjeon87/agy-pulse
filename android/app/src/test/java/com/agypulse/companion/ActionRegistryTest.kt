package com.agypulse.companion

import com.agypulse.companion.action.ActionExecutionContext
import com.agypulse.companion.action.ActionRegistry
import com.agypulse.companion.action.ActionResult
import com.agypulse.companion.action.DeviceStatusProvider
import com.agypulse.companion.action.NotificationController
import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.data.ActionPolicyMode
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.protocol.DeviceContextSnapshot
import com.agypulse.companion.protocol.IncomingCommand
import com.agypulse.companion.protocol.NotificationPayload
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ActionRegistryTest {

    private class FakeNotifications(var connected: Boolean = true) : NotificationController {
        val replied = mutableListOf<Pair<String, String>>()
        val dismissed = mutableListOf<String>()
        val opened = mutableListOf<String>()

        private val activeByKey = mapOf(
            "k_kakao" to NotificationPayload(
                key = "k_kakao",
                packageName = "com.kakao.talk",
                appName = "카카오톡",
                title = "홍길동",
                text = "안녕",
                canReply = true,
            ),
            "k_slack" to NotificationPayload(
                key = "k_slack",
                packageName = "com.Slack",
                appName = "Slack",
                title = "#dev",
                text = "배포 완료",
                canReply = true,
            ),
            "k_bank" to NotificationPayload(
                key = "k_bank",
                packageName = "viva.republica.toss",
                appName = "토스",
                title = "입금 알림",
                text = "10,000원",
                canReply = false,
            ),
        )

        override fun isListenerConnected(): Boolean = connected

        override fun listActiveNotifications(
            packageFilter: String?,
            includeOngoing: Boolean,
        ): List<NotificationPayload> = activeByKey.values
            .filter { packageFilter == null || it.packageName == packageFilter }

        override fun resolvePackageForKey(key: String): String? = activeByKey[key]?.packageName

        override fun replyToNotification(key: String, text: String): ActionResult {
            if (key !in activeByKey) return ActionResult.Failure("NOT_FOUND", "missing")
            replied.add(key to text)
            return ActionResult.Success(buildJsonObject { put("replied", true) })
        }

        override fun dismissNotification(key: String): ActionResult {
            if (key !in activeByKey) return ActionResult.Failure("NOT_FOUND", "missing")
            dismissed.add(key)
            return ActionResult.Success(buildJsonObject { put("dismissed", true) })
        }

        override fun openNotification(key: String): ActionResult {
            if (key !in activeByKey) return ActionResult.Failure("NOT_FOUND", "missing")
            opened.add(key)
            return ActionResult.Success(buildJsonObject { put("opened", true) })
        }
    }

    private fun makeContext(
        settings: BridgeSettings,
        listenerConnected: Boolean = true,
    ): Pair<ActionExecutionContext, FakeNotifications> {
        val fakeNotifs = FakeNotifications(connected = listenerConnected)
        val ctx = ActionExecutionContext(
            settingsProvider = { settings },
            deviceStatusProvider = object : DeviceStatusProvider {
                override fun currentSnapshot() = DeviceContextSnapshot(
                    batteryPct = 73,
                    isCharging = false,
                    networkType = "wifi",
                    notificationListenerConnected = listenerConnected,
                    actionsEnabled = settings.allowRemoteActions,
                )
            },
            notifications = fakeNotifs,
        )
        return ctx to fakeNotifs
    }

    @Test
    fun readActionsWorkEvenWhenAllGlobalActionsDisabled() = runTest {
        val registry = ActionRegistry.defaultRegistry()
        val settings = BridgeSettings(deviceId = "s25u-test", deviceName = "Test Phone")
        val (ctx, _) = makeContext(settings)

        val statusRes = registry.dispatch(
            IncomingCommand("c1", "device.status", buildJsonObject {}, 5000),
            ctx,
        )
        assertTrue(statusRes is ActionResult.Success)
        val obj = (statusRes as ActionResult.Success).data.jsonObject
        assertEquals(73, obj["battery_pct"]!!.jsonPrimitive.int)
        val ap = obj["action_policies"]!!.jsonObject
        assertFalse(ap["reply"]!!.jsonPrimitive.boolean)
        assertFalse(ap["dismiss"]!!.jsonPrimitive.boolean)
        assertFalse(ap["open"]!!.jsonPrimitive.boolean)

        val listRes = registry.dispatch(
            IncomingCommand("c2", "notifications.list", buildJsonObject {}, 5000),
            ctx,
        )
        assertTrue(listRes is ActionResult.Success)
        assertEquals(3, (listRes as ActionResult.Success).data.jsonObject["count"]!!.jsonPrimitive.int)
    }

    @Test
    fun separateGlobalActionSwitchesControlReplyDismissOpenIndependently() = runTest {
        val registry = ActionRegistry.defaultRegistry()
        val settings = BridgeSettings(deviceId = "s25u-test")
            .withGlobalAction(ActionPermissionKeys.REPLY, true)
            .withGlobalAction(ActionPermissionKeys.DISMISS, false)
            .withGlobalAction(ActionPermissionKeys.OPEN, false)

        val (ctx, fakeNotifs) = makeContext(settings)

        val replyOk = registry.dispatch(
            IncomingCommand(
                "c1",
                ActionPermissionKeys.REPLY,
                buildJsonObject {
                    put("key", "k_kakao")
                    put("text", "확인!")
                },
                5000,
            ),
            ctx,
        )
        assertTrue(replyOk is ActionResult.Success)
        assertEquals(listOf("k_kakao" to "확인!"), fakeNotifs.replied)

        val dismissDenied = registry.dispatch(
            IncomingCommand("c2", ActionPermissionKeys.DISMISS, buildJsonObject { put("key", "k_kakao") }, 5000),
            ctx,
        )
        assertEquals("ACTION_DISABLED", (dismissDenied as ActionResult.Failure).errorCode)

        val openDenied = registry.dispatch(
            IncomingCommand("c3", ActionPermissionKeys.OPEN, buildJsonObject { put("key", "k_kakao") }, 5000),
            ctx,
        )
        assertEquals("ACTION_DISABLED", (openDenied as ActionResult.Failure).errorCode)
    }

    @Test
    fun perAppAllowAndDenyOverridesGlobalPolicy() = runTest {
        val registry = ActionRegistry.defaultRegistry()
        // Global reply=OFF, dismiss=ON
        // Per-app overrides: KakaoTalk reply=ALLOW, Toss dismiss=DENY
        val settings = BridgeSettings(deviceId = "s25u-test")
            .withGlobalAction(ActionPermissionKeys.REPLY, false)
            .withGlobalAction(ActionPermissionKeys.DISMISS, true)
            .withPerAppAction("com.kakao.talk", ActionPermissionKeys.REPLY, ActionPolicyMode.ALLOW)
            .withPerAppAction("viva.republica.toss", ActionPermissionKeys.DISMISS, ActionPolicyMode.DENY)

        val (ctx, fakeNotifs) = makeContext(settings)

        // KakaoTalk reply succeeds via per-app ALLOW even though global reply is OFF
        val kakaoReply = registry.dispatch(
            IncomingCommand(
                "c1",
                ActionPermissionKeys.REPLY,
                buildJsonObject {
                    put("key", "k_kakao")
                    put("text", "곧 갈게")
                },
                5000,
            ),
            ctx,
        )
        assertTrue(kakaoReply is ActionResult.Success)

        // Slack reply is still blocked by global OFF
        val slackReply = registry.dispatch(
            IncomingCommand(
                "c2",
                ActionPermissionKeys.REPLY,
                buildJsonObject {
                    put("key", "k_slack")
                    put("text", "ok")
                },
                5000,
            ),
            ctx,
        )
        assertEquals("ACTION_DISABLED", (slackReply as ActionResult.Failure).errorCode)

        // Toss dismiss is blocked by per-app DENY even though global dismiss is ON
        val tossDismiss = registry.dispatch(
            IncomingCommand("c3", ActionPermissionKeys.DISMISS, buildJsonObject { put("key", "k_bank") }, 5000),
            ctx,
        )
        assertEquals("ACTION_DISABLED", (tossDismiss as ActionResult.Failure).errorCode)

        // KakaoTalk dismiss succeeds via global ON (INHERIT)
        val kakaoDismiss = registry.dispatch(
            IncomingCommand("c4", ActionPermissionKeys.DISMISS, buildJsonObject { put("key", "k_kakao") }, 5000),
            ctx,
        )
        assertTrue(kakaoDismiss is ActionResult.Success)
        assertEquals(listOf("k_kakao"), fakeNotifs.dismissed)
    }

    @Test
    fun unknownActionAndValidationErrorsReturnStandardCodes() = runTest {
        val registry = ActionRegistry.defaultRegistry()
        val settings = BridgeSettings(deviceId = "s25u-test")
            .withGlobalAction(ActionPermissionKeys.REPLY, true)
        val (ctx, _) = makeContext(settings)

        val unknown = registry.dispatch(IncomingCommand("c5", "future.tool", buildJsonObject {}, 5000), ctx)
        assertEquals("UNKNOWN_ACTION", (unknown as ActionResult.Failure).errorCode)

        val badParams = registry.dispatch(
            IncomingCommand("c6", ActionPermissionKeys.REPLY, buildJsonObject { put("key", "k_kakao") }, 5000),
            ctx,
        )
        assertEquals("INVALID_PARAMS", (badParams as ActionResult.Failure).errorCode)

        val (disconnectedCtx, _) = makeContext(settings, listenerConnected = false)
        val noPerm = registry.dispatch(
            IncomingCommand("c7", "notifications.list", buildJsonObject {}, 5000),
            disconnectedCtx,
        )
        assertEquals("PERMISSION_DENIED", (noPerm as ActionResult.Failure).errorCode)
    }
}
