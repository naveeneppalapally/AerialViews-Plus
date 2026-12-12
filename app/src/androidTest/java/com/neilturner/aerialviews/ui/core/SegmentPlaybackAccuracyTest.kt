package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.core.net.toUri
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.preference.PreferenceManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import com.neilturner.aerialviews.providers.curated.CuratedDatabase
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.StreamingCatalogFixtures
import com.neilturner.aerialviews.providers.curated.YouTubeCatalog
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.Collections
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.math.abs

@RunWith(AndroidJUnit4::class)
class SegmentPlaybackAccuracyTest {
    private lateinit var context: Context
    private lateinit var fixtureFile: File

    @Before
    fun setUp() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        context = instrumentation.targetContext
        fixtureFile =
            LocalRangeMediaServer.copyTestAsset(
                testContext = instrumentation.context,
                targetDir = File(context.cacheDir, "segment-accuracy-fixtures"),
                assetName = "curation-boundary-fixture.mp4",
            )
    }

    @After
    fun tearDown() {
        fixtureFile.delete()
    }

    @Test
    fun adjacentNonOverlappingSegmentsInSameVideoPlayWithinStrictBounds() {
        // Two adjacent 90s segments inside the 184s fixture: [2s..92s] and [92s..182s].
        playAndVerifyBounds(
            segmentId = "SYNTHETIC_ADJ_1",
            startMs = 2_000L,
            endMs = 92_000L,
            seekOffsetMs = 45_000L,
        )
        playAndVerifyBounds(
            segmentId = "SYNTHETIC_ADJ_2",
            startMs = 92_000L,
            endMs = 182_000L,
            seekOffsetMs = 45_000L,
        )
    }

    @Test
    fun shortRemainingSegmentWindowEndsCleanlyWithoutOutroLeakage() {
        playAndVerifyBounds(
            segmentId = "SYNTHETIC_SHORT_TAIL",
            startMs = 179_000L,
            endMs = 183_000L,
            seekOffsetMs = null,
        )
    }

    @Test
    fun catalogRejectsOverlappingAndInvalidSegmentBoundsWhileAcceptingAdjacent() {
        val adjacentRows =
            listOf(
                StreamingCatalogFixtures.row(videoId = "SEGADJ12345", start = 0L, end = 180_000L),
                StreamingCatalogFixtures.row(videoId = "SEGADJ12345", start = 180_000L, end = 360_000L),
            )
        val adjacentCatalog = YouTubeCatalog.parse(JSONArray(adjacentRows).toString().toByteArray())
        assertEquals(2, adjacentCatalog.segments.size)
        assertEquals(1, adjacentCatalog.sources.size)

        val overlappingRows =
            listOf(
                StreamingCatalogFixtures.row(videoId = "SEGOVL12345", start = 0L, end = 180_000L),
                StreamingCatalogFixtures.row(videoId = "SEGOVL12345", start = 179_999L, end = 360_000L),
            )
        assertThrows(IllegalArgumentException::class.java) {
            YouTubeCatalog.parse(JSONArray(overlappingRows).toString().toByteArray())
        }

        val invalidBounds =
            listOf(
                StreamingCatalogFixtures.row(videoId = "SEGINV12345", start = -1L, end = 180_000L),
                StreamingCatalogFixtures.row(videoId = "SEGINV12345", start = 200_000L, end = 200_000L),
                StreamingCatalogFixtures.row(videoId = "SEGINV12345", start = 200_000L, end = 100_000L),
                StreamingCatalogFixtures.row(videoId = "SEGINV12345", start = 0L, end = 179_999L),
            )
        invalidBounds.forEach { badRow ->
            assertThrows(IllegalArgumentException::class.java) {
                YouTubeCatalog.parse(JSONArray(listOf(badRow)).toString().toByteArray())
            }
        }
    }

    @Test
    fun multipleReviewedSegmentsFromSameVideoAdvanceWithoutOverlapOrRepeat() =
        runBlocking {
            val prefs = PreferenceManager.getDefaultSharedPreferences(context)
            val cacheDb = YouTubeCacheDatabase.getInstance(context)
            CuratedRepository.resetTestState()
            StreamingCatalogFixtures.remove(context)
            CuratedDatabase.get(context).clearAllTables()
            YouTubeInstrumentationFixtures.resetAppState(context, cacheDb, prefs)
            try {
                YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, prefs)
                YouTubeVideoPrefs.approvedOnly = true
                YouTubeVideoPrefs.playbackLengthMode = "segment"
                YouTubeVideoPrefs.playbackMaxMinutes = 8

                val rows =
                    listOf(
                        StreamingCatalogFixtures.row(videoId = "MULTISEG001", start = 0L, end = 180_000L, theme = "NATURE"),
                        StreamingCatalogFixtures.row(videoId = "MULTISEG001", start = 180_000L, end = 360_000L, theme = "FOREST"),
                    )
                StreamingCatalogFixtures.install(context, rows, reviewed = true)
                val repo = CuratedRepository.get(context)
                val firstList = repo.playlist()
                assertEquals(2, firstList.size)
                val first = firstList.first()
                val resId = repo.reserve(first)
                repo.arm(resId)
                repo.rendered(resId, first, 0L)
                repo.progress(resId, first.metadata.approvedEndMs - first.metadata.approvedStartMs, close = true, skipped = true)

                val remaining = repo.playlist()
                assertEquals(1, remaining.size)
                assertTrue(
                    "Expected remaining segment to be the other reviewed window",
                    remaining.single().metadata.approvedSegmentId != first.metadata.approvedSegmentId,
                )
            } finally {
                CuratedRepository.resetTestState()
                StreamingCatalogFixtures.remove(context)
                CuratedDatabase.get(context).clearAllTables()
                YouTubeInstrumentationFixtures.resetAppState(context, cacheDb, prefs)
            }
        }

    private fun playAndVerifyBounds(
        segmentId: String,
        startMs: Long,
        endMs: Long,
        seekOffsetMs: Long?,
    ) {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val expectedDurationMs = endMs - startMs
        val framesUs = Collections.synchronizedList(mutableListOf<Long>())
        val firstFrameLatch = CountDownLatch(1)
        val endedLatch = CountDownLatch(1)
        var failure: Throwable? = null
        var player: ExoPlayer? = null
        var texture: SurfaceTexture? = null
        var surface: Surface? = null

        try {
            instrumentation.runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player =
                    ExoPlayer.Builder(context).build().apply {
                        setVideoSurface(surface)
                        setVideoFrameMetadataListener { ptsUs, _, _, _ ->
                            framesUs.add(ptsUs)
                            firstFrameLatch.countDown()
                        }
                        addListener(
                            object : Player.Listener {
                                override fun onPlayerError(error: PlaybackException) {
                                    failure = error
                                    firstFrameLatch.countDown()
                                    endedLatch.countDown()
                                }

                                override fun onPlaybackStateChanged(playbackState: Int) {
                                    if (playbackState == Player.STATE_ENDED) {
                                        endedLatch.countDown()
                                    }
                                }
                            },
                        )
                        val media =
                            AerialMedia(
                                uri = fixtureFile.toUri(),
                                source = AerialMediaSource.CUSTOM,
                                metadata =
                                    AerialMediaMetadata(
                                        approvedSegmentId = segmentId,
                                        approvedStartMs = startMs,
                                        approvedEndMs = endMs,
                                    ),
                            )
                        VideoPlayerHelper.setupMediaSource(context, this, media)
                        prepare()
                        play()
                    }
            }

            assertTrue("Timed out waiting for first frame on $segmentId", firstFrameLatch.await(20, TimeUnit.SECONDS))
            failure?.let { throw AssertionError("Playback failed for $segmentId", it) }

            instrumentation.runOnMainSync {
                val p = requireNotNull(player)
                assertEquals("Clipped duration mismatch for $segmentId", expectedDurationMs, p.duration)
                assertTrue(
                    "Initial clipped position should start near 0ms, got ${p.currentPosition}",
                    p.currentPosition in 0L..2_500L,
                )
                if (seekOffsetMs != null) {
                    p.seekTo(seekOffsetMs)
                    val deltaMs = abs(p.currentPosition - seekOffsetMs)
                    assertTrue(
                        "Seek accuracy outside tolerance (target=$seekOffsetMs, actual=${p.currentPosition}, delta=$deltaMs)",
                        deltaMs <= 2_500L,
                    )
                    p.setPlaybackSpeed(2f)
                    p.seekTo((expectedDurationMs - 1_000L).coerceAtLeast(0L))
                }
            }

            assertTrue("Timed out waiting for segment end on $segmentId", endedLatch.await(25, TimeUnit.SECONDS))
            failure?.let { throw AssertionError("Playback failed before end for $segmentId", it) }

            val snapshot = synchronized(framesUs) { framesUs.toList() }
            assertTrue("Expected decoded video frames for $segmentId", snapshot.isNotEmpty())
            assertTrue(
                "Frames leaked outside [$startMs, $endMs): min=${snapshot.minOrNull()} max=${snapshot.maxOrNull()}",
                snapshot.all { ptsUs -> ptsUs >= startMs * 1_000L && ptsUs < endMs * 1_000L },
            )
            if (seekOffsetMs != null) {
                assertTrue(
                    "Expected rendered frame near end of $segmentId",
                    snapshot.any { ptsUs -> ptsUs >= (endMs - 2_000L) * 1_000L },
                )
            }
        } finally {
            instrumentation.runOnMainSync {
                player?.setVideoSurface(null)
                player?.release()
            }
            surface?.release()
            texture?.release()
        }
    }
}
