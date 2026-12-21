package com.neilturner.aerialviews.ui.core

import com.neilturner.aerialviews.utils.PlaybackIssue
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

@OptIn(ExperimentalCoroutinesApi::class)
class DynamicLiveWatchdogTest {
    private class LivePlayer(
        private val scope: TestScope,
        var frames: Int? = 1,
        var periodPosition: Long? = null,
    ) {
        private var position = 20_000L
        private var clock = 0L
        var progress = 0
        val stalls = mutableListOf<Long>()
        val diagnostics = mutableListOf<PlaybackIssue>()
        val watchdog =
            PlaybackWatchdog(
                scope.backgroundScope,
                renderedFrames = { frames },
                report = diagnostics::add,
                positionMs = { position },
                nowMs = { clock },
                onStalled = { stalls += clock },
                onProgress = { progress++ },
                isDynamicLive = { true },
                livePeriodPositionMs = { periodPosition },
            )

        fun play() {
            watchdog.update(active = true, buffering = false, playing = true, rendered = true)
            scope.runCurrent()
        }

        fun sample(
            relativeMs: Long,
            rendered: Int?,
            periodMs: Long? = null,
            elapsedMs: Long = clock + 15_000L,
        ) {
            // advanceTimeBy excludes work at the target time. Set the simulated player
            // observations before letting the production watchdog take that sample.
            scope.advanceTimeBy(15_000)
            clock = elapsedMs
            position = relativeMs
            frames = rendered
            periodPosition = periodMs
            scope.runCurrent()
        }
    }

    @Test
    fun `five second live window aliases every sample without hiding a subsequent real freeze`() =
        runTest {
            val p = LivePlayer(this)
            p.play()
            for (elapsed in 15_000L..60_000L step 15_000L) {
                p.sample(20_000L + elapsed % 5_000L, 1 + (elapsed * 30 / 1_000).toInt())
                assertEquals(emptyList<Long>(), p.stalls, "rendering at ${elapsed}ms")
            }
            assertTrue(p.progress > 0, "actual rendering replenishes the consecutive-stall budget")
            repeat(3) { p.sample(20_000L, 1_801) }
            assertEquals(listOf(90_000L), p.stalls)
        }

    @Test
    fun `fixed and sliding windows keep playing with jittered sampling`() =
        runTest {
            for (stepMs in listOf(0L, 4_000L, 5_000L, 7_000L)) {
                val p = LivePlayer(this)
                p.play()
                for (elapsed in listOf(15_280L, 30_823L, 46_005L, 61_670L)) {
                    val windowStart = if (stepMs == 0L) 0L else elapsed / stepMs * stepMs
                    p.sample(20_000L + elapsed - windowStart, 1 + (elapsed * 30 / 1_000).toInt(), elapsedMs = elapsed)
                }
                assertEquals(emptyList<Long>(), p.stalls, "window step ${stepMs}ms")
                p.watchdog.reset()
            }
        }

    @Test
    fun `moving the playlist around a frozen playhead does not count as rendering`() =
        runTest {
            val p = LivePlayer(this, periodPosition = 120_000L)
            p.play()
            // A millisecond of rounding either way is not a new frame or forward playback.
            p.sample(15_000L, 1, 119_999L)
            p.sample(10_000L, 1, 120_001L)
            p.sample(5_000L, 1, 120_000L)
            assertEquals(listOf(30_000L), p.stalls)
            assertEquals(0, p.progress)
        }

    @Test
    fun `forward media time works when a rendered frame count is unavailable or unsupported`() =
        runTest {
            for (counter in listOf(null, 0)) {
                val p = LivePlayer(this, frames = counter, periodPosition = 120_000L)
                p.play()
                for (elapsed in 15_000L..60_000L step 15_000L) {
                    p.sample(20_000L, counter, 120_000L + elapsed)
                    assertEquals(emptyList<Long>(), p.stalls, "counter=$counter")
                }
                assertEquals(emptyList<PlaybackIssue>(), p.diagnostics, "verified media progress is not a frozen decoder")
                p.sample(15_000L, counter, 180_000L)
                p.sample(10_000L, counter, 180_000L)
                assertEquals(listOf(90_000L), p.stalls)
                p.watchdog.reset()
            }

            val unknown = LivePlayer(this, frames = 0) // Neither a supported counter nor a known period.
            unknown.play()
            repeat(3) { unknown.sample(20_000L, 0) }
            assertEquals(emptyList<Long>(), unknown.stalls, "inconclusive evidence cannot prove a stall")
            assertEquals(0, unknown.progress)
            unknown.watchdog.reset()

            val p = LivePlayer(this, frames = 451, periodPosition = 120_000L)
            p.play()
            p.sample(20_000L, 451, 135_000L)
            p.sample(20_000L, null, 150_000L) // Counter unavailable at the exact deadline.
            assertEquals(emptyList<Long>(), p.stalls)
        }

    @Test
    fun `advancing media clock cannot conceal a stopped live video decoder`() =
        runTest {
            val p = LivePlayer(this, frames = 11, periodPosition = 120_000L)
            p.play()
            p.sample(21_000L, 461, 135_000L)
            p.sample(22_000L, 461, 150_000L)
            p.sample(23_000L, 461, 165_000L)
            assertEquals(listOf(45_000L), p.stalls)
            assertEquals(1, p.progress, "audio or timeline progress cannot replenish a frozen decoder's stall budget")
        }

    @Test
    fun `counter replacement seek and pause do not manufacture live progress`() =
        runTest {
            val p = LivePlayer(this, frames = 901)
            p.play()
            p.sample(20_000L, 1)
            assertEquals(0, p.progress, "new decoder's counter is not forward playback")
            p.watchdog.reset() // A seek or a timeline discontinuity starts a new observation.
            p.frames = 901
            p.play()
            p.sample(5_000L, 901)
            assertEquals(0, p.progress, "do not compare with the decoder before the seek")
            p.watchdog.update(active = false, buffering = false, playing = false, rendered = true)
            repeat(3) { p.sample(5_000L, 901) }
            p.play()
            p.sample(5_000L, 1_351)
            assertEquals(emptyList<Long>(), p.stalls)
            assertTrue(p.progress > 0)
        }

    @Test
    fun `live buffering can resume but a permanently buffered decoder still times out`() =
        runTest {
            val p = LivePlayer(this)
            p.watchdog.update(active = true, buffering = true, playing = false, rendered = false)
            runCurrent()
            repeat(3) { p.sample(20_000L, 1) }
            assertEquals(emptyList<Long>(), p.stalls)
            p.play()
            p.sample(20_000L, 451)
            p.sample(20_000L, 901)
            assertEquals(emptyList<Long>(), p.stalls)

            p.watchdog.update(active = true, buffering = true, playing = false, rendered = true)
            runCurrent()
            repeat(4) { p.sample(20_000L, 901) }
            assertEquals(listOf(135_000L), p.stalls)
        }
}
