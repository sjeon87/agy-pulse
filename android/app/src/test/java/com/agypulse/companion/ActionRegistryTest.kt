package com.agypulse.companion

import com.agypulse.companion.action.ActionExecutionContext
import com.agypulse.companion.action.ActionRegistry
import com.agypulse.companion.action.ActionResult
import com.agypulse.companion.action.DeviceStatusProvider
import com.agypulse.companion.action.MatchedUiNode
import com.agypulse.companion.action.NotificationController
import com.agypulse.companion.action.ScreenInteractionController
import com.agypulse.companion.action.ScreenMetrics
import com.agypulse.companion.action.TouchPoint
import com.agypulse.companion.data.ActionPermissionKeys
import com.agypulse.companion.data.ActionPolicyMode
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.data.PackageFilterMode
import com.agypulse.companion.protocol.DeviceContextSnapshot
import com.agypulse.companion.protocol.IncomingCommand
import com.agypulse.companion.protocol.NotificationPayload
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ActionRegistryTest {

    private class FakeNotifications(var connected: Boolean = true) : NotificationController {
        data class QuickActionCall(val key: String, val title: String?, val index: Int?, val text: String?)

        val replied = mutableListOf<Pair<String, String>>()
        val quickActions = mutableListOf<QuickActionCall>()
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

        override fun invokeNotificationAction(
            key: String,
            actionTitle: String?,
            actionIndex: Int?,
            text: String?,
        ): ActionResult {
            if (key !in activeByKey) return ActionResult.Failure("NOT_FOUND", "missing")
            quickActions.add(QuickActionCall(key, actionTitle, actionIndex, text))
            return ActionResult.Success(
                buildJsonObject {
                    put("executed", true)
                    put("action_title", actionTitle.orEmpty())
                    if (actionIndex != null) put("action_index", actionIndex)
                },
            )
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

    private class FakeScreenController(
        var connected: Boolean = true,
        var visiblePackages: List<String> = listOf("com.kakao.talk"),
        var metrics: ScreenMetrics = ScreenMetrics(1080, 2400, 420, 0),
    ) : ScreenInteractionController {
        data class TapCall(val x: Float, val y: Float, val durationMs: Long, val count: Int)
        data class SwipeCall(val points: List<TouchPoint>, val durationMs: Long, val holdStartMs: Long)
        data class InputCall(
            val text: String,
            val clear: Boolean,
            val append: Boolean,
            val submit: Boolean,
            val viewId: String?,
            val x: Float?,
            val y: Float?,
        )

        val taps = mutableListOf<TapCall>()
        val swipes = mutableListOf<SwipeCall>()
        val inputs = mutableListOf<InputCall>()
        val keys = mutableListOf<String>()
        val launched = mutableListOf<String>()
        var lastCaptureFormat: String? = null
        var lastCaptureMaxDim: Int? = null
        var lastTreeInteractiveOnly: Boolean? = null

        override fun isAccessibilityConnected(): Boolean = connected
        override fun activeForegroundPackage(): String? = visiblePackages.firstOrNull()
        override fun visibleApplicationPackages(): List<String> = if (connected) visiblePackages else emptyList()
        override fun screenMetrics(): ScreenMetrics = metrics

        override suspend fun captureScreen(
            format: String,
            quality: Int,
            maxDimension: Int,
            displayId: Int,
        ): ActionResult {
            lastCaptureFormat = format
            lastCaptureMaxDim = maxDimension
            return ActionResult.Success(
                buildJsonObject {
                    put("format", format)
                    put("screen_width", metrics.width)
                    put("screen_height", metrics.height)
                    put("image_base64", "ZmFrZQ==")
                },
            )
        }

        override suspend fun dumpUiTree(
            interactiveOnly: Boolean,
            includeInvisible: Boolean,
            maxDepth: Int,
            maxNodes: Int,
            query: String?,
            allWindows: Boolean,
        ): ActionResult {
            lastTreeInteractiveOnly = interactiveOnly
            return ActionResult.Success(
                buildJsonObject {
                    put("foreground_package", activeForegroundPackage().orEmpty())
                    put("node_count", 2)
                },
            )
        }

        override suspend fun findNode(
            text: String?,
            contentDesc: String?,
            viewId: String?,
            occurrence: Int,
        ): MatchedUiNode? {
            if (text == "보내기" || viewId == "send_btn") {
                return MatchedUiNode(
                    className = "Button",
                    viewId = "com.kakao.talk:id/send_btn",
                    text = "보내기",
                    contentDesc = "",
                    left = 900,
                    top = 2100,
                    right = 1040,
                    bottom = 2200,
                )
            }
            return null
        }

        override suspend fun tap(x: Float, y: Float, durationMs: Long, count: Int): ActionResult {
            taps.add(TapCall(x, y, durationMs, count))
            return ActionResult.Success(
                buildJsonObject {
                    put("tapped", true)
                    put("x", x.toInt())
                    put("y", y.toInt())
                    put("duration_ms", durationMs)
                    put("count", count)
                },
            )
        }

        override suspend fun swipe(
            points: List<TouchPoint>,
            durationMs: Long,
            holdStartMs: Long,
        ): ActionResult {
            swipes.add(SwipeCall(points, durationMs, holdStartMs))
            return ActionResult.Success(
                buildJsonObject {
                    put("swiped", true)
                    put("point_count", points.size)
                    put("hold_start_ms", holdStartMs)
                },
            )
        }

        override suspend fun inputText(
            text: String,
            clear: Boolean,
            append: Boolean,
            submit: Boolean,
            viewId: String?,
            textMatch: String?,
            hint: String?,
            x: Float?,
            y: Float?,
        ): ActionResult {
            inputs.add(InputCall(text, clear, append, submit, viewId, x, y))
            return ActionResult.Success(
                buildJsonObject {
                    put("input_applied", true)
                    put("length", text.length)
                    put("submitted", submit)
                },
            )
        }

        override suspend fun performGlobalKey(key: String): ActionResult {
            keys.add(key)
            return ActionResult.Success(buildJsonObject { put("key", key); put("performed", true) })
        }

        override fun resolveLaunchPackage(packageName: String?, appName: String?): String? {
            if (!packageName.isNullOrBlank()) return packageName.trim()
            return when (appName?.trim()) {
                "카카오톡" -> "com.kakao.talk"
                "토스" -> "viva.republica.toss"
                else -> null
            }
        }

        override suspend fun launchApp(packageName: String): ActionResult {
            launched.add(packageName)
            return ActionResult.Success(buildJsonObject { put("launched", true); put("package_name", packageName) })
        }
    }

    private fun makeContext(
        settings: BridgeSettings,
        listenerConnected: Boolean = true,
        screen: FakeScreenController = FakeScreenController(),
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
                    accessibilityServiceConnected = screen.connected,
                    foregroundPackage = screen.activeForegroundPackage().orEmpty(),
                    actionsEnabled = settings.allowRemoteActions,
                )
            },
            notifications = fakeNotifs,
            screen = screen,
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
        assertFalse(ap["action"]!!.jsonPrimitive.boolean)
        assertFalse(ap["dismiss"]!!.jsonPrimitive.boolean)
        assertFalse(ap["open"]!!.jsonPrimitive.boolean)
        val nf = obj["notification_filter"]!!.jsonObject
        assertEquals("blocklist", nf["mode"]!!.jsonPrimitive.content)
        assertEquals(BridgeSettings.DEFAULT_BLOCKED_PACKAGES.size, nf["package_count"]!!.jsonPrimitive.int)
        assertTrue(nf["ignore_ongoing"]!!.jsonPrimitive.boolean)
        assertTrue(nf["ignore_group_summary"]!!.jsonPrimitive.boolean)

        val allowSettings = settings.copy(
            filterMode = PackageFilterMode.ALLOWLIST,
            filteredPackages = setOf("viva.republica.toss", "com.kakao.talk"),
        )
        val (allowCtx, _) = makeContext(allowSettings)
        val allowStatus = registry.dispatch(
            IncomingCommand("c1b", "device.status", buildJsonObject {}, 5000),
            allowCtx,
        )
        assertTrue(allowStatus is ActionResult.Success)
        val allowNf = (allowStatus as ActionResult.Success).data.jsonObject["notification_filter"]!!.jsonObject
        assertEquals("allowlist", allowNf["mode"]!!.jsonPrimitive.content)
        assertEquals(2, allowNf["package_count"]!!.jsonPrimitive.int)
        assertEquals(
            listOf("com.kakao.talk", "viva.republica.toss"),
            allowNf["packages"]!!.jsonArray.map { it.jsonPrimitive.content },
        )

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

    @Test
    fun screenReadAndUiControlRespectGlobalPerAppAndSplitScreenPolicies() = runTest {
        val registry = ActionRegistry.defaultRegistry()

        // Default OFF blocks both screen.capture, ui.tree, and ui.tap
        val defaultSettings = BridgeSettings(deviceId = "s25u-test")
        val screen = FakeScreenController(connected = true, visiblePackages = listOf("com.kakao.talk"))
        val (defaultCtx, _) = makeContext(defaultSettings, screen = screen)

        assertEquals(
            "ACTION_DISABLED",
            (registry.dispatch(IncomingCommand("s1", "screen.capture", buildJsonObject {}, 5000), defaultCtx) as ActionResult.Failure).errorCode,
        )
        assertEquals(
            "ACTION_DISABLED",
            (registry.dispatch(IncomingCommand("s2", "ui.tree", buildJsonObject {}, 5000), defaultCtx) as ActionResult.Failure).errorCode,
        )
        assertEquals(
            "ACTION_DISABLED",
            (registry.dispatch(
                IncomingCommand("s3", "ui.tap", buildJsonObject { put("x", 100); put("y", 200) }, 5000),
                defaultCtx,
            ) as ActionResult.Failure).errorCode,
        )

        // Global screen.read ON + Toss per-app DENY -> KakaoTalk allowed, Toss & split-screen(KakaoTalk+Toss) blocked
        val splitSettings = BridgeSettings(deviceId = "s25u-test")
            .withGlobalAction(ActionPermissionKeys.SCREEN_READ, true)
            .withPerAppAction("viva.republica.toss", ActionPermissionKeys.SCREEN_READ, ActionPolicyMode.DENY)

        val (kakaoCtx, _) = makeContext(splitSettings, screen = FakeScreenController(visiblePackages = listOf("com.kakao.talk")))
        assertTrue(
            registry.dispatch(IncomingCommand("s4", "screen.capture", buildJsonObject { put("format", "webp") }, 5000), kakaoCtx) is ActionResult.Success,
        )

        val (splitCtx, _) = makeContext(
            splitSettings,
            screen = FakeScreenController(visiblePackages = listOf("com.kakao.talk", "viva.republica.toss")),
        )
        assertEquals(
            "ACTION_DISABLED",
            (registry.dispatch(IncomingCommand("s5", "screen.capture", buildJsonObject {}, 5000), splitCtx) as ActionResult.Failure).errorCode,
        )

        // Global screen.read OFF + KakaoTalk ALLOW + unknown foreground (lock screen) -> fail-closed ACTION_DISABLED
        val appOnlySettings = BridgeSettings(deviceId = "s25u-test")
            .withGlobalAction(ActionPermissionKeys.SCREEN_READ, false)
            .withPerAppAction("com.kakao.talk", ActionPermissionKeys.SCREEN_READ, ActionPolicyMode.ALLOW)
        val (lockScreenCtx, _) = makeContext(
            appOnlySettings,
            screen = FakeScreenController(connected = true, visiblePackages = emptyList()),
        )
        assertEquals(
            "ACTION_DISABLED",
            (registry.dispatch(IncomingCommand("s6", "screen.capture", buildJsonObject {}, 5000), lockScreenCtx) as ActionResult.Failure).errorCode,
        )

        // Global screen.read ON + accessibility disconnected -> PERMISSION_DENIED
        val (noAccCtx, _) = makeContext(
            splitSettings,
            screen = FakeScreenController(connected = false),
        )
        assertEquals(
            "PERMISSION_DENIED",
            (registry.dispatch(IncomingCommand("s7", "screen.capture", buildJsonObject {}, 5000), noAccCtx) as ActionResult.Failure).errorCode,
        )
    }

    @Test
    fun uiTapSwipeInputKeyAndAppLaunchExecuteWithCoordinateMappingAndValidation() = runTest {
        val registry = ActionRegistry.defaultRegistry()
        val settings = BridgeSettings(deviceId = "s25u-test")
            .withGlobalAction(ActionPermissionKeys.SCREEN_READ, true)
            .withGlobalAction(ActionPermissionKeys.UI_CONTROL, true)
            .withPerAppAction("viva.republica.toss", ActionPermissionKeys.UI_CONTROL, ActionPolicyMode.DENY)

        val screen = FakeScreenController(
            connected = true,
            visiblePackages = listOf("com.kakao.talk"),
            metrics = ScreenMetrics(1080, 2400, 420, 0),
        )
        val (ctx, _) = makeContext(settings, screen = screen)

        // 1. Normalized long-press tap
        val tapNorm = registry.dispatch(
            IncomingCommand(
                "u1",
                "ui.tap",
                buildJsonObject {
                    put("x", 0.5)
                    put("y", 0.25)
                    put("normalized", true)
                    put("long_press", true)
                },
                5000,
            ),
            ctx,
        )
        assertTrue(tapNorm is ActionResult.Success)
        assertEquals(540f, screen.taps.last().x, 0.5f)
        assertEquals(600f, screen.taps.last().y, 0.5f)
        assertEquals(650L, screen.taps.last().durationMs)

        // 2. Reference-image scaled double tap
        val tapScaled = registry.dispatch(
            IncomingCommand(
                "u2",
                "ui.tap",
                buildJsonObject {
                    put("x", 270)
                    put("y", 600)
                    put("ref_width", 540)
                    put("ref_height", 1200)
                    put("count", 2)
                },
                5000,
            ),
            ctx,
        )
        assertTrue(tapScaled is ActionResult.Success)
        assertEquals(540f, screen.taps.last().x, 0.5f)
        assertEquals(1200f, screen.taps.last().y, 0.5f)
        assertEquals(2, screen.taps.last().count)

        // 3. Selector tap ("보내기")
        val tapSel = registry.dispatch(
            IncomingCommand("u3", "ui.tap", buildJsonObject { put("text", "보내기") }, 5000),
            ctx,
        )
        assertTrue(tapSel is ActionResult.Success)
        assertEquals(970f, screen.taps.last().x, 0.5f)
        assertEquals(2150f, screen.taps.last().y, 0.5f)
        assertTrue((tapSel as ActionResult.Success).data.jsonObject.containsKey("matched_node"))

        // 4. Directional swipe shorthand
        val swipeDir = registry.dispatch(
            IncomingCommand("u4", "ui.swipe", buildJsonObject { put("direction", "up"); put("distance", 0.5) }, 5000),
            ctx,
        )
        assertTrue(swipeDir is ActionResult.Success)
        assertEquals(2, screen.swipes.last().points.size)
        assertTrue(screen.swipes.last().points.first().y > screen.swipes.last().points.last().y)

        // 5. Multi-point drag-and-drop with hold_start_ms
        val swipeDrag = registry.dispatch(
            IncomingCommand(
                "u5",
                "ui.swipe",
                buildJsonObject {
                    put(
                        "points",
                        buildJsonArray {
                            add(buildJsonObject { put("x", 100); put("y", 200) })
                            add(buildJsonObject { put("x", 400); put("y", 200) })
                            add(buildJsonObject { put("x", 400); put("y", 800) })
                        },
                    )
                    put("hold_start_ms", 500)
                    put("duration_ms", 450)
                },
                5000,
            ),
            ctx,
        )
        assertTrue(swipeDrag is ActionResult.Success)
        assertEquals(3, screen.swipes.last().points.size)
        assertEquals(500L, screen.swipes.last().holdStartMs)

        // 6. Text input + submit
        val inputRes = registry.dispatch(
            IncomingCommand(
                "u6",
                "ui.input_text",
                buildJsonObject {
                    put("text", "안녕하세요")
                    put("submit", true)
                    put("view_id", "msg_input")
                },
                5000,
            ),
            ctx,
        )
        assertTrue(inputRes is ActionResult.Success)
        assertEquals("안녕하세요", screen.inputs.last().text)
        assertTrue(screen.inputs.last().submit)

        // 7. Global system key
        val keyRes = registry.dispatch(
            IncomingCommand("u7", "device.key", buildJsonObject { put("key", "back") }, 5000),
            ctx,
        )
        assertTrue(keyRes is ActionResult.Success)
        assertEquals(listOf("back"), screen.keys)

        // 8. App launch (allowed app succeeds, per-app DENY banking app is blocked!)
        val launchOk = registry.dispatch(
            IncomingCommand("u8", "app.launch", buildJsonObject { put("app_name", "카카오톡") }, 5000),
            ctx,
        )
        assertTrue(launchOk is ActionResult.Success)
        assertEquals(listOf("com.kakao.talk"), screen.launched)

        val launchDenied = registry.dispatch(
            IncomingCommand("u9", "app.launch", buildJsonObject { put("app_name", "토스") }, 5000),
            ctx,
        )
        assertEquals("ACTION_DISABLED", (launchDenied as ActionResult.Failure).errorCode)
    }

    @Test
    fun notificationQuickActionEnforcesGlobalPerAppPolicyAndValidation() = runTest {
        val registry = ActionRegistry.defaultRegistry()

        // Default OFF blocks notification.action
        val defaultSettings = BridgeSettings(deviceId = "s25u-test")
        val (defaultCtx, _) = makeContext(defaultSettings)
        val blocked = registry.dispatch(
            IncomingCommand(
                "qa1",
                ActionPermissionKeys.ACTION,
                buildJsonObject {
                    put("key", "k_kakao")
                    put("action_title", "읽음 표시")
                },
                5000,
            ),
            defaultCtx,
        )
        assertEquals("ACTION_DISABLED", (blocked as ActionResult.Failure).errorCode)

        // Global ON + Toss DENY -> KakaoTalk allowed by title/index, Toss blocked, missing selector -> INVALID_PARAMS
        val settings = BridgeSettings(deviceId = "s25u-test")
            .withGlobalAction(ActionPermissionKeys.ACTION, true)
            .withPerAppAction("viva.republica.toss", ActionPermissionKeys.ACTION, ActionPolicyMode.DENY)
        val (ctx, fakeNotifs) = makeContext(settings)

        val okTitle = registry.dispatch(
            IncomingCommand(
                "qa2",
                ActionPermissionKeys.ACTION,
                buildJsonObject {
                    put("key", "k_kakao")
                    put("action_title", "읽음 표시")
                },
                5000,
            ),
            ctx,
        )
        assertTrue(okTitle is ActionResult.Success)
        assertEquals("읽음 표시", fakeNotifs.quickActions.last().title)

        val okIndexWithText = registry.dispatch(
            IncomingCommand(
                "qa3",
                ActionPermissionKeys.ACTION,
                buildJsonObject {
                    put("key", "k_slack")
                    put("action_index", 0)
                    put("text", "확인했어요")
                },
                5000,
            ),
            ctx,
        )
        assertTrue(okIndexWithText is ActionResult.Success)
        assertEquals(0, fakeNotifs.quickActions.last().index)
        assertEquals("확인했어요", fakeNotifs.quickActions.last().text)

        val tossDenied = registry.dispatch(
            IncomingCommand(
                "qa4",
                ActionPermissionKeys.ACTION,
                buildJsonObject {
                    put("key", "k_bank")
                    put("action_title", "확인")
                },
                5000,
            ),
            ctx,
        )
        assertEquals("ACTION_DISABLED", (tossDenied as ActionResult.Failure).errorCode)

        val missingSelector = registry.dispatch(
            IncomingCommand(
                "qa5",
                ActionPermissionKeys.ACTION,
                buildJsonObject { put("key", "k_kakao") },
                5000,
            ),
            ctx,
        )
        assertEquals("INVALID_PARAMS", (missingSelector as ActionResult.Failure).errorCode)

        // Global OFF + per-app ALLOW for KakaoTalk only
        val perAppOnly = BridgeSettings(deviceId = "s25u-test")
            .withGlobalAction(ActionPermissionKeys.ACTION, false)
            .withPerAppAction("com.kakao.talk", ActionPermissionKeys.ACTION, ActionPolicyMode.ALLOW)
        val (perAppCtx, _) = makeContext(perAppOnly)
        assertTrue(
            registry.dispatch(
                IncomingCommand(
                    "qa6",
                    ActionPermissionKeys.ACTION,
                    buildJsonObject { put("key", "k_kakao"); put("title", "읽음 표시") },
                    5000,
                ),
                perAppCtx,
            ) is ActionResult.Success,
        )
        assertEquals(
            "ACTION_DISABLED",
            (registry.dispatch(
                IncomingCommand(
                    "qa7",
                    ActionPermissionKeys.ACTION,
                    buildJsonObject { put("key", "k_slack"); put("title", "읽음 표시") },
                    5000,
                ),
                perAppCtx,
            ) as ActionResult.Failure).errorCode,
        )
    }
}
