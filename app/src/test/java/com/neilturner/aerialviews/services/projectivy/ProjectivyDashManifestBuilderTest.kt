package com.neilturner.aerialviews.services.projectivy

import android.net.Uri
import androidx.media3.exoplayer.dash.manifest.DashManifestParser
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheEntity
import com.neilturner.aerialviews.providers.youtube.YouTubeDashMediaSpec
import com.neilturner.aerialviews.providers.youtube.YouTubeDashSpecCodec
import com.neilturner.aerialviews.providers.youtube.YouTubeDashTrackSpec
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

@DisplayName("Projectivy DASH Manifest Builder Tests")
internal class ProjectivyDashManifestBuilderTest {
    private val sampleVideoTrack =
        YouTubeDashTrackSpec(
            url = "https://rr3---sn-gwpa.googlevideo.com/videoplayback?expire=1799999999&itag=315&mime=video%2Fwebm",
            mimeType = "video/webm",
            codecs = "vp9",
            bandwidth = 14_500_000,
            width = 3840,
            height = 2160,
            frameRate = 60,
            initStart = 0,
            initEnd = 218,
            indexStart = 219,
            indexEnd = 1650,
        )

    private val sampleAudioTrack =
        YouTubeDashTrackSpec(
            url = "https://rr3---sn-gwpa.googlevideo.com/videoplayback?expire=1799999999&itag=140&mime=audio%2Fmp4",
            mimeType = "audio/mp4",
            codecs = "mp4a.40.2",
            bandwidth = 128_000,
            initStart = 0,
            initEnd = 631,
            indexStart = 632,
            indexEnd = 1180,
        )

    @Test
    @DisplayName("Should build valid MPD XML with presentationTimeOffset and XML-escaped BaseURL")
    fun testBuildMpdXmlAndMedia3Parse() {
        val spec =
            YouTubeDashMediaSpec(
                video = sampleVideoTrack,
                audio = sampleAudioTrack,
                durationMs = 1_200_000L,
            )

        val xml =
            ProjectivyDashManifestBuilder.buildMpdXml(
                spec = spec,
                startMs = 300_000L,
            )
        assertNotNull(xml)
        val nonNullXml = requireNotNull(xml)
        assertTrue(nonNullXml.contains("presentationTimeOffset=\"300000\""))
        assertTrue(nonNullXml.contains("mediaPresentationDuration=\"PT900S\""))
        assertTrue(nonNullXml.contains("&amp;itag=315&amp;"))

        // If an XmlPullParser implementation is present on JVM test classpath, verify Media3 parses it cleanly.
        val hasPullParser =
            runCatching {
                org.xmlpull.v1.XmlPullParserFactory
                    .newInstance()
            }.isSuccess
        if (hasPullParser) {
            val manifest =
                DashManifestParser().parse(
                    Uri.parse("content://com.naveen.aerialviewsplus.projectivy.mpd/v1/abc_300000_1799.mpd"),
                    nonNullXml.byteInputStream(),
                )
            assertEquals(900_000L, manifest.durationMs)
            assertEquals(1, manifest.periodCount)
            val period = manifest.getPeriod(0)
            assertEquals(2, period.adaptationSets.size)
            val videoRep = period.adaptationSets[0].representations.single()
            assertEquals(3840, videoRep.format.width)
            assertEquals(2160, videoRep.format.height)
            assertEquals(300_000_000L, videoRep.presentationTimeOffsetUs)
            assertEquals(0L, videoRep.initializationUri?.start)
            assertEquals(219L, videoRep.initializationUri?.length)
            assertEquals(219L, videoRep.indexUri?.start)
        }
    }

    @Test
    @DisplayName("Should clamp start offset away from end of video and keep positive remaining duration")
    fun testStartClamp() {
        assertEquals(0L, ProjectivyDashManifestBuilder.clampStartMs(-5_000L, 600_000L))
        assertEquals(585_000L, ProjectivyDashManifestBuilder.clampStartMs(598_000L, 600_000L))
        assertEquals(0L, ProjectivyDashManifestBuilder.clampStartMs(5_000L, 10_000L))
    }

    @Test
    @DisplayName("Should build and parse content filenames safely including IDs with underscores and hyphens")
    fun testBuildAndParseMpdFilename() {
        val uri =
            ProjectivyDashManifestBuilder.buildContentUri(
                authority = "com.naveen.aerialviewsplus.projectivy.mpd",
                videoId = "0x_Ab-9Z_12",
                startMs = 30_000L,
                expiresAtMs = 1_796_600_000_000L,
                fragments = "t=30,360&yt=0x_Ab-9Z_12&seg=seg_1",
            )
        assertEquals(
            "content://com.naveen.aerialviewsplus.projectivy.mpd/v1/0x_Ab-9Z_12_30000_1796600000000.mpd#t=30,360&yt=0x_Ab-9Z_12&seg=seg_1",
            uri,
        )

        val fileName = uri.substringAfter("/v1/").substringBefore('#')
        val parsed = ProjectivyDashManifestBuilder.parseMpdFileName(fileName)
        assertEquals(
            ProjectivyDashManifestBuilder.ParsedMpdRequest(
                videoId = "0x_Ab-9Z_12",
                startMs = 30_000L,
                expiresAtMs = 1_796_600_000_000L,
            ),
            parsed,
        )

        assertNull(ProjectivyDashManifestBuilder.parseMpdFileName("../secret.mpd"))
        assertNull(ProjectivyDashManifestBuilder.parseMpdFileName("bad/path_30_1.mpd"))
        assertNull(ProjectivyDashManifestBuilder.parseMpdFileName("noext_30_1"))
    }

    @Test
    @DisplayName("Should encode and decode YouTubeDashMediaSpec and reject invalid byte ranges")
    fun testCodecValidation() {
        val validSpec = YouTubeDashMediaSpec(video = sampleVideoTrack, audio = sampleAudioTrack, durationMs = 600_000L)
        val encoded = YouTubeDashSpecCodec.encode(validSpec)
        assertEquals(validSpec, YouTubeDashSpecCodec.decodeOrNull(encoded))

        val invalidTrack = sampleVideoTrack.copy(initStart = 0, initEnd = 500, indexStart = 400, indexEnd = 900)
        val invalidSpec = validSpec.copy(video = invalidTrack)
        assertEquals("", YouTubeDashSpecCodec.encode(invalidSpec))
        assertNull(ProjectivyDashManifestBuilder.buildMpdXml(invalidSpec, startMs = 30_000L))
    }

    @Test
    @DisplayName("Should reject expired or bad cache entries when rebuilding DASH manifests")
    fun testDashManifestExpiryAndFreshSpecGuard() {
        assertFalse(ProjectivyDashManifestStore.isManifestExpired(0L, nowMs = 1_000L))
        assertFalse(ProjectivyDashManifestStore.isManifestExpired(2_000L, nowMs = 1_999L))
        assertTrue(ProjectivyDashManifestStore.isManifestExpired(2_000L, nowMs = 2_000L))
        assertTrue(ProjectivyDashManifestStore.isManifestExpired(2_000L, nowMs = 5_000L))

        val spec = YouTubeDashMediaSpec(video = sampleVideoTrack, audio = sampleAudioTrack, durationMs = 600_000L)
        val dashJson = YouTubeDashSpecCodec.encode(spec)
        val freshEntry =
            YouTubeCacheEntity(
                videoId = "abc",
                videoPageUrl = "https://www.youtube.com/watch?v=abc",
                streamUrl = sampleVideoTrack.url,
                audioStreamUrl = sampleAudioTrack.url,
                title = "Sample",
                durationSeconds = 600,
                streamUrlExpiresAt = 10_000L,
                searchCachedAt = 1_000L,
                isBad = false,
                dashMetadataJson = dashJson,
            )

        assertEquals(spec, ProjectivyDashManifestStore.resolveFreshSpec(freshEntry, nowMs = 9_999L))
        assertNull(ProjectivyDashManifestStore.resolveFreshSpec(freshEntry, nowMs = 10_000L))
        assertNull(ProjectivyDashManifestStore.resolveFreshSpec(freshEntry.copy(isBad = true), nowMs = 5_000L))
        assertNull(ProjectivyDashManifestStore.resolveFreshSpec(freshEntry.copy(dashMetadataJson = ""), nowMs = 5_000L))
        assertNull(ProjectivyDashManifestStore.resolveFreshSpec(null, nowMs = 5_000L))
    }
}
