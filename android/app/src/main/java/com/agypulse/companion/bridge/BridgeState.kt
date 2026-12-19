package com.agypulse.companion.bridge

enum class ConnectionStatus {
    STOPPED,
    CONNECTING,
    CONNECTED,
    RECONNECTING,
    ERROR,
}

data class BridgeRuntimeState(
    val status: ConnectionStatus = ConnectionStatus.STOPPED,
    val sessionId: String = "",
    val serverVersion: String = "",
    val lastError: String = "",
    val lastConnectedAtMs: Long = 0L,
    val reconnectAttempt: Int = 0,
    val listenerConnected: Boolean = false,
)
