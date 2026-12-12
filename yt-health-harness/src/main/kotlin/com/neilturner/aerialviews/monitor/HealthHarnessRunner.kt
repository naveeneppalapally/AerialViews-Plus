package com.neilturner.aerialviews.monitor

import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import com.neilturner.aerialviews.youtube.core.YouTubeFailureClassifier
import com.neilturner.aerialviews.youtube.core.YouTubeOkHttpDownloader
import com.neilturner.aerialviews.youtube.core.YouTubeRequestConfig
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore
import okhttp3.OkHttpClient
import org.schabi.newpipe.extractor.NewPipe
import org.schabi.newpipe.extractor.exceptions.ExtractionException
import org.schabi.newpipe.extractor.linkhandler.LinkHandler
import org.schabi.newpipe.extractor.stream.AudioStream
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
        val videoId = request.videoId.trim()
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

        val targetHeight =
            YouTubeStreamSelectionCore.resolveTargetHeight(
                screenHeight = request.screenHeight,
                preferredQuality = request.quality,
                supportsUhdDecoding = true,
            )
        val decision =
            YouTubeStreamSelectionCore.selectBestStream(
                progressiveStreams = extracted.progressiveStreams,
                videoOnlyStreams = extracted.videoOnlyStreams,
                audioStreams = extracted.audioStreams,
                dashUrl = extracted.dashMpdUrl,
                hlsUrl = extracted.hlsUrl,
                targetHeight = targetHeight,
                preferVideoOnly = request.preferVideoOnly,
                allowAdaptiveManifests = request.allowAdaptiveManifests,
                preferAdaptiveManifests = false,
                preferManifests = false,
                hdrSupported = request.hdrSupported,
            ) ?: return HarnessVideoResult(
                timestampUtc = nowIso(),
                extractorVersion = extractorVersion,
                videoId = videoId,
                status = "FAILED",
                selectedQuality = request.quality,
                extractionDurationMs = extractionDurationMs,
                failureCategory = YouTubeFailureCategory.MISSING_SUITABLE_FORMAT.name,
                retryCount = retryCount,
                diagnosticNote = "No playable stream matched quality=${request.quality} (${targetHeight}p)",
            )

        val probe = rangeProber(decision.videoUrl, request.probeBytes.coerceIn(2048, 262_144))
        val status = if (probe.plausibleMedia && probe.failureCategory == null) "OK" else "FAILED"
        val note =
            if (status == "OK") {
                val tier = decision.usedFallbackTier?.let { " ($it)" }.orEmpty()
                "Verified ${decision.selectedResolution} ${decision.selectedCodec}$tier in ${probe.bytesSampled} bytes"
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
                    ?: throw ExtractionException("Invalid video ID: $videoId")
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

        internal fun detectExtractorVersion(): String {
            NewPipe::class.java.`package`
                ?.implementationVersion
                ?.takeIf { it.isNotBlank() }
                ?.let { return it }
            val pomStream =
                NewPipe::class.java.getResourceAsStream(
                    "/META-INF/maven/com.github.TeamNewPipe/NewPipeExtractor/pom.properties",
                )
            if (pomStream != null) {
                pomStream.use { stream ->
                    val props = Properties().apply { load(stream) }
                    props.getProperty("version")?.takeIf { it.isNotBlank() }?.let { return it }
                }
            }
            return "v0.27.1"
        }
    }
}
