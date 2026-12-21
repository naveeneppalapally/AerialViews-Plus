package com.neilturner.aerialviews.ui.core

import android.content.ContentResolver
import android.content.Context
import android.net.Uri
import android.os.Build
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.effect.Contrast
import androidx.media3.effect.HslAdjustment
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.SeekParameters
import androidx.media3.exoplayer.dash.DashMediaSource
import androidx.media3.exoplayer.hls.HlsMediaSource
import androidx.media3.exoplayer.rtsp.RtspMediaSource
import androidx.media3.exoplayer.source.ClippingMediaSource
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector.Parameters
import androidx.media3.exoplayer.util.EventLogger
import androidx.media3.ui.AspectRatioFrameLayout
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.LimitLongerVideos
import com.neilturner.aerialviews.models.enums.NCMemoriesVideoType
import com.neilturner.aerialviews.models.enums.SchemeType
import com.neilturner.aerialviews.models.enums.VideoScale
import com.neilturner.aerialviews.models.music.MusicTrack
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.NCMemoriesMediaPrefs
import com.neilturner.aerialviews.models.prefs.WebDavMediaPrefs
import com.neilturner.aerialviews.models.prefs.WebDavMediaPrefs2
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.immich.ImmichDataSourceFactory
import com.neilturner.aerialviews.providers.ncmemories.NCMemoriesDataSourceFactory
import com.neilturner.aerialviews.providers.samba.SambaDataSourceFactory
import com.neilturner.aerialviews.providers.webdav.WebDavDataSourceFactory
import com.neilturner.aerialviews.providers.webdav.WebDavHostParser
import com.neilturner.aerialviews.providers.webdav.defaultPortFor
import com.neilturner.aerialviews.providers.youtube.NewPipeHelper
import com.neilturner.aerialviews.providers.youtube.SegmentMaskEngine
import com.neilturner.aerialviews.services.philips.CustomRendererFactory
import com.neilturner.aerialviews.utils.PlaybackTiming
import timber.log.Timber
import java.util.concurrent.TimeUnit
import kotlin.random.Random
import kotlin.time.Duration.Companion.milliseconds

object VideoPlayerHelper {
    private const val TEN_SECONDS = 10 * 1000
    private const val INTRO_SKIP_MS = 30_000L
    private const val OUTRO_GUARD_MS = 20_000L
    private const val VIVID_SATURATION = 1.35f
    private const val VIVID_LIGHTNESS = 0.02f
    private const val VIVID_CONTRAST = 0.08f

    fun toggleAudioTrack(
        player: ExoPlayer,
        disableAudio: Boolean,
    ) {
        player.trackSelectionParameters =
            player.trackSelectionParameters
                .buildUpon()
                .setTrackTypeDisabled(C.TRACK_TYPE_AUDIO, disableAudio)
                .build()
    }

    fun disableTextTrack(player: ExoPlayer) {
        player.trackSelectionParameters =
            player.trackSelectionParameters
                .buildUpon()
                .setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true)
                .build()
    }

    @OptIn(UnstableApi::class)
    fun getResizeMode(
        scale: VideoScale?,
        forceCrop: Boolean = false,
    ): Int =
        if (forceCrop || scale == VideoScale.SCALE_TO_FIT_WITH_CROPPING) {
            AspectRatioFrameLayout.RESIZE_MODE_ZOOM
        } else {
            AspectRatioFrameLayout.RESIZE_MODE_FIT
        }

    fun getVideoScalingMode(
        scale: VideoScale?,
        forceCrop: Boolean = false,
    ): Int =
        if (forceCrop || scale == VideoScale.SCALE_TO_FIT_WITH_CROPPING) {
            C.VIDEO_SCALING_MODE_SCALE_TO_FIT_WITH_CROPPING
        } else {
            C.VIDEO_SCALING_MODE_SCALE_TO_FIT
        }

    @OptIn(UnstableApi::class)
    fun buildAudioPlayer(context: Context): ExoPlayer {
        val loadControl =
            DefaultLoadControl
                .Builder()
                .setBufferDurationsMs(
                    10_000,
                    20_000,
                    3_000,
                    5_000,
                ).build()

        return ExoPlayer
            .Builder(context)
            .setLoadControl(loadControl)
            .build()
    }

    @OptIn(UnstableApi::class)
    fun buildPlayer(
        context: Context,
        prefs: GeneralPrefs,
    ): ExoPlayer {
        val parametersBuilder =
            Parameters
                .Builder()
                .setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true)

        // Video effects bypass the tunneled playback path, so vivid mode needs it off
        if (prefs.enableTunneling && !prefs.vividVideo) {
            parametersBuilder
                .setTunnelingEnabled(true)
        }

        val trackSelector = SdrPreferredTrackSelector(context)
        trackSelector.parameters = parametersBuilder.build()

        var rendererFactory: DefaultRenderersFactory = DefaultRenderersFactory(context)
        rendererFactory.setExtensionRendererMode(DefaultRenderersFactory.EXTENSION_RENDERER_MODE_OFF)
        if (prefs.allowFallbackDecoders) {
            rendererFactory.setEnableDecoderFallback(true)
        }

        if (prefs.philipsDolbyVisionFix) {
            rendererFactory = CustomRendererFactory(context)
        }

        // In tunneling mode ExoPlayer's own speed change (audio processors) is switched off, so with an
        // audio track — which is what lets tunneling engage — every video played at 1x whatever the
        // speed setting said. The speed then has to go through AudioTrack.setPlaybackParams; with
        // tunneling the video follows the audio clock (measured on a Philips 65OLED808: 1.8x asked,
        // 1.79x played, still tunneled).
        if (prefs.enableTunneling) {
            rendererFactory.setEnableAudioOutputPlaybackParameters(true)
        }

        val loadControl =
            DefaultLoadControl
                .Builder()
                .setBufferDurationsMs(
                    if (prefs.reduceBufferMemory) 2_000 else 15_000,
                    if (prefs.reduceBufferMemory) 10_000 else 60_000,
                    if (prefs.reduceBufferMemory) 500 else 1_000,
                    if (prefs.reduceBufferMemory) 1_000 else 2_000,
                ).setTargetBufferBytes(C.LENGTH_UNSET)
                .build()

        val player =
            ExoPlayer
                .Builder(context)
                .setTrackSelector(trackSelector)
                .setLoadControl(loadControl)
                .setRenderersFactory(rendererFactory)
                .build()

        if (prefs.enableLogCapture) {
            player.addAnalyticsListener(EventLogger())
            player.addAnalyticsListener(PlaybackDiagnosticsListener(context))
        }

        if (prefs.playsVideoAudio) {
            player.volume =
                prefs.videoVolume.toFloat() / 100
        } else {
            player.volume = 0f
        }

        // https://medium.com/androiddevelopers/prep-your-tv-app-for-android-12-9a859d9bb967
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && prefs.refreshRateSwitching) {
            player.videoChangeFrameRateStrategy = C.VIDEO_CHANGE_FRAME_RATE_STRATEGY_OFF
        }

        player.videoScalingMode = getVideoScalingMode(prefs.videoScale)

        if (prefs.vividVideo) {
            Timber.i("Applying vivid video effect (saturation + contrast boost)")
            player.setVideoEffects(
                listOf(
                    HslAdjustment
                        .Builder()
                        .adjustSaturation(VIVID_SATURATION)
                        .adjustLightness(VIVID_LIGHTNESS)
                        .build(),
                    Contrast(VIVID_CONTRAST),
                ),
            )
        }

        player.setPlaybackSpeed(prefs.playbackSpeed.toFloat())
        return player
    }

    @OptIn(UnstableApi::class)
    fun setupMediaSource(
        context: Context,
        player: ExoPlayer,
        media: AerialMedia,
        startPositionMs: Long = C.TIME_UNSET,
        includeSeparateAudio: Boolean = true,
    ) {
        (player.trackSelector as? SdrPreferredTrackSelector)?.forceSdrForCurrentMedia =
            media.source == AerialMediaSource.YOUTUBE && !NewPipeHelper.shouldUseHdrForYouTube(context)
        val mediaSource =
            if (media.source == AerialMediaSource.YOUTUBE) {
                val dataSourceFactory =
                    DefaultHttpDataSource
                        .Factory()
                        .setDefaultRequestProperties(NewPipeHelper.playbackRequestHeaders())
                        .setAllowCrossProtocolRedirects(true)
                        .setConnectTimeoutMs(TimeUnit.SECONDS.toMillis(10).toInt())
                        .setReadTimeoutMs(TimeUnit.SECONDS.toMillis(15).toInt())

                val shouldMergeAudio = includeSeparateAudio && GeneralPrefs.playsVideoAudio
                val youtubeMedia =
                    if (shouldMergeAudio || media.audioStreamUrl.isBlank()) {
                        media
                    } else {
                        media.copy(audioStreamUrl = "")
                    }
                Timber.i(
                    "Created YouTube media source (merged=%s, video=%s, audio=%s)",
                    youtubeMedia.audioStreamUrl.isNotBlank(),
                    youtubeMedia.uri,
                    youtubeMedia.audioStreamUrl.ifBlank { "none" },
                )
                buildYouTubeMediaSource(youtubeMedia, dataSourceFactory)
            } else {
                createVideoWithAudio(context, media, includeSeparateAudio)
            }
        if (media.metadata.approvedSegmentId.isNotBlank()) {
            val start = media.metadata.approvedStartMs
            val end = media.metadata.approvedEndMs
            // Admission owns the 180-second policy and explicit legacy exceptions.
            // Playback must honor every admitted positive interval, including shorter legacy windows.
            require(start >= 0 && end > start && end <= Long.MAX_VALUE / 1000)
            // Clip AFTER merging: video and audio share the same authoritative timeline.
            val clipped =
                ClippingMediaSource
                    .Builder(mediaSource)
                    .setStartPositionMs(start)
                    .setEndPositionMs(end)
                    .build()
            player.setSeekParameters(SeekParameters.NEXT_SYNC)
            player.setMediaSource(clipped, 0L)
        } else {
            player.setSeekParameters(SeekParameters.DEFAULT)
            setMediaSourceWithOptionalStart(player, mediaSource, startPositionMs)
        }
    }

    private fun createVideoWithAudio(
        context: Context,
        media: AerialMedia,
        includeSeparateAudio: Boolean,
    ): MediaSource {
        val video = createMediaSource(context, MediaItem.fromUri(media.uri), media.source)
        val audioUri = media.audioUri

        return when {
            // A separate audio stream is used when there is one. Only fetch it when video
            // audio is the chosen mode, as the muted and background music modes would
            // download it just to silence it
            audioUri != null && includeSeparateAudio && GeneralPrefs.playsVideoAudio -> {
                Timber.i("Using MergingMediaSource to combine video and audio streams: $audioUri")
                val audio = createMediaSource(context, MediaItem.fromUri(audioUri), media.source)
                MergingMediaSource(video, audio)
            }

            // No usable audio stream, so merge in silence instead
            GeneralPrefs.alwaysProvideAudioTrack -> {
                withSilentAudioTrack(context, video)
            }

            else -> {
                video
            }
        }
    }

    // Most aerial footage ships without an audio track, and the track selector only turns on
    // tunneling when a video and an audio track are selected together. Merging in silence keeps
    // the video on the hardware plane, which some TVs (eg. Philips OLEDs) check before they
    // decide the screen is static and drop their own burn-in screensaver over the top.
    @OptIn(UnstableApi::class)
    private fun withSilentAudioTrack(
        context: Context,
        videoSource: MediaSource,
    ): MediaSource {
        val silence =
            ProgressiveMediaSource
                .Factory(DefaultDataSource.Factory(context))
                .createMediaSource(
                    MediaItem.fromUri(
                        Uri
                            .Builder()
                            .scheme(ContentResolver.SCHEME_ANDROID_RESOURCE)
                            .path(R.raw.silent_audio.toString())
                            .build(),
                    ),
                )
        // Clip to the shorter source, ie. the video - the silence is far longer than any clip
        return MergingMediaSource(false, true, videoSource, silence)
    }

    @OptIn(UnstableApi::class)
    fun createAudioMediaSource(
        context: Context,
        track: MusicTrack,
    ) = createMediaSource(context, MediaItem.fromUri(track.uri), track.source)

    @OptIn(UnstableApi::class)
    private fun createMediaSource(
        context: Context,
        mediaItem: MediaItem,
        source: AerialMediaSource,
    ) = when (source) {
        AerialMediaSource.SAMBA -> {
            ProgressiveMediaSource
                .Factory(SambaDataSourceFactory())
                .createMediaSource(mediaItem)
        }

        AerialMediaSource.HLS -> {
            HlsMediaSource.Factory(DefaultDataSource.Factory(context)).createMediaSource(mediaItem)
        }

        AerialMediaSource.RTSP -> {
            RtspMediaSource
                .Factory()
                .setDebugLoggingEnabled(true)
                .setForceUseRtpTcp(true)
                .createMediaSource(mediaItem)
        }

        AerialMediaSource.IMMICH -> {
            Timber.d("Setting up Immich media source with URI: ${mediaItem.localConfiguration?.uri}")
            ProgressiveMediaSource
                .Factory(ImmichDataSourceFactory())
                .createMediaSource(mediaItem)
        }

        AerialMediaSource.NCMEMORIES -> {
            val uri = mediaItem.localConfiguration?.uri
            val uriText = uri?.toString().orEmpty()
            val isHls =
                NCMemoriesMediaPrefs.videoType == NCMemoriesVideoType.TRANSCODED ||
                    uriText.contains(".m3u8", ignoreCase = true)
            Timber.d("Setting up Nextcloud Memories media source (hls=$isHls) with URI: $uri")
            if (isHls) {
                HlsMediaSource
                    .Factory(NCMemoriesDataSourceFactory())
                    .createMediaSource(mediaItem)
            } else {
                ProgressiveMediaSource
                    .Factory(NCMemoriesDataSourceFactory())
                    .createMediaSource(mediaItem)
            }
        }

        AerialMediaSource.WEBDAV -> {
            val validateSsl = getWebDavValidateSslFromUri(mediaItem.localConfiguration!!.uri)
            ProgressiveMediaSource
                .Factory(WebDavDataSourceFactory(validateSsl))
                .createMediaSource(mediaItem)
        }

        else -> {
            val dataSourceFactory = DefaultDataSource.Factory(context)
            val path = mediaItem.localConfiguration?.uri?.lastPathSegment
            if (source == AerialMediaSource.CUSTOM && path?.endsWith(".m3u8", ignoreCase = true) == true) {
                HlsMediaSource.Factory(dataSourceFactory).createMediaSource(mediaItem)
            } else {
                ProgressiveMediaSource.Factory(dataSourceFactory).createMediaSource(mediaItem)
            }
        }
    }

    @OptIn(UnstableApi::class)
    private fun buildYouTubeMediaSource(
        media: AerialMedia,
        dataSourceFactory: DefaultHttpDataSource.Factory,
    ): MediaSource {
        val videoItem = MediaItem.fromUri(media.uri)
        val videoUrl = media.uri.toString()

        if (media.audioStreamUrl.isNotBlank()) {
            val videoSource =
                ProgressiveMediaSource
                    .Factory(dataSourceFactory)
                    .createMediaSource(videoItem)
            val audioSource =
                ProgressiveMediaSource
                    .Factory(dataSourceFactory)
                    .createMediaSource(MediaItem.fromUri(media.audioStreamUrl))
            return MergingMediaSource(videoSource, audioSource)
        }

        return when {
            videoUrl.contains("manifest/dash", ignoreCase = true) ||
                videoUrl.contains(".mpd", ignoreCase = true) -> {
                DashMediaSource
                    .Factory(dataSourceFactory)
                    .createMediaSource(videoItem)
            }

            videoUrl.contains("manifest/hls", ignoreCase = true) ||
                videoUrl.contains(".m3u8", ignoreCase = true) -> {
                HlsMediaSource
                    .Factory(dataSourceFactory)
                    .createMediaSource(videoItem)
            }

            else -> {
                ProgressiveMediaSource
                    .Factory(dataSourceFactory)
                    .createMediaSource(videoItem)
            }
        }
    }

    private fun setMediaSourceWithOptionalStart(
        player: ExoPlayer,
        mediaSource: MediaSource,
        startPositionMs: Long,
    ) {
        if (startPositionMs > 0L) {
            player.setMediaSource(mediaSource, startPositionMs)
        } else {
            player.setMediaSource(mediaSource)
        }
    }

    fun calculatePlaybackParameters(
        player: ExoPlayer,
        media: AerialMedia,
        prefs: GeneralPrefs,
        usePlayerDuration: Boolean = true,
    ): Pair<Long, Long> {
        if (media.metadata.approvedSegmentId.isNotBlank()) {
            return Pair(0L, media.metadata.approvedEndMs - media.metadata.approvedStartMs)
        }
        // This is an elapsed playback budget, never a position in the sliding timeline.
        if (usePlayerDuration && hasSlidingWindow(player, media)) return 0L to liveSkipLimitMs(prefs)

        val type = media.source
        val metadataDurationMs =
            media.metadata.exif.durationSeconds
                ?.toLong()
                ?.times(1000) ?: 0L
        val effectiveDuration = if (usePlayerDuration && player.duration > 0) player.duration else metadataDurationMs

        val playbackPolicy = resolvePlaybackPolicy(type, prefs)
        val maxVideoLength = playbackPolicy.maxVideoLengthMs
        val isLengthLimited = maxVideoLength >= TEN_SECONDS

        if (type == AerialMediaSource.RTSP) {
            Timber.i("Calculating RTSP stream length...")
            val duration = if (isLengthLimited) maxVideoLength else 0L
            return Pair(0, duration)
        }

        // For curated YouTube media with AI trims, respect startTime and endTime
        val isCurated =
            media.source == AerialMediaSource.YOUTUBE &&
                (media.metadata.startTimeSeconds > 0 || media.metadata.endTimeSeconds > 0)
        val curatedStartMs = (media.metadata.startTimeSeconds * 1000L).coerceAtLeast(0L)
        val curatedEndMs =
            if (media.metadata.endTimeSeconds > 0) {
                val explicitEnd = media.metadata.endTimeSeconds * 1000L
                if (effectiveDuration > 0L) explicitEnd.coerceAtMost(effectiveDuration) else explicitEnd
            } else {
                effectiveDuration
            }

        val allowedSpan = if (isCurated) (curatedEndMs - curatedStartMs).coerceAtLeast(0L) else effectiveDuration
        val isShortVideo = allowedSpan < maxVideoLength && allowedSpan > 0

        if (!isLengthLimited && playbackPolicy.randomStartEnabled) {
            Timber.i("Calculating random start position...")
            val range = GeneralPrefs.randomStartPositionRange.toInt()
            return if (isCurated) {
                calculateRandomStartPosition(
                    duration = curatedEndMs,
                    range = range,
                    startOffset = curatedStartMs,
                )
            } else {
                calculateRandomStartPosition(effectiveDuration, range)
            }
        }

        if (isShortVideo && isLengthLimited && prefs.loopShortVideos) {
            Timber.i("Calculating looping short video...")
            return if (isCurated) {
                calculateLoopingVideo(
                    duration = curatedEndMs,
                    maxLength = maxVideoLength,
                    startOffset = curatedStartMs,
                )
            } else {
                calculateLoopingVideo(effectiveDuration, maxVideoLength)
            }
        }

        if (!isShortVideo && isLengthLimited) {
            when (playbackPolicy.limitMode) {
                LimitLongerVideos.LIMIT -> {
                    Timber.i("Calculating long video type... obey limit, play until time limit")
                    val start = if (isCurated) curatedStartMs else 0L
                    val duration =
                        if (maxVideoLength >= allowedSpan) {
                            Timber.i("Using video duration as limit (shorter than max!)")
                            if (isCurated) curatedEndMs else effectiveDuration
                        } else {
                            Timber.i("Using user limit")
                            start + maxVideoLength
                        }
                    return Pair(start, duration)
                }

                LimitLongerVideos.SEGMENT -> {
                    Timber.i("Calculating long video type... play random segment")
                    val mask = media.metadata.consumedSegmentsMask
                    return calculateRandomSegment(
                        duration = if (isCurated) curatedEndMs else effectiveDuration,
                        maxLength = maxVideoLength,
                        consumedMask = mask,
                        introSkipMs = if (isCurated) 0L else INTRO_SKIP_MS,
                        startOffset = if (isCurated) curatedStartMs else 0L,
                    )
                }

                else -> {
                    Timber.i("Calculating long video type... ignore limit, play full video")
                    return Pair(if (isCurated) curatedStartMs else 0L, if (isCurated) curatedEndMs else effectiveDuration)
                }
            }
        }

        // Use normal start + end/duration
        Timber.i("Calculating normal video type...")
        return Pair(if (isCurated) curatedStartMs else 0L, if (isCurated) curatedEndMs else effectiveDuration)
    }

    internal fun liveSkipLimitMs(prefs: GeneralPrefs): Long {
        val seconds = prefs.maxVideoLength.toLongOrNull() ?: return 0
        if (prefs.limitLongerVideos != LimitLongerVideos.LIMIT || seconds !in 10L..Long.MAX_VALUE / 1000L) return 0L
        return seconds * 1000L
    }

    // The current live DVR window is not the end of the program. A finite HLS playlist
    // (EXT-X-ENDLIST) is a normal clip. Keep approved/YouTube and RTSP policy independent.
    internal fun hasSlidingWindow(
        player: ExoPlayer,
        media: AerialMedia?,
    ): Boolean =
        when (media?.source) {
            AerialMediaSource.HLS, AerialMediaSource.CUSTOM, AerialMediaSource.NCMEMORIES -> {
                media.metadata.approvedSegmentId.isBlank() && player.isCurrentMediaItemLive && player.isCurrentMediaItemDynamic
            }

            else -> {
                false
            }
        }

    private fun resolvePlaybackPolicy(
        mediaSource: AerialMediaSource,
        prefs: GeneralPrefs,
    ): PlaybackPolicy {
        if (mediaSource != AerialMediaSource.YOUTUBE) {
            return PlaybackPolicy(
                maxVideoLengthMs = prefs.maxVideoLength.toLongOrNull()?.times(1000L) ?: 0L,
                limitMode = prefs.limitLongerVideos,
                randomStartEnabled = prefs.randomStartPosition,
            )
        }

        val youtubeMode = YouTubeVideoPrefs.playbackLengthMode.trim().lowercase()
        val youtubeMaxLengthMs = YouTubeVideoPrefs.playbackMaxMinutes.toLong() * 60L * 1000L
        return when (youtubeMode) {
            "full" -> {
                PlaybackPolicy(
                    maxVideoLengthMs = 0L,
                    limitMode = LimitLongerVideos.IGNORE,
                    randomStartEnabled = false,
                )
            }

            "segment" -> {
                PlaybackPolicy(
                    maxVideoLengthMs = youtubeMaxLengthMs,
                    limitMode = LimitLongerVideos.SEGMENT,
                    randomStartEnabled = true,
                )
            }

            else -> {
                PlaybackPolicy(
                    maxVideoLengthMs = youtubeMaxLengthMs,
                    limitMode = LimitLongerVideos.LIMIT,
                    randomStartEnabled = false,
                )
            }
        }
    }

    private data class PlaybackPolicy(
        val maxVideoLengthMs: Long,
        val limitMode: LimitLongerVideos?,
        val randomStartEnabled: Boolean,
    )

    private fun calculateRandomStartPosition(
        duration: Long,
        range: Int,
        startOffset: Long = 0L,
    ): Pair<Long, Long> {
        val playableDuration = duration - startOffset
        if (playableDuration <= 0 || range < 5) {
            Timber.e("Invalid duration or range: duration=$duration, range=$range%, startOffset=$startOffset")
            return Pair(startOffset, duration)
        }
        val seekPosition = (playableDuration * range / 100.0).toLong()
        val randomOffset = Random.nextLong(seekPosition.coerceAtLeast(1L))
        val randomPosition = startOffset + randomOffset

        val percent = ((randomOffset.toFloat() / playableDuration.toFloat()) * 100).toInt()
        Timber.i(
            "Start at ${randomPosition.milliseconds} ($percent%, from 0%-%$range " +
                "of valid window [${startOffset.milliseconds}..${duration.milliseconds}])",
        )

        return Pair(randomPosition, duration)
    }

    fun calculateRandomSegment(
        duration: Long,
        maxLength: Long,
        consumedMask: Long = 0L,
        random: Random = Random.Default,
        introSkipMs: Long = INTRO_SKIP_MS,
        startOffset: Long = 0L,
    ): Pair<Long, Long> {
        val span = duration - startOffset
        if (span <= 0 || maxLength < TEN_SECONDS) {
            Timber.e("Invalid duration or max length: duration=$duration, startOffset=$startOffset, maxLength=$maxLength")
            return Pair(startOffset, duration.coerceAtLeast(startOffset))
        }

        val res =
            SegmentMaskEngine.calculateNextSegment(
                durationMs = span,
                segmentDurationMs = maxLength,
                currentMask = consumedMask,
                random = random,
                introSkipMs = introSkipMs,
                outroGuardMs = if (startOffset > 0L) 0L else OUTRO_GUARD_MS,
            )
        val boundedStart = (startOffset + res.startMs).coerceIn(startOffset, duration)
        val boundedEnd = (startOffset + res.endMs).coerceIn(boundedStart, duration)
        Timber.i(
            "64-bit segment: [${res.segmentIndex}] ${boundedStart.milliseconds} - ${boundedEnd.milliseconds} " +
                "(mask=0x${res.updatedMask.toString(16)}, rollover=${res.isRollover})",
        )
        return Pair(boundedStart, boundedEnd)
    }

    private fun getWebDavValidateSslFromUri(uri: android.net.Uri): Boolean {
        val host =
            uri.host
                ?.removePrefix("[")
                ?.removeSuffix("]")
                ?.lowercase() ?: return true
        val port = if (uri.port == -1) null else uri.port

        if (WebDavMediaPrefs.hostName.isNotBlank()) {
            val parsed = runCatching { WebDavHostParser.parse(WebDavMediaPrefs.hostName) }.getOrNull()
            if (parsed != null && parsed.host.equals(host, ignoreCase = true)) {
                val prefPort = parsed.port ?: defaultPortFor(WebDavMediaPrefs.scheme ?: SchemeType.HTTP)
                if (port == null || port == prefPort) return WebDavMediaPrefs.validateSsl
            }
        }

        if (WebDavMediaPrefs2.hostName.isNotBlank()) {
            val parsed = runCatching { WebDavHostParser.parse(WebDavMediaPrefs2.hostName) }.getOrNull()
            if (parsed != null && parsed.host.equals(host, ignoreCase = true)) {
                val prefPort = parsed.port ?: defaultPortFor(WebDavMediaPrefs2.scheme ?: SchemeType.HTTP)
                if (port == null || port == prefPort) return WebDavMediaPrefs2.validateSsl
            }
        }

        return true
    }

    private fun calculateLoopingVideo(
        duration: Long,
        maxLength: Long,
        startOffset: Long = 0L,
    ): Pair<Long, Long> {
        val span = duration - startOffset
        if (span <= 0 || maxLength < TEN_SECONDS) {
            Timber.e("Invalid duration or video length: duration=$duration, startOffset=$startOffset, maxLength=$maxLength")
            return Pair(startOffset, duration)
        }
        // Only whole loops count: rounding up would play past the user's maximum length.
        val loopCount = PlaybackTiming.wholeLoops(span, maxLength)
        if (loopCount <= 0) {
            return Pair(startOffset, duration)
        }
        val targetDuration = startOffset + PlaybackTiming.loopingTargetDuration(span, maxLength)
        Timber.i(
            "Looping $loopCount times (span is ${span.milliseconds}, total is ${targetDuration.milliseconds}, limit is ${maxLength.milliseconds})",
        )
        return Pair(startOffset, targetDuration)
    }
}
