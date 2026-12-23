package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.os.SystemClock
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.common.Tracks
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DecoderReuseEvaluation
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.media3.exoplayer.source.LoadEventInfo
import androidx.media3.exoplayer.source.MediaLoadData
import com.neilturner.aerialviews.data.network.NetworkHelper
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.utils.DiagnosticField
import com.neilturner.aerialviews.utils.DiagnosticValue
import com.neilturner.aerialviews.utils.PlaybackIssue
import com.neilturner.aerialviews.utils.PlaybackMetrics
import com.neilturner.aerialviews.utils.VideoCodec

/** Extends the analytics listener already installed by VideoPlayerView; never retains the Player. */
@OptIn(UnstableApi::class)
internal open class YouTubeQualityObserver(
    context: Context,
) : AnalyticsListener {
    private val app = context.applicationContext
    private var period: PlaybackMetrics? = null
    private var active: YouTubeQualitySession? = null
    private val session: YouTubeQualitySession?
        get() {
            if (active != null && period !== PlaybackIssue.contextPeriod) end()
            return active
        }
    private var uid: Any? = null
    private val scratch = Timeline.Window()
    private var codec = VideoCodec.OTHER
    private var fps = Fps.UNKNOWN
    private var range = Range.UNKNOWN

    fun end() {
        active = null
        period = null
        uid = null
        codec = VideoCodec.OTHER
        fps = Fps.UNKNOWN
        range = Range.UNKNOWN
    }

    fun begin(
        media: AerialMedia,
        preference: String,
        displayHeight: Int,
        player: Player,
    ) {
        end()
        if (media.source != AerialMediaSource.YOUTUBE) return
        period = PlaybackIssue.contextPeriod ?: return
        uid = windowUid(player.currentTimeline, player.currentMediaItemIndex) ?: return
        // Same classification as buildYouTubeMediaSource. Never retain the URI itself.
        val stream =
            when {
                media.audioStreamUrl.isNotBlank() -> QualityStream.DIRECT
                media.uri.toString().let { it.contains("manifest/dash", true) || it.contains(".mpd", true) } -> QualityStream.DASH
                media.uri.toString().let { it.contains("manifest/hls", true) || it.contains(".m3u8", true) } -> QualityStream.HLS
                else -> QualityStream.DIRECT
            }
        active = YouTubeQualitySession(QualityRequest.parse(preference), displayHeight, stream, SystemClock.elapsedRealtime())
    }

    private fun windowUid(
        t: Timeline,
        index: Int,
    ): Any? {
        if (index !in 0 until t.windowCount) return null
        val key = t.getWindow(index, scratch).uid
        // Avoid a Window allocation per load and never retain media metadata or a manifest.
        scratch.uid = Timeline.Window.SINGLE_WINDOW_UID
        scratch.mediaItem = MediaItem.EMPTY
        scratch.manifest = null
        @Suppress("DEPRECATION")
        scratch.tag = null
        scratch.liveConfiguration = null
        return key
    }

    fun currentEvent(e: AnalyticsListener.EventTime): Boolean =
        session != null && uid != null && (e.mediaPeriodId == null || e.mediaPeriodId == e.currentMediaPeriodId) &&
            windowUid(e.timeline, e.windowIndex) == uid && windowUid(e.currentTimeline, e.currentWindowIndex) == uid

    // onEvents coalesces repeated event codes. Account for each actual input format so
    // even a return to target between two load samples interrupts the degradation streak.
    override fun onVideoInputFormatChanged(
        eventTime: AnalyticsListener.EventTime,
        format: Format,
        decoderReuseEvaluation: DecoderReuseEvaluation?,
    ) {
        val s = session ?: return
        if (eventTime.mediaPeriodId == null || !currentEvent(eventTime)) return
        s.tick(SystemClock.elapsedRealtime())
        s.format(format.height, format.bitrate)
    }

    override fun onPositionDiscontinuity(
        eventTime: AnalyticsListener.EventTime,
        oldPosition: Player.PositionInfo,
        newPosition: Player.PositionInfo,
        reason: Int,
    ) {
        if (currentEvent(eventTime)) session?.discontinuity(SystemClock.elapsedRealtime())
    }

    override fun onEvents(
        player: Player,
        events: AnalyticsListener.Events,
    ) {
        val s = session ?: return
        // Completed video loads are handled individually. Ignore unrelated events.
        if (!OBSERVED_EVENTS.any(events::contains)) return
        // Read state from the current player, not values on historical renderer callbacks.
        if (player !is ExoPlayer ||
            windowUid(player.currentTimeline, player.currentMediaItemIndex) != uid
        ) {
            return
        }
        val now = SystemClock.elapsedRealtime()
        s.state(
            now,
            player.playWhenReady && player.playbackSuppressionReason == Player.PLAYBACK_SUPPRESSION_REASON_NONE,
            player.isPlaying,
            player.playbackState == Player.STATE_BUFFERING,
        )
        if (events.contains(AnalyticsListener.EVENT_TRACKS_CHANGED) ||
            events.contains(AnalyticsListener.EVENT_VIDEO_INPUT_FORMAT_CHANGED)
        ) {
            val format = player.videoFormat
            val previousTarget = s.target
            eligibility(s, player.currentTracks, format)
            if (s.target != previousTarget) s.interruptEpisode()
            s.format(format?.height ?: 0, format?.bitrate ?: 0)
            codec = VideoCodec.fromMime(format?.sampleMimeType)
            fps =
                when {
                    format == null || format.frameRate <= 0 -> Fps.UNKNOWN
                    format.frameRate <= 30 -> Fps.UP_TO_30
                    format.frameRate <= 60 -> Fps.UP_TO_60
                    else -> Fps.ABOVE_60
                }
            range =
                when {
                    codec == VideoCodec.DOLBY_VISION -> Range.HDR

                    (
                        format?.colorInfo?.colorTransfer == C.COLOR_TRANSFER_ST2084 ||
                            format?.colorInfo?.colorTransfer == C.COLOR_TRANSFER_HLG
                    ) -> Range.HDR

                    format?.colorInfo?.colorTransfer == C.COLOR_TRANSFER_SDR -> Range.SDR

                    else -> Range.UNKNOWN
                }
        }
        if (events.contains(AnalyticsListener.EVENT_RENDERED_FIRST_FRAME) &&
            currentEvent(events.getEventTime(AnalyticsListener.EVENT_RENDERED_FIRST_FRAME))
        ) {
            s.firstFrame(now)
        }
    }

    private fun eligibility(
        s: YouTubeQualitySession,
        tracks: Tracks,
        input: Format?,
    ) {
        s.available = 0
        s.adaptive = false
        s.target = 0
        s.targetBitrate = 0
        val group = tracks.groups.singleOrNull { it.type == C.TRACK_TYPE_VIDEO && it.isSelected } ?: return
        var selected = 0
        for (i in 0 until group.length) {
            if (!group.isTrackSupported(i)) continue
            val f = group.getTrackFormat(i)
            if (f.height <= 0) continue
            s.available = maxOf(s.available, f.height)
            if (!group.isTrackSelected(i)) continue
            selected++
            // No claim about formats excluded by the selector, a different codec/dynamic range,
            // unknown target bitrate, or tracks on a different group/source.
            if (input == null || f.sampleMimeType != input.sampleMimeType ||
                f.colorInfo?.colorTransfer != input.colorInfo?.colorTransfer ||
                f.height > minOf(s.request.cap, s.displayHeight)
            ) {
                continue
            }
            if (f.height > s.target || (f.height == s.target && f.bitrate > s.targetBitrate)) {
                s.target = f.height
                s.targetBitrate = f.bitrate
            }
        }
        s.adaptive = group.isAdaptiveSupported && selected > 1
    }

    // The default bandwidth meter broadcasts samples across players and its EventTime is
    // synthesized by each receiver. Use only this MediaSource's completed network load.
    override fun onLoadCompleted(
        eventTime: AnalyticsListener.EventTime,
        loadEventInfo: LoadEventInfo,
        mediaLoadData: MediaLoadData,
    ) {
        val s = session ?: return
        if (eventTime.mediaPeriodId == null || !currentEvent(eventTime)) return
        val f = mediaLoadData.trackFormat ?: return
        if (!isVideoSegment(mediaLoadData.dataType, mediaLoadData.trackType, f.sampleMimeType, f.codecs, loadEventInfo.uri.scheme)) return
        // A prefetched rendition need not be the one being rendered.
        if (f.height <= 0 || f.height != s.input || VideoCodec.fromMime(f.sampleMimeType) != codec || codec == VideoCodec.OTHER) return
        val captured = period
        val issue =
            s.videoLoad(
                SystemClock.elapsedRealtime(),
                loadEventInfo.elapsedRealtimeMs,
                loadEventInfo.loadDurationMs,
                loadEventInfo.bytesLoaded,
            )
                ?: return
        PlaybackIssue.ifCurrentPeriod(captured) { issue.report(*fields()) }
    }

    /** Only an issue (not a frame callback) constructs bounded fields or queries transport. */
    fun fields(): Array<Pair<DiagnosticField, Enum<*>>> {
        val s = session ?: return emptyArray()
        val now = SystemClock.elapsedRealtime()
        s.tick(now)
        return arrayOf(
            DiagnosticField.SURFACE to SurfaceRole.IN_APP_PLAYER,
            DiagnosticField.QUALITY_REQUEST to s.request,
            DiagnosticField.DISPLAY_HEIGHT to heightBucket(s.displayHeight),
            DiagnosticField.AVAILABLE_HEIGHT to heightBucket(s.available),
            DiagnosticField.INITIAL_HEIGHT to heightBucket(s.initial),
            DiagnosticField.INPUT_HEIGHT to heightBucket(s.input),
            DiagnosticField.PREVIOUS_HEIGHT to heightBucket(s.previous),
            DiagnosticField.LOWEST_HEIGHT to heightBucket(s.lowest),
            DiagnosticField.CODEC to codec,
            DiagnosticField.VIDEO_BITRATE to rate(s.bitrate.toLong()),
            DiagnosticField.BANDWIDTH to rate(if (now - s.lastEstimateMs in 0..20_000) s.bandwidth else 0),
            DiagnosticField.FRAME_RATE to fps,
            DiagnosticField.DYNAMIC_RANGE to range,
            DiagnosticField.STREAM_TYPE to s.stream,
            DiagnosticField.SELECTION_MODE to
                when {
                    s.available <= 0 -> Selection.UNKNOWN
                    s.adaptive -> Selection.ADAPTIVE
                    else -> Selection.FIXED
                },
            DiagnosticField.QUALITY_SWITCHES to count(s.switches),
            DiagnosticField.DEGRADATION_DURATION to duration(s.degradedMs),
            DiagnosticField.QUALITY_RECOVERY to if (s.restored) Recovery.RETURNED_TO_TARGET else Recovery.NOT_ESTABLISHED,
            DiagnosticField.STARTUP_DURATION to duration(s.startupMs),
            DiagnosticField.REBUFFER_COUNT to count(s.rebufferCount),
            DiagnosticField.REBUFFER_TOTAL to duration(s.rebufferTotalMs),
            DiagnosticField.REBUFFER_LONGEST to duration(s.rebufferLongestMs),
            DiagnosticField.REBUFFER_RATIO to fraction(s.rebufferTotalMs, s.playingMs),
            DiagnosticField.NETWORK_TRANSPORT to
                when (NetworkHelper.getNetworkType(app)) {
                    "Wi-Fi" -> Transport.WIFI
                    "Ethernet" -> Transport.ETHERNET
                    "Cellular" -> Transport.CELLULAR
                    "Disconnected" -> Transport.DISCONNECTED
                    "Restricted" -> Transport.RESTRICTED
                    else -> Transport.UNKNOWN
                },
            DiagnosticField.NETWORK_EVIDENCE to s.networkEvidence(now),
        )
    }

    private companion object {
        val OBSERVED_EVENTS =
            intArrayOf(
                AnalyticsListener.EVENT_PLAYBACK_STATE_CHANGED,
                AnalyticsListener.EVENT_PLAY_WHEN_READY_CHANGED,
                AnalyticsListener.EVENT_IS_PLAYING_CHANGED,
                AnalyticsListener.EVENT_PLAYBACK_SUPPRESSION_REASON_CHANGED,
                AnalyticsListener.EVENT_TRACKS_CHANGED,
                AnalyticsListener.EVENT_VIDEO_INPUT_FORMAT_CHANGED,
                AnalyticsListener.EVENT_RENDERED_FIRST_FRAME,
            )
    }

    private enum class SurfaceRole : DiagnosticValue { IN_APP_PLAYER }

    private enum class Recovery : DiagnosticValue { RETURNED_TO_TARGET, NOT_ESTABLISHED }

    private enum class Selection : DiagnosticValue { ADAPTIVE, FIXED, UNKNOWN }

    private enum class Fps : DiagnosticValue { UNKNOWN, UP_TO_30, UP_TO_60, ABOVE_60 }

    private enum class Range : DiagnosticValue { UNKNOWN, HDR, SDR }

    private enum class Transport : DiagnosticValue { WIFI, ETHERNET, CELLULAR, DISCONNECTED, RESTRICTED, UNKNOWN }

    private enum class Rate : DiagnosticValue { UNKNOWN, UNDER_2M, UNDER_8M, UNDER_20M, AT_LEAST_20M }

    private enum class Time : DiagnosticValue { UNKNOWN, ZERO, UNDER_2S, UNDER_10S, UNDER_30S, UNDER_60S, AT_LEAST_60S }

    private enum class Count : DiagnosticValue { ZERO, ONE, TWO_TO_FIVE, SIX_PLUS }

    private enum class Fraction : DiagnosticValue { UNKNOWN, NONE, UNDER_10_PCT, UNDER_30_PCT, AT_LEAST_30_PCT }

    private fun rate(bps: Long) =
        when {
            bps <= 0 -> Rate.UNKNOWN
            bps < 2_000_000 -> Rate.UNDER_2M
            bps < 8_000_000 -> Rate.UNDER_8M
            bps < 20_000_000 -> Rate.UNDER_20M
            else -> Rate.AT_LEAST_20M
        }

    private fun duration(ms: Long) =
        when {
            ms < 0 -> Time.UNKNOWN
            ms == 0L -> Time.ZERO
            ms < 2_000 -> Time.UNDER_2S
            ms < 10_000 -> Time.UNDER_10S
            ms < 30_000 -> Time.UNDER_30S
            ms < 60_000 -> Time.UNDER_60S
            else -> Time.AT_LEAST_60S
        }

    private fun count(n: Int) =
        when (n) {
            0 -> Count.ZERO
            1 -> Count.ONE
            in 2..5 -> Count.TWO_TO_FIVE
            else -> Count.SIX_PLUS
        }

    private fun fraction(
        buffer: Long,
        playing: Long,
    ) = when {
        playing + buffer <= 0 -> Fraction.UNKNOWN
        buffer == 0L -> Fraction.NONE
        buffer * 10 < playing + buffer -> Fraction.UNDER_10_PCT
        buffer * 10 < 3 * (playing + buffer) -> Fraction.UNDER_30_PCT
        else -> Fraction.AT_LEAST_30_PCT
    }
}

/** Ambiguous/multiplexed, initialization, manifest, audio and non-network loads prove nothing. */
@OptIn(UnstableApi::class)
internal fun isVideoSegment(
    dataType: Int,
    trackType: Int,
    mime: String?,
    codecs: String?,
    scheme: String?,
): Boolean =
    dataType == C.DATA_TYPE_MEDIA && trackType == C.TRACK_TYPE_VIDEO &&
        (scheme == "http" || scheme == "https") && mime != null && MimeTypes.isVideo(mime) &&
        !codecs.isNullOrBlank() && ',' !in codecs && MimeTypes.getMediaMimeType(codecs) == mime
