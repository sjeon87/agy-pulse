package com.agypulse.companion.ui.screens

import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.isMetaPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.type

enum class ComposerKeyAction {
    NONE,
    CONSUME,
    SEND_AND_CONSUME,
}

/**
 * Tracks Ctrl+Enter (and Ctrl+NumPadEnter) send shortcuts for the chat composer.
 *
 * Kept framework-free so modifier filtering, key-repeat suppression, release order,
 * and empty-draft behavior can be unit-tested cleanly on the JVM.
 */
class CtrlEnterSendTracker {
    private var pendingKeyUpKeyCode: Int? = null

    fun onKeyEvent(
        keyCode: Int,
        isKeyDown: Boolean,
        isKeyUp: Boolean,
        repeatCount: Int,
        isCtrlPressed: Boolean,
        isAltPressed: Boolean,
        isMetaPressed: Boolean,
        isShiftPressed: Boolean,
        canSend: Boolean,
    ): ComposerKeyAction {
        if (!isEnterKeyCode(keyCode)) {
            return ComposerKeyAction.NONE
        }

        val isCtrlOnly = isCtrlPressed && !isAltPressed && !isMetaPressed && !isShiftPressed

        if (isKeyDown) {
            if (isCtrlOnly) {
                pendingKeyUpKeyCode = keyCode
                return if (repeatCount == 0 && canSend) {
                    ComposerKeyAction.SEND_AND_CONSUME
                } else {
                    ComposerKeyAction.CONSUME
                }
            }
            if (pendingKeyUpKeyCode == keyCode) {
                pendingKeyUpKeyCode = null
            }
            return ComposerKeyAction.NONE
        }

        if (isKeyUp) {
            if (pendingKeyUpKeyCode == keyCode) {
                pendingKeyUpKeyCode = null
                return ComposerKeyAction.CONSUME
            }
            if (isCtrlOnly) {
                return ComposerKeyAction.CONSUME
            }
        }

        return ComposerKeyAction.NONE
    }

    fun onComposeKeyEvent(
        event: KeyEvent,
        canSend: Boolean,
    ): ComposerKeyAction {
        val native = event.nativeKeyEvent
        return onKeyEvent(
            keyCode = native.keyCode,
            isKeyDown = event.type == KeyEventType.KeyDown,
            isKeyUp = event.type == KeyEventType.KeyUp,
            repeatCount = native.repeatCount,
            isCtrlPressed = event.isCtrlPressed,
            isAltPressed = event.isAltPressed,
            isMetaPressed = event.isMetaPressed,
            isShiftPressed = event.isShiftPressed,
            canSend = canSend,
        )
    }

    fun reset() {
        pendingKeyUpKeyCode = null
    }

    companion object {
        // Matches android.view.KeyEvent.KEYCODE_ENTER / KEYCODE_NUMPAD_ENTER
        const val KEYCODE_ENTER = 66
        const val KEYCODE_NUMPAD_ENTER = 160

        fun isEnterKeyCode(keyCode: Int): Boolean =
            keyCode == KEYCODE_ENTER || keyCode == KEYCODE_NUMPAD_ENTER
    }
}
