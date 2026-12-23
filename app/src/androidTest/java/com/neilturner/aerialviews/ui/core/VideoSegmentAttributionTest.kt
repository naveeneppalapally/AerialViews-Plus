package com.neilturner.aerialviews.ui.core

import android.graphics.SurfaceTexture
import android.view.Surface
import androidx.annotation.OptIn
import androidx.core.net.toUri
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.media3.exoplayer.source.LoadEventInfo
import androidx.media3.exoplayer.source.MediaLoadData
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.utils.DiagnosticField
import com.neilturner.aerialviews.utils.PlaybackIssue
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.nio.ByteBuffer
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

@OptIn(UnstableApi::class)
@RunWith(AndroidJUnit4::class)
class VideoSegmentAttributionTest {
    @Test
    fun videoOnlyDashLoadOnRenderingPlayerSuppliesThroughput() {
        val inst = InstrumentationRegistry.getInstrumentation()
        val ctx = inst.targetContext
        val dir = File(ctx.cacheDir, "video-load-${System.nanoTime()}").apply { check(mkdir()) }
        val server = LocalRangeMediaServer().start()
        val capture = PlaybackIssue.recordForTest { }
        val sampled = CountDownLatch(1)
        val frame = CountDownLatch(1)
        val err = AtomicReference<PlaybackException?>()
        var player: ExoPlayer? = null
        var surface: Surface? = null
        var texture: SurfaceTexture? = null
        try {
            val assets = inst.context.assets
            val data = assets.open("live5s/clip.m4s").use { it.readBytes() }
            val index = assets.open("live5s/all.m3u8").bufferedReader().use { it.readText() }
            val ranges = Regex("#EXT-X-BYTERANGE:(\\d+)@(\\d+)").findAll(index).take(6).toList()
            check(ranges.size == 6)
            val initLength = ranges.first().groupValues[2].toInt()
            server.registerFile("/init.mp4", File(dir, "init").apply { writeBytes(data.copyOf(initLength)) }, "video/mp4")
            // Pad the existing tiny playable fMP4 fragments with a legal ignored ISO-BMFF box.
            // A substantive loopback transfer must satisfy the same thresholds as production.
            val padding =
                ByteBuffer
                    .allocate(96 * 1024)
                    .apply {
                        putInt(capacity())
                        put("free".toByteArray())
                    }.array()
            for ((i, match) in ranges.withIndex()) {
                val length = match.groupValues[1].toInt()
                val offset = match.groupValues[2].toInt()
                val file = File(dir, "$i.m4s").apply { writeBytes(padding + data.copyOfRange(offset, offset + length)) }
                server.registerFile("/$i.m4s", file, "video/mp4", perChunkDelayMs = 45)
            }
            val segments = ranges.indices.joinToString("") { """<SegmentURL media="$it.m4s"/>""" }
            val manifest =
                File(dir, "fixture.mpd").apply {
                    writeText(
                        """<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" minBufferTime="PT1S" mediaPresentationDuration="PT30S"><Period><AdaptationSet contentType="video" mimeType="video/mp4"><Representation id="v" codecs="avc1.42c00a" bandwidth="192000" width="96" height="64"><SegmentList timescale="1" duration="5"><Initialization sourceURL="init.mp4"/>$segments</SegmentList></Representation></AdaptationSet></Period></MPD>""",
                    )
                }
            server.registerFile("/fixture.mpd", manifest, "application/dash+xml")
            val observer =
                object : YouTubeQualityObserver(ctx) {
                    override fun onRenderedFirstFrame(
                        eventTime: AnalyticsListener.EventTime,
                        output: Any,
                        renderTimeMs: Long,
                    ) {
                        if (currentEvent(eventTime)) frame.countDown()
                    }

                    override fun onLoadCompleted(
                        eventTime: AnalyticsListener.EventTime,
                        loadEventInfo: LoadEventInfo,
                        mediaLoadData: MediaLoadData,
                    ) {
                        super.onLoadCompleted(eventTime, loadEventInfo, mediaLoadData)
                        if (frame.count == 0L && loadEventInfo.bytesLoaded >= 65_536 && loadEventInfo.loadDurationMs >= 100 &&
                            fields().any { it.first == DiagnosticField.BANDWIDTH && it.second.name != "UNKNOWN" }
                        ) {
                            sampled.countDown()
                        }
                    }
                }
            inst.runOnMainSync {
                val control = DefaultLoadControl.Builder().setBufferDurationsMs(5_000, 10_000, 300, 300).build()
                val p = ExoPlayer.Builder(ctx).setLoadControl(control).build()
                player = p
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                p.setVideoSurface(surface)
                p.addAnalyticsListener(observer)
                p.addListener(
                    object : Player.Listener {
                        override fun onPlayerError(error: PlaybackException) {
                            err.set(error)
                            sampled.countDown()
                        }
                    },
                )
                val media = AerialMedia(server.urlFor("/fixture.mpd").toUri(), source = AerialMediaSource.YOUTUBE)
                VideoPlayerHelper.setupMediaSource(ctx, p, media)
                observer.begin(media, "auto", 2160, p)
                p.prepare()
                p.play()
            }
            assertTrue("No video-attributable DASH completion", sampled.await(25, TimeUnit.SECONDS))
            err.get()?.let { throw AssertionError("Local DASH failed", it) }
            assertTrue(server.recordedRequests().any { it.path.endsWith(".m4s") })
        } finally {
            inst.runOnMainSync {
                player?.release()
                surface?.release()
                texture?.release()
            }
            capture.close()
            server.stop()
            dir.deleteRecursively()
        }
    }
}
