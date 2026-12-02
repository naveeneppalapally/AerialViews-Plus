package com.neilturner.aerialviews.ui.helpers

import android.view.KeyEvent
import io.mockk.every
import io.mockk.mockk
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test

class InputHelperTest {
    @BeforeEach
    fun setUp() {
        InputHelper.resetState()
        InputHelper.wakeOnAnyButtonPressProvider = { false }
    }

    @AfterEach
    fun tearDown() {
        InputHelper.wakeOnAnyButtonPressProvider = { false }
    }

    @Test
    fun `KEYCODE_BACK consumes ACTION_DOWN and exits once on ACTION_UP`() {
        val exits = mutableListOf<Boolean>()
        val down = mockKeyEvent(action = KeyEvent.ACTION_DOWN, keyCode = KeyEvent.KEYCODE_BACK)
        val up = mockKeyEvent(action = KeyEvent.ACTION_UP, keyCode = KeyEvent.KEYCODE_BACK)

        val downHandled = InputHelper.handleKeyEvent(down, controller = null) { exits.add(it) }
        assertTrue(downHandled)
        assertTrue(exits.isEmpty())

        val upHandled = InputHelper.handleKeyEvent(up, controller = null) { exits.add(it) }
        assertTrue(upHandled)
        assertEquals(listOf(true), exits)
    }

    @Test
    fun `KEYCODE_BACK still exits on ACTION_UP after repeated ACTION_DOWN`() {
        val exits = mutableListOf<Boolean>()
        val down0 = mockKeyEvent(action = KeyEvent.ACTION_DOWN, keyCode = KeyEvent.KEYCODE_BACK, repeatCount = 0)
        val down1 = mockKeyEvent(action = KeyEvent.ACTION_DOWN, keyCode = KeyEvent.KEYCODE_BACK, repeatCount = 1)
        val up = mockKeyEvent(action = KeyEvent.ACTION_UP, keyCode = KeyEvent.KEYCODE_BACK, repeatCount = 0)

        assertTrue(InputHelper.handleKeyEvent(down0, controller = null) { exits.add(it) })
        assertTrue(InputHelper.handleKeyEvent(down1, controller = null) { exits.add(it) })
        assertTrue(exits.isEmpty())

        assertTrue(InputHelper.handleKeyEvent(up, controller = null) { exits.add(it) })
        assertEquals(listOf(true), exits)
    }

    @Test
    fun `KEYCODE_BACK long press exits once and does not duplicate on ACTION_UP`() {
        val exits = mutableListOf<Boolean>()
        val down0 = mockKeyEvent(action = KeyEvent.ACTION_DOWN, keyCode = KeyEvent.KEYCODE_BACK, repeatCount = 0)
        val longDown =
            mockKeyEvent(
                action = KeyEvent.ACTION_DOWN,
                keyCode = KeyEvent.KEYCODE_BACK,
                repeatCount = 1,
                isLongPress = true,
            )
        val up = mockKeyEvent(action = KeyEvent.ACTION_UP, keyCode = KeyEvent.KEYCODE_BACK)

        assertTrue(InputHelper.handleKeyEvent(down0, controller = null) { exits.add(it) })
        assertTrue(InputHelper.handleKeyEvent(longDown, controller = null) { exits.add(it) })
        assertEquals(listOf(true), exits)

        assertTrue(InputHelper.handleKeyEvent(up, controller = null) { exits.add(it) })
        assertEquals(listOf(true), exits)
    }

    private fun mockKeyEvent(
        action: Int,
        keyCode: Int,
        repeatCount: Int = 0,
        isLongPress: Boolean = false,
        isCanceled: Boolean = false,
    ): KeyEvent {
        val event = mockk<KeyEvent>(relaxed = true)
        every { event.action } returns action
        every { event.keyCode } returns keyCode
        every { event.repeatCount } returns repeatCount
        every { event.isLongPress } returns isLongPress
        every { event.isCanceled } returns isCanceled
        every { event.source } returns 0
        return event
    }
}
