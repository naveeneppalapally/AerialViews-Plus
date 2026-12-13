package com.neilturner.aerialviews.monitor

import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import com.neilturner.aerialviews.youtube.core.YouTubeFailureClassifier
import com.neilturner.aerialviews.youtube.core.YouTubeOkHttpDownloader
import com.neilturner.aerialviews.youtube.core.YouTubeRequestConfig
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore
import okhttp3.OkHttpClient
import org.schabi.newpipe.extractor.MediaFormat
import org.schabi.newpipe.extractor.NewPipe
import org.schabi.newpipe.extractor.linkhandler.LinkHandler
import org.schabi.newpipe.extractor.services.youtube.ItagItem
import org.schabi.newpipe.extractor.stream.AudioStream
import org.schabi.newpipe.extractor.stream.DeliveryMethod
import org.schabi.newpipe.extractor.stream.VideoStream
import java.time.Instant
import java.util.Properties

/**
 * Executes application-equivalent YouTube extraction, stream selection, and bounded HTTP range
 * verification using the shared `:youtube-core` logic and pinned `NewPipeExtractor`.
 */
class HealthHarnessRunner(
    private val httpClient: OkHttpClient = YouTubeOkHttpDownloader.defaultHttpClient(),
    private val streamFetcher: (videoId: String) -> ExtractedStreamsSnapshot = ::fetchWithNewPipe,
    private val rangeProber: (url: String, maxBytes: Int) -> YouTubeStreamSelectionCore.MediaRangeProbeResult = { url, maxBytes ->
        YouTubeStreamSelectionCore.probeBoundedMediaRange(httpClient, url, maxBytes)
    },
    private val sleeper: (Long) -> Unit = Thread::sleep,
    private val nowIso: () -> String = { Instant.now().toString() },
) {
    data class ExtractedStreamsSnapshot(
        val title: String,
        val progressiveStreams: List<VideoStream>,
        val videoOnlyStreams: List<VideoStream>,
        val audioStreams: List<AudioStream>,
        val dashMpdUrl: String?,
        val hlsUrl: String?,
    )

    val extractorVersion: String by lazy { detectExtractorVersion() }

    fun runBatch(input: HarnessBatchInput): HarnessBatchOutput {
        ensureNewPipeInitialized()
        val results = mutableListOf<HarnessVideoResult>()
        input.requests.forEachIndexed { index, req ->
            if (index > 0 && input.delayBetweenRequestsMs > 0L) {
                sleeper(input.delayBetweenRequestsMs)
            }
            results += checkVideo(req, maxAttempts = input.retryAttempts.coerceIn(1, 3))
        }
        return HarnessBatchOutput(
            extractorVersion = extractorVersion,
            results = results,
        )
    }

    fun checkVideo(
        request: HarnessVideoRequest,
        maxAttempts: Int = 2,
    ): HarnessVideoResult {
        ensureNewPipeInitialized()
        val rawInput = request.videoId.trim()
        val videoId =
            YouTubeRequestConfig.extractVideoId(rawInput)
                ?: return HarnessVideoResult(
                    timestampUtc = nowIso(),
                    extractorVersion = extractorVersion,
                    videoId = rawInput,
                    status = "FAILED",
                    selectedQuality = request.quality,
                    extractionDurationMs = 0L,
                    failureCategory = YouTubeFailureCategory.INVALID_VIDEO_INPUT.name,
                    retryCount = 0,
                    diagnosticNote = "Invalid monitor input: expected 11-char YouTube ID or supported URL",
                )
        val extractionStartNs = System.nanoTime()
        var retryCount = 0
        var lastError: Throwable? = null
        var snapshot: ExtractedStreamsSnapshot? = null

        for (attempt in 1..maxAttempts.coerceIn(1, 3)) {
            try {
                snapshot = streamFetcher(videoId)
                break
            } catch (error: Throwable) {
                lastError = error
                val category = YouTubeFailureClassifier.classifyThrowable(error)
                if (attempt < maxAttempts && YouTubeFailureClassifier.isRetryableCategory(category)) {
                    retryCount += 1
                    sleeper(500L * attempt)
                    continue
                }
                val durationMs = (System.nanoTime() - extractionStartNs) / 1_000_000L
                return HarnessVideoResult(
                    timestampUtc = nowIso(),
                    extractorVersion = extractorVersion,
                    videoId = videoId,
                    status = "FAILED",
                    selectedQuality = request.quality,
                    extractionDurationMs = durationMs,
                    failureCategory = category.name,
                    retryCount = retryCount,
                    diagnosticNote =
                        YouTubeFailureClassifier.sanitizeDiagnostic(
                            "${error::class.simpleName}: ${error.message.orEmpty()}",
                        ),
                )
            }
        }

        val extractionDurationMs = (System.nanoTime() - extractionStartNs) / 1_000_000L
        val extracted =
            snapshot ?: return HarnessVideoResult(
                timestampUtc = nowIso(),
                extractorVersion = extractorVersion,
                videoId = videoId,
                status = "FAILED",
                selectedQuality = request.quality,
                extractionDurationMs = extractionDurationMs,
                failureCategory = YouTubeFailureCategory.MONITOR_INFRASTRUCTURE_FAILURE.name,
                retryCount = retryCount,
                diagnosticNote =
                    YouTubeFailureClassifier.sanitizeDiagnostic(
                        lastError?.message ?: "Extraction snapshot missing",
                    ),
            )

        val allStreams = extracted.progressiveStreams + extracted.videoOnlyStreams
        if (allStreams.isNotEmpty() && !YouTubeStreamSelectionCore.hasPreferredAspectRatioCandidate(allStreams)) {
            return HarnessVideoResult(
                timestampUtc = nowIso(),
                extractorVersion = extractorVersion,
                videoId = videoId,
                status = "FAILED",
                selectedQuality = request.quality,
                extractionDurationMs = extractionDurationMs,
                failureCategory = YouTubeFailureCategory.UNSUPPORTED_CODEC.name,
                retryCount = retryCount,
                diagnosticNote = "Rejected non-16:9 YouTube stream candidates",
            )
        }

        val profile =
            YouTubeStreamSelectionCore.DevicePlaybackProfile(
                screenHeight = request.screenHeight,
                supportsUhdDecoding = request.supportsUhdDecoding,
                hdrSupported = request.hdrSupported,
                excludeAv1 = request.excludeAv1,
            )
        val targetHeight =
            YouTubeStreamSelectionCore.resolveTargetHeight(
                screenHeight = profile.screenHeight,
                preferredQuality = request.quality,
                supportsUhdDecoding = profile.supportsUhdDecoding,
                isAmlogicDevice = profile.isAmlogicDevice,
            )
        val effectiveSurface = request.resolvedSurface()
        val effectivePreferManifests = request.resolvedPreferManifests()
        val decision =
            YouTubeStreamSelectionCore.selectBestStream(
                progressiveStreams = extracted.progressiveStreams,
                videoOnlyStreams = extracted.videoOnlyStreams,
                audioStreams = extracted.audioStreams,
                dashUrl = extracted.dashMpdUrl,
                hlsUrl = extracted.hlsUrl,
                preferredQuality = request.quality,
                preferVideoOnly = request.preferVideoOnly,
                allowAdaptiveManifests = request.allowAdaptiveManifests,
                preferAdaptiveManifests = request.preferAdaptiveManifests,
                preferManifests = effectivePreferManifests,
                profile = profile,
            ) ?: return HarnessVideoResult(
                timestampUtc = nowIso(),
                extractorVersion = extractorVersion,
                videoId = videoId,
                status = "FAILED",
                selectedQuality = request.quality,
                playbackProfile = effectiveSurface.profileName,
                extractionDurationMs = extractionDurationMs,
                failureCategory = YouTubeFailureCategory.MISSING_SUITABLE_FORMAT.name,
                retryCount = retryCount,
                diagnosticNote = "No playable stream matched quality=${request.quality} (${targetHeight}p)",
            )

        val (selectedStreamKind, probedTarget, separateAudioSelected) =
            when {
                decision.isDashManifest -> {
                    Triple("DASH_MANIFEST", "dash_mpd_manifest", false)
                }

                decision.isHlsManifest -> {
                    Triple("HLS_MANIFEST", "hls_m3u8_manifest", false)
                }

                decision.selectedVideoStream?.isVideoOnly() == true -> {
                    Triple(
                        if (decision.audioUrl.isNotBlank()) "DIRECT_VIDEO_ONLY_WITH_SEPARATE_AUDIO" else "DIRECT_VIDEO_ONLY_NO_AUDIO",
                        "direct_video_only_url",
                        decision.audioUrl.isNotBlank(),
                    )
                }

                else -> {
                    Triple("DIRECT_PROGRESSIVE", "direct_progressive_url", false)
                }
            }

        val probe = rangeProber(decision.videoUrl, request.probeBytes.coerceIn(2048, 65_536))
        val status = if (probe.plausibleMedia && probe.failureCategory == null) "OK" else "FAILED"
        val note =
            if (status == "OK") {
                val tier = decision.usedFallbackTier?.let { " ($it)" }.orEmpty()
                "Verified ${decision.selectedResolution} ${decision.selectedCodec} [$probedTarget]$tier in ${probe.bytesSampled} bytes"
            } else {
                YouTubeFailureClassifier.sanitizeDiagnostic(probe.diagnosticNote)
            }

        return HarnessVideoResult(
            timestampUtc = nowIso(),
            extractorVersion = extractorVersion,
            videoId = videoId,
            status = status,
            selectedQuality = request.quality,
            selectedCodec = decision.selectedCodec,
            resolution = decision.selectedResolution,
            isHdr = decision.isHdr,
            playbackProfile = effectiveSurface.profileName,
            selectedStreamKind = selectedStreamKind,
            probedTarget = probedTarget,
            separateAudioSelected = separateAudioSelected,
            extractionDurationMs = extractionDurationMs,
            mediaLatencyMs = probe.latencyMs,
            mediaHttpStatus = probe.httpStatus,
            mediaBytesSampled = probe.bytesSampled,
            plausibleMedia = probe.plausibleMedia,
            failureCategory = probe.failureCategory?.name,
            retryCount = retryCount,
            diagnosticNote = note,
        )
    }

    @Synchronized
    private fun ensureNewPipeInitialized() {
        if (!newPipeInitialized) {
            NewPipe.init(YouTubeOkHttpDownloader(httpClient))
            newPipeInitialized = true
        }
    }

    companion object {
        @Volatile
        private var newPipeInitialized = false

        private fun fetchWithNewPipe(videoId: String): ExtractedStreamsSnapshot {
            val cleanId =
                YouTubeRequestConfig.extractVideoId(videoId)
                    ?: throw com.neilturner.aerialviews.youtube.core
                        .InvalidMonitorInputException("Invalid video ID: $videoId")
            val pageUrl = "https://www.youtube.com/watch?v=$cleanId"
            val service = NewPipe.getService("YouTube")
            val extractor = service.getStreamExtractor(LinkHandler(pageUrl, pageUrl, cleanId))
            extractor.fetchPage()
            return ExtractedStreamsSnapshot(
                title = extractor.name.orEmpty(),
                progressiveStreams = extractor.videoStreams.orEmpty(),
                videoOnlyStreams = extractor.videoOnlyStreams.orEmpty(),
                audioStreams = extractor.audioStreams.orEmpty(),
                dashMpdUrl = extractor.dashMpdUrl,
                hlsUrl = extractor.hlsUrl,
            )
        }

        fun offlineSimulatedRunner(): HealthHarnessRunner =
            HealthHarnessRunner(
                streamFetcher = { cleanId -> simulatedStreamsSnapshot(cleanId) },
                rangeProber = { _, maxBytes ->
                    YouTubeStreamSelectionCore.MediaRangeProbeResult(
                        httpStatus = 206,
                        bytesSampled = minOf(maxBytes, 65_536),
                        plausibleMedia = true,
                        latencyMs = 5L,
                        contentType = "video/mp4",
                    )
                },
                sleeper = {},
            )

        private fun simulatedStreamsSnapshot(cleanId: String): ExtractedStreamsSnapshot {
            val itag1080 =
                ItagItem(137, ItagItem.ItagType.VIDEO_ONLY, MediaFormat.MPEG_4, "1080p", 5_500_000).apply {
                    width = 1920
                    height = 1080
                    fps = 30
                }
            val itag2160 =
                ItagItem(313, ItagItem.ItagType.VIDEO_ONLY, MediaFormat.WEBM, "2160p", 16_000_000).apply {
                    width = 3840
                    height = 2160
                    fps = 30
                }
            val stream1080 =
                VideoStream
                    .Builder()
                    .setId("sim137_$cleanId")
                    .setContent("https://offline-sim.invalid/$cleanId/1080p.mp4", true)
                    .setMediaFormat(MediaFormat.MPEG_4)
                    .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
                    .setIsVideoOnly(true)
                    .setResolution("1920x1080")
                    .setItagItem(itag1080)
                    .build()
            val stream2160 =
                VideoStream
                    .Builder()
                    .setId("sim313_$cleanId")
                    .setContent("https://offline-sim.invalid/$cleanId/2160p.webm", true)
                    .setMediaFormat(MediaFormat.WEBM)
                    .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
                    .setIsVideoOnly(true)
                    .setResolution("3840x2160")
                    .setItagItem(itag2160)
                    .build()
            val itagAudio = ItagItem(140, ItagItem.ItagType.AUDIO, MediaFormat.M4A, "128kbps", 128_000)
            val audio =
                AudioStream
                    .Builder()
                    .setId("sim140_$cleanId")
                    .setContent("https://offline-sim.invalid/$cleanId/audio.m4a", true)
                    .setMediaFormat(MediaFormat.M4A)
                    .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
                    .setAverageBitrate(128_000)
                    .setItagItem(itagAudio)
                    .build()
            return ExtractedStreamsSnapshot(
                title = "Simulated Stream $cleanId",
                progressiveStreams = emptyList(),
                videoOnlyStreams = listOf(stream1080, stream2160),
                audioStreams = listOf(audio),
                dashMpdUrl = null,
                hlsUrl = null,
            )
        }

        internal fun detectExtractorVersion(): String {
            NewPipe::class.java.`package`
                ?.implementationVersion
                ?.takeIf { it.isNotBlank() }
                ?.let { return it }
            for (resourcePath in listOf(
                "/META-INF/maven/com.github.TeamNewPipe/NewPipeExtractor/pom.properties",
                "/META-INF/maven/com.github.teamnewpipe/NewPipeExtractor/pom.properties",
            )) {
                val pomStream = NewPipe::class.java.getResourceAsStream(resourcePath)
                if (pomStream != null) {
                    pomStream.use { stream ->
                        val props = Properties().apply { load(stream) }
                        props.getProperty("version")?.takeIf { it.isNotBlank() }?.let { return it }
                    }
                }
            }
            HealthHarnessRunner::class.java.getResourceAsStream("/yt-health-harness-meta.properties")?.use { stream ->
                val props = Properties().apply { load(stream) }
                props.getProperty("newpipe.version")?.takeIf { it.isNotBlank() }?.let { return it }
            }
            return "unknown"
        }
    }
}
