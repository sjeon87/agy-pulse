package com.agypulse.companion.bridge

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
)
