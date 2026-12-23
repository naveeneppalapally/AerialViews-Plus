package com.neilturner.aerialviews.utils

import android.content.ComponentCallbacks2
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test

@Suppress("DEPRECATION")
class PlaybackPressureTest {
    private var now = 0L
    private val advisories = mutableListOf<MemoryAdvisory>()
    private val pressure = PlaybackPressure({ now }, advisories::add)
    private val owner = pressure.Owner()

    private val backend =
        object : DiagnosticsBackend {
            override fun crashes(enabled: Boolean) = Unit

            override fun usage(enabled: Boolean) = Unit
        }

    @BeforeEach
    fun enable() = PlaybackMetrics.reporting.update(true, true, false) { backend }

    @AfterEach
    fun disable() = PlaybackMetrics.reporting.update(true, false, false) { backend }

    @Test
    fun `low callbacks must agree within one authorized period`() {
        owner.playing(true)
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        disable()
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        enable()
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        assertEquals(emptyList<MemoryAdvisory>(), advisories)
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        assertEquals(listOf(MemoryAdvisory.REPEATED_RUNNING_LOW), advisories)
    }

    @Test
    fun `ordinary and inactive callbacks do not imply memory failure`() {
        pressure.systemLowMemory()
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_CRITICAL)
        owner.playing(true)
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_UI_HIDDEN)
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_MODERATE)
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        assertEquals(emptyList<MemoryAdvisory>(), advisories)
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_CRITICAL)
        pressure.systemLowMemory()
        assertEquals(listOf(MemoryAdvisory.RUNNING_CRITICAL, MemoryAdvisory.SYSTEM_LOW_MEMORY), advisories)
    }

    @Test
    fun `low pressure requires corroboration in one active playback interval`() {
        owner.playing(true)
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        now += 60_001
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        owner.playing(false)
        owner.playing(true)
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        assertEquals(emptyList<MemoryAdvisory>(), advisories)
        now += 60_000
        pressure.trim(ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW)
        assertEquals(listOf(MemoryAdvisory.REPEATED_RUNNING_LOW), advisories)
    }

    @Test
    fun `destroyed or repeatedly paused owners cannot remove another view's evidence`() {
        val other = pressure.Owner()
        owner.playing(true)
        other.playing(true)
        repeat(2) { owner.playing(false) }
        pressure.systemLowMemory()
        other.playing(false)
        pressure.systemLowMemory()
        assertEquals(listOf(MemoryAdvisory.SYSTEM_LOW_MEMORY), advisories)
    }
}
