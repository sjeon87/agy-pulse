package com.agypulse.companion.bridge

import com.agypulse.companion.protocol.QuietHoursModes

enum class ConnectionStatus {
    STOPPED,
    CONNECTING,
    CONNECTED,
    RECONNECTING,
    ERROR,
}

data class TypingIndicatorState(
    val active: Boolean = false,
    val label: String = "",
    val cancelling: Boolean = false,
)

data class DaemonQuietHoursState(
    val synced: Boolean = false,
    val enabled: Boolean = false,
    val start: String = "23:00",
    val end: String = "07:30",
    val mode: String = QuietHoursModes.DIGEST,
    val timezone: String = "Asia/Seoul",
    val activeNow: Boolean = false,
    val saving: Boolean = false,
    val lastError: String = "",
)

data class BridgeRuntimeState(
    val status: ConnectionStatus = ConnectionStatus.STOPPED,
    val sessionId: String = "",
    val serverVersion: String = "",
    val lastError: String = "",
    val lastConnectedAtMs: Long = 0L,
    val lastChatSyncRequestedAtMs: Long = 0L,
    val reconnectAttempt: Int = 0,
    val listenerConnected: Boolean = false,
    val accessibilityConnected: Boolean = false,
    val typing: TypingIndicatorState = TypingIndicatorState(),
    val quietHours: DaemonQuietHoursState = DaemonQuietHoursState(),
)
