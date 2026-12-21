package com.neilturner.aerialviews.providers.apple

import android.graphics.SurfaceTexture
import android.net.http.X509TrustManagerExtensions
import android.os.Build
import android.security.NetworkSecurityPolicy
import android.view.Surface
import androidx.core.net.toUri
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.datasource.HttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.data.network.JsonHelper
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.VideoQuality
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.Apple2018Videos
import com.neilturner.aerialviews.testing.LocalRangeMediaServer
import com.neilturner.aerialviews.ui.core.VideoPlayerHelper
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.security.KeyStore
import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509TrustManager

@RunWith(AndroidJUnit4::class)
class AppleTransportTest {
    private val inst = InstrumentationRegistry.getInstrumentation()

    @Test
    fun everyQualityKeepsTheOriginalBundledHttpsUrl() {
        val json =
            inst.targetContext.resources
                .openRawResource(R.raw.tvos26)
                .bufferedReader()
                .use { it.readText() }
        val assets = requireNotNull(JsonHelper.json.decodeFromString<Apple2018Videos>(json).assets)
        assertTrue(assets.isNotEmpty())
        assets.forEach { video ->
            val selected =
                mapOf(
                    VideoQuality.VIDEO_1080_H264 to video.video1080h264,
                    VideoQuality.VIDEO_1080_SDR to video.video1080sdr,
                    VideoQuality.VIDEO_1080_HDR to video.video1080hdr,
                    VideoQuality.VIDEO_4K_SDR to video.video4ksdr,
                    VideoQuality.VIDEO_4K_HDR to video.video4khdr,
                )
            selected.forEach { (quality, original) ->
                val uri = video.uriAtQuality(quality)
                assertEquals(original, uri.toString())
                assertEquals("https", uri.scheme)
            }
        }
    }

    @Test
    fun installedPlatformPolicyChecksTheAppleChainAndRejectsAnUntrustedCertificate() {
        val host = "sylvan.apple.com"
        val policy = NetworkSecurityPolicy.getInstance()
        assertFalse(policy.isCleartextTrafficPermitted(host))
        assertTrue(policy.isCleartextTrafficPermitted("127.0.0.1"))
        val tmf = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
        tmf.init(null as KeyStore?)
        val extensions = X509TrustManagerExtensions(tmf.trustManagers.filterIsInstance<X509TrustManager>().single())
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            // Includes a lookalike, a subdomain and the application's independent video source.
            listOf("sylvan.apple.com.invalid", "other.sylvan.apple.com", "www.youtube.com").forEach {
                assertFalse(extensions.isSameTrustConfiguration(host, it))
            }
        }
        val factory = CertificateFactory.getInstance("X.509")
        val anchor =
            inst.targetContext.resources.openRawResource(R.raw.apple_root_ca).use {
                factory.generateCertificate(it) as X509Certificate
            }
        assertEquals(anchor, extensions.checkServerTrusted(arrayOf(anchor), "RSA", host).last())
        val untrusted =
            inst.context.assets.open("apple-untrusted-tls.pem").use {
                factory.generateCertificate(it) as X509Certificate
            }
        assertThrows(CertificateException::class.java) {
            extensions.checkServerTrusted(arrayOf(untrusted), "ECDHE_ECDSA", host)
        }
    }

    @Test
    fun applePlaybackCanPrepareAfterFailureAndFollowALoopbackRedirect() {
        val context = inst.targetContext
        val file =
            LocalRangeMediaServer.copyTestAsset(
                inst.context,
                File(context.cacheDir, "apple-playback-fixtures"),
                "fixture-720p-h264.mp4",
            )
        val server = LocalRangeMediaServer().start()
        var texture: SurfaceTexture? = null
        var surface: Surface? = null
        var player: ExoPlayer? = null
        val errorReceived = CountDownLatch(1)
        val initialError = AtomicReference<PlaybackException>()
        val frame = AtomicReference(CountDownLatch(1))

        fun play(
            source: AerialMediaSource,
            path: String,
        ) {
            inst.runOnMainSync {
                val active = requireNotNull(player)
                VideoPlayerHelper.setupMediaSource(context, active, AerialMedia(uri = server.urlFor(path).toUri(), source = source))
                active.prepare()
                active.play()
            }
        }
        try {
            server.registerFile("/video.mp4", file)
            server.registerBehavior(
                "/redirect",
                LocalRangeMediaServer.RouteBehavior.HttpError(302, "Found", mapOf("Location" to server.urlFor("/video.mp4"))),
            )
            // Media3 refuses protocol changes for this source. Check the 302 itself; a
            // handshake error at the redirect target would mean that it was followed.
            server.registerBehavior(
                "/protocol-change",
                LocalRangeMediaServer.RouteBehavior.HttpError(302, "Found", mapOf("Location" to "https://127.0.0.1:1/unused")),
            )
            inst.runOnMainSync {
                texture = SurfaceTexture(false)
                surface = Surface(texture)
                player =
                    ExoPlayer.Builder(context).build().apply {
                        setVideoSurface(surface)
                        addListener(
                            object : Player.Listener {
                                override fun onPlayerError(error: PlaybackException) {
                                    initialError.set(error)
                                    errorReceived.countDown()
                                }

                                override fun onRenderedFirstFrame() = frame.get().countDown()
                            },
                        )
                    }
            }
            play(AerialMediaSource.APPLE, "/protocol-change")
            assertTrue("Cross-protocol redirect must fail", errorReceived.await(20, TimeUnit.SECONDS))
            val response =
                generateSequence<Throwable>(requireNotNull(initialError.get())) { it.cause }
                    .filterIsInstance<HttpDataSource.InvalidResponseCodeException>()
                    .firstOrNull()
            assertEquals("Must refuse the redirect, not contact its target", 302, response?.responseCode)
            play(AerialMediaSource.APPLE, "/redirect")
            assertTrue("Apple media should render after the error", frame.get().await(20, TimeUnit.SECONDS))
            assertTrue(server.recordedRequests().any { it.path == "/video.mp4" })
            frame.set(CountDownLatch(1))
            server.registerFile("/custom.mp4", file)
            play(AerialMediaSource.CUSTOM, "/custom.mp4")
            assertTrue("Unrelated source should still render", frame.get().await(20, TimeUnit.SECONDS))
            assertTrue(server.recordedRequests().any { it.path == "/custom.mp4" })
        } finally {
            inst.runOnMainSync { player?.release() }
            surface?.release()
            texture?.release()
            server.stop()
        }
    }
}
