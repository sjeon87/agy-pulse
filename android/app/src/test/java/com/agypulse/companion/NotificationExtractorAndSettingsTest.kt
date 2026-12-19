package com.agypulse.companion

import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.data.PackageFilterMode
import com.agypulse.companion.protocol.NotificationExtractor
import com.agypulse.companion.protocol.NotificationMessageItem
import com.agypulse.companion.protocol.NotificationPayload
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class NotificationExtractorAndSettingsTest {

    @Test
    fun dedupeKeyDistinguishesNewChatMessagesUnderSameNotificationKey() {
        val msg1 = NotificationPayload(
            key = "0|com.kakao.talk|1|null|100",
            packageName = "com.kakao.talk",
            appName = "카카오톡",
            title = "홍길동",
            text = "첫 번째 메시지",
            messages = listOf(NotificationMessageItem("홍길동", "첫 번째 메시지", 1797660001000L)),
            postTimeMs = 1797660001000L,
        )
        val msg1Duplicate = msg1.copy()
        val msg2SameRoom = msg1.copy(
            text = "두 번째 메시지",
            messages = listOf(NotificationMessageItem("홍길동", "두 번째 메시지", 1797660005000L)),
            postTimeMs = 1797660005000L,
        )

        val k1 = NotificationExtractor.buildDedupeKey(msg1)
        val k1Dup = NotificationExtractor.buildDedupeKey(msg1Duplicate)
        val k2 = NotificationExtractor.buildDedupeKey(msg2SameRoom)

        assertEquals(k1, k1Dup)
        assertNotEquals(k1, k2)
    }

    @Test
    fun packageFilterRespectsBlocklistAllowlistAndSelfExclusion() {
        val blockSettings = BridgeSettings(
            filterMode = PackageFilterMode.BLOCKLIST,
            filteredPackages = setOf("com.android.systemui"),
        )
        assertTrue(blockSettings.shouldForwardPackage("com.kakao.talk"))
        assertFalse(blockSettings.shouldForwardPackage("com.android.systemui"))
        assertFalse(blockSettings.shouldForwardPackage(BridgeSettings.SELF_PACKAGE))

        val allowSettings = BridgeSettings(
            filterMode = PackageFilterMode.ALLOWLIST,
            filteredPackages = setOf("com.kakao.talk", BridgeSettings.SELF_PACKAGE),
        )
        assertTrue(allowSettings.shouldForwardPackage("com.kakao.talk"))
        assertFalse(allowSettings.shouldForwardPackage("com.slack"))
        assertFalse(allowSettings.shouldForwardPackage(BridgeSettings.SELF_PACKAGE))
    }

    @Test
    fun urlNormalizationAndHealthCheckDerivation() {
        val wsTailscale = BridgeSettings(serverUrl = "ws://100.65.97.57:8766/ws")
        assertEquals("ws://100.65.97.57:8766/ws", wsTailscale.normalizedWebSocketUrl())
        assertEquals("http://100.65.97.57:8766/healthz", wsTailscale.healthCheckUrl())

        val bareHost = BridgeSettings(serverUrl = "100.65.97.57:8766")
        assertEquals("ws://100.65.97.57:8766/ws", bareHost.normalizedWebSocketUrl())
        assertEquals("http://100.65.97.57:8766/healthz", bareHost.healthCheckUrl())

        val wssProxy = BridgeSettings(serverUrl = "https://pulse.example.com")
        assertEquals("wss://pulse.example.com/ws", wssProxy.normalizedWebSocketUrl())
        assertEquals("https://pulse.example.com/healthz", wssProxy.healthCheckUrl())
    }
}
