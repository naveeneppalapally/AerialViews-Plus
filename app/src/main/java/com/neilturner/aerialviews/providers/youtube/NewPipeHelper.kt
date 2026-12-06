package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import android.hardware.display.DisplayManager
import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.os.Build
import android.util.DisplayMetrics
import android.util.Log
import android.view.Display
import android.view.WindowManager
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.common.util.Util
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.OkHttpClient
import okhttp3.Request.Builder
import okhttp3.RequestBody.Companion.toRequestBody
import org.schabi.newpipe.extractor.NewPipe
import org.schabi.newpipe.extractor.downloader.Downloader
import org.schabi.newpipe.extractor.downloader.Request
import org.schabi.newpipe.extractor.downloader.Response
import org.schabi.newpipe.extractor.exceptions.AgeRestrictedContentException
import org.schabi.newpipe.extractor.exceptions.ContentNotAvailableException
import org.schabi.newpipe.extractor.exceptions.ExtractionException
import org.schabi.newpipe.extractor.exceptions.GeographicRestrictionException
import org.schabi.newpipe.extractor.exceptions.ReCaptchaException
import org.schabi.newpipe.extractor.exceptions.SignInConfirmNotBotException
import org.schabi.newpipe.extractor.linkhandler.LinkHandler
import org.schabi.newpipe.extractor.stream.AudioStream
import org.schabi.newpipe.extractor.stream.VideoStream
import timber.log.Timber
import java.io.IOException
import java.util.Locale
import java.util.concurrent.TimeUnit

object NewPipeHelper {
    private const val TAG = "NewPipeHelper"

    // Matches NewPipeExtractor v0.27.x Firefox ESR default client header.
    private const val USER_AGENT =
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:153.0) Gecko/20100101 Firefox/153.0"
    private const val REFERER = "https://www.youtube.com/"
    private const val ORIGIN = "https://www.youtube.com"

    data class PlaybackStreams(
        val videoUrl: String,
        val audioUrl: String = "",
        val dashMediaSpec: YouTubeDashMediaSpec? = null,
    )

    @Volatile
    private var initialized = false

    private val httpClient by lazy {
        OkHttpClient
            .Builder()
            .followRedirects(true)
            .followSslRedirects(true)
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .writeTimeout(10, TimeUnit.SECONDS)
            .build()
    }

    fun init() {
        if (initialized) {
            return
        }

        synchronized(this) {
            if (initialized) {
                return
            }

            NewPipe.init(OkHttpDownloader(httpClient))
            initialized = true
        }
    }

    suspend fun extractPlaybackStreams(
        videoPageUrl: String,
        context: Context,
        preferredQuality: String = "1080p",
        preferVideoOnly: Boolean = false,
        allowAdaptiveManifests: Boolean = true,
        preferAdaptiveManifests: Boolean = false,
        preferManifests: Boolean = false,
    ): PlaybackStreams =
        withContext(Dispatchers.IO) {
            init()

            try {
                loadPlayableStreamUrls(
                    videoPageUrl = videoPageUrl,
                    context = context,
                    preferredQuality = preferredQuality,
                    preferVideoOnly = preferVideoOnly,
                    allowAdaptiveManifests = allowAdaptiveManifests,
                    preferAdaptiveManifests = preferAdaptiveManifests,
                    preferManifests = preferManifests,
                )
            } catch (exception: AgeRestrictedContentException) {
                Timber.tag(TAG).d("Age-restricted stream rejected: %s", videoPageUrl)
                throw exception
            } catch (exception: SignInConfirmNotBotException) {
                // IP-level bot gate, not a bad video: open the circuit breaker
                // so callers back off instead of hammering (which extends it).
                YouTubeThrottling.noteBotBlock()
                Timber.tag(TAG).w("YouTube bot gate for %s, cooling down", videoPageUrl)
                throw exception
            } catch (exception: ReCaptchaException) {
                YouTubeThrottling.noteBotBlock()
                Timber.tag(TAG).w("YouTube rate-limit/captcha gate for %s, cooling down", videoPageUrl)
                throw exception
            } catch (exception: GeographicRestrictionException) {
                Timber.tag(TAG).d("Geo-blocked stream rejected: %s", videoPageUrl)
                throw exception
            } catch (exception: ContentNotAvailableException) {
                Timber.tag(TAG).d("Unavailable stream rejected: %s", videoPageUrl)
                throw exception
            } catch (exception: ExtractionException) {
                Timber.tag(TAG).w(exception, "NewPipe extraction failed for %s", videoPageUrl)
                throw exception
            } catch (exception: YouTubeExtractionException) {
                throw exception
            } catch (exception: Exception) {
                if (exception is kotlinx.coroutines.CancellationException) {
                    throw exception
                }
                Timber.tag(TAG).w(exception, "Unexpected stream extraction failure for %s", videoPageUrl)
                throw YouTubeExtractionException(
                    "Failed to extract a playable stream for $videoPageUrl",
                    exception,
                )
            }
        }

    internal fun isBotGateFailure(throwable: Throwable): Boolean =
        hasCauseMatching(throwable) {
            it is YouTubeBotBlockedException ||
                it is SignInConfirmNotBotException ||
                it is ReCaptchaException
        }

    internal fun isPermanentVideoFailure(throwable: Throwable): Boolean =
        hasCauseMatching(throwable) { error ->
            when (error) {
                is AgeRestrictedContentException,
                is GeographicRestrictionException,
                is ContentNotAvailableException,
                -> {
                    true
                }

                is YouTubeExtractionException -> {
                    val message = error.message.orEmpty().lowercase(Locale.US)
                    message.contains("rejected non-16:9") ||
                        message.contains("could not extract a video id") ||
                        message.contains("not available") ||
                        message.contains("unavailable") ||
                        message.contains("private") ||
                        message.contains("403")
                }

                is ExtractionException -> {
                    val message = error.message.orEmpty().lowercase(Locale.US)
                    message.contains("not available") ||
                        message.contains("unavailable") ||
                        message.contains("private") ||
                        message.contains("403") ||
                        message.contains("404") ||
                        message.contains("410")
                }

                else -> {
                    false
                }
            }
        }

    internal fun isRetryableExtractionFailure(throwable: Throwable): Boolean {
        if (throwable is kotlinx.coroutines.CancellationException) {
            return false
        }
        if (isBotGateFailure(throwable) || isPermanentVideoFailure(throwable)) {
            return false
        }
        return throwable.isNetworkError() ||
            hasCauseMatching(throwable) { it is ExtractionException || it is YouTubeExtractionException }
    }

    private inline fun hasCauseMatching(
        throwable: Throwable,
        predicate: (Throwable) -> Boolean,
    ): Boolean {
        var current: Throwable? = throwable
        while (current != null) {
            if (predicate(current)) {
                return true
            }
            current = current.cause
        }
        return false
    }

    private fun loadPlayableStreamUrls(
        videoPageUrl: String,
        context: Context,
        preferredQuality: String,
        preferVideoOnly: Boolean,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
        preferManifests: Boolean,
    ): PlaybackStreams {
        val service = NewPipe.getService("YouTube")
        val videoId =
            extractVideoId(videoPageUrl)
                ?: throw YouTubeExtractionException("Could not extract a video ID from $videoPageUrl")
        val streamExtractor =
            service.getStreamExtractor(
                LinkHandler(
                    videoPageUrl,
                    videoPageUrl,
                    videoId,
                ),
            )
        streamExtractor.fetchPage()
        val allStreams = streamExtractor.videoStreams + streamExtractor.videoOnlyStreams
        if (!hasPreferredAspectRatioCandidate(allStreams)) {
            throw YouTubeExtractionException("Rejected non-16:9 YouTube video for $videoPageUrl")
        }
        val screenHeight = getScreenHeight(context)
        val hdrSupported = shouldUseHdrForYouTube(context)
        val durationMs = streamExtractor.length.takeIf { it > 0L }?.times(1000L) ?: 0L

        return selectBestStreamUrl(
            progressiveStreams = streamExtractor.videoStreams,
            videoOnlyStreams = streamExtractor.videoOnlyStreams,
            audioStreams = streamExtractor.audioStreams,
            dashUrl = streamExtractor.dashMpdUrl,
            hlsUrl = streamExtractor.hlsUrl,
            screenHeight = screenHeight,
            preferredQuality = preferredQuality,
            preferVideoOnly = preferVideoOnly,
            allowAdaptiveManifests = allowAdaptiveManifests,
            preferAdaptiveManifests = preferAdaptiveManifests,
            preferManifests = preferManifests,
            hdrSupported = hdrSupported,
            videoDurationMs = durationMs,
        )?.takeIf { playback -> playback.videoUrl.isNotBlank() }
            ?: throw YouTubeExtractionException("No playable stream found for $videoPageUrl")
    }

    private fun selectBestStreamUrl(
        progressiveStreams: List<VideoStream>,
        videoOnlyStreams: List<VideoStream>,
        audioStreams: List<AudioStream>,
        dashUrl: String?,
        hlsUrl: String?,
        screenHeight: Int,
        preferredQuality: String,
        preferVideoOnly: Boolean,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
        preferManifests: Boolean,
        hdrSupported: Boolean = true,
        videoDurationMs: Long = 0L,
    ): PlaybackStreams? {
        // Adaptive-first (like the official YouTube/TizenTube player): a DASH
        // manifest starts quickly without parsing thousands of multi-hour HLS DVR
        // segments. Keep HLS as a fallback rather than bypassing direct streams.
        if (preferManifests && allowAdaptiveManifests) {
            selectAdaptiveManifest(dashUrl)?.let { return it }
        }
        val targetHeight = resolveTargetHeight(screenHeight, preferredQuality)
        val minimumFallbackHeight = minimumAllowedHeight(targetHeight)
        val playableProgressiveStreams =
            progressiveStreams.filter { !it.isVideoOnly() && it.isUrl() && it.getContent().isNotBlank() }
        val playableVideoOnlyStreams =
            videoOnlyStreams.filter { it.isUrl() && it.getContent().isNotBlank() }
        val primaryStreams =
            if (preferVideoOnly && playableVideoOnlyStreams.isNotEmpty()) {
                playableVideoOnlyStreams
            } else {
                playableProgressiveStreams
            }
        val secondaryStreams =
            if (primaryStreams === playableVideoOnlyStreams) {
                playableProgressiveStreams
            } else {
                playableVideoOnlyStreams
            }
        Timber.tag(TAG).i(
            "Evaluating YouTube streams (preferred=%s, progressive=%s, videoOnly=%s, mode=%s, hdrSupported=%s)",
            preferredQuality,
            playableProgressiveStreams.size,
            playableVideoOnlyStreams.size,
            if (primaryStreams === playableVideoOnlyStreams) "videoOnlyPreferred" else "progressivePreferred",
            hdrSupported,
        )
        selectCandidatePlayback(
            candidates = primaryStreams,
            audioStreams = audioStreams,
            dashUrl = dashUrl,
            targetHeight = targetHeight,
            allowAdaptiveManifests = allowAdaptiveManifests,
            preferAdaptiveManifests = preferAdaptiveManifests,
            hdrSupported = hdrSupported,
            videoDurationMs = videoDurationMs,
        )?.let { return it }

        selectCandidatePlayback(
            candidates = secondaryStreams,
            audioStreams = audioStreams,
            dashUrl = dashUrl,
            targetHeight = targetHeight,
            allowAdaptiveManifests = allowAdaptiveManifests,
            preferAdaptiveManifests = preferAdaptiveManifests,
            hdrSupported = hdrSupported,
            videoDurationMs = videoDurationMs,
        )?.let { return it }

        return selectFallbackPlayback(
            playableProgressiveStreams = playableProgressiveStreams,
            playableAnyStreams = playableProgressiveStreams + playableVideoOnlyStreams,
            audioStreams = audioStreams,
            dashUrl = dashUrl,
            hlsUrl = hlsUrl,
            targetHeight = targetHeight,
            minimumFallbackHeight = minimumFallbackHeight,
            preferredQuality = preferredQuality,
            preferVideoOnly = preferVideoOnly,
            allowAdaptiveManifests = allowAdaptiveManifests,
            hdrSupported = hdrSupported,
            videoDurationMs = videoDurationMs,
        )
    }

    private fun selectAdaptiveManifest(dashUrl: String?): PlaybackStreams? {
        dashUrl?.takeIf { it.isNotBlank() }?.let {
            Log.i(TAG, "STREAM PICKED: DASH manifest (adaptive)")
            return PlaybackStreams(videoUrl = it)
        }
        return null
    }

    internal fun selectBestStreamUrlForTest(
        progressiveStreams: List<VideoStream> = emptyList(),
        videoOnlyStreams: List<VideoStream> = emptyList(),
        audioStreams: List<AudioStream> = emptyList(),
        dashUrl: String? = null,
        hlsUrl: String? = null,
        screenHeight: Int = 1080,
        preferredQuality: String = "1080p",
        preferVideoOnly: Boolean = true,
        allowAdaptiveManifests: Boolean = true,
        preferAdaptiveManifests: Boolean = false,
        preferManifests: Boolean = true,
        hdrSupported: Boolean = true,
    ): PlaybackStreams? =
        selectBestStreamUrl(
            progressiveStreams = progressiveStreams,
            videoOnlyStreams = videoOnlyStreams,
            audioStreams = audioStreams,
            dashUrl = dashUrl,
            hlsUrl = hlsUrl,
            screenHeight = screenHeight,
            preferredQuality = preferredQuality,
            preferVideoOnly = preferVideoOnly,
            allowAdaptiveManifests = allowAdaptiveManifests,
            preferAdaptiveManifests = preferAdaptiveManifests,
            preferManifests = preferManifests,
            hdrSupported = hdrSupported,
        )

    private fun resolveTargetHeight(
        screenHeight: Int,
        preferredQuality: String,
    ): Int =
        resolveTargetHeight(
            screenHeight = screenHeight,
            preferredQuality = preferredQuality,
            supportsUhdDecoding = ::supportsUhdDecoding,
        )

    internal fun resolveTargetHeightForTest(
        screenHeight: Int,
        preferredQuality: String,
        supportsUhdDecoding: Boolean,
    ): Int =
        resolveTargetHeight(
            screenHeight = screenHeight,
            preferredQuality = preferredQuality,
            supportsUhdDecoding = { supportsUhdDecoding },
        )

    private fun resolveTargetHeight(
        screenHeight: Int,
        preferredQuality: String,
        supportsUhdDecoding: () -> Boolean,
    ): Int {
        val effectiveScreenHeight =
            if (isAmlogicDevice() && screenHeight in 1 until 1080) {
                1080
            } else {
                screenHeight
            }
        val screenTargetHeight = targetHeightForScreen(effectiveScreenHeight)
        val qualityTargetHeight = preferredHeightForQuality(preferredQuality)
        // "best" (Highest Available) matches the display, except 1080p screens
        // backed by a hardware 4K VP9/AV1 decoder (e.g. 4K streaming boxes on a
        // 1080p TV) step up to 1440p for sharper supersampled bitrates without
        // forcing heavy 4K streams by default.
        val targetHeight =
            if (preferredQuality.trim().equals("best", ignoreCase = true)) {
                when {
                    screenTargetHeight >= 2160 -> 2160
                    screenTargetHeight >= 1440 -> 1440
                    screenHeight >= 1080 && supportsUhdDecoding() -> 1440
                    else -> minOf(screenTargetHeight, 2160)
                }
            } else if (qualityTargetHeight > 0) {
                qualityTargetHeight
            } else {
                screenTargetHeight
            }
        Log.i(
            TAG,
            "Screen: ${screenHeight}p (effective=${effectiveScreenHeight}p, screenTarget=${screenTargetHeight}p), quality=$preferredQuality, targeting: ${targetHeight}p",
        )
        return targetHeight
    }

    private fun selectCandidatePlayback(
        candidates: List<VideoStream>,
        audioStreams: List<AudioStream>,
        dashUrl: String?,
        targetHeight: Int,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
        hdrSupported: Boolean = true,
        videoDurationMs: Long = 0L,
    ): PlaybackStreams? {
        val selection = selectPreferredStream(candidates, targetHeight, hdrSupported) ?: return null
        if (shouldPreferDashManifest(dashUrl, selection, targetHeight, allowAdaptiveManifests, preferAdaptiveManifests)) {
            Log.i(TAG, "STREAM PICKED: DASH manifest preferred for ${targetHeight}p over ${describeStream(selection)}")
            return PlaybackStreams(videoUrl = checkNotNull(dashUrl))
        }
        return playbackStreamsFor(selection, audioStreams, videoDurationMs)?.also {
            logSelectedStream(selection)
        }
    }

    private fun selectFallbackPlayback(
        playableProgressiveStreams: List<VideoStream>,
        playableAnyStreams: List<VideoStream>,
        audioStreams: List<AudioStream>,
        dashUrl: String?,
        hlsUrl: String?,
        targetHeight: Int,
        minimumFallbackHeight: Int,
        preferredQuality: String,
        preferVideoOnly: Boolean,
        allowAdaptiveManifests: Boolean,
        hdrSupported: Boolean = true,
        videoDurationMs: Long = 0L,
    ): PlaybackStreams? {
        val progressiveBudget =
            preferSdrWhenUnsupported(
                playableProgressiveStreams.filter { stream -> streamHeight(stream) in minimumFallbackHeight..targetHeight },
                hdrSupported,
            )
        val anyBudget =
            preferSdrWhenUnsupported(
                playableAnyStreams.filter { stream -> streamHeight(stream) in minimumFallbackHeight..targetHeight },
                hdrSupported,
            )
        // Fallbacks stay within budget AND above the bitrate floor: a weak
        // high-res file (e.g. 720p at 140kbps) must not beat a strong lower
        // one. Anything weaker falls through to adaptive DASH (which carries
        // proper-bitrate renditions) or skips the video entirely.
        return progressiveBudget
            .filter(::meetsBitrateFloor)
            .sortedWith(streamQualityComparator(hdrSupported = hdrSupported))
            .firstOrNull()
            ?.let { stream ->
                Log.w(TAG, "STREAM FALLBACK 1 (quality floor ${minimumFallbackHeight}p): ${describeStream(stream)}")
                PlaybackStreams(
                    videoUrl = stream.getContent(),
                    dashMediaSpec = buildDashMediaSpec(stream, null, videoDurationMs),
                )
            }
            ?: anyBudget
                .filter(::meetsBitrateFloor)
                .sortedWith(streamQualityComparator(hdrSupported = hdrSupported))
                .firstOrNull()
                ?.let { stream ->
                    Log.w(TAG, "STREAM FALLBACK 2 (quality floor ${minimumFallbackHeight}p): ${describeStream(stream)}")
                    playbackStreamsFor(stream, audioStreams, videoDurationMs)
                        ?: PlaybackStreams(
                            videoUrl = stream.getContent(),
                            dashMediaSpec = buildDashMediaSpec(stream, null, videoDurationMs),
                        )
                }
            ?: dashUrl?.takeIf { allowAdaptiveManifests && it.isNotBlank() }?.let {
                Log.w(TAG, "STREAM FALLBACK 3 (dash): using DASH manifest URL")
                PlaybackStreams(videoUrl = it)
            }
            ?: hlsUrl?.takeIf { allowAdaptiveManifests && it.isNotBlank() }?.let {
                Log.w(TAG, "STREAM FALLBACK 4 (hls): using HLS manifest URL")
                PlaybackStreams(videoUrl = it)
            }
            ?: run {
                Timber.tag(TAG).w(
                    "No playable YouTube stream found for target=%sp (preference=%s progressive=%s videoOnly=%s dash=%s hls=%s preferVideoOnly=%s)",
                    targetHeight,
                    preferredQuality,
                    playableProgressiveStreams.size,
                    playableAnyStreams.size - playableProgressiveStreams.size,
                    !dashUrl.isNullOrBlank(),
                    !hlsUrl.isNullOrBlank(),
                    preferVideoOnly,
                )
                null
            }
    }

    private fun playbackStreamsFor(
        stream: VideoStream,
        audioStreams: List<AudioStream>,
        videoDurationMs: Long = 0L,
    ): PlaybackStreams? {
        if (!stream.isVideoOnly()) {
            return PlaybackStreams(
                videoUrl = stream.getContent(),
                dashMediaSpec = buildDashMediaSpec(stream, null, videoDurationMs),
            )
        }

        val audioStream = selectBestAudioStream(audioStreams)
        if (audioStream == null) {
            Timber.tag(TAG).w("No audio-only stream available to merge with %s", describeStream(stream))
            return null
        }

        Log.i(
            TAG,
            "AUDIO PICKED: codec=${audioStream.getCodec()} itag=${audioStream.getItag()} bitrate=${audioBitrate(audioStream)}",
        )
        return PlaybackStreams(
            videoUrl = stream.getContent(),
            audioUrl = audioStream.getContent(),
            dashMediaSpec = buildDashMediaSpec(stream, audioStream, videoDurationMs),
        )
    }

    internal fun buildDashMediaSpec(
        videoStream: VideoStream,
        audioStream: AudioStream?,
        videoDurationMs: Long = 0L,
    ): YouTubeDashMediaSpec? {
        val videoTrack = buildDashVideoTrackSpec(videoStream) ?: return null
        val audioTrack = audioStream?.let(::buildDashAudioTrackSpec)
        val resolvedDurationMs =
            videoDurationMs.takeIf { it > 0L }
                ?: runCatching { videoStream.getItagItem()?.getApproxDurationMs() }.getOrNull()?.takeIf { it > 0L }
                ?: 0L
        return YouTubeDashMediaSpec(
            video = videoTrack,
            audio = audioTrack,
            durationMs = resolvedDurationMs,
        )
    }

    private fun buildDashVideoTrackSpec(stream: VideoStream): YouTubeDashTrackSpec? {
        val url = runCatching { stream.getContent() }.getOrNull().orEmpty()
        if (!stream.isUrl() || url.isBlank()) return null
        val initStart = stream.getInitStart()
        val initEnd = stream.getInitEnd()
        val indexStart = stream.getIndexStart()
        val indexEnd = stream.getIndexEnd()
        val codecs = stream.getCodec().orEmpty()
        val mimeType =
            YouTubeDashSpecCodec.resolveVideoMimeType(
                formatMimeType = stream.getFormat()?.mimeType,
                codecs = codecs,
                streamUrl = url,
            )
        val track =
            YouTubeDashTrackSpec(
                url = url,
                mimeType = mimeType,
                codecs = codecs,
                bandwidth = stream.getBitrate().coerceAtLeast(0),
                width = stream.getWidth().coerceAtLeast(0),
                height = streamHeight(stream).coerceAtLeast(0),
                frameRate = stream.getFps().coerceAtLeast(0),
                initStart = initStart,
                initEnd = initEnd,
                indexStart = indexStart,
                indexEnd = indexEnd,
            )
        return track.takeIf { it.hasValidRanges() }
    }

    private fun buildDashAudioTrackSpec(stream: AudioStream): YouTubeDashTrackSpec? {
        val url = runCatching { stream.getContent() }.getOrNull().orEmpty()
        if (!stream.isUrl() || url.isBlank()) return null
        val itagItem = runCatching { stream.getItagItem() }.getOrNull() ?: return null
        val initStart = itagItem.getInitStart()
        val initEnd = itagItem.getInitEnd()
        val indexStart = itagItem.getIndexStart()
        val indexEnd = itagItem.getIndexEnd()
        val codecs = stream.getCodec().orEmpty()
        val mimeType =
            YouTubeDashSpecCodec.resolveAudioMimeType(
                formatMimeType = stream.getFormat()?.mimeType,
                codecs = codecs,
                streamUrl = url,
            )
        val track =
            YouTubeDashTrackSpec(
                url = url,
                mimeType = mimeType,
                codecs = codecs,
                bandwidth = audioBitrate(stream),
                initStart = initStart,
                initEnd = initEnd,
                indexStart = indexStart,
                indexEnd = indexEnd,
            )
        return track.takeIf { it.hasValidRanges() }
    }

    private fun selectPreferredStream(
        streams: List<VideoStream>,
        targetHeight: Int,
        hdrSupported: Boolean = true,
    ): VideoStream? =
        selectBestVideoStream(streams, targetHeight, allowUnsupportedFallback = false, hdrSupported = hdrSupported)
            ?: selectBestVideoStream(streams, targetHeight, allowUnsupportedFallback = true, hdrSupported = hdrSupported)

    private fun shouldPreferDashManifest(
        dashUrl: String?,
        selectedStream: VideoStream?,
        targetHeight: Int,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
    ): Boolean {
        if (
            !allowAdaptiveManifests ||
            !preferAdaptiveManifests ||
            dashUrl.isNullOrBlank() ||
            selectedStream == null ||
            targetHeight < MIN_DASH_PREFERRED_HEIGHT
        ) {
            return false
        }

        val selectedHeight = streamHeight(selectedStream)
        val selectedCodec = selectedStream.getCodec().orEmpty().lowercase(Locale.US)
        val selectedNeedsAdaptiveHelp =
            selectedHeight < targetHeight ||
                !meetsBitrateFloor(selectedStream) ||
                (
                    selectedHeight >= 2160 &&
                        (selectedCodec.contains("vp9") || selectedCodec.contains("av01") || selectedCodec.contains("av1"))
                )

        return selectedNeedsAdaptiveHelp
    }

    private fun selectStreamContent(
        streams: List<VideoStream>,
        targetHeight: Int,
        allowUnsupportedFallback: Boolean,
    ): String? =
        selectBestVideoStream(streams, targetHeight, allowUnsupportedFallback)?.let { stream ->
            logSelectedStream(stream)
            stream.getContent()
        }

    private fun selectBestVideoStream(
        streams: List<VideoStream>,
        targetHeight: Int,
        allowUnsupportedFallback: Boolean = false,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport = ::decoderSupport,
        hdrSupported: Boolean = true,
    ): VideoStream? {
        val minimumHeight = minimumAllowedHeight(targetHeight)
        val deviceSafeCandidates =
            streams
                .let(::applyDeviceCodecRestrictions)
                .let { candidates -> preferSdrWhenUnsupported(candidates, hdrSupported) }
                .filter { streamHeight(it) > 0 }
                .filter { streamHeight(it) >= minimumHeight }
                .filter { streamHeight(it) <= maxTargetHeight(targetHeight) }
        val aspectRatioCandidates = deviceSafeCandidates.filter(::hasPreferredAspectRatio)
        val sizeConstrainedCandidates = aspectRatioCandidates.ifEmpty { deviceSafeCandidates }
        if (sizeConstrainedCandidates.isEmpty()) {
            Timber.tag(TAG).w(
                "Rejecting YouTube streams because no candidates fit target=%sp min=%sp (available=%s)",
                targetHeight,
                minimumHeight,
                streams.map { stream -> "${streamHeight(stream)}p/itag=${stream.getItag()}" },
            )
            return null
        }

        val preferredCandidates =
            sizeConstrainedCandidates.filter { candidate ->
                streamHeight(candidate) in MIN_PREFERRED_PROGRESSIVE_HEIGHT..targetHeight &&
                    candidate.getItag() !in REJECTED_LOW_QUALITY_ITAGS
            }
        val rankedCandidates =
            preferredCandidates.ifEmpty { sizeConstrainedCandidates }
        val strictPreferredMinimumHeight = strictMinimumPreferredHeight(targetHeight)
        val strictCandidates =
            rankedCandidates.filter { candidate ->
                streamHeight(candidate) >= strictPreferredMinimumHeight
            }
        val supportPriority =
            buildList {
                add(DecoderSupport.SUPPORTED)
                add(DecoderSupport.UNKNOWN)
                if (allowUnsupportedFallback) {
                    add(DecoderSupport.UNSUPPORTED)
                }
            }

        pickBestFromSupportTiers(strictCandidates, targetHeight, supportPriority, supportResolver, hdrSupported)?.let { return it }
        if (strictCandidates.size != rankedCandidates.size) {
            pickBestFromSupportTiers(rankedCandidates, targetHeight, supportPriority, supportResolver, hdrSupported)?.let { return it }
        }

        return null
    }

    internal fun selectBestVideoStreamForTest(
        streams: List<VideoStream>,
        targetHeight: Int,
        allowUnsupportedFallback: Boolean = false,
        supportedItags: Set<Int> = emptySet(),
        unsupportedItags: Set<Int> = emptySet(),
        hdrSupported: Boolean = true,
    ): VideoStream? =
        selectBestVideoStream(
            streams = streams,
            targetHeight = targetHeight,
            allowUnsupportedFallback = allowUnsupportedFallback,
            hdrSupported = hdrSupported,
            supportResolver = { _, stream ->
                when (stream.getItag()) {
                    in supportedItags -> DecoderSupport.SUPPORTED
                    in unsupportedItags -> DecoderSupport.UNSUPPORTED
                    else -> DecoderSupport.UNKNOWN
                }
            },
        )

    internal fun selectBestAudioStreamForTest(audioStreams: List<AudioStream>): AudioStream? = selectBestAudioStream(audioStreams)

    private fun selectBestAudioStream(audioStreams: List<AudioStream>): AudioStream? =
        audioStreams
            .filter { stream -> stream.isUrl() && stream.getContent().isNotBlank() }
            .sortedWith(audioStreamComparator())
            .firstOrNull()

    private fun audioStreamComparator(): Comparator<AudioStream> =
        compareBy<AudioStream> { audioCodecPriorityIndex(it) }
            .thenByDescending(::audioBitrate)

    private fun audioCodecPriorityIndex(stream: AudioStream): Int {
        val codec = stream.getCodec().orEmpty().lowercase(Locale.US)
        return when {
            codec.contains("mp4a") || codec.contains("aac") -> 0
            codec.contains("opus") -> 1
            codec.contains("vorbis") -> 2
            else -> 3
        }
    }

    private fun audioBitrate(stream: AudioStream): Int = maxOf(stream.getBitrate(), stream.getAverageBitrate())

    private fun pickBestFromSupportTiers(
        candidates: List<VideoStream>,
        targetHeight: Int,
        supportPriority: List<DecoderSupport>,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport,
        hdrSupported: Boolean,
    ): VideoStream? {
        if (candidates.isEmpty()) {
            return null
        }

        supportPriority.forEach { support ->
            val supportCandidates =
                candidates.filter { candidate ->
                    supportResolver(codecFamily(candidate), candidate) == support
                }
            if (supportCandidates.isEmpty()) {
                return@forEach
            }
            selectBestVideoStreamFromTier(supportCandidates, targetHeight, supportResolver, hdrSupported)?.let { return it }
        }
        return null
    }

    private fun applyDeviceCodecRestrictions(streams: List<VideoStream>): List<VideoStream> {
        if (!isAmlogicDevice()) {
            return streams
        }

        val nonAv1Candidates =
            streams.filter { stream ->
                codecFamily(stream) != CodecFamily.AV1
            }
        if (nonAv1Candidates.size != streams.size) {
            Log.i(
                TAG,
                "Applying Amlogic safe codec restriction: removing AV1 streams (${nonAv1Candidates.size}/${streams.size} streams remain)",
            )
        }
        return nonAv1Candidates.ifEmpty { streams }
    }

    private fun selectBestVideoStreamFromTier(
        streams: List<VideoStream>,
        preferredHeight: Int,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport,
        hdrSupported: Boolean,
    ): VideoStream? {
        resolutionPriority(preferredHeight).forEach { resolution ->
            selectBestStreamAtResolution(
                streams = streams,
                resolution = resolution,
                supportResolver = supportResolver,
                requireBitrateFloor = true,
                hdrSupported = hdrSupported,
            )?.let { return it }
        }

        Timber.tag(TAG).w("No preferred YouTube stream quality found, using best available fallback")
        return streams.sortedWith(streamQualityComparator(supportResolver, hdrSupported)).firstOrNull()
    }

    private fun selectBestStreamAtResolution(
        streams: List<VideoStream>,
        resolution: Int,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport,
        requireBitrateFloor: Boolean,
        hdrSupported: Boolean,
    ): VideoStream? {
        val atResolution = streams.filter { streamHeight(it) == resolution }
        if (atResolution.isEmpty()) {
            return null
        }

        val candidates =
            if (requireBitrateFloor) {
                atResolution.filter(::meetsBitrateFloor)
            } else {
                atResolution
            }

        if (candidates.isEmpty()) {
            return null
        }

        // Compare by codec family (so SDR "vp9" never shadows HDR "vp09" when both exist).
        CODEC_FAMILY_PRIORITY.forEach { family ->
            candidates
                .filter { stream -> codecFamily(stream) == family }
                .sortedWith(streamQualityComparator(supportResolver, hdrSupported))
                .firstOrNull()
                ?.let { return it }
        }

        return candidates.sortedWith(streamQualityComparator(supportResolver, hdrSupported)).firstOrNull()
    }

    private fun resolutionPriority(preferredHeight: Int): List<Int> =
        buildList {
            add(preferredHeight)
            // Nearest above first (a strong 1080p beats a starved 720p when
            // targeting 720p), then below in descending order. Entries above
            // maxTargetHeight simply find no candidates downstream.
            addAll(RESOLUTION_PRIORITY.filter { it > preferredHeight }.sorted())
            addAll(RESOLUTION_PRIORITY.filter { it < preferredHeight })
        }.distinct()

    private fun streamHeight(stream: VideoStream): Int {
        if (stream.getHeight() > 0) {
            return stream.getHeight()
        }

        val fromResolution =
            RESOLUTION_REGEX
                .find(stream.getResolution())
                ?.groupValues
                ?.getOrNull(1)
                ?.toIntOrNull()
        if (fromResolution != null) {
            return fromResolution
        }

        return RESOLUTION_REGEX
            .find(stream.getQuality().orEmpty())
            ?.groupValues
            ?.getOrNull(1)
            ?.toIntOrNull()
            ?: 0
    }

    private fun codecScore(stream: VideoStream): Int {
        val codec = stream.getCodec().orEmpty().lowercase(Locale.US)
        return when {
            codec.contains("vp9") || codec.contains("vp09") -> 3
            codec.contains("avc") || codec.contains("h264") -> 2
            codec.contains("av01") || codec.contains("av1") -> 1
            else -> 0
        }
    }

    private fun codecPriorityIndex(stream: VideoStream): Int {
        val codec = stream.getCodec().orEmpty().lowercase(Locale.US)
        return CODEC_PRIORITY.indexOfFirst(codec::contains).takeIf { it >= 0 } ?: CODEC_PRIORITY.size
    }

    private fun codecPenalty(
        stream: VideoStream,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport,
    ): Int {
        val codecFamily = codecFamily(stream)
        return when (supportResolver(codecFamily, stream)) {
            DecoderSupport.SUPPORTED -> {
                when (codecFamily) {
                    CodecFamily.VP9 -> 0
                    CodecFamily.AVC -> 100
                    CodecFamily.AV1 -> 200
                    CodecFamily.OTHER -> 300
                }
            }

            DecoderSupport.UNKNOWN -> {
                when (codecFamily) {
                    CodecFamily.VP9 -> 0
                    CodecFamily.AVC -> 100
                    CodecFamily.AV1 -> 200
                    CodecFamily.OTHER -> 300
                }
            }

            DecoderSupport.UNSUPPORTED -> {
                when (codecFamily) {
                    CodecFamily.VP9 -> 2_000

                    // Heavily penalize but still allow if no other choice
                    CodecFamily.AVC -> 2_100

                    CodecFamily.AV1 -> 5_200

                    // AV1 is risky on some TV chips, keep high penalty
                    CodecFamily.OTHER -> 3_300
                }
            }
        }
    }

    private fun logSelectedStream(stream: VideoStream) {
        Log.i(TAG, "STREAM PICKED: ${describeStream(stream)}")
    }

    private fun describeStream(stream: VideoStream): String =
        "${streamHeight(
            stream,
        )}p codec=${stream.getCodec()} itag=${stream.getItag()} bitrate=${stream.getBitrate()} support=${decoderSupport(
            codecFamily(stream),
            stream,
        )}"

    private fun streamQualityComparator(
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport = ::decoderSupport,
        hdrSupported: Boolean = true,
    ): Comparator<VideoStream> =
        compareByDescending<VideoStream> { streamHeight(it) }
            .thenByDescending { meetsBitrateFloor(it) }
            .thenBy { codecPenalty(it, supportResolver) }
            .thenByDescending { codecScore(it) }
            .thenByDescending { hdrSupported && isHdrStream(it) }
            .thenByDescending { it.getBitrate() }
            .thenBy { codecPriorityIndex(it) }

    private fun meetsBitrateFloor(stream: VideoStream): Boolean {
        val bitrate = stream.getBitrate()
        if (bitrate <= 0) {
            return true
        }

        val floor =
            when {
                streamHeight(stream) >= 2160 -> 12_000_000
                streamHeight(stream) >= 1440 -> 8_000_000
                streamHeight(stream) >= 1080 -> 4_500_000
                streamHeight(stream) >= 720 -> 2_500_000
                streamHeight(stream) >= 480 -> 1_200_000
                else -> 0
            }
        return bitrate >= floor
    }

    private fun decoderSupport(
        codecFamily: CodecFamily,
        stream: VideoStream,
    ): DecoderSupport {
        if (isKnownUnsupportedTvCodecPath(codecFamily, stream)) {
            return DecoderSupport.UNSUPPORTED
        }

        val mimeType = codecFamily.mimeType ?: return DecoderSupport.UNKNOWN
        val streamSize = streamSize(stream) ?: return decoderAvailability(mimeType)
        val cacheKey = DecoderSupportKey(mimeType, streamSize.first, streamSize.second)

        synchronized(decoderSupportCache) {
            decoderSupportCache[cacheKey]?.let { return it }
        }

        val support = inspectDecoderSupport(mimeType, streamSize)

        synchronized(decoderSupportCache) {
            decoderSupportCache[cacheKey] = support
        }
        return support
    }

    private fun inspectDecoderSupport(
        mimeType: String,
        streamSize: Pair<Int, Int>,
        hardwareOnly: Boolean = false,
    ): DecoderSupport =
        runCatching {
            val decoders =
                MediaCodecList(MediaCodecList.ALL_CODECS)
                    .codecInfos
                    .asSequence()
                    .filterNot { it.isEncoder }
                    .filter { codecInfo ->
                        !hardwareOnly || isHardwareVideoDecoder(codecInfo)
                    }.filter { codecInfo ->
                        codecInfo.supportedTypes.any { it.equals(mimeType, ignoreCase = true) }
                    }.toList()

            when {
                decoders.isEmpty() -> DecoderSupport.UNSUPPORTED
                decoders.any { codecInfo -> codecSupportsSize(codecInfo, mimeType, streamSize) } -> DecoderSupport.SUPPORTED
                else -> DecoderSupport.UNSUPPORTED
            }
        }.getOrElse { exception ->
            Timber.tag(TAG).w(
                exception,
                "Failed to inspect decoder support for %s at %sx%s",
                mimeType,
                streamSize.first,
                streamSize.second,
            )
            DecoderSupport.UNKNOWN
        }

    private fun isHardwareVideoDecoder(codecInfo: MediaCodecInfo): Boolean =
        isHardwareVideoDecoderForTest(
            name = codecInfo.name,
            isSoftwareOnly = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) codecInfo.isSoftwareOnly else null,
            isHardwareAccelerated = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) codecInfo.isHardwareAccelerated else null,
        )

    internal fun isHardwareVideoDecoderForTest(
        name: String,
        isSoftwareOnly: Boolean? = null,
        isHardwareAccelerated: Boolean? = null,
    ): Boolean {
        if (isSoftwareOnly == true || isHardwareAccelerated == false) {
            return false
        }
        val normalized = name.lowercase(Locale.US)
        if (
            normalized.startsWith("omx.google.") ||
            normalized.startsWith("c2.android.") ||
            normalized.startsWith("omx.ffmpeg.") ||
            normalized.contains(".sw.") ||
            normalized.endsWith(".sw")
        ) {
            return false
        }
        return true
    }

    private fun codecSupportsSize(
        codecInfo: android.media.MediaCodecInfo,
        mimeType: String,
        streamSize: Pair<Int, Int>,
    ): Boolean {
        val supportedType =
            codecInfo.supportedTypes.firstOrNull { it.equals(mimeType, ignoreCase = true) }
                ?: return false
        val capabilities = codecInfo.getCapabilitiesForType(supportedType)
        val videoCapabilities = capabilities.videoCapabilities ?: return true
        return videoCapabilities.isSizeSupported(streamSize.first, streamSize.second) ||
            videoCapabilities.isSizeSupported(streamSize.second, streamSize.first)
    }

    private fun decoderAvailability(mimeType: String): DecoderSupport {
        synchronized(decoderAvailabilityCache) {
            decoderAvailabilityCache[mimeType]?.let { return it }
        }

        val support =
            runCatching {
                val hasDecoder =
                    MediaCodecList(MediaCodecList.ALL_CODECS)
                        .codecInfos
                        .asSequence()
                        .filterNot { it.isEncoder }
                        .any { codecInfo ->
                            codecInfo.supportedTypes.any { it.equals(mimeType, ignoreCase = true) }
                        }
                if (hasDecoder) {
                    DecoderSupport.UNKNOWN
                } else {
                    DecoderSupport.UNSUPPORTED
                }
            }.getOrElse { exception ->
                Timber.tag(TAG).w(exception, "Failed to inspect decoder availability for %s", mimeType)
                DecoderSupport.UNKNOWN
            }

        synchronized(decoderAvailabilityCache) {
            decoderAvailabilityCache[mimeType] = support
        }
        return support
    }

    private fun codecFamily(stream: VideoStream): CodecFamily {
        val codec = stream.getCodec().orEmpty().lowercase(Locale.US)
        return when {
            codec.contains("av01") -> CodecFamily.AV1
            codec.contains("vp09") || codec.contains("vp9") -> CodecFamily.VP9
            codec.contains("avc") -> CodecFamily.AVC
            else -> CodecFamily.OTHER
        }
    }

    private fun streamSize(stream: VideoStream): Pair<Int, Int>? {
        actualStreamSize(stream)?.let { return it }

        val height = streamHeight(stream)
        if (height <= 0) {
            return null
        }

        val width = (height * 16f / 9f).toInt().coerceAtLeast(1)
        return Pair(width, height)
    }

    internal fun hasPreferredAspectRatioForTest(resolution: String): Boolean =
        streamSizeFromResolution(resolution)?.let { (width, height) ->
            hasPreferredAspectRatio(width, height)
        } ?: true

    private fun hasPreferredAspectRatioCandidate(streams: List<VideoStream>): Boolean {
        val knownSizes = streams.mapNotNull(::actualStreamSize)
        if (knownSizes.isEmpty()) {
            return true
        }

        return knownSizes.any { (width, height) -> hasPreferredAspectRatio(width, height) }
    }

    private fun hasPreferredAspectRatio(stream: VideoStream): Boolean =
        actualStreamSize(stream)?.let { (width, height) ->
            hasPreferredAspectRatio(width, height)
        } ?: true

    private fun hasPreferredAspectRatio(
        width: Int,
        height: Int,
    ): Boolean {
        if (width <= 0 || height <= 0) {
            return true
        }

        val aspectRatio = width.toDouble() / height.toDouble()
        return aspectRatio in MIN_ACCEPTABLE_ASPECT_RATIO..MAX_ACCEPTABLE_ASPECT_RATIO
    }

    private fun actualStreamSize(stream: VideoStream): Pair<Int, Int>? = streamSizeFromResolution(stream.getResolution().orEmpty())

    private fun streamSizeFromResolution(resolution: String): Pair<Int, Int>? {
        RESOLUTION_PAIR_REGEX.find(resolution)?.let { match ->
            val width = match.groupValues.getOrNull(1)?.toIntOrNull()
            val height = match.groupValues.getOrNull(2)?.toIntOrNull()
            if (width != null && height != null) {
                return Pair(width, height)
            }
        }
        return null
    }

    private fun isKnownUnsupportedTvCodecPath(
        codecFamily: CodecFamily,
        stream: VideoStream,
    ): Boolean {
        val height = streamHeight(stream)
        if (isAmlogicDevice() && codecFamily == CodecFamily.AV1) {
            Timber.tag(TAG).w(
                "Treating %sp %s as unsupported on this device due to Amlogic AV1 decoder instability",
                height,
                stream.getCodec(),
            )
            return true
        }

        return false
    }

    private fun isAmlogicDevice(): Boolean =
        DEVICE_FINGERPRINT.contains("amlogic") ||
            DEVICE_FINGERPRINT.contains("t5d") ||
            DEVICE_FINGERPRINT.contains("rango") ||
            DEVICE_FINGERPRINT.contains("mitv")

    private fun resolveDisplay(context: Context): Display? {
        val displayManager = context.getSystemService(DisplayManager::class.java)
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            runCatching { context.display }.getOrNull() ?: displayManager?.getDisplay(Display.DEFAULT_DISPLAY)
        } else {
            displayManager?.getDisplay(Display.DEFAULT_DISPLAY)
        }
    }

    /** Returns true only when the active display advertises hardware HDR support. */
    fun displaySupportsHdr(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.N) {
            return false
        }
        val display = resolveDisplay(context) ?: return false
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            display.mode?.supportedHdrTypes?.isNotEmpty() == true || display.isHdr
        } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            display.isHdr
        } else {
            @Suppress("DEPRECATION")
            display.hdrCapabilities?.supportedHdrTypes?.isNotEmpty() == true
        }
    }

    /**
     * Resolves whether YouTube playback should request/prefer HDR streams.
     *
     * Panels like TCL/Amlogic on Android 12 advertise `display.isHdr = true` while
     * exposing only `supportedColorModes = [0]` (SDR SurfaceFlinger composition),
     * leaving un-tone-mapped HDR video milky/white. Default `auto` therefore
     * requires wide/HDR color modes below Android 14 unless the user sets `on`.
     */
    fun shouldUseHdrForYouTube(
        context: Context,
        hdrMode: String =
            com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs.hdrMode,
    ): Boolean {
        val normalizedMode = hdrMode.trim().lowercase(Locale.US)
        if (normalizedMode == "off") {
            return false
        }
        val displayHdrCapable = displaySupportsHdr(context)
        val display = resolveDisplay(context)
        val wideColorOrRatioSupported =
            if (display == null) {
                false
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                display.isHdrSdrRatioAvailable || display.isWideColorGamut
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                display.isWideColorGamut
            } else {
                false
            }
        return resolveHdrSupportForDisplay(
            hdrCapable = displayHdrCapable,
            wideColorOrRatioSupported = wideColorOrRatioSupported,
            hdrMode = normalizedMode,
        )
    }

    internal fun resolveHdrSupportForDisplay(
        hdrCapable: Boolean,
        wideColorOrRatioSupported: Boolean,
        hdrMode: String,
    ): Boolean {
        val normalizedMode = hdrMode.trim().lowercase(Locale.US)
        return when (normalizedMode) {
            "off" -> {
                false
            }

            "on" -> {
                hdrCapable
            }

            else -> {
                if (!hdrCapable) {
                    false
                } else {
                    wideColorOrRatioSupported
                }
            }
        }
    }

    private val AV1_HDR_BIT_DEPTH_REGEX = Regex("^av01\\.\\d+\\.\\d+[mh]\\.1[02](?:\\.|$)")

    internal fun isHdrCodec(codec: String?): Boolean {
        val normalized = codec.orEmpty().trim().lowercase(Locale.US)
        if (normalized.isBlank()) return false
        return normalized.contains("vp09.02") ||
            normalized.contains("vp09.03") ||
            normalized.contains("vp9.2") ||
            normalized.contains("hev1.2.") ||
            normalized.contains("hvc1.2.") ||
            normalized.contains("dvhe") ||
            normalized.contains("dvh1") ||
            AV1_HDR_BIT_DEPTH_REGEX.containsMatchIn(normalized)
    }

    private fun isHdrStream(stream: VideoStream): Boolean = stream.getItag() in HDR_ITAGS || isHdrCodec(stream.getCodec())

    private fun preferSdrWhenUnsupported(
        streams: List<VideoStream>,
        hdrSupported: Boolean,
    ): List<VideoStream> {
        if (hdrSupported || streams.isEmpty()) {
            return streams
        }
        val sdrStreams = streams.filterNot(::isHdrStream)
        if (sdrStreams.isEmpty()) {
            return streams
        }
        if (sdrStreams.size != streams.size) {
            Timber.tag(TAG).i("Filtering HDR streams on SDR display (%d/%d SDR streams remain)", sdrStreams.size, streams.size)
        }
        return sdrStreams
    }

    fun supportsUhdDecoding(): Boolean =
        // YouTube 1440p and 4K streams are VP9 or AV1 only; exclude AVC/HEVC and
        // software decoders so non-UHD 1080p TVs are never promoted into 1440p/4K.
        listOfNotNull(CodecFamily.VP9.mimeType, CodecFamily.AV1.mimeType)
            .any { mimeType ->
                inspectDecoderSupport(mimeType, 3840 to 2160, hardwareOnly = true) == DecoderSupport.SUPPORTED
            }

    @OptIn(UnstableApi::class)
    fun getScreenHeight(context: Context): Int {
        val wm = context.applicationContext.getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val display = resolveDisplay(context)
        val displayModeHeight =
            display?.let { runCatching { Util.getCurrentDisplayModeSize(context, it).y }.getOrNull() } ?: 0
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val activeHeight = display?.mode?.physicalHeight ?: 0
            val supportedHeight = display?.supportedModes?.maxOfOrNull { mode -> mode.physicalHeight } ?: 0
            val windowHeight = wm.currentWindowMetrics.bounds.height()
            return maxOf(displayModeHeight, activeHeight, supportedHeight, windowHeight).coerceAtLeast(720)
        }

        val metrics = DisplayMetrics()
        @Suppress("DEPRECATION")
        wm.defaultDisplay.getRealMetrics(metrics)
        return maxOf(displayModeHeight, metrics.heightPixels).coerceAtLeast(720)
    }

    private fun targetHeightForScreen(screenHeight: Int): Int =
        when {
            screenHeight >= 2160 -> 2160

            screenHeight >= 1440 -> 1440

            screenHeight >= 1080 -> 1080

            // Deliberately supersample 1080p on 720p screens: 1080p YouTube
            // renditions carry far higher bitrates than 720p ones, and the
            // downscale looks markedly better than native 720p playback.
            else -> 1080
        }

    private fun preferredHeightForQuality(preferredQuality: String): Int {
        val quality = preferredQuality.lowercase(Locale.US)
        return when {
            quality == "best" -> 2160

            // Ceiling only; callers resolve "best" against the screen first
            quality.contains("2160") || quality.contains("4k") -> 2160

            quality.contains("1440") -> 1440

            quality.contains("1080") -> 1080

            quality.contains("720") -> 720

            else -> 1080 // Default to 1080p if not specified
        }
    }

    // Screen-bounded ceiling: an explicit low pick may use one step above
    // its target (1080p downscaled beats starved 720p), but never 4K waste
    // for a sub-4K target, and never above the target once at/above 1080p.
    private fun maxTargetHeight(targetHeight: Int): Int = maxOf(targetHeight, 1080)

    private fun minimumAllowedHeight(targetHeight: Int): Int =
        when {
            targetHeight >= 2160 -> 1080
            targetHeight >= 1440 -> 1080
            targetHeight >= 1080 -> 720
            targetHeight >= 720 -> 480
            else -> 360
        }

    private fun strictMinimumPreferredHeight(targetHeight: Int): Int =
        when {
            targetHeight >= 2160 -> 1440
            targetHeight >= 1440 -> 1080
            targetHeight >= 1080 -> 1080
            targetHeight >= 720 -> 720
            else -> minimumAllowedHeight(targetHeight)
        }

    private class OkHttpDownloader(
        private val client: OkHttpClient,
    ) : Downloader() {
        override fun execute(request: Request): Response {
            val okHttpRequest = buildOkHttpRequest(request)

            client.newCall(okHttpRequest).execute().use { response ->
                if (response.code == 429) {
                    throw ReCaptchaException("YouTube rate-limited request (HTTP 429)", request.url())
                }
                return Response(
                    response.code,
                    response.message,
                    response.headers.toMultimap(),
                    if (request.httpMethod() == "HEAD") "" else readCappedBody(response),
                    response.request.url.toString(),
                )
            }
        }

        private fun readCappedBody(response: okhttp3.Response): String {
            val body = response.body
            val declaredLength = body.contentLength()
            if (declaredLength > MAX_DOWNLOAD_BYTES) {
                throw IOException("NewPipe response too large ($declaredLength bytes): ${response.request.url}")
            }
            body.source().use { source ->
                source.request(MAX_DOWNLOAD_BYTES + 1)
                val buffered = source.buffer
                if (buffered.size > MAX_DOWNLOAD_BYTES) {
                    throw IOException("NewPipe response exceeded ${MAX_DOWNLOAD_BYTES} bytes: ${response.request.url}")
                }
                return buffered.readUtf8()
            }
        }

        private fun buildOkHttpRequest(request: Request) =
            requestBuilder(request).let { requestBuilder ->
                when (request.httpMethod()) {
                    "POST" -> {
                        val mediaType = request.getHeader("Content-Type")?.toMediaTypeOrNull()
                        val body = (request.dataToSend() ?: ByteArray(0)).toRequestBody(mediaType)
                        requestBuilder.post(body).build()
                    }

                    "HEAD" -> {
                        requestBuilder.head().build()
                    }

                    else -> {
                        requestBuilder.get().build()
                    }
                }
            }

        private fun requestBuilder(request: Request): Builder =
            Builder()
                .url(request.url())
                .header("User-Agent", USER_AGENT)
                .header("Referer", REFERER)
                .header("Origin", ORIGIN)
                .also { requestBuilder ->
                    request.headers().forEach { (name, values) ->
                        if (name.isBlank()) {
                            return@forEach
                        }

                        requestBuilder.removeHeader(name)
                        values.forEach { value ->
                            requestBuilder.addHeader(name, value)
                        }
                    }
                }

        private fun Request.getHeader(name: String): String? = headers()[name]?.firstOrNull()
    }

    private const val MAX_DOWNLOAD_BYTES = 8L * 1024L * 1024L // YouTube pages/manifests are KBs; refuse absurd bodies before OOM
    private val DEVICE_FINGERPRINT =
        listOf(
            Build.HARDWARE,
            Build.BOARD,
            Build.DEVICE,
            Build.MANUFACTURER,
            Build.MODEL,
        ).joinToString(" ") { value ->
            value.orEmpty()
        }.lowercase(Locale.US)
    private const val MIN_DASH_PREFERRED_HEIGHT = 1080
    private const val MIN_PREFERRED_PROGRESSIVE_HEIGHT = 1080
    private const val MIN_ACCEPTABLE_ASPECT_RATIO = 1.70
    private const val MAX_ACCEPTABLE_ASPECT_RATIO = 1.90
    private val RESOLUTION_PRIORITY = listOf(2160, 1440, 1080, 720, 480)
    private val CODEC_FAMILY_PRIORITY = listOf(CodecFamily.VP9, CodecFamily.AVC, CodecFamily.AV1, CodecFamily.OTHER)
    private val CODEC_PRIORITY = listOf("vp9", "vp09", "avc1", "avc", "av01", "av1")
    private val HDR_ITAGS =
        setOf(
            330,
            331,
            332,
            333,
            334,
            335,
            336,
            337,
            631,
            632,
            633,
            634,
            635,
            636,
            639,
            642,
            694,
            695,
            696,
            697,
            698,
            699,
            700,
            701,
            702,
        )

    // itag 18 is 360p, 133 is 240p, 134 is 360p, 135 is 480p, 160 is 144p, 36 is 240p.
    private val REJECTED_LOW_QUALITY_ITAGS = setOf(18, 36, 133, 134, 135, 160)
    private val RESOLUTION_REGEX = Regex("(\\d{3,4})p")
    private val RESOLUTION_PAIR_REGEX = Regex("(\\d{3,4})\\s*[xX]\\s*(\\d{3,4})")
    private val decoderSupportCache = mutableMapOf<DecoderSupportKey, DecoderSupport>()
    private val decoderAvailabilityCache = mutableMapOf<String, DecoderSupport>()

    private fun extractVideoId(videoPageUrl: String): String? {
        QUERY_VIDEO_ID_REGEX
            .find(videoPageUrl)
            ?.groupValues
            ?.getOrNull(1)
            ?.takeIf { it.isNotBlank() }
            ?.let { return it }

        val trimmedPath =
            videoPageUrl
                .substringAfter("://", videoPageUrl)
                .substringAfter('/', "")
                .substringBefore('?')
                .substringBefore('#')
                .substringAfterLast('/')

        // A bare endpoint path (".../watch" with no ?v=) is not a video ID;
        // without this guard every malformed URL collapsed to cache key "watch".
        return trimmedPath.takeIf { it.isNotBlank() && it.lowercase(Locale.US) !in NON_VIDEO_ID_PATH_SEGMENTS }
    }

    fun playbackRequestHeaders(): Map<String, String> =
        mapOf(
            "User-Agent" to USER_AGENT,
            "Referer" to REFERER,
            "Origin" to ORIGIN,
        )

    private data class DecoderSupportKey(
        val mimeType: String,
        val width: Int,
        val height: Int,
    )

    private enum class CodecFamily(
        val mimeType: String?,
    ) {
        AV1("video/av01"),
        VP9("video/x-vnd.on2.vp9"),
        AVC("video/avc"),
        OTHER(null),
    }

    private enum class DecoderSupport {
        SUPPORTED,
        UNSUPPORTED,
        UNKNOWN,
    }

    private val QUERY_VIDEO_ID_REGEX = Regex("[?&]v=([^&#]+)")
    private val NON_VIDEO_ID_PATH_SEGMENTS =
        setOf(
            "watch",
            "results",
            "playlist",
            "channel",
            "feed",
            "hashtag",
            "shorts",
            "live",
        )
}
