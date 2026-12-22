package com.agypulse.companion

import com.agypulse.companion.ui.screens.ComposerKeyAction
import com.agypulse.companion.ui.screens.CtrlEnterSendTracker
import org.junit.Assert.assertEquals
import org.junit.Test

class ChatComposerShortcutsTest {

    @Test
    fun ctrlEnter_withSendableContent_sendsOnDownAndConsumesUp() {
        val tracker = CtrlEnterSendTracker()

        assertEquals(
            ComposerKeyAction.SEND_AND_CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )

        assertEquals(
            ComposerKeyAction.CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = false,
                isKeyUp = true,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = false,
            ),
        )
    }

    @Test
    fun ctrlNumPadEnter_withSendableContent_sendsAndConsumes() {
        val tracker = CtrlEnterSendTracker()

        assertEquals(
            ComposerKeyAction.SEND_AND_CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_NUMPAD_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )

        assertEquals(
            ComposerKeyAction.CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_NUMPAD_ENTER,
                isKeyDown = false,
                isKeyUp = true,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = false,
            ),
        )
    }

    @Test
    fun ctrlReleasedBeforeEnter_stillConsumesMatchingEnterKeyUp() {
        val tracker = CtrlEnterSendTracker()

        assertEquals(
            ComposerKeyAction.SEND_AND_CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )

        // Ctrl released first -> Enter KeyUp arrives with isCtrlPressed = false
        assertEquals(
            ComposerKeyAction.CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = false,
                isKeyUp = true,
                repeatCount = 0,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = false,
            ),
        )

        // Subsequent plain Enter works normally (inserts newline)
        assertEquals(
            ComposerKeyAction.NONE,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )
    }

    @Test
    fun ctrlEnter_keyRepeat_consumesWithoutResending() {
        val tracker = CtrlEnterSendTracker()

        assertEquals(
            ComposerKeyAction.SEND_AND_CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )

        assertEquals(
            ComposerKeyAction.CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 1,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )
    }

    @Test
    fun ctrlEnter_whenCannotSend_consumesWithoutInsertingNewlineOrSending() {
        val tracker = CtrlEnterSendTracker()

        assertEquals(
            ComposerKeyAction.CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = false,
            ),
        )

        assertEquals(
            ComposerKeyAction.CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = false,
                isKeyUp = true,
                repeatCount = 0,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = false,
            ),
        )
    }

    @Test
    fun plainEnterAndOtherModifiers_areNotIntercepted() {
        val tracker = CtrlEnterSendTracker()

        // Plain Enter -> newline
        assertEquals(
            ComposerKeyAction.NONE,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )

        // Shift+Enter -> newline
        assertEquals(
            ComposerKeyAction.NONE,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = true,
                canSend = true,
            ),
        )

        // Ctrl+Shift+Enter -> ignored
        assertEquals(
            ComposerKeyAction.NONE,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = true,
                canSend = true,
            ),
        )

        // Ctrl+Alt+Enter -> ignored
        assertEquals(
            ComposerKeyAction.NONE,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = true,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )

        // Ctrl+Meta+Enter -> ignored
        assertEquals(
            ComposerKeyAction.NONE,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = true,
                isShiftPressed = false,
                canSend = true,
            ),
        )

        // Non-Enter key with Ctrl (e.g. Ctrl+A = 29) -> ignored
        assertEquals(
            ComposerKeyAction.NONE,
            tracker.onKeyEvent(
                keyCode = 29,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )
    }

    @Test
    fun reset_clearsPendingKeyUpTracking() {
        val tracker = CtrlEnterSendTracker()

        assertEquals(
            ComposerKeyAction.SEND_AND_CONSUME,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = true,
            ),
        )

        tracker.reset()

        assertEquals(
            ComposerKeyAction.NONE,
            tracker.onKeyEvent(
                keyCode = CtrlEnterSendTracker.KEYCODE_ENTER,
                isKeyDown = false,
                isKeyUp = true,
                repeatCount = 0,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                canSend = false,
            ),
        )
    }
}
