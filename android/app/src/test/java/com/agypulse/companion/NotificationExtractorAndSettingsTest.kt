package com.agypulse.companion

import com.agypulse.companion.action.QuickActionCandidate
import com.agypulse.companion.action.QuickActionMatch
import com.agypulse.companion.action.QuickActionMatcher
import com.agypulse.companion.data.BridgeSettings
import com.agypulse.companion.data.PackageFilterMode
import com.agypulse.companion.protocol.NotificationActionItem
import com.agypulse.companion.protocol.NotificationExtractor
import com.agypulse.companion.protocol.NotificationMessageItem
import com.agypulse.companion.protocol.NotificationPayload
import com.agypulse.companion.protocol.PulseJson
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

    @Test
    fun quickActionMatcherHandlesExactPartialIndexAmbiguityAndMismatch() {
        val actions = listOf(
            QuickActionCandidate(index = 0, title = "답장", hasIntent = true),
            QuickActionCandidate(index = 1, title = "읽음 표시", hasIntent = true),
            QuickActionCandidate(index = 2, title = "알림 음소거", hasIntent = true),
            QuickActionCandidate(index = 3, title = "알림 삭제", hasIntent = true),
            QuickActionCandidate(index = 4, title = "비활성", hasIntent = false),
        )

        // Exact match (case-insensitive trimmed)
        val m1 = QuickActionMatcher.resolve(actions, " 읽음 표시 ", null) as QuickActionMatch.Matched
        assertEquals(1, m1.candidate.index)

        // Unique partial match
        val m2 = QuickActionMatcher.resolve(actions, "읽음", null) as QuickActionMatch.Matched
        assertEquals(1, m2.candidate.index)

        // Ambiguous partial match ("알림" matches both index 2 & 3) -> INVALID_PARAMS
        val amb = QuickActionMatcher.resolve(actions, "알림", null) as QuickActionMatch.Error
        assertEquals("INVALID_PARAMS", amb.errorCode)

        // Index lookup
        val m3 = QuickActionMatcher.resolve(actions, null, 2) as QuickActionMatch.Matched
        assertEquals("알림 음소거", m3.candidate.title)

        // Index + matching title succeeds, mismatched title fails safely
        val m4 = QuickActionMatcher.resolve(actions, "알림 삭제", 3) as QuickActionMatch.Matched
        assertEquals(3, m4.candidate.index)
        val mismatch = QuickActionMatcher.resolve(actions, "읽음 표시", 3) as QuickActionMatch.Error
        assertEquals("NOT_FOUND", mismatch.errorCode)

        // Out-of-range index & non-executable intent
        val oor = QuickActionMatcher.resolve(actions, null, 99) as QuickActionMatch.Error
        assertEquals("NOT_FOUND", oor.errorCode)
        val noIntent = QuickActionMatcher.resolve(actions, "비활성", null) as QuickActionMatch.Error
        assertEquals("NOT_FOUND", noIntent.errorCode)

        // NotificationPayload serializes action_items alongside actions
        val payload = NotificationPayload(
            key = "k1",
            packageName = "com.kakao.talk",
            appName = "카카오톡",
            title = "홍길동",
            text = "안녕",
            actions = listOf("답장", "읽음 표시"),
            actionItems = listOf(
                NotificationActionItem(0, "답장", hasRemoteInput = true, semanticAction = "reply"),
                NotificationActionItem(1, "읽음 표시", hasRemoteInput = false, semanticAction = "mark_as_read"),
            ),
        )
        val encoded = PulseJson.encodeToString(NotificationPayload.serializer(), payload)
        assertTrue(encoded.contains("\"action_items\""))
        assertTrue(encoded.contains("\"semantic_action\":\"mark_as_read\""))
    }
}
