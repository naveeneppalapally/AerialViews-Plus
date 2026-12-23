package com.neilturner.aerialviews.utils

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Test

class DiagnosticsGateTest {
    private class Backend : DiagnosticsBackend {
        var crash = true // Deliberately simulate a prior installation's persisted SDK override.
        var extra = true
        var rejectUsage = false

        override fun crashes(enabled: Boolean) {
            crash = enabled
        }

        override fun usage(enabled: Boolean) {
            if (rejectUsage && enabled) error("unavailable")
            extra = enabled
        }
    }

    @Test
    fun `cold opt-out and unofficial builds do not initialize SDK even with old overrides`() {
        val sdk = Backend()
        var connections = 0
        var events = 0
        for (official in listOf(false, true)) {
            for (choice in listOf(false, true)) {
                if (official && choice) continue
                val gate = DiagnosticsGate()
                gate.update(official, choice, true) {
                    connections++
                    sdk
                }
                gate.ifEnabled { events++ }
                gate.ifUsageEnabled { events++ }
                assertFalse(gate.crashes)
            }
        }
        assertEquals(0, connections)
        assertEquals(0, events)
    }

    @Test
    fun `choices take effect without double initialization and are reapplied after restart`() {
        val sdk = Backend()
        val gate = DiagnosticsGate()
        var connections = 0
        var events = 0
        var screens = 0

        fun apply(
            crash: Boolean,
            usage: Boolean,
        ) {
            gate.update(true, crash, usage) {
                connections++
                sdk
            }
            gate.ifEnabled { events++ }
            gate.ifUsageEnabled { screens++ }
        }
        apply(true, false)
        assertFalse(sdk.extra)
        apply(true, true)
        apply(false, true)
        assertFalse(sdk.crash)
        assertFalse(sdk.extra)
        DiagnosticsGate().update(true, false, false) {
            connections++
            sdk
        }
        apply(true, false)
        assertEquals(1, connections)
        assertEquals(3, events)
        assertEquals(1, screens)
    }

    @Test
    fun `missing service and failing optional backend do not break playback or suppress crashes`() {
        val gate = DiagnosticsGate()
        var events = 0
        var screens = 0
        gate.update(true, true, false) { error("missing configuration") }
        gate.ifEnabled { events++ }
        assertFalse(gate.crashes)
        val sdk = Backend().apply { rejectUsage = true }
        gate.update(true, true, true) { sdk }
        gate.ifEnabled { events++ }
        gate.ifUsageEnabled { screens++ }
        assertEquals(1, events)
        assertEquals(0, screens)
        assertFalse(sdk.extra)
    }

    @Test
    fun `revocation reaches all SDK controls even if any earlier access throws`() {
        for (broken in 0..2) {
            val tries = mutableListOf<Int>()
            val sdkEnabled = mutableListOf(true, true, true)

            fun control(index: Int): (Boolean) -> Unit =
                { enabled ->
                    tries.add(index)
                    if (index == broken) error("simulated SDK outage")
                    sdkEnabled[index] = enabled
                }
            assertThrows(IllegalStateException::class.java) {
                setUsageCollection(false, control(0), control(1), control(2))
            }
            assertEquals(listOf(0, 1, 2), tries)
            assertEquals(listOf(broken == 0, broken == 1, broken == 2), sdkEnabled)
        }
    }

    @Test
    fun `no metrics are enabled if consent update fails`() {
        var settings = 0
        assertThrows(IllegalStateException::class.java) {
            setUsageCollection(true, { error("consent unavailable") }, { settings++ }, { settings++ })
        }
        assertEquals(0, settings)
    }

    @Test
    fun `failed build identification does not lose the SDK revocation handle`() {
        val crashAttempts = mutableListOf<Boolean>()
        val sink =
            object : DiagnosticsBackend {
                override fun crashes(enabled: Boolean) {
                    crashAttempts.add(enabled)
                    if (enabled) error("build metadata unavailable")
                }

                override fun usage(enabled: Boolean) = Unit
            }
        var connects = 0
        val gate = DiagnosticsGate()
        gate.update(true, true, false) {
            connects++
            sink
        }
        gate.update(true, false, false) {
            connects++
            sink
        }
        assertFalse(gate.crashes)
        assertEquals(1, connects)
        assertEquals(listOf(true, false, false), crashAttempts)
    }
}
