package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import androidx.core.content.edit
import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.schabi.newpipe.extractor.exceptions.AgeRestrictedContentException
import org.schabi.newpipe.extractor.exceptions.ContentNotAvailableException
import org.schabi.newpipe.extractor.exceptions.ExtractionException
import org.schabi.newpipe.extractor.exceptions.GeographicRestrictionException
import timber.log.Timber
import java.net.URI
import java.net.URLDecoder
import java.nio.charset.StandardCharsets
import java.util.Locale

class YouTubeSourceRepository(
    private val context: Context,
    private val cacheDao: YouTubeCacheDao,
    private val watchHistoryDao: YouTubeWatchHistoryDao,
    private val sharedPreferences: SharedPreferences,
    extractor: StreamExtractor? = null,
) {
    private val injectedExtractor: StreamExtractor? = extractor
    private val defaultStreamExtractor: StreamExtractor by lazy {
        NewPipeStreamExtractor(context.applicationContext)
    }

    private fun activeStreamExtractor(): StreamExtractor =
        injectedExtractor ?: YouTubeFeature.testStreamExtractorOverride ?: defaultStreamExtractor

    suspend fun markAsPlayed(videoId: String) {
        val now = System.currentTimeMillis()
        cacheDao.markAsPlayed(videoId, now)
        watchHistoryDao.insert(YouTubeWatchHistoryEntity(videoId = videoId, playedAt = now))
        watchHistoryDao.trimToLimit(5000)
    }

    data class ProjectivyResolvedPlayback(
        val streamUrl: String,
        val dashMediaSpec: YouTubeDashMediaSpec? = null,
        val streamUrlExpiresAt: Long = 0L,
    )

    private fun entryPlaybackUrls(entry: YouTubeCacheEntity): YouTubePlaybackUrls =
        YouTubePlaybackUrls(
            videoUrl = entry.streamUrl,
            audioUrl = entry.audioStreamUrl,
            dashMediaSpec = YouTubeDashSpecCodec.decodeOrNull(entry.dashMetadataJson),
        )

    suspend fun preloadVideoPlayback(videoPageUrl: String): YouTubePlaybackUrls? = preloadVideoPlayback(videoPageUrl) {}

    private suspend fun preloadVideoPlayback(
        videoPageUrl: String,
        captureFailure: (Throwable) -> Unit,
    ): YouTubePlaybackUrls? =
        withContext(Dispatchers.IO) {
            ensureStreamQualitySignatureFresh()
            val entry = cacheDao.getByVideoPageUrl(videoPageUrl)?.takeUnless { it.isBad }
            if (entry == null) {
                fetchDirectEntry(videoPageUrl, captureFailure)?.let(::entryPlaybackUrls)
            } else {
                resolveEntryPlaybackOrNull(entry, captureFailure)
            }
        }

    suspend fun resolveVideoPlayback(videoPageUrl: String): YouTubePlaybackUrls {
        var cause: Throwable? = null
        val playback =
            preloadVideoPlayback(videoPageUrl) { cause = it }
                ?: throw if (YouTubeThrottling.isBlocked()) {
                    YouTubeBotBlockedException(YouTubeThrottling.remainingCooldownMinutes(), cause)
                } else {
                    YouTubeSourceException("No videos available", cause)
                }
        extractVideoId(videoPageUrl)?.let { markAsPlayed(it) }
        return playback
    }

    private suspend fun fetchDirectEntry(
        videoPageUrl: String,
        captureFailure: (Throwable) -> Unit,
    ): YouTubeCacheEntity? {
        // Fail fast while blocked: a network attempt here only burns the
        // resolve timeout and extends the gate.
        if (YouTubeThrottling.isBlocked()) {
            return null
        }
        return runCatching {
            buildDirectCacheEntry(
                videoPageUrl = videoPageUrl,
                cachedAt = System.currentTimeMillis(),
                preferredQuality = preferredQuality(),
            )
        }.orNullCapturing(captureFailure)?.also { directEntry ->
            // IGNORE preserves the stable categoryKey when this video is
            // already cached; refresh only its stream URL below.
            val inserted = cacheDao.insertIgnore(listOf(directEntry))
            if (inserted.firstOrNull() == -1L && directEntry.streamUrl.isNotBlank()) {
                cacheDao.updateStreamUrlWithDash(
                    directEntry.videoId,
                    directEntry.streamUrl,
                    directEntry.audioStreamUrl,
                    directEntry.dashMetadataJson,
                    directEntry.streamUrlExpiresAt,
                )
            }
        }
    }

    suspend fun getCachedProjectivyVideoUrl(videoPageUrl: String): String? = getCachedProjectivyPlayback(videoPageUrl)?.streamUrl

    suspend fun getCachedProjectivyPlayback(videoPageUrl: String): ProjectivyResolvedPlayback? =
        withContext(Dispatchers.IO) {
            ensureStreamQualitySignatureFresh()
            val projectivyQuality = projectivyPlaybackResolutionQuality()
            cacheDao.getByVideoPageUrl(videoPageUrl)?.let { entry ->
                cachedFreshProjectivyPlayback(entry, projectivyQuality)
            }
        }

    suspend fun preloadProjectivyVideoUrl(videoPageUrl: String): String? = preloadProjectivyPlayback(videoPageUrl)?.streamUrl

    suspend fun preloadProjectivyPlayback(
        videoPageUrl: String,
        captureFailure: (Throwable) -> Unit = {},
    ): ProjectivyResolvedPlayback? =
        withContext(Dispatchers.IO) {
            ensureStreamQualitySignatureFresh()
            val projectivyQuality = projectivyPlaybackResolutionQuality()
            val existingEntry = cacheDao.getByVideoPageUrl(videoPageUrl)
            if (existingEntry != null) {
                if (existingEntry.isBad) {
                    return@withContext null
                }
                cachedFreshProjectivyPlayback(existingEntry, projectivyQuality)?.let { freshPlayback ->
                    return@withContext freshPlayback
                }

                resolveProjectivyPlayback(
                    videoPageUrl = videoPageUrl,
                    preferredQuality = projectivyQuality,
                    captureFailure = captureFailure,
                )?.also { resolvedPlayback ->
                    val resolvedAudioUrl =
                        resolvedPlayback.dashMediaSpec
                            ?.audio
                            ?.url
                            .orEmpty()
                    val dashJson = resolvedPlayback.dashMediaSpec?.let(YouTubeDashSpecCodec::encode).orEmpty()
                    cacheDao.updateStreamUrlWithDash(
                        existingEntry.videoId,
                        resolvedPlayback.streamUrl,
                        resolvedAudioUrl,
                        dashJson,
                        resolvedPlayback.streamUrlExpiresAt,
                    )
                    return@withContext resolvedPlayback
                }

                if (hasFreshProjectivyStreamUrl(existingEntry, projectivyQuality)) {
                    return@withContext ProjectivyResolvedPlayback(
                        streamUrl = existingEntry.streamUrl,
                        dashMediaSpec = YouTubeDashSpecCodec.decodeOrNull(existingEntry.dashMetadataJson),
                        streamUrlExpiresAt = existingEntry.streamUrlExpiresAt,
                    )
                }
                return@withContext null
            }

            runCatching {
                buildDirectCacheEntry(
                    videoPageUrl = videoPageUrl,
                    cachedAt = System.currentTimeMillis(),
                    preferredQuality = projectivyQuality,
                    preferVideoOnly = true,
                    allowAdaptiveManifests = true,
                    preferAdaptiveManifests = false,
                    preferManifests = false,
                )
            }.orNullCapturing(captureFailure)
                ?.also { directEntry ->
                    if (!isProjectivyStableStreamUrl(directEntry.streamUrl, projectivyQuality, directEntry.dashMetadataJson)) {
                        return@also
                    }
                    // IGNORE preserves the stable categoryKey when this video
                    // is already cached; refresh only its stream URL below.
                    val inserted = cacheDao.insertIgnore(listOf(directEntry))
                    if (inserted.firstOrNull() == -1L && directEntry.streamUrl.isNotBlank()) {
                        cacheDao.updateStreamUrlWithDash(
                            directEntry.videoId,
                            directEntry.streamUrl,
                            directEntry.audioStreamUrl,
                            directEntry.dashMetadataJson,
                            directEntry.streamUrlExpiresAt,
                        )
                    }
                }?.takeIf { entry -> isProjectivyUsableStreamUrl(entry.streamUrl) }
                ?.let { entry ->
                    ProjectivyResolvedPlayback(
                        streamUrl = entry.streamUrl,
                        dashMediaSpec = YouTubeDashSpecCodec.decodeOrNull(entry.dashMetadataJson),
                        streamUrlExpiresAt = entry.streamUrlExpiresAt,
                    )
                }
        }

    private fun cachedFreshProjectivyPlayback(
        entry: YouTubeCacheEntity,
        projectivyQuality: String,
    ): ProjectivyResolvedPlayback? {
        if (entry.isBad) return null
        if (!hasFreshProjectivyStreamUrl(entry, projectivyQuality)) return null
        if (!isProjectivyPreferredReusableStream(entry.streamUrl, projectivyQuality, entry.dashMetadataJson)) {
            return null
        }
        return ProjectivyResolvedPlayback(
            streamUrl = entry.streamUrl,
            dashMediaSpec = YouTubeDashSpecCodec.decodeOrNull(entry.dashMetadataJson),
            streamUrlExpiresAt = entry.streamUrlExpiresAt,
        )
    }

    private fun hasFreshStreamUrl(entry: YouTubeCacheEntity): Boolean =
        entry.streamUrl.isNotBlank() &&
            !isStreamUrlExpiringSoon(entry) &&
            !isBelowMinimumCachedQuality(entry.streamUrl)

    private fun isStreamUrlExpiringSoon(entry: YouTubeCacheEntity): Boolean =
        entry.streamUrlExpiresAt < System.currentTimeMillis() + STREAM_REEXTRACT_BUFFER_MS

    private suspend fun ensureStreamQualitySignatureFresh() {
        val currentSignature = currentStreamQualitySignature()
        val storedSignature = sharedPreferences.getString(KEY_STREAM_QUALITY_SIGNATURE, "").orEmpty()
        if (storedSignature == currentSignature) {
            return
        }

        val invalidatedCount = cacheDao.invalidateAllStreamUrls()
        sharedPreferences.edit {
            putString(KEY_STREAM_QUALITY_SIGNATURE, currentSignature)
        }
        Timber.tag(TAG).i(
            "Invalidated %s cached YouTube stream URLs after quality target changed from \"%s\" to \"%s\"",
            invalidatedCount,
            storedSignature,
            currentSignature,
        )
    }

    private fun currentStreamQualitySignature(): String {
        val base = "${preferredQuality().lowercase(Locale.US)}|videoOnly=true|selector=v$STREAM_SELECTION_STRATEGY_VERSION"
        val hdr = preferredHdrMode()
        return if (hdr == DEFAULT_HDR_MODE) base else "$base|hdr=$hdr"
    }

    private suspend fun resolveEntryPlaybackOrNull(
        entry: YouTubeCacheEntity,
        captureFailure: (Throwable) -> Unit,
    ): YouTubePlaybackUrls? =
        runCatching { resolveEntryPlayback(entry) }
            .onFailure { exception ->
                if (exception is CancellationException) {
                    throw exception
                }
                markEntryAsBadIfPermanent(entry, exception)
            }.orNullCapturing(captureFailure)

    private suspend fun resolveEntryPlayback(entry: YouTubeCacheEntity): YouTubePlaybackUrls {
        // While the bot gate is up, never touch the network: every blocked
        // extraction resets YouTube's sliding-window penalty clock. Reuse any
        // usable cached URL; with nothing cached, fail fast as BotBlocked so
        // callers skip instead of burning a 25s timeout per candidate.
        if (YouTubeThrottling.isBlocked()) {
            if (isUsableStreamUrl(entry.streamUrl)) {
                Timber.tag(TAG).w("Bot cooldown active, reusing cached stream for %s", entry.videoId)
                return entryPlaybackUrls(entry)
            }
            throw YouTubeBotBlockedException(YouTubeThrottling.remainingCooldownMinutes())
        }
        val now = System.currentTimeMillis()
        val resolvedPlayback =
            if (!hasFreshStreamUrl(entry)) {
                try {
                    val updatedPlayback =
                        activeStreamExtractor().extractPlaybackStreams(
                            entry.videoPageUrl,
                            preferredQuality(),
                            preferVideoOnly = true,
                        )
                    val newExpiresAt = now + STREAM_URL_TTL_MS
                    if (!isUsableStreamUrl(updatedPlayback.videoUrl)) {
                        markEntryAsBad(entry)
                        throw YouTubeSourceException("No videos available")
                    }
                    val dashJson = updatedPlayback.dashMediaSpec?.let(YouTubeDashSpecCodec::encode).orEmpty()
                    cacheDao.updateStreamUrlWithDash(
                        entry.videoId,
                        updatedPlayback.videoUrl,
                        updatedPlayback.audioUrl,
                        dashJson,
                        newExpiresAt,
                    )
                    YouTubePlaybackUrls(
                        videoUrl = updatedPlayback.videoUrl,
                        audioUrl = updatedPlayback.audioUrl,
                        dashMediaSpec = updatedPlayback.dashMediaSpec,
                    )
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (exception: Exception) {
                    if (isUsableCachedStream(entry)) {
                        Timber.tag(TAG).w(exception, "Falling back to cached YouTube stream URL for %s", entry.videoId)
                        entryPlaybackUrls(entry)
                    } else {
                        markEntryAsBadIfPermanent(entry, exception)
                        throw YouTubeSourceException("No videos available", exception)
                    }
                }
            } else {
                if (!isUsableCachedStream(entry)) {
                    markEntryAsBad(entry)
                    throw YouTubeSourceException("No videos available")
                }
                entryPlaybackUrls(entry)
            }
        return resolvedPlayback
    }

    private suspend fun resolveProjectivyPlayback(
        videoPageUrl: String,
        preferredQuality: String = projectivyPlaybackResolutionQuality(),
        captureFailure: (Throwable) -> Unit,
    ): ProjectivyResolvedPlayback? =
        runCatching {
            val now = System.currentTimeMillis()
            val urls =
                activeStreamExtractor().extractPlaybackStreams(
                    videoPageUrl,
                    preferredQuality,
                    preferVideoOnly = true,
                    allowAdaptiveManifests = true,
                    preferAdaptiveManifests = false,
                    preferManifests = false,
                )
            if (!isProjectivyUsableStreamUrl(urls.videoUrl)) {
                throw YouTubeExtractionException(
                    "No usable wallpaper stream",
                    diagnosticReason = YouTubeFailureCategory.MISSING_SUITABLE_FORMAT,
                )
            }
            ProjectivyResolvedPlayback(
                streamUrl = urls.videoUrl,
                dashMediaSpec = urls.dashMediaSpec,
                streamUrlExpiresAt = now + STREAM_URL_TTL_MS,
            )
        }.orNullCapturing(captureFailure)

    // Capture foreground evidence for the caller, not background prewarming. Never swallow cancellation or JVM errors.
    private inline fun <T> Result<T>.orNullCapturing(captureFailure: (Throwable) -> Unit): T? =
        onFailure {
            if (it is CancellationException || it !is Exception) throw it
            captureFailure(it)
        }.getOrNull()

    /**
     * Burns a cache row only for permanent content failures (age/geo blocked,
     * video gone, rejected shape). Timeouts, network blips and cancellations
     * must never poison good rows — a tunnel drive-by used to burn entries.
     */
    private suspend fun markEntryAsBadIfPermanent(
        entry: YouTubeCacheEntity,
        exception: Throwable,
    ) {
        if (isPermanentFailure(exception)) {
            markEntryAsBad(entry, exception)
        } else {
            Timber.tag(TAG).w(exception, "Transient YouTube failure for %s, keeping cache entry", entry.videoId)
        }
    }

    private fun isPermanentFailure(exception: Throwable): Boolean = !exception.isNetworkError() && shouldSilentlySkip(exception)

    private suspend fun markEntryAsBad(
        entry: YouTubeCacheEntity,
        exception: Throwable? = null,
    ) {
        cacheDao.markAsBad(entry.videoId)
        Timber.tag(TAG).w(exception, "Marking broken YouTube cache entry as bad: %s", entry.videoId)
    }

    private fun isUsableStreamUrl(url: String): Boolean = url.isNotBlank() && url.startsWith("http", ignoreCase = true)

    private fun isProjectivyUsableStreamUrl(url: String): Boolean {
        if (!isUsableStreamUrl(url)) {
            return false
        }

        val parsed = parseHttpUriOrNull(url) ?: return false
        val host = parsed.host.orEmpty().lowercase(Locale.US)

        if (host.contains("youtube.com") || host.contains("youtu.be")) {
            return false
        }

        return true
    }

    private fun hasFreshProjectivyStreamUrl(
        entry: YouTubeCacheEntity,
        preferredQuality: String,
    ): Boolean =
        entry.streamUrl.isNotBlank() &&
            !isStreamUrlExpiringSoon(entry) &&
            isProjectivyStableStreamUrl(entry.streamUrl, preferredQuality, entry.dashMetadataJson)

    private fun isProjectivyPreferredReusableStream(
        streamUrl: String,
        preferredQuality: String,
        dashMetadataJson: String = "",
    ): Boolean {
        if (!isProjectivyStableStreamUrl(streamUrl, preferredQuality, dashMetadataJson)) {
            return false
        }
        if (YouTubeDashSpecCodec.decodeOrNull(dashMetadataJson) != null) {
            return true
        }
        val itag = parseHttpUriOrNull(streamUrl)?.let { queryParameter(it, "itag")?.toIntOrNull() }
        return itag in PROJECTIVY_PROGRESSIVE_FALLBACK_ITAGS
    }

    private fun isProjectivyStableStreamUrl(
        streamUrl: String,
        preferredQuality: String,
        dashMetadataJson: String = "",
    ): Boolean {
        if (!isProjectivyUsableStreamUrl(streamUrl)) {
            return false
        }

        val parsed = parseHttpUriOrNull(streamUrl) ?: return false
        if (isAdaptiveManifestUrl(parsed)) {
            return projectivyPreferAdaptiveManifests(preferredQuality)
        }

        val mime = queryParameter(parsed, "mime")?.lowercase(Locale.US).orEmpty()
        val itag = queryParameter(parsed, "itag")?.toIntOrNull()
        val streamHeight = cachedStreamHeight(streamUrl)
        val minimumHeight = projectivyMinimumHeightForQuality(preferredQuality)
        val hasDashSpec = YouTubeDashSpecCodec.decodeOrNull(dashMetadataJson) != null

        if (streamHeight != null) {
            return streamHeight >= minimumHeight
        }
        if (mime.contains("video/webm")) {
            return hasDashSpec || !projectivyPreferAdaptiveManifests(preferredQuality)
        }
        if (mime.contains("video/mp4")) {
            return true
        }

        return hasDashSpec || itag in PROJECTIVY_STABLE_MP4_ITAGS || mime.isBlank()
    }

    private fun isAdaptiveManifestStreamUrl(streamUrl: String): Boolean =
        parseHttpUriOrNull(streamUrl)?.let(::isAdaptiveManifestUrl) == true

    private fun projectivyMinimumHeightForQuality(preferredQuality: String): Int =
        when (projectivyPlaybackResolutionQualityFor(preferredQuality).lowercase(Locale.US)) {
            "best",
            "2160p",
            "4k",
            -> 2160

            "1440p" -> 1440

            "1080p" -> 1080

            "720p" -> 720

            else -> 2160
        }

    private fun isUsableCachedStream(entry: YouTubeCacheEntity): Boolean {
        if (!isUsableStreamUrl(entry.streamUrl)) {
            return false
        }
        val streamHeight = cachedStreamHeight(entry.streamUrl)
        val minimumHeight = minimumAcceptableCachedStreamHeight()
        if (streamHeight != null && streamHeight in 1 until minimumHeight) {
            Log.i(
                TAG,
                "Rejecting cached low-quality stream for ${entry.videoId}: ${streamHeight}p (< ${minimumHeight}p). Forcing re-extraction.",
            )
            return false
        }
        return true
    }

    private fun isBelowMinimumCachedQuality(streamUrl: String): Boolean =
        cachedStreamHeight(streamUrl)?.let { height ->
            height in 1 until minimumAcceptableCachedStreamHeight()
        } == true

    private fun minimumAcceptableCachedStreamHeight(): Int =
        when (preferredQuality().trim().lowercase(Locale.US)) {
            "best",
            "2160p",
            "4k",
            -> 1440

            "1440p" -> 1080

            else -> MIN_ACCEPTABLE_CACHED_STREAM_HEIGHT
        }

    private fun cachedStreamHeight(streamUrl: String): Int? {
        val uri = parseHttpUriOrNull(streamUrl)
        parseHeightHint(uri?.let { queryParameter(it, "quality_label") })?.let { return it }
        parseHeightHint(uri?.let { queryParameter(it, "quality") })?.let { return it }
        parseHeightHint(streamUrl)?.let { return it }

        val itag = uri?.let { queryParameter(it, "itag")?.toIntOrNull() } ?: return null
        return STREAM_ITAG_HEIGHT_HINTS[itag]
    }

    private fun parseHeightHint(value: String?): Int? {
        val normalized = value?.lowercase(Locale.US)?.trim().orEmpty()
        if (normalized.isBlank()) {
            return null
        }

        HEIGHT_HINT_REGEX
            .find(normalized)
            ?.groupValues
            ?.getOrNull(1)
            ?.toIntOrNull()
            ?.let { return it }
        return QUALITY_LABEL_HEIGHT_HINTS[normalized]
    }

    private suspend fun buildDirectCacheEntry(
        videoPageUrl: String,
        cachedAt: Long,
        preferredQuality: String,
        preferVideoOnly: Boolean = true,
        allowAdaptiveManifests: Boolean = true,
        preferAdaptiveManifests: Boolean = false,
        preferManifests: Boolean = true,
    ): YouTubeCacheEntity? {
        val videoId =
            extractVideoId(videoPageUrl) ?: throw YouTubeExtractionException(
                "Invalid YouTube input",
                diagnosticReason = YouTubeFailureCategory.INVALID_VIDEO_INPUT,
            )
        val playbackStreams =
            activeStreamExtractor().extractPlaybackStreams(
                videoPageUrl,
                preferredQuality,
                preferVideoOnly = preferVideoOnly,
                allowAdaptiveManifests = allowAdaptiveManifests,
                preferAdaptiveManifests = preferAdaptiveManifests,
                preferManifests = preferManifests,
            )
        val dashJson = playbackStreams.dashMediaSpec?.let(YouTubeDashSpecCodec::encode).orEmpty()
        return YouTubeCacheEntity(
            videoId = videoId,
            videoPageUrl = videoPageUrl,
            streamUrl = playbackStreams.videoUrl,
            audioStreamUrl = playbackStreams.audioUrl,
            title = videoId,
            uploaderName = "",
            durationSeconds = 0,
            streamUrlExpiresAt = cachedAt + STREAM_URL_TTL_MS,
            searchCachedAt = cachedAt,
            dashMetadataJson = dashJson,
        )
    }

    private fun shouldSilentlySkip(exception: Throwable): Boolean =
        when (exception) {
            is AgeRestrictedContentException,
            is GeographicRestrictionException,
            is ContentNotAvailableException,
            -> true

            is ExtractionException -> skipMessage(exception.message)

            is YouTubeExtractionException -> skipMessage(exception.message) || exception.cause?.let(::shouldSilentlySkip) == true

            else -> skipMessage(exception.message)
        }

    private fun skipMessage(message: String?): Boolean {
        val normalizedMessage = message?.lowercase().orEmpty()
        return normalizedMessage.contains("403") || normalizedMessage.contains("not available")
    }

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

        // Keep in sync with NewPipeHelper: a bare endpoint path is not a video ID.
        return trimmedPath.takeIf { it.isNotBlank() && it.lowercase() !in NON_VIDEO_ID_PATH_SEGMENTS }
    }

    private fun preferredQuality(): String =
        sharedPreferences
            .getString(KEY_QUALITY, DEFAULT_QUALITY)
            ?.trim()
            .orEmpty()
            .ifBlank { DEFAULT_QUALITY }

    private fun preferredHdrMode(): String =
        sharedPreferences
            .getString(KEY_HDR_MODE, DEFAULT_HDR_MODE)
            ?.trim()
            ?.lowercase(Locale.US)
            .orEmpty()
            .ifBlank { DEFAULT_HDR_MODE }

    private fun projectivyPlaybackResolutionQuality(): String = projectivyPlaybackResolutionQualityFor(preferredQuality())

    private fun projectivyPreferAdaptiveManifests(preferredQuality: String): Boolean =
        projectivyMinimumHeightForQuality(preferredQuality) >= 2160

    companion object {
        private const val TAG = "YouTubeSource"
        const val KEY_QUALITY = "yt_quality"
        const val KEY_HDR_MODE = "yt_hdr_mode"
        const val KEY_MIX_WEIGHT = "yt_mix_weight"
        const val KEY_SHUFFLE = "yt_shuffle"
        const val KEY_ENABLED = "yt_enabled"
        const val KEY_STREAM_QUALITY_SIGNATURE = "yt_stream_quality_signature"
        const val KEY_APPROVED_THEMES = "approved_themes"

        const val DEFAULT_QUALITY = "best"
        const val DEFAULT_HDR_MODE = "auto"
        const val DEFAULT_MIX_WEIGHT = "3"
        const val DEFAULT_SHUFFLE = true
        internal const val STREAM_SELECTION_STRATEGY_VERSION = 6
        private const val STREAM_URL_TTL_MS = 330L * 60L * 1000L
        private const val STREAM_REEXTRACT_BUFFER_MS = 30L * 60L * 1000L
        private const val MIN_ACCEPTABLE_CACHED_STREAM_HEIGHT = 720
        private const val PROJECTIVY_DEFAULT_QUALITY = "2160p"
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
        private val HEIGHT_HINT_REGEX = Regex("(\\d{3,4})p")
        private val QUALITY_LABEL_HEIGHT_HINTS =
            mapOf(
                "hd2160" to 2160,
                "hd1440" to 1440,
                "hd1080" to 1080,
                "hd720" to 720,
                "large" to 480,
                "medium" to 360,
                "small" to 240,
                "tiny" to 144,
            )
        private val STREAM_ITAG_HEIGHT_HINTS =
            mapOf(
                5 to 240,
                6 to 270,
                13 to 144,
                17 to 144,
                18 to 360,
                22 to 720,
                34 to 360,
                36 to 240,
                37 to 1080,
                43 to 360,
                82 to 360,
                83 to 480,
                92 to 240,
                93 to 360,
                94 to 480,
                100 to 360,
                101 to 480,
                132 to 240,
                133 to 240,
                134 to 360,
                135 to 480,
                136 to 720,
                137 to 1080,
                160 to 144,
                242 to 240,
                243 to 360,
                244 to 480,
                247 to 720,
                248 to 1080,
                264 to 1440,
                266 to 2160,
                271 to 1440,
                272 to 2160,
                278 to 144,
                298 to 720,
                299 to 1080,
                313 to 2160,
                315 to 2160,
                394 to 144,
                395 to 240,
                396 to 360,
            )
        private val PROJECTIVY_STABLE_MP4_ITAGS =
            setOf(
                18,
                22,
                37,
                135,
                136,
                137,
                160,
                298,
                299,
            )
        private val PROJECTIVY_PROGRESSIVE_FALLBACK_ITAGS =
            setOf(
                18,
                22,
                37,
            )

        internal fun projectivyPlaybackResolutionQualityFor(quality: String): String {
            val normalized = quality.trim().lowercase(Locale.US)
            return when {
                normalized.isBlank() -> PROJECTIVY_DEFAULT_QUALITY
                normalized == "best" -> "2160p"
                normalized.contains("4k") -> "2160p"
                else -> quality.trim()
            }
        }

        private fun parseHttpUriOrNull(url: String): URI? = runCatching { URI.create(url.trim()) }.getOrNull()

        private fun queryParameter(
            parsed: URI,
            name: String,
        ): String? {
            val rawQuery = parsed.rawQuery ?: return null
            for (pair in rawQuery.split('&')) {
                if (pair.isEmpty()) continue
                val eqIndex = pair.indexOf('=')
                val rawKey = if (eqIndex >= 0) pair.substring(0, eqIndex) else pair
                val decodedKey =
                    runCatching { URLDecoder.decode(rawKey, StandardCharsets.UTF_8.name()) }.getOrDefault(rawKey)
                if (decodedKey == name) {
                    val rawValue = if (eqIndex >= 0) pair.substring(eqIndex + 1) else ""
                    return runCatching { URLDecoder.decode(rawValue, StandardCharsets.UTF_8.name()) }.getOrDefault(rawValue)
                }
            }
            return null
        }

        private fun isAdaptiveManifestUrl(parsed: URI): Boolean {
            val host = parsed.host.orEmpty().lowercase(Locale.US)
            val path = parsed.rawPath.orEmpty().lowercase(Locale.US)
            val mime = queryParameter(parsed, "mime")?.lowercase(Locale.US).orEmpty()
            return host.contains("manifest.googlevideo.com") ||
                path.endsWith(".mpd") ||
                path.endsWith(".m3u8") ||
                path.contains("/manifest/") ||
                mime.contains("application/dash+xml") ||
                mime.contains("application/vnd.apple.mpegurl") ||
                mime.contains("application/x-mpegurl")
        }
    }
}
