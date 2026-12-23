package com.neilturner.aerialviews.utils

import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotSame
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

class ReportingConsentTest {
    private val gate = PlaybackMetrics.reporting
    private val backend =
        object : DiagnosticsBackend {
            override fun crashes(enabled: Boolean) = Unit

            override fun usage(enabled: Boolean) = Unit
        }

    private fun consent(on: Boolean) = gate.update(true, on, false) { backend }

    @AfterEach
    fun disable() = consent(false)

    @Test
    fun `off-period evidence is local and only a fresh playback failure can recover`() {
        var now = 0L
        val local = PlaybackMetrics()
        val events = mutableListOf<PlaybackTotals>()
        val reporter = IssueReporter({ 0L }) { e -> gate.ifCurrent(e.period) { events.add(e.totals) } }
        consent(false)
        val playback = PlaybackSession({ now }, local)
        now += 500
        playback.failure(player = 1)
        playback.firstFrame(player = 1)
        consent(true)
        reporter.record(PlaybackIssue.VIDEO_PLAYBACK)
        now += 1000
        playback.progressed()
        reporter.record(PlaybackIssue.VIDEO_PREPARATION)
        assertEquals(listOf(PlaybackTotals(), PlaybackTotals()), events)
        assertEquals(1L, local.totals.recoveries)
        assertEquals(1L, local.totals.starts)
        val eligible = PlaybackSession({ now }, local)
        now += 200
        eligible.failure(player = 2)
        now += 250
        eligible.firstFrame(player = 3)
        eligible.progressed()
        reporter.record(PlaybackIssue.YOUTUBE_RESOLUTION)
        assertEquals(PlaybackTotals(1, 450, 1, 1, 250, ConfirmedRecovery.RECREATED_PLAYER), events.last())
    }

    @Test
    fun `same item cannot bridge reporting periods and preference changes do not replenish budget`() {
        consent(true)
        val events = mutableListOf<PlaybackDiagnostic>()
        val reporter = IssueReporter({ 0L }) { e -> gate.ifCurrent(e.period) { events.add(e) } }
        val playback = PlaybackSession({ 0L }, PlaybackMetrics())
        playback.failure(player = 1)
        playback.firstFrame(player = 1)
        reporter.record(PlaybackIssue.VIDEO_PLAYBACK)
        val old = events.single()
        gate.revoke() // immediate, before persistence or SDK callback
        consent(false)
        playback.failure(player = 1)
        consent(true)
        playback.progressed()
        reporter.record(PlaybackIssue.VIDEO_PLAYBACK)
        assertEquals(1, events.size)
        reporter.record(PlaybackIssue.VIDEO_PREPARATION)
        assertEquals(PlaybackTotals(), events.last().totals)
        assertNotSame(old.period, events.last().period)
        gate.ifCurrent(old.period) { events.add(old) }
        assertEquals(2, events.size)
        val same = gate.reportingPeriod
        gate.update(true, true, true) { backend }
        assertEquals(same, gate.reportingPeriod) // unrelated usage toggle preserves crash scope
    }

    @Test
    fun `in-flight callback spanning two enabled periods never moves data to new period`() {
        consent(true)
        val entered = CountDownLatch(1)
        val finish = CountDownLatch(1)
        val blockClock = AtomicBoolean(false)
        val local = PlaybackMetrics()
        val playback =
            PlaybackSession({
                if (blockClock.compareAndSet(true, false)) {
                    entered.countDown()
                    check(finish.await(5, TimeUnit.SECONDS))
                }
                10L
            }, local)
        val pool = Executors.newSingleThreadExecutor()
        try {
            blockClock.set(true)
            val work = pool.submit { playback.failure() }
            check(entered.await(5, TimeUnit.SECONDS))
            consent(false)
            consent(true)
            finish.countDown()
            work.get(5, TimeUnit.SECONDS)
            val events = mutableListOf<PlaybackDiagnostic>()
            IssueReporter({ 0L }, events::add).record(PlaybackIssue.FROZEN_VIDEO)
            assertEquals(PlaybackTotals(), events.single().totals)
            assertEquals(1L, local.totals.failures)
        } finally {
            finish.countDown()
            pool.shutdownNow()
        }
    }

    @Test
    fun `unavailable backend never establishes reportable permission`() {
        val isolated = DiagnosticsGate()
        isolated.update(true, true, false) { error("unavailable") }
        assertNull(isolated.reportingPeriod)
        isolated.update(false, true, true) { backend }
        assertNull(isolated.reportingPeriod)
    }
}
