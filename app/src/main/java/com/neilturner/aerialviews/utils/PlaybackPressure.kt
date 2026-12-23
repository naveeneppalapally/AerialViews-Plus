package com.neilturner.aerialviews.utils

import android.content.ComponentCallbacks2

internal enum class MemoryAdvisory : DiagnosticValue { REPEATED_RUNNING_LOW, RUNNING_CRITICAL, SYSTEM_LOW_MEMORY }

// Count currently playing owners without retaining a View, Player, Activity, or device identifier.
// A trim callback is an OS advisory, never evidence of a crash, leak, or OOM.
internal class PlaybackPressure(
    private val nowMs: () -> Long,
    private val report: (MemoryAdvisory) -> Unit,
) {
    private var playing = 0
    private var firstLow: Long? = null

    inner class Owner {
        private var active = false

        fun playing(value: Boolean) =
            synchronized(this@PlaybackPressure) {
                if (active != value) {
                    active = value
                    this@PlaybackPressure.playing += if (value) 1 else -1
                    if (this@PlaybackPressure.playing == 0) firstLow = null
                }
            }
    }

    @Suppress("DEPRECATION")
    fun trim(level: Int) {
        val result =
            synchronized(this) {
                if (playing == 0) return
                when (level) {
                    ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW -> {
                        val now = nowMs()
                        val first = firstLow
                        if (first == null || now - first !in 0L..60_000L) {
                            firstLow = now
                            null
                        } else {
                            firstLow = null
                            MemoryAdvisory.REPEATED_RUNNING_LOW
                        }
                    }

                    ComponentCallbacks2.TRIM_MEMORY_RUNNING_CRITICAL -> {
                        MemoryAdvisory.RUNNING_CRITICAL
                    }

                    else -> {
                        null
                    } // UI hidden, background, running-moderate and unknown levels.
                }
            }
        result?.let(report)
    }

    fun systemLowMemory() {
        if (synchronized(this) { playing > 0 }) report(MemoryAdvisory.SYSTEM_LOW_MEMORY)
    }

    companion object {
        val process =
            PlaybackPressure({ System.nanoTime() / 1_000_000L }) {
                PlaybackIssue.MEMORY_PRESSURE.report(DiagnosticField.MEMORY_PRESSURE to it)
            }
    }
}
