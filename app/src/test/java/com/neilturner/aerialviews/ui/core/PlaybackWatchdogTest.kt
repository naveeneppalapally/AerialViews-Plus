package com.neilturner.aerialviews.ui.core

import com.neilturner.aerialviews.utils.PlaybackIssue
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

@OptIn(ExperimentalCoroutinesApi::class)
class PlaybackWatchdogTest {
    private val issues = mutableListOf<PlaybackIssue>()

    @Test
    fun `repeated events do not postpone or duplicate sustained buffering`() =
        runTest {
            val monitor = PlaybackWatchdog(this, report = issues::add)
            repeat(3) {
                monitor.update(active = true, buffering = true, playing = false, rendered = true)
                advanceTimeBy(10_000)
            }
            assertTrue(issues.isEmpty())
            advanceTimeBy(1)
            monitor.update(active = true, buffering = true, playing = false, rendered = true)
            advanceUntilIdle()
            assertEquals(listOf(PlaybackIssue.BUFFERING_30S), issues)
        }

    @Test
    fun `the first frame deadline starts when playing and excludes initial buffering`() =
        runTest {
            val monitor = PlaybackWatchdog(this, report = issues::add)
            monitor.update(active = true, buffering = true, playing = false, rendered = false)
            advanceTimeBy(29_999)
            monitor.update(active = true, buffering = false, playing = true, rendered = false)
            advanceTimeBy(14_999)
            assertTrue(issues.isEmpty())
            advanceTimeBy(2)
            assertEquals(listOf(PlaybackIssue.NO_FIRST_FRAME_15S), issues)
        }

    @Test
    fun `rendering pause suppression and item replacement cancel pending alarms`() =
        runTest {
            val monitor = PlaybackWatchdog(this, report = issues::add)
            monitor.update(true, false, true, false)
            advanceTimeBy(14_999)
            monitor.update(true, false, true, true)
            advanceUntilIdle()
            monitor.update(true, true, false, true)
            advanceTimeBy(29_999)
            monitor.update(false, true, false, true)
            advanceUntilIdle()
            monitor.update(true, false, true, false)
            advanceTimeBy(14_999)
            monitor.reset()
            advanceUntilIdle()
            assertTrue(issues.isEmpty())
        }

    @Test
    fun `frozen output requires an unchanged counter through active playback`() =
        runTest {
            var frames: Int? = null
            val monitor = PlaybackWatchdog(this, { frames }, issues::add)
            monitor.update(true, false, true, true)
            advanceTimeBy(15_001)
            frames = 42
            advanceTimeBy(15_000)
            frames = 43
            advanceTimeBy(15_000)
            assertTrue(issues.isEmpty())
            monitor.update(false, false, false, true)
            advanceTimeBy(30_000)
            monitor.update(true, false, true, true)
            advanceTimeBy(14_999)
            assertTrue(issues.isEmpty())
            advanceTimeBy(2)
            assertEquals(listOf(PlaybackIssue.FROZEN_VIDEO), issues)
            monitor.reset()
        }
}
