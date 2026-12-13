package com.neilturner.aerialviews.youtube.core

import okhttp3.OkHttpClient
import okhttp3.Request
import org.schabi.newpipe.extractor.stream.AudioStream
import org.schabi.newpipe.extractor.stream.VideoStream
import java.io.IOException
import java.util.Locale

/**
 * Pure JVM YouTube stream filtering, codec/quality ranking, HDR/SDR prioritization,
 * and bounded HTTP range probing shared between Android TV playback and the health harness.
 */
object YouTubeStreamSelectionCore {
    enum class CodecFamily(
        val mimeType: String?,
    ) {
        AV1("video/av01"),
        VP9("video/x-vnd.on2.vp9"),
        AVC("video/avc"),
        OTHER(null),
    }

    enum class DecoderSupport {
        SUPPORTED,
        UNSUPPORTED,
        UNKNOWN,
    }

    /**
     * Canonical stream-selection defaults per playback surface so offline monitors
     * match production defaults in `CuratedRepository.extractStreams` (screensaver)
     * and `YouTubeSourceRepository` (Projectivy wallpaper).
     */
    enum class PlaybackSurface(
        val profileName: String,
        val preferVideoOnly: Boolean,
        val allowAdaptiveManifests: Boolean,
        val preferAdaptiveManifests: Boolean,
        val preferManifests: Boolean,
    ) {
        SCREENSAVER(
            profileName = "screensaver",
            preferVideoOnly = true,
            allowAdaptiveManifests = true,
            preferAdaptiveManifests = false,
            preferManifests = true,
        ),
        PROJECTIVY(
            profileName = "projectivy",
            preferVideoOnly = true,
            allowAdaptiveManifests = true,
            preferAdaptiveManifests = false,
            preferManifests = false,
        ),
    }

    data class DevicePlaybackProfile(
        val screenHeight: Int = 1080,
        val supportsUhdDecoding: Boolean = false,
        val hdrSupported: Boolean = true,
        val excludeAv1: Boolean = false,
        val isAmlogicDevice: Boolean = false,
        val supportResolver: (CodecFamily, VideoStream) -> DecoderSupport = { _, _ -> DecoderSupport.UNKNOWN },
    )

    data class SelectionDecision(
        val videoUrl: String,
        val audioUrl: String = "",
        val selectedVideoStream: VideoStream? = null,
        val selectedAudioStream: AudioStream? = null,
        val isDashManifest: Boolean = false,
        val isHlsManifest: Boolean = false,
        val usedFallbackTier: String? = null,
        val selectedCodec: String = "",
        val selectedResolution: String = "",
        val selectedHeight: Int = 0,
        val isHdr: Boolean = false,
    )

    data class MediaRangeProbeResult(
        val httpStatus: Int?,
        val bytesSampled: Int,
        val plausibleMedia: Boolean,
        val latencyMs: Long,
        val contentType: String = "",
        val failureCategory: YouTubeFailureCategory? = null,
        val diagnosticNote: String = "",
    )

    private const val MIN_DASH_PREFERRED_HEIGHT = 1080
    private const val MIN_PREFERRED_PROGRESSIVE_HEIGHT = 1080
    private const val MIN_ACCEPTABLE_ASPECT_RATIO = 1.70
    private const val MAX_ACCEPTABLE_ASPECT_RATIO = 1.90
    private val RESOLUTION_PRIORITY = listOf(2160, 1440, 1080, 720, 480)
    private val CODEC_FAMILY_PRIORITY = listOf(CodecFamily.VP9, CodecFamily.AVC, CodecFamily.AV1, CodecFamily.OTHER)
    private val CODEC_PRIORITY = listOf("vp9", "vp09", "avc1", "avc", "av01", "av1")
    private val RESOLUTION_REGEX = Regex("(\\d{3,4})p")
    private val RESOLUTION_PAIR_REGEX = Regex("(\\d{3,4})\\s*[xX]\\s*(\\d{3,4})")
    private val AV1_HDR_BIT_DEPTH_REGEX = Regex("^av01\\.\\d+\\.\\d+[mh]\\.1[02](?:\\.|$)")
    private val REJECTED_LOW_QUALITY_ITAGS = setOf(18, 36, 133, 134, 135, 160)
    val HDR_ITAGS =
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

    fun selectBestStream(
        progressiveStreams: List<VideoStream>,
        videoOnlyStreams: List<VideoStream>,
        audioStreams: List<AudioStream>,
        dashUrl: String?,
        hlsUrl: String?,
        targetHeight: Int,
        preferVideoOnly: Boolean,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
        preferManifests: Boolean,
        hdrSupported: Boolean = true,
        excludeAv1: Boolean = false,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport = { _, _ -> DecoderSupport.UNKNOWN },
        logSink: (String) -> Unit = {},
    ): SelectionDecision? {
        if (preferManifests && allowAdaptiveManifests) {
            dashUrl?.takeIf { it.isNotBlank() }?.let { manifestUrl ->
                logSink("STREAM PICKED: DASH manifest (adaptive)")
                return SelectionDecision(
                    videoUrl = manifestUrl,
                    isDashManifest = true,
                    selectedCodec = "dash",
                    selectedResolution = "${targetHeight}p",
                    selectedHeight = targetHeight,
                )
            }
        }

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

        selectCandidateDecision(
            candidates = primaryStreams,
            audioStreams = audioStreams,
            dashUrl = dashUrl,
            targetHeight = targetHeight,
            allowAdaptiveManifests = allowAdaptiveManifests,
            preferAdaptiveManifests = preferAdaptiveManifests,
            hdrSupported = hdrSupported,
            excludeAv1 = excludeAv1,
            supportResolver = supportResolver,
            logSink = logSink,
        )?.let { return it }

        selectCandidateDecision(
            candidates = secondaryStreams,
            audioStreams = audioStreams,
            dashUrl = dashUrl,
            targetHeight = targetHeight,
            allowAdaptiveManifests = allowAdaptiveManifests,
            preferAdaptiveManifests = preferAdaptiveManifests,
            hdrSupported = hdrSupported,
            excludeAv1 = excludeAv1,
            supportResolver = supportResolver,
            logSink = logSink,
        )?.let { return it }

        return selectFallbackDecision(
            playableProgressiveStreams = playableProgressiveStreams,
            playableAnyStreams = playableProgressiveStreams + playableVideoOnlyStreams,
            audioStreams = audioStreams,
            dashUrl = dashUrl,
            hlsUrl = hlsUrl,
            targetHeight = targetHeight,
            minimumFallbackHeight = minimumFallbackHeight,
            allowAdaptiveManifests = allowAdaptiveManifests,
            hdrSupported = hdrSupported,
            excludeAv1 = excludeAv1,
            supportResolver = supportResolver,
            logSink = logSink,
        )
    }

    fun selectBestStream(
        progressiveStreams: List<VideoStream>,
        videoOnlyStreams: List<VideoStream>,
        audioStreams: List<AudioStream>,
        dashUrl: String?,
        hlsUrl: String?,
        preferredQuality: String,
        preferVideoOnly: Boolean,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
        preferManifests: Boolean,
        profile: DevicePlaybackProfile,
        logSink: (String) -> Unit = {},
    ): SelectionDecision? {
        val targetHeight =
            resolveTargetHeight(
                screenHeight = profile.screenHeight,
                preferredQuality = preferredQuality,
                supportsUhdDecoding = profile.supportsUhdDecoding,
                isAmlogicDevice = profile.isAmlogicDevice,
                logSink = logSink,
            )
        return selectBestStream(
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
            hdrSupported = profile.hdrSupported,
            excludeAv1 = profile.excludeAv1 || profile.isAmlogicDevice,
            supportResolver = profile.supportResolver,
            logSink = logSink,
        )
    }

    fun resolveTargetHeight(
        screenHeight: Int,
        preferredQuality: String,
        supportsUhdDecoding: Boolean,
        isAmlogicDevice: Boolean = false,
        logSink: (String) -> Unit = {},
    ): Int {
        val effectiveScreenHeight =
            if (isAmlogicDevice && screenHeight in 1 until 1080) {
                1080
            } else {
                screenHeight
            }
        val screenTargetHeight = targetHeightForScreen(effectiveScreenHeight)
        val qualityTargetHeight = targetHeightForQuality(preferredQuality)
        val targetHeight =
            if (preferredQuality.trim().equals("best", ignoreCase = true) || qualityTargetHeight == Int.MAX_VALUE) {
                when {
                    screenTargetHeight >= 2160 -> 2160
                    screenTargetHeight >= 1440 -> 1440
                    screenHeight >= 1080 && supportsUhdDecoding -> 1440
                    else -> minOf(screenTargetHeight, 2160)
                }
            } else if (qualityTargetHeight > 0) {
                qualityTargetHeight
            } else {
                screenTargetHeight
            }
        logSink(
            "Screen: ${screenHeight}p (effective=${effectiveScreenHeight}p, screenTarget=${screenTargetHeight}p), quality=$preferredQuality, targeting: ${targetHeight}p",
        )
        return targetHeight
    }

    fun maxTargetHeight(targetHeight: Int): Int = maxOf(targetHeight, 1080)

    fun minimumAllowedHeight(targetHeight: Int): Int =
        when {
            targetHeight >= 2160 -> 1080
            targetHeight >= 1440 -> 1080
            targetHeight >= 1080 -> 720
            targetHeight >= 720 -> 480
            else -> 360
        }

    fun strictMinimumPreferredHeight(targetHeight: Int): Int =
        when {
            targetHeight >= 2160 -> 1440
            targetHeight >= 1440 -> 1080
            targetHeight >= 1080 -> 1080
            targetHeight >= 720 -> 720
            else -> minimumAllowedHeight(targetHeight)
        }

    fun applyDeviceCodecRestrictions(
        streams: List<VideoStream>,
        excludeAv1: Boolean,
        logSink: (String) -> Unit = {},
    ): List<VideoStream> {
        if (!excludeAv1) {
            return streams
        }
        val nonAv1Candidates = streams.filter { codecFamily(it) != CodecFamily.AV1 }
        if (nonAv1Candidates.size != streams.size) {
            logSink(
                "Applying safe codec restriction: removing AV1 streams (${nonAv1Candidates.size}/${streams.size} remain)",
            )
        }
        return nonAv1Candidates.ifEmpty { streams }
    }

    fun shouldPreferDashManifest(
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
        return selectedHeight < targetHeight ||
            !meetsBitrateFloor(selectedStream) ||
            (
                selectedHeight >= 2160 &&
                    (selectedCodec.contains("vp9") || selectedCodec.contains("av01") || selectedCodec.contains("av1"))
            )
    }

    fun selectBestVideoStream(
        streams: List<VideoStream>,
        targetHeight: Int,
        allowUnsupportedFallback: Boolean = false,
        hdrSupported: Boolean = true,
        excludeAv1: Boolean = false,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport = { _, _ -> DecoderSupport.UNKNOWN },
        logSink: (String) -> Unit = {},
    ): VideoStream? {
        val minimumHeight = minimumAllowedHeight(targetHeight)
        val deviceSafeCandidates =
            streams
                .let { applyDeviceCodecRestrictions(it, excludeAv1, logSink) }
                .let { candidates -> preferSdrWhenUnsupported(candidates, hdrSupported) }
                .filter { it.isUrl() && it.getContent().isNotBlank() }
                .filter { streamHeight(it) > 0 }
                .filter { streamHeight(it) >= minimumHeight }
                .filter { streamHeight(it) <= maxTargetHeight(targetHeight) }
        val aspectRatioCandidates = deviceSafeCandidates.filter(::hasPreferredAspectRatio)
        val sizeConstrainedCandidates = aspectRatioCandidates.ifEmpty { deviceSafeCandidates }
        if (sizeConstrainedCandidates.isEmpty()) {
            logSink("Rejecting YouTube streams: no candidates fit target=${targetHeight}p min=${minimumHeight}p")
            return null
        }

        val preferredCandidates =
            sizeConstrainedCandidates.filter { candidate ->
                streamHeight(candidate) in MIN_PREFERRED_PROGRESSIVE_HEIGHT..targetHeight &&
                    candidate.getItag() !in REJECTED_LOW_QUALITY_ITAGS
            }
        val rankedCandidates = preferredCandidates.ifEmpty { sizeConstrainedCandidates }
        val strictPreferredMinHeight = strictMinimumPreferredHeight(targetHeight)
        val strictCandidates =
            rankedCandidates.filter { candidate -> streamHeight(candidate) >= strictPreferredMinHeight }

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

    fun selectBestAudioStream(audioStreams: List<AudioStream>): AudioStream? =
        audioStreams
            .filter { stream -> stream.isUrl() && stream.getContent().isNotBlank() }
            .sortedWith(audioStreamComparator())
            .firstOrNull()

    fun hasPreferredAspectRatioCandidate(streams: List<VideoStream>): Boolean {
        val knownSizes = streams.mapNotNull(::actualStreamSize)
        if (knownSizes.isEmpty()) {
            return true
        }
        return knownSizes.any { (width, height) -> hasPreferredAspectRatio(width, height) }
    }

    fun hasPreferredAspectRatio(resolution: String): Boolean =
        streamSizeFromResolution(resolution)?.let { (width, height) ->
            hasPreferredAspectRatio(width, height)
        } ?: true

    fun codecFamily(stream: VideoStream): CodecFamily {
        val codec = stream.getCodec().orEmpty().lowercase(Locale.US)
        return when {
            codec.contains("av01") -> CodecFamily.AV1
            codec.contains("vp09") || codec.contains("vp9") -> CodecFamily.VP9
            codec.contains("avc") -> CodecFamily.AVC
            else -> CodecFamily.OTHER
        }
    }

    fun streamSize(stream: VideoStream): Pair<Int, Int>? {
        actualStreamSize(stream)?.let { return it }
        val height = streamHeight(stream)
        if (height <= 0) return null
        val width = (height * 16f / 9f).toInt().coerceAtLeast(1)
        return Pair(width, height)
    }

    fun streamHeight(stream: VideoStream): Int {
        if (stream.getHeight() > 0) {
            return stream.getHeight()
        }
        RESOLUTION_REGEX
            .find(stream.getResolution())
            ?.groupValues
            ?.getOrNull(1)
            ?.toIntOrNull()
            ?.let { return it }

        return RESOLUTION_REGEX
            .find(stream.getQuality().orEmpty())
            ?.groupValues
            ?.getOrNull(1)
            ?.toIntOrNull()
            ?: 0
    }

    fun isHdrCodec(codec: String?): Boolean {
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

    fun isHdrStream(stream: VideoStream): Boolean = stream.getItag() in HDR_ITAGS || isHdrCodec(stream.getCodec())

    fun preferSdrWhenUnsupported(
        streams: List<VideoStream>,
        hdrSupported: Boolean,
    ): List<VideoStream> {
        if (hdrSupported || streams.isEmpty()) {
            return streams
        }
        val sdrStreams = streams.filterNot(::isHdrStream)
        return sdrStreams.ifEmpty { streams }
    }

    fun meetsBitrateFloor(stream: VideoStream): Boolean {
        val bitrate = stream.getBitrate()
        if (bitrate <= 0) return true
        val height = streamHeight(stream)
        val floor =
            when {
                height >= 2160 -> 12_000_000
                height >= 1440 -> 8_000_000
                height >= 1080 -> 4_500_000
                height >= 720 -> 2_500_000
                height >= 480 -> 1_200_000
                else -> 0
            }
        return bitrate >= floor
    }

    fun streamQualityComparator(
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport = { _, _ -> DecoderSupport.UNKNOWN },
        hdrSupported: Boolean = true,
    ): Comparator<VideoStream> =
        compareByDescending<VideoStream> { streamHeight(it) }
            .thenByDescending { meetsBitrateFloor(it) }
            .thenBy { codecPenalty(it, supportResolver) }
            .thenByDescending { codecScore(it) }
            .thenByDescending { hdrSupported && isHdrStream(it) }
            .thenByDescending { it.getBitrate() }
            .thenBy { codecPriorityIndex(it) }

    fun audioBitrate(stream: AudioStream): Int = maxOf(stream.getBitrate(), stream.getAverageBitrate())

    /**
     * Fetches a bounded byte range (`bytes=0-(maxBytes-1)`) from a resolved stream/manifest URL
     * using the application's playback headers and verifies plausible media headers.
     *
     * Note: When separate video-only + audio streams are selected, only [url] (the selected video
     * stream or adaptive manifest) is probed here to keep each check within a single bounded HTTP
     * range request; separate audio URLs are checked structurally during stream selection, not fetched.
     */
    fun probeBoundedMediaRange(
        client: OkHttpClient,
        url: String,
        maxBytes: Int = 65_536,
    ): MediaRangeProbeResult {
        val boundedMaxBytes = maxBytes.coerceIn(1024, 65_536)
        val startNs = System.nanoTime()
        val requestBuilder =
            Request
                .Builder()
                .url(url)
                .header("Range", "bytes=0-${boundedMaxBytes - 1}")
        YouTubeRequestConfig.playbackRequestHeaders().forEach { (key, value) ->
            requestBuilder.header(key, value)
        }
        return try {
            client.newCall(requestBuilder.build()).execute().use { response ->
                val latencyMs = (System.nanoTime() - startNs) / 1_000_000L
                val status = response.code
                val contentType = response.header("Content-Type").orEmpty()
                if (status !in listOf(200, 206)) {
                    val cat = YouTubeFailureClassifier.classifyMediaProbeFailure(status, null, false)
                    return MediaRangeProbeResult(
                        httpStatus = status,
                        bytesSampled = 0,
                        plausibleMedia = false,
                        latencyMs = latencyMs,
                        contentType = contentType,
                        failureCategory = cat,
                        diagnosticNote = "Media range probe returned HTTP $status",
                    )
                }
                val sample =
                    response.body.source().use { source ->
                        val out = ByteArray(boundedMaxBytes)
                        var total = 0
                        while (total < boundedMaxBytes) {
                            val read = source.read(out, total, boundedMaxBytes - total)
                            if (read <= 0) break
                            total += read
                        }
                        out.copyOf(total)
                    }
                val resourceSize = response.header("Content-Range")?.substringAfterLast('/')?.toLongOrNull()
                val partial =
                    sample.size == boundedMaxBytes && (resourceSize ?: response.body.contentLength()).let { it < 0 || it > sample.size }
                val plausible = isPlausibleMediaSample(sample, contentType, partial)
                if (!plausible) {
                    return MediaRangeProbeResult(
                        httpStatus = status,
                        bytesSampled = sample.size,
                        plausibleMedia = false,
                        latencyMs = latencyMs,
                        contentType = contentType,
                        failureCategory = YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE,
                        diagnosticNote =
                            "Response did not contain plausible media/manifest bytes (size=${sample.size}, contentType=$contentType)",
                    )
                }
                MediaRangeProbeResult(
                    httpStatus = status,
                    bytesSampled = sample.size,
                    plausibleMedia = true,
                    latencyMs = latencyMs,
                    contentType = contentType,
                )
            }
        } catch (error: IOException) {
            val latencyMs = (System.nanoTime() - startNs) / 1_000_000L
            val category = YouTubeFailureClassifier.classifyMediaProbeFailure(null, error, false)
            MediaRangeProbeResult(
                httpStatus = null,
                bytesSampled = 0,
                plausibleMedia = false,
                latencyMs = latencyMs,
                failureCategory = category,
                diagnosticNote = YouTubeFailureClassifier.sanitizeDiagnostic(error.message ?: error::class.simpleName),
            )
        }
    }

    fun isPlausibleMediaSample(
        sample: ByteArray,
        contentType: String = "",
    ): Boolean = isPlausibleMediaSample(sample, contentType, partial = null)

    private fun isPlausibleMediaSample(
        sample: ByteArray,
        contentType: String,
        // Without HTTP metadata, a complete first box may precede a partially sampled second box.
        partial: Boolean?,
    ): Boolean {
        if (sample.size < 16) return false
        val mime = contentType.substringBefore(';').trim().lowercase()
        val prefix = sample.toString(Charsets.UTF_8).removePrefix("\uFEFF").trimStart()
        if (prefix.startsWith("#EXTM3U")) {
            if (mime == "application/dash+xml") return false
            val lines =
                prefix
                    .lineSequence()
                    .map { it.trim() }
                    .filter { it.isNotEmpty() }
                    .iterator()
            if (lines.next() != "#EXTM3U") return false
            var expectingUri = false
            for (line in lines) {
                if (line.startsWith("#EXT-X-STREAM-INF:") && line.contains("BANDWIDTH=")) expectingUri = true
                if (line.startsWith("#EXTINF:") &&
                    line
                        .substringAfter(':')
                        .substringBefore(',')
                        .toDoubleOrNull()
                        ?.let { it > 0 } == true
                ) {
                    expectingUri = true
                }
                if (expectingUri && !line.startsWith("#")) return true
            }
            return false
        }
        if (prefix.startsWith("<")) {
            if ("mpegurl" in mime) return false
            val root = DASH_MPD_TAG_REGEX.find(prefix) ?: return false
            return "urn:mpeg:dash:schema:mpd:2011" in root.value &&
                DASH_PERIOD_REGEX.containsMatchIn(prefix) && (partial == true || prefix.trimEnd().endsWith("</MPD>"))
        }
        if (mime == "application/dash+xml" || "mpegurl" in mime) return false
        // WebM / Matroska EBML header: 1A 45 DF A3 + valid VINT header size + EBML structure.
        if (isPlausibleEbmlSample(sample)) {
            return true
        }
        // MP4 / ISOBMFF top-level box structure check.
        return isPlausibleIsobmffSample(sample, partial)
    }

    private fun isPlausibleEbmlSample(sample: ByteArray): Boolean {
        if (sample.size < 24) return false
        if (sample[0] != 0x1A.toByte() ||
            sample[1] != 0x45.toByte() ||
            sample[2] != 0xDF.toByte() ||
            sample[3] != 0xA3.toByte()
        ) {
            return false
        }
        // First EBML header size VINT byte cannot be zero.
        val sizeByte = sample[4].toInt() and 0xFF
        if (sizeByte == 0) return false
        val scanLimit = minOf(sample.size, 128)
        val hasDocTypeElement = containsBytes(sample, 4, scanLimit, byteArrayOf(0x42.toByte(), 0x82.toByte()))
        val hasEbmlVersionElement = containsBytes(sample, 4, scanLimit, byteArrayOf(0x42.toByte(), 0x86.toByte()))
        val headerSliceText = sample.copyOfRange(0, scanLimit).toString(Charsets.ISO_8859_1).lowercase(Locale.US)
        val hasWebmOrMatroskaDocType =
            hasDocTypeElement && (headerSliceText.contains("webm") || headerSliceText.contains("matroska"))
        val hasSegmentElement =
            containsBytes(sample, 16, minOf(sample.size, 256), byteArrayOf(0x18.toByte(), 0x53.toByte(), 0x80.toByte(), 0x67.toByte()))
        return hasWebmOrMatroskaDocType || (hasEbmlVersionElement && hasSegmentElement)
    }

    private fun isPlausibleIsobmffSample(
        sample: ByteArray,
        // Without HTTP metadata, a complete first box may precede a partially sampled second box.
        partial: Boolean?,
    ): Boolean {
        if (sample.size < 16) return false
        val boxSize = readUInt32BigEndian(sample, 0)
        val boxType = String(sample, 4, 4, Charsets.US_ASCII)
        if (boxType !in ISOBMFF_ENTRY_BOX_TYPES) {
            return false
        }
        if (boxSize == 1L) {
            if (sample.size < 24) return false
            val largeSize = readUInt64BigEndian(sample, 8)
            return largeSize >= 24L && (partial == true || largeSize <= sample.size)
        }
        if (boxSize < 16L || (partial != true && boxSize > sample.size)) {
            return false
        }
        if (boxType == "ftyp" || boxType == "styp") {
            if (boxSize > 4096L || sample.size < boxSize) {
                return false
            }
            // Major brand bytes 8..11 must be printable ASCII (e.g. 'isom', 'dash', 'M4A ').
            for (i in 8 until 12) {
                val b = sample[i].toInt() and 0xFF
                if (b !in 0x20..0x7E) return false
            }
            val nextBoxOffset = boxSize.toInt()
            if (nextBoxOffset + 8 <= sample.size) {
                return hasValidBoxHeaderAt(sample, nextBoxOffset, partial != false)
            }
            return true
        }
        // 'sidx', 'moov', 'moof'
        val nextBoxOffset = boxSize.toInt()
        if (boxSize <= sample.size - 8 && nextBoxOffset >= 16) {
            return hasValidBoxHeaderAt(sample, nextBoxOffset, partial != false)
        }
        return true
    }

    private fun hasValidBoxHeaderAt(
        sample: ByteArray,
        offset: Int,
        partial: Boolean,
    ): Boolean {
        val nextSize = readUInt32BigEndian(sample, offset)
        if (!partial && nextSize > sample.size - offset) return false
        if (nextSize != 1L && nextSize < 8L) return false
        for (i in (offset + 4) until (offset + 8)) {
            val b = sample[i].toInt() and 0xFF
            if (b !in 0x20..0x7E) return false
        }
        return true
    }

    private fun readUInt32BigEndian(
        bytes: ByteArray,
        offset: Int,
    ): Long =
        ((bytes[offset].toLong() and 0xFFL) shl 24) or
            ((bytes[offset + 1].toLong() and 0xFFL) shl 16) or
            ((bytes[offset + 2].toLong() and 0xFFL) shl 8) or
            (bytes[offset + 3].toLong() and 0xFFL)

    private fun readUInt64BigEndian(
        bytes: ByteArray,
        offset: Int,
    ): Long {
        var result = 0L
        for (i in 0 until 8) {
            result = (result shl 8) or (bytes[offset + i].toLong() and 0xFFL)
        }
        return result
    }

    private fun containsBytes(
        haystack: ByteArray,
        start: Int,
        endExclusive: Int,
        needle: ByteArray,
    ): Boolean {
        val maxStart = endExclusive - needle.size
        if (maxStart < start) return false
        for (i in start..maxStart) {
            var matched = true
            for (j in needle.indices) {
                if (haystack[i + j] != needle[j]) {
                    matched = false
                    break
                }
            }
            if (matched) return true
        }
        return false
    }

    private val DASH_MPD_TAG_REGEX = Regex("""^(?:<\?xml[^>]*>\s*)?(?:<!--.*?-->\s*)?<MPD\s[^>]*>""", RegexOption.DOT_MATCHES_ALL)
    private val DASH_PERIOD_REGEX = Regex("""<Period(?:\s|/?>)""")
    private val ISOBMFF_ENTRY_BOX_TYPES = setOf("ftyp", "styp", "sidx", "moov", "moof")

    private fun selectCandidateDecision(
        candidates: List<VideoStream>,
        audioStreams: List<AudioStream>,
        dashUrl: String?,
        targetHeight: Int,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
        hdrSupported: Boolean,
        excludeAv1: Boolean,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport,
        logSink: (String) -> Unit,
    ): SelectionDecision? {
        val selection =
            selectBestVideoStream(
                streams = candidates,
                targetHeight = targetHeight,
                allowUnsupportedFallback = false,
                hdrSupported = hdrSupported,
                excludeAv1 = excludeAv1,
                supportResolver = supportResolver,
                logSink = logSink,
            ) ?: selectBestVideoStream(
                streams = candidates,
                targetHeight = targetHeight,
                allowUnsupportedFallback = true,
                hdrSupported = hdrSupported,
                excludeAv1 = excludeAv1,
                supportResolver = supportResolver,
                logSink = logSink,
            ) ?: return null

        if (shouldPreferDashManifest(dashUrl, selection, targetHeight, allowAdaptiveManifests, preferAdaptiveManifests)) {
            logSink("STREAM PICKED: DASH manifest preferred for ${targetHeight}p")
            return SelectionDecision(
                videoUrl = checkNotNull(dashUrl),
                isDashManifest = true,
                selectedCodec = "dash",
                selectedResolution = "${targetHeight}p",
                selectedHeight = targetHeight,
            )
        }
        return decisionFor(selection, audioStreams)
    }

    private fun selectFallbackDecision(
        playableProgressiveStreams: List<VideoStream>,
        playableAnyStreams: List<VideoStream>,
        audioStreams: List<AudioStream>,
        dashUrl: String?,
        hlsUrl: String?,
        targetHeight: Int,
        minimumFallbackHeight: Int,
        allowAdaptiveManifests: Boolean,
        hdrSupported: Boolean,
        excludeAv1: Boolean,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport,
        logSink: (String) -> Unit,
    ): SelectionDecision? {
        val progressiveBudget =
            preferSdrWhenUnsupported(
                applyDeviceCodecRestrictions(playableProgressiveStreams, excludeAv1, logSink)
                    .filter { streamHeight(it) in minimumFallbackHeight..targetHeight },
                hdrSupported,
            )
        val anyBudget =
            preferSdrWhenUnsupported(
                applyDeviceCodecRestrictions(playableAnyStreams, excludeAv1, logSink)
                    .filter { streamHeight(it) in minimumFallbackHeight..targetHeight },
                hdrSupported,
            )

        progressiveBudget
            .filter(::meetsBitrateFloor)
            .sortedWith(streamQualityComparator(supportResolver = supportResolver, hdrSupported = hdrSupported))
            .firstOrNull()
            ?.let { stream ->
                logSink("STREAM FALLBACK 1 (quality floor ${minimumFallbackHeight}p)")
                return decisionFor(stream, emptyList(), fallbackTier = "fallback_progressive")
            }

        anyBudget
            .filter(::meetsBitrateFloor)
            .sortedWith(streamQualityComparator(supportResolver = supportResolver, hdrSupported = hdrSupported))
            .firstOrNull()
            ?.let { stream ->
                logSink("STREAM FALLBACK 2 (quality floor ${minimumFallbackHeight}p)")
                return decisionFor(stream, audioStreams, fallbackTier = "fallback_any")
                    ?: SelectionDecision(
                        videoUrl = stream.getContent(),
                        selectedVideoStream = stream,
                        usedFallbackTier = "fallback_any",
                        selectedCodec = stream.getCodec().orEmpty(),
                        selectedResolution = "${streamHeight(stream)}p",
                        selectedHeight = streamHeight(stream),
                        isHdr = isHdrStream(stream),
                    )
            }

        dashUrl?.takeIf { allowAdaptiveManifests && it.isNotBlank() }?.let {
            logSink("STREAM FALLBACK 3 (dash)")
            return SelectionDecision(
                videoUrl = it,
                isDashManifest = true,
                usedFallbackTier = "fallback_dash",
                selectedCodec = "dash",
                selectedResolution = "${targetHeight}p",
                selectedHeight = targetHeight,
            )
        }

        hlsUrl?.takeIf { allowAdaptiveManifests && it.isNotBlank() }?.let {
            logSink("STREAM FALLBACK 4 (hls)")
            return SelectionDecision(
                videoUrl = it,
                isHlsManifest = true,
                usedFallbackTier = "fallback_hls",
                selectedCodec = "hls",
                selectedResolution = "${targetHeight}p",
                selectedHeight = targetHeight,
            )
        }

        return null
    }

    private fun decisionFor(
        stream: VideoStream,
        audioStreams: List<AudioStream>,
        fallbackTier: String? = null,
    ): SelectionDecision? {
        val height = streamHeight(stream)
        val res = stream.getResolution().orEmpty().ifBlank { if (height > 0) "${height}p" else "" }
        if (!stream.isVideoOnly()) {
            return SelectionDecision(
                videoUrl = stream.getContent(),
                selectedVideoStream = stream,
                usedFallbackTier = fallbackTier,
                selectedCodec = stream.getCodec().orEmpty(),
                selectedResolution = res,
                selectedHeight = height,
                isHdr = isHdrStream(stream),
            )
        }
        val audio = selectBestAudioStream(audioStreams) ?: return null
        return SelectionDecision(
            videoUrl = stream.getContent(),
            audioUrl = audio.getContent(),
            selectedVideoStream = stream,
            selectedAudioStream = audio,
            usedFallbackTier = fallbackTier,
            selectedCodec = stream.getCodec().orEmpty(),
            selectedResolution = res,
            selectedHeight = height,
            isHdr = isHdrStream(stream),
        )
    }

    private fun targetHeightForScreen(screenHeight: Int): Int =
        when {
            screenHeight >= 2160 -> 2160
            screenHeight >= 1440 -> 1440
            screenHeight >= 1080 -> 1080
            else -> 1080
        }

    private fun targetHeightForQuality(preferredQuality: String): Int {
        val normalized = preferredQuality.trim().lowercase(Locale.US)
        return when {
            normalized == "best" || normalized == "max" || normalized == "highest" -> Int.MAX_VALUE
            normalized.contains("2160") || normalized.contains("4k") -> 2160
            normalized.contains("1440") -> 1440
            normalized.contains("1080") -> 1080
            normalized.contains("720") -> 720
            else -> 1080
        }
    }

    private fun pickBestFromSupportTiers(
        candidates: List<VideoStream>,
        targetHeight: Int,
        supportPriority: List<DecoderSupport>,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport,
        hdrSupported: Boolean,
    ): VideoStream? {
        if (candidates.isEmpty()) return null
        supportPriority.forEach { support ->
            val tier = candidates.filter { supportResolver(codecFamily(it), it) == support }
            if (tier.isNotEmpty()) {
                selectBestVideoStreamFromTier(tier, targetHeight, supportResolver, hdrSupported)?.let { return it }
            }
        }
        return null
    }

    private fun selectBestVideoStreamFromTier(
        streams: List<VideoStream>,
        preferredHeight: Int,
        supportResolver: (CodecFamily, VideoStream) -> DecoderSupport,
        hdrSupported: Boolean,
    ): VideoStream? {
        resolutionPriority(preferredHeight).forEach { resolution ->
            selectBestStreamAtResolution(streams, resolution, supportResolver, requireBitrateFloor = true, hdrSupported = hdrSupported)
                ?.let { return it }
        }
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
        if (atResolution.isEmpty()) return null
        val candidates = if (requireBitrateFloor) atResolution.filter(::meetsBitrateFloor) else atResolution
        if (candidates.isEmpty()) return null
        CODEC_FAMILY_PRIORITY.forEach { family ->
            candidates
                .filter { codecFamily(it) == family }
                .sortedWith(streamQualityComparator(supportResolver, hdrSupported))
                .firstOrNull()
                ?.let { return it }
        }
        return candidates.sortedWith(streamQualityComparator(supportResolver, hdrSupported)).firstOrNull()
    }

    private fun resolutionPriority(preferredHeight: Int): List<Int> =
        buildList {
            add(preferredHeight)
            addAll(RESOLUTION_PRIORITY.filter { it > preferredHeight }.sorted())
            addAll(RESOLUTION_PRIORITY.filter { it < preferredHeight })
        }.distinct()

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
        val family = codecFamily(stream)
        return when (supportResolver(family, stream)) {
            DecoderSupport.SUPPORTED,
            DecoderSupport.UNKNOWN,
            -> {
                when (family) {
                    CodecFamily.VP9 -> 0
                    CodecFamily.AVC -> 100
                    CodecFamily.AV1 -> 200
                    CodecFamily.OTHER -> 300
                }
            }

            DecoderSupport.UNSUPPORTED -> {
                when (family) {
                    CodecFamily.VP9 -> 2_000
                    CodecFamily.AVC -> 2_100
                    CodecFamily.AV1 -> 5_200
                    CodecFamily.OTHER -> 3_300
                }
            }
        }
    }

    private fun actualStreamSize(stream: VideoStream): Pair<Int, Int>? = streamSizeFromResolution(stream.getResolution().orEmpty())

    private fun streamSizeFromResolution(resolution: String): Pair<Int, Int>? {
        val explicitPair =
            RESOLUTION_PAIR_REGEX
                .find(resolution)
                ?.let { match ->
                    val width = match.groupValues.getOrNull(1)?.toIntOrNull()
                    val height = match.groupValues.getOrNull(2)?.toIntOrNull()
                    if (width != null && height != null && width > 0 && height > 0) Pair(width, height) else null
                }
        if (explicitPair != null) return explicitPair
        return RESOLUTION_REGEX
            .find(resolution)
            ?.groupValues
            ?.getOrNull(1)
            ?.toIntOrNull()
            ?.takeIf { it > 0 }
            ?.let { height -> Pair((height * 16f / 9f).toInt().coerceAtLeast(1), height) }
    }

    private fun hasPreferredAspectRatio(stream: VideoStream): Boolean =
        actualStreamSize(stream)?.let { (width, height) -> hasPreferredAspectRatio(width, height) } ?: true

    private fun hasPreferredAspectRatio(
        width: Int,
        height: Int,
    ): Boolean {
        if (width <= 0 || height <= 0) return true
        return (width.toDouble() / height.toDouble()) in MIN_ACCEPTABLE_ASPECT_RATIO..MAX_ACCEPTABLE_ASPECT_RATIO
    }
}
