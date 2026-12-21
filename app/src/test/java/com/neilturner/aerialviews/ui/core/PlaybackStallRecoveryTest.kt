package com.neilturner.aerialviews.ui.core

import com.neilturner.aerialviews.utils.PlaybackIssue
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

@OptIn(ExperimentalCoroutinesApi::class)
class PlaybackStallRecoveryTest {
    private class Playback(
        scope: TestScope,
    ) {
        var position: Long? = 0
        var frames = 1
        var item = "first"
        val errors = mutableListOf<String>()
        val diagnostics = mutableListOf<PlaybackIssue>()
        val monitor =
            PlaybackWatchdog(
                scope,
                renderedFrames = { frames },
                report = diagnostics::add,
                positionMs = { position },
                nowMs = { scope.testScheduler.currentTime },
                onStalled = { errors += item },
            )

        fun play(firstFrame: Boolean = true) = monitor.update(true, false, true, firstFrame)

        fun buffer() = monitor.update(true, true, false, false)
    }

    @Test
    fun `consecutive stalls are bounded across new players and actual progress replenishes the budget`() =
        runTest {
            val budget = ConsecutivePlaybackFailures(3)
            val stops = mutableListOf<Boolean>()
            var position = 0L

            fun player() =
                PlaybackWatchdog(
                    this,
                    positionMs = { position },
                    nowMs = { testScheduler.currentTime },
                    report = {},
                    onStalled = { stops += budget.recordFailure() },
                    onProgress = budget::reset,
                )

            fun stallNewPlayer() {
                val p = player()
                position = 0
                p.update(true, false, true, true) // A first frame alone is not recovery.
                advanceTimeBy(30_001)
                p.reset(position)
            }

            repeat(2) { stallNewPlayer() }
            val good = player()
            good.update(true, false, true, true)
            runCurrent()
            position = 900
            good.update(false, false, false, true, finalRenderedPosition = position)
            good.reset(position) // Suspend follows ENDED after the loading fade.
            repeat(3) { stallNewPlayer() }
            assertEquals(listOf(false, false, false, false, true), stops)
        }

    @Test
    fun `frozen position triggers the normal error path once even if frames keep arriving`() =
        runTest {
            val p = Playback(this)
            p.play()
            advanceTimeBy(15_000)
            p.frames++
            p.play()
            advanceTimeBy(15_000)
            assertEquals(emptyList<String>(), p.errors)
            runCurrent()
            assertEquals(listOf("first"), p.errors)
            p.buffer()
            advanceTimeBy(120_000)
            assertEquals(listOf("first"), p.errors)
            p.monitor.reset()
        }

    @Test
    fun `slow buffering has its own grace and can recover without a false skip`() =
        runTest {
            val p = Playback(this)
            p.buffer()
            advanceTimeBy(45_000)
            assertEquals(listOf(PlaybackIssue.BUFFERING_30S), p.diagnostics)
            assertEquals(emptyList<String>(), p.errors)
            p.position = 1_000
            p.play()
            repeat(6) {
                p.position = p.position!! + 1_000
                advanceTimeBy(15_000)
                runCurrent()
            }
            assertEquals(emptyList<String>(), p.errors)
            p.monitor.reset()
        }

    @Test
    fun `a source permanently buffering before the first frame can advance`() =
        runTest {
            val p = Playback(this)
            p.buffer()
            advanceTimeBy(59_999)
            assertEquals(emptyList<String>(), p.errors)
            advanceTimeBy(1)
            runCurrent()
            assertEquals(listOf("first"), p.errors)
            assertEquals(listOf(PlaybackIssue.BUFFERING_30S), p.diagnostics)
            p.monitor.reset()
        }

    @Test
    fun `a source alternating between buffering and ready cannot evade recovery forever`() =
        runTest {
            val p = Playback(this)
            repeat(4) {
                p.buffer()
                advanceTimeBy(10_000)
                p.play(firstFrame = false)
                advanceTimeBy(10_000)
            }
            assertEquals(listOf("first"), p.errors)
            p.monitor.reset()
        }

    @Test
    fun `static picture and unknown duration do not cause a skip if position moves`() =
        runTest {
            val p = Playback(this)
            p.play()
            runCurrent()
            repeat(8) {
                p.position = p.position!! + 500
                advanceTimeBy(15_000)
                runCurrent()
            }
            assertEquals(emptyList<String>(), p.errors)
            assertEquals(listOf(PlaybackIssue.FROZEN_VIDEO), p.diagnostics)
            p.monitor.reset()
        }

    @Test
    fun `pause replacement and destruction discard old evidence and a new item gets a fresh deadline`() =
        runTest {
            val p = Playback(this)
            p.play()
            advanceTimeBy(29_999)
            p.monitor.update(false, false, false, true)
            advanceTimeBy(120_000)
            p.play()
            advanceTimeBy(29_999)
            assertEquals(emptyList<String>(), p.errors)
            p.monitor.reset()
            p.item = "second"
            p.play()
            advanceTimeBy(30_001)
            assertEquals(listOf("second"), p.errors)
            p.monitor.reset()
            p.item = "third"
            p.play()
            advanceTimeBy(29_999)
            p.monitor.reset()
            advanceTimeBy(90_000)
            assertEquals(listOf("second"), p.errors)
        }

    @Test
    fun `unavailable or negative position is not proof of a stall`() =
        runTest {
            val p = Playback(this)
            p.position = null
            p.play()
            advanceTimeBy(60_000)
            p.position = -1
            advanceTimeBy(60_000)
            assertEquals(emptyList<String>(), p.errors)
            p.position = 0
            advanceTimeBy(30_001)
            assertEquals(listOf("first"), p.errors)
            p.monitor.reset()
        }
}
