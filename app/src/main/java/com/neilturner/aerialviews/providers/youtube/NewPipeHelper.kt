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
import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import com.neilturner.aerialviews.youtube.core.YouTubeOkHttpDownloader
import com.neilturner.aerialviews.youtube.core.YouTubeRequestConfig
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore.CodecFamily
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore.DecoderSupport
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import org.schabi.newpipe.extractor.NewPipe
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

object NewPipeHelper {
    private const val TAG = "NewPipeHelper"

    data class PlaybackStreams(
        val videoUrl: String,
        val audioUrl: String = "",
        val dashMediaSpec: YouTubeDashMediaSpec? = null,
    )

    @Volatile
    private var initialized = false

    private val httpClient: OkHttpClient by lazy { YouTubeOkHttpDownloader.defaultHttpClient() }

    fun init() {
        if (initialized) {
            return
        }

        synchronized(this) {
            if (initialized) {
                return
            }

            NewPipe.init(YouTubeOkHttpDownloader(httpClient))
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
                ?: throw YouTubeExtractionException(
                    "Could not extract a video ID from $videoPageUrl",
                    diagnosticReason = YouTubeFailureCategory.INVALID_VIDEO_INPUT,
                )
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
            throw YouTubeExtractionException(
                "Rejected non-16:9 YouTube video for $videoPageUrl",
                diagnosticReason = YouTubeFailureCategory.MISSING_SUITABLE_FORMAT,
            )
        }
        val profile = buildDevicePlaybackProfile(context)
        val durationMs = streamExtractor.length.takeIf { it > 0L }?.times(1000L) ?: 0L

        return selectBestStreamUrl(
            progressiveStreams = streamExtractor.videoStreams,
            videoOnlyStreams = streamExtractor.videoOnlyStreams,
            audioStreams = streamExtractor.audioStreams,
            dashUrl = streamExtractor.dashMpdUrl,
            hlsUrl = streamExtractor.hlsUrl,
            screenHeight = profile.screenHeight,
            preferredQuality = preferredQuality,
            preferVideoOnly = preferVideoOnly,
            allowAdaptiveManifests = allowAdaptiveManifests,
            preferAdaptiveManifests = preferAdaptiveManifests,
            preferManifests = preferManifests,
            hdrSupported = profile.hdrSupported,
            supportsUhdDecoding = profile.supportsUhdDecoding,
            excludeAv1 = profile.excludeAv1,
            isAmlogic = profile.isAmlogicDevice,
            supportResolver = profile.supportResolver,
            videoDurationMs = durationMs,
        )?.takeIf { playback -> playback.videoUrl.isNotBlank() }
            ?: throw YouTubeExtractionException(
                "No playable stream found for $videoPageUrl",
                diagnosticReason = YouTubeFailureCategory.MISSING_SUITABLE_FORMAT,
            )
    }

    internal fun buildDevicePlaybackProfile(context: Context): YouTubeStreamSelectionCore.DevicePlaybackProfile =
        YouTubeStreamSelectionCore.DevicePlaybackProfile(
            screenHeight = getScreenHeight(context),
            supportsUhdDecoding = supportsUhdDecoding(),
            hdrSupported = shouldUseHdrForYouTube(context),
            excludeAv1 = isAmlogicDevice(),
            isAmlogicDevice = isAmlogicDevice(),
            supportResolver = ::decoderSupport,
        )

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
        supportsUhdDecoding: Boolean = supportsUhdDecoding(),
        excludeAv1: Boolean = isAmlogicDevice(),
        isAmlogic: Boolean = isAmlogicDevice(),
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport = ::decoderSupport,
        videoDurationMs: Long = 0L,
    ): PlaybackStreams? {
        val targetHeight =
            YouTubeStreamSelectionCore.resolveTargetHeight(
                screenHeight = screenHeight,
                preferredQuality = preferredQuality,
                supportsUhdDecoding = supportsUhdDecoding,
                isAmlogicDevice = isAmlogic,
                logSink = { message -> Timber.tag(TAG).i(message) },
            )
        val decision =
            YouTubeStreamSelectionCore.selectBestStream(
                progressiveStreams = progressiveStreams,
                videoOnlyStreams = videoOnlyStreams,
                audioStreams = audioStreams,
                dashUrl = dashUrl,
                hlsUrl = hlsUrl,
                targetHeight = targetHeight,
                preferVideoOnly = preferVideoOnly,
                allowAdaptiveManifests = allowAdaptiveManifests,
                preferAdaptiveManifests = preferAdaptiveManifests,
                preferManifests = preferManifests,
                hdrSupported = hdrSupported,
                excludeAv1 = excludeAv1,
                supportResolver = supportResolver,
                logSink = { message -> Log.i(TAG, message) },
            ) ?: run {
                Timber.tag(TAG).w(
                    "No playable YouTube stream found for target=%sp (preference=%s dash=%s hls=%s preferVideoOnly=%s)",
                    targetHeight,
                    preferredQuality,
                    !dashUrl.isNullOrBlank(),
                    !hlsUrl.isNullOrBlank(),
                    preferVideoOnly,
                )
                return null
            }

        decision.selectedVideoStream?.let(::logSelectedStream)
        decision.selectedAudioStream?.let { audioStream ->
            Log.i(
                TAG,
                "AUDIO PICKED: codec=${audioStream.getCodec()} itag=${audioStream.getItag()} bitrate=${audioBitrate(audioStream)}",
            )
        }

        val videoStream = decision.selectedVideoStream
        val dashSpec =
            if (!decision.isDashManifest && !decision.isHlsManifest && videoStream != null) {
                buildDashMediaSpec(videoStream, decision.selectedAudioStream, videoDurationMs)
            } else {
                null
            }
        return PlaybackStreams(
            videoUrl = decision.videoUrl,
            audioUrl = decision.audioUrl,
            dashMediaSpec = dashSpec,
        )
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
        supportsUhdDecoding: Boolean = false,
        excludeAv1: Boolean = false,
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
            supportsUhdDecoding = supportsUhdDecoding,
            excludeAv1 = excludeAv1,
            isAmlogic = excludeAv1,
            supportResolver = { _, _ -> DecoderSupport.UNKNOWN },
        )

    internal fun resolveTargetHeightForTest(
        screenHeight: Int,
        preferredQuality: String,
        supportsUhdDecoding: Boolean,
        isAmlogic: Boolean = isAmlogicDevice(),
    ): Int =
        YouTubeStreamSelectionCore.resolveTargetHeight(
            screenHeight = screenHeight,
            preferredQuality = preferredQuality,
            supportsUhdDecoding = supportsUhdDecoding,
            isAmlogicDevice = isAmlogic,
        )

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
                height = YouTubeStreamSelectionCore.streamHeight(stream).coerceAtLeast(0),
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

    internal fun selectBestVideoStreamForTest(
        streams: List<VideoStream>,
        targetHeight: Int,
        allowUnsupportedFallback: Boolean = false,
        supportedItags: Set<Int> = emptySet(),
        unsupportedItags: Set<Int> = emptySet(),
        hdrSupported: Boolean = true,
        excludeAv1: Boolean = isAmlogicDevice(),
    ): VideoStream? =
        YouTubeStreamSelectionCore.selectBestVideoStream(
            streams = streams,
            targetHeight = targetHeight,
            allowUnsupportedFallback = allowUnsupportedFallback,
            hdrSupported = hdrSupported,
            excludeAv1 = excludeAv1,
            supportResolver = { _, stream ->
                when (stream.getItag()) {
                    in supportedItags -> DecoderSupport.SUPPORTED
                    in unsupportedItags -> DecoderSupport.UNSUPPORTED
                    else -> DecoderSupport.UNKNOWN
                }
            },
        )

    internal fun selectBestAudioStreamForTest(audioStreams: List<AudioStream>): AudioStream? =
        YouTubeStreamSelectionCore.selectBestAudioStream(audioStreams)

    private fun audioBitrate(stream: AudioStream): Int = YouTubeStreamSelectionCore.audioBitrate(stream)

    private fun logSelectedStream(stream: VideoStream) {
        Log.i(TAG, "STREAM PICKED: ${describeStream(stream)}")
    }

    private fun describeStream(stream: VideoStream): String =
        "${YouTubeStreamSelectionCore.streamHeight(
            stream,
        )}p codec=${stream.getCodec()} itag=${stream.getItag()} bitrate=${stream.getBitrate()} support=${decoderSupport(
            YouTubeStreamSelectionCore.codecFamily(stream),
            stream,
        )}"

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

    private fun streamSize(stream: VideoStream): Pair<Int, Int>? = YouTubeStreamSelectionCore.streamSize(stream)

    internal fun hasPreferredAspectRatioForTest(resolution: String): Boolean =
        YouTubeStreamSelectionCore.hasPreferredAspectRatio(resolution)

    private fun hasPreferredAspectRatioCandidate(streams: List<VideoStream>): Boolean =
        YouTubeStreamSelectionCore.hasPreferredAspectRatioCandidate(streams)

    private fun isKnownUnsupportedTvCodecPath(
        codecFamily: CodecFamily,
        stream: VideoStream,
    ): Boolean {
        val height = YouTubeStreamSelectionCore.streamHeight(stream)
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

    internal fun isHdrCodec(codec: String?): Boolean = YouTubeStreamSelectionCore.isHdrCodec(codec)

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
    private val decoderSupportCache = mutableMapOf<DecoderSupportKey, DecoderSupport>()
    private val decoderAvailabilityCache = mutableMapOf<String, DecoderSupport>()

    private fun extractVideoId(videoPageUrl: String): String? = YouTubeRequestConfig.extractVideoId(videoPageUrl)

    fun playbackRequestHeaders(): Map<String, String> = YouTubeRequestConfig.playbackRequestHeaders()

    private data class DecoderSupportKey(
        val mimeType: String,
        val width: Int,
        val height: Int,
    )
}
