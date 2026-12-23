package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.os.SystemClock
import android.util.AttributeSet
import android.util.Log
import androidx.annotation.OptIn
import androidx.core.net.toUri
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.media3.ui.PlayerView
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.ProgressBarLocation
import com.neilturner.aerialviews.models.enums.ProgressBarType
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.FootageUnavailable
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.services.philips.PhilipsMediaCodecAdapterFactory
import com.neilturner.aerialviews.ui.controls.ProgressBarEvent
import com.neilturner.aerialviews.ui.controls.ProgressState
import com.neilturner.aerialviews.ui.helpers.LocaleHelper
import com.neilturner.aerialviews.ui.helpers.PermissionHelper
import com.neilturner.aerialviews.ui.helpers.RefreshRateHelper
import com.neilturner.aerialviews.ui.helpers.ToastHelper
import com.neilturner.aerialviews.ui.helpers.VolumeHelper
import com.neilturner.aerialviews.utils.DiagnosticField
import com.neilturner.aerialviews.utils.DreamTiming
import com.neilturner.aerialviews.utils.FirebaseHelper
import com.neilturner.aerialviews.utils.MediaObservation
import com.neilturner.aerialviews.utils.PlaybackFailureEvidence
import com.neilturner.aerialviews.utils.PlaybackIssue
import com.neilturner.aerialviews.utils.PlaybackMetrics
import com.neilturner.aerialviews.utils.PlaybackPressure
import com.neilturner.aerialviews.utils.PlaybackTiming
import com.neilturner.aerialviews.utils.RecoveryAction
import com.neilturner.aerialviews.utils.VideoCodec
import com.neilturner.aerialviews.utils.YouTubeDiagnosticEvidence
import com.neilturner.aerialviews.utils.YouTubeDiagnosticStage
import com.neilturner.aerialviews.utils.excessiveDrops
import com.neilturner.aerialviews.utils.resolveYouTube
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import me.kosert.flowbus.GlobalBus
import timber.log.Timber
import kotlin.time.Duration.Companion.milliseconds

@Suppress("SameParameterValue")
class VideoPlayerView
    @OptIn(UnstableApi::class)
    @JvmOverloads
    constructor(
        context: Context,
        attrs: AttributeSet? = null,
        defStyleAttr: Int = 0,
    ) : PlayerView(context.applicationContext, attrs, defStyleAttr),
        Player.Listener {
        private lateinit var exoPlayer: ExoPlayer
        private var state = VideoState()
        private val memoryOwner = PlaybackPressure.process.Owner()
        private var waitingForQualityTimeline = false
        private var qualityObserver: YouTubeQualityObserver? = null
        private val historyWriter by lazy {
            com.neilturner.aerialviews.providers.curated.PlaybackHistoryQueue(
                CuratedRepository.get(context),
            )
        }
        private var finalHistoryCommit: kotlinx.coroutines.Deferred<Unit>? = null

        private fun checkpoint(
            discontinuity: Boolean = false,
            close: Boolean = false,
        ) {
            val captured = state
            if (captured.reservationId.isBlank() || captured.historyClosed) return
            val commit =
                historyWriter.record(
                    captured.reservationId,
                    exoPlayer.currentPosition,
                    discontinuity,
                    close,
                    captured.rendered,
                )
            if (discontinuity) captured.lastHistoryPositionMs = -1
            if (close) {
                captured.historyClosed = true
                finalHistoryCommit = commit
            }
        }

        private var listener: OnVideoPlayerEventListener? = null
        private var almostFinishedRunnable = Runnable {}

        private fun signalFinished() {
            if (!sourceInstalled || isDestroyed || state.finishSignalled) return
            state.finishSignalled = true
            listener?.onVideoAlmostFinished()
        }

        private val approvedPollRunnable = Runnable { if (!isDestroyed) setupAlmostFinishedRunnable() }
        private var canChangePlaybackSpeedRunnable = Runnable { this.canChangePlaybackSpeed = true }
        private var onErrorRunnable: Runnable? = null

        // Claim the terminal event before queuing delivery. A delayed error, timer and
        // Media3's ENDED may race during a fade; only the first belongs to this item.
        private fun postTerminalError(
            selected: VideoState,
            decoderFailure: Boolean = false,
        ) {
            if (isDestroyed || state !== selected || selected.finishSignalled) return
            selected.finishSignalled = true
            val delivery =
                object : Runnable {
                    override fun run() {
                        if (state !== selected || onErrorRunnable !== this || isDestroyed) return
                        onErrorRunnable = null
                        listener?.onVideoError(decoderFailure)
                    }
                }
            onErrorRunnable = delivery
            post(delivery)
        }

        private val refreshRateHelper by lazy { RefreshRateHelper(context) }
        private val mainScopeJob = SupervisorJob()
        private val mainScope = CoroutineScope(Dispatchers.Main + mainScopeJob)

        @OptIn(UnstableApi::class)
        private val watchdogPeriod = Timeline.Period()
        private var watchdogPeriodUid: Any? = null
        private val watchdog =
            PlaybackWatchdog(
                mainScope,
                renderedFrames = { if (exoPlayer.isPlaying) renderedFrames() else null },
                terminalRenderedFrames = ::renderedFrames,
                report = { issue -> withReportFields { issue.report(*it) } },
                positionMs = { if (watchdogActive(exoPlayer)) exoPlayer.currentPosition else null },
                onStalled = {
                    Timber.w("Playback position stalled; moving to the next item")
                    // Use the ordinary failure path, not a decoder or YouTube-specific error.
                    stop()
                    listener?.onVideoStalled()
                },
                onProgress = { listener?.onVideoPositionAdvanced() },
                onRenderProgress = {
                    listener?.onVideoRenderingAdvanced()
                    observeExpectedAudio()
                },
                isDynamicLive = ::hasSlidingWindow,
                livePeriodPositionMs = ::livePeriodPositionMs,
            )

        @OptIn(UnstableApi::class)
        private fun watchdogActive(player: Player): Boolean =
            sourceInstalled && startRequested && !isDestroyed && !state.finishSignalled && player.playWhenReady &&
                player.playbackSuppressionReason == Player.PLAYBACK_SUPPRESSION_REASON_NONE &&
                (player.isPlaying || player.playbackState == Player.STATE_BUFFERING)

        private fun hasSlidingWindow() = VideoPlayerHelper.hasSlidingWindow(exoPlayer, state.currentMedia)

        // Media3 currentPosition is window-relative. Remove the period's offset in
        // that same window, so a manifest refresh alone is not evidence of playback.
        @OptIn(UnstableApi::class)
        private fun livePeriodPositionMs(): Long? {
            val timeline = exoPlayer.currentTimeline
            val index = exoPlayer.currentPeriodIndex
            if (index !in 0 until timeline.periodCount) return null
            timeline.getPeriod(index, watchdogPeriod, true)
            val previousUid = watchdogPeriodUid
            watchdogPeriodUid = watchdogPeriod.uid
            if (previousUid != null && previousUid != watchdogPeriodUid) return null
            val offset = watchdogPeriod.positionInWindowMs
            return if (offset == C.TIME_UNSET) null else exoPlayer.currentPosition - offset
        }

        @OptIn(UnstableApi::class)
        private fun renderedFrames(): Int? {
            if (!sourceInstalled) return null
            if (hasSlidingWindow()) {
                val format = exoPlayer.videoFormat ?: return null
                val fps = format.frameRate * exoPlayer.playbackParameters.speed
                // Sparse video can legitimately hold a frame. Tunneling may not expose
                // renderer output counts. Use the period clock for either, not wall time.
                if (exoPlayer.isTunnelingEnabled || (fps > 0f && fps < 1f)) return null
            }
            val counters = exoPlayer.videoDecoderCounters ?: return null
            counters.ensureUpdated()
            return counters.renderedOutputBufferCount
        }

        private var resolveVideoJob: Job? = null
        private var lastStaleUrlRetryVideoId: String? = null
        private var canChangePlaybackSpeed = true
        private var playbackSpeed = GeneralPrefs.playbackSpeed
        private var pausedTimestamp: Long = 0
        private var startRequested = false
        private var sourceInstalled = false
        private var wasPlaying = false
        private var isDestroyed = false

        private val progressBar =
            GeneralPrefs.progressBarLocation != ProgressBarLocation.DISABLED && GeneralPrefs.progressBarType != ProgressBarType.PHOTOS

        private val volumeHelper =
            VolumeHelper(
                getVolume = { exoPlayer.volume },
                setVolume = { v -> exoPlayer.volume = v },
            )
        private var forcedMuted = false
        private var separateAudioFailed = false

        private var isMuted = !GeneralPrefs.playsVideoAudio

        init {
            // Use applicationContext to prevent activity context leaks
            replacePlayer(context)
            mainScope.launch {
                com.neilturner.aerialviews.providers.curated.CatalogChanges.observe(context).collect {
                    val captured = state
                    if (captured.armed && captured.reservationId.isNotBlank() && !captured.historyClosed) {
                        val valid =
                            runCatching {
                                CuratedRepository
                                    .get(
                                        context,
                                    ).executionValid(captured.reservationId)
                            }.getOrDefault(false)
                        if (state === captured && !valid) {
                            stop()
                            listener?.onApprovedFootageExhausted()
                        }
                    }
                }
            }
            if (GeneralPrefs.enableLogCapture) {
                exoPlayer.setVideoFrameMetadataListener { ptsUs, _, _, _ ->
                    post {
                        state.currentMedia?.takeIf { it.metadata.approvedSegmentId.isNotBlank() }?.let { media ->
                            Timber.d(
                                "Approved frame scheduled before rendering id=%s rawPtsUs=%s clippedPositionMs=%s sourceStartMs=%s sourceEndMs=%s",
                                media.metadata.approvedSegmentId,
                                ptsUs,
                                exoPlayer.currentPosition,
                                media.metadata.approvedStartMs,
                                media.metadata.approvedEndMs,
                            )
                        }
                    }
                }
            }

            controllerAutoShow = false
            useController = false
            resizeMode = VideoPlayerHelper.getResizeMode(GeneralPrefs.videoScale)
        }

        // Read bounded item statistics outside the reporting lock; if consent changes before
        // submission, drop the diagnostic rather than attach stale fields to a new period.
        private fun withReportFields(
            period: PlaybackMetrics? = PlaybackIssue.contextPeriod,
            includeQuality: Boolean = true,
            report: (Array<Pair<DiagnosticField, Enum<*>>>) -> Unit,
        ) {
            if (period == null) return
            val fields = if (includeQuality) qualityObserver?.fields() ?: emptyArray() else emptyArray()
            PlaybackIssue.ifCurrentPeriod(period) { report(fields) }
        }

        @OptIn(UnstableApi::class)
        private fun replacePlayer(context: Context) {
            waitingForQualityTimeline = false
            qualityObserver?.end()
            qualityObserver = null
            memoryOwner.playing(false)
            if (::exoPlayer.isInitialized) {
                player = null
                exoPlayer.setVideoSurface(null)
                exoPlayer.release()
            }

            exoPlayer = VideoPlayerHelper.buildPlayer(context.applicationContext, GeneralPrefs)
            player = exoPlayer
            player?.addListener(this)
            exoPlayer.addAnalyticsListener(
                object : YouTubeQualityObserver(context.applicationContext) {
                    override fun onDroppedVideoFrames(
                        eventTime: AnalyticsListener.EventTime,
                        droppedFrames: Int,
                        elapsedMs: Long,
                    ) {
                        if (qualityObserver === this && sourceInstalled && startRequested && exoPlayer.isPlaying &&
                            excessiveDrops(droppedFrames, elapsedMs) &&
                            PlaybackFailureEvidence.currentDrop(
                                eventTime.timeline,
                                eventTime.currentTimeline,
                                exoPlayer.currentTimeline,
                                eventTime.windowIndex,
                                eventTime.currentWindowIndex,
                                exoPlayer.currentMediaItemIndex,
                                eventTime.mediaPeriodId,
                                eventTime.currentMediaPeriodId,
                            )
                        ) {
                            withReportFields(includeQuality = currentEvent(eventTime)) { PlaybackIssue.EXCESSIVE_FRAME_DROPS.report(*it) }
                        }
                    }

                    override fun onVideoDecoderInitialized(
                        eventTime: AnalyticsListener.EventTime,
                        decoderName: String,
                        initializedTimestampMs: Long,
                        initializationDurationMs: Long,
                    ) {
                        Timber.tag("VideoPlayerView").i("Video decoder initialized: %s (%dms)", decoderName, initializationDurationMs)
                    }

                    override fun onAudioDecoderInitialized(
                        eventTime: AnalyticsListener.EventTime,
                        decoderName: String,
                        initializedTimestampMs: Long,
                        initializationDurationMs: Long,
                    ) {
                        Timber.tag("VideoPlayerView").i("Audio decoder initialized: %s (%dms)", decoderName, initializationDurationMs)
                    }
                }.also { qualityObserver = it },
            )
            player?.repeatMode = Player.REPEAT_MODE_OFF
        }

        fun release() {
            if (isDestroyed) return

            Timber.i("Releasing VideoPlayerView...")
            isDestroyed = true

            stop()
            historyWriter.finish()
            resolveVideoJob?.cancel()
            mainScopeJob.cancel()

            // Clear surface first to stop rendering, then release the player
            exoPlayer.setVideoSurface(null)
            player?.release()
            player = null

            removeCallbacks(almostFinishedRunnable)
            removeCallbacks(approvedPollRunnable)
            removeCallbacks(canChangePlaybackSpeedRunnable)
            onErrorRunnable?.let { removeCallbacks(it) }
            onErrorRunnable = null
            state.currentMedia = null
            cancelVolumeFade()
            listener = null
        }

        fun setVideo(media: AerialMedia) {
            suspendPlayback()
            state = VideoState() // Reset params for each video
            state.type = media.source
            state.currentMedia = media
            separateAudioFailed = false
            cancelVolumeFade()
            resetRotation()

            val approved = media.metadata.approvedSegmentId.isNotBlank()
            val forceCropForYouTube = media.source == AerialMediaSource.YOUTUBE && !approved
            if (approved) {
                // An empty effects list still activates Media3's GPU color-processing path.
                // Retain the direct display path (or the user's explicitly enabled Vivid effect).
                exoPlayer.setPlaybackSpeed(1f)
                playbackSpeed = "1"
                player?.repeatMode = Player.REPEAT_MODE_OFF
            } else {
                val configuredSpeed = GeneralPrefs.playbackSpeed
                playbackSpeed = configuredSpeed
                exoPlayer.setPlaybackSpeed(configuredSpeed.toFloatOrNull()?.takeIf { it > 0f } ?: 1f)
                player?.repeatMode = Player.REPEAT_MODE_OFF
            }
            resizeMode = VideoPlayerHelper.getResizeMode(GeneralPrefs.videoScale, forceCropForYouTube)
            exoPlayer.videoScalingMode = VideoPlayerHelper.getVideoScalingMode(GeneralPrefs.videoScale, forceCropForYouTube)
            if (forceCropForYouTube) {
                Log.i("VideoPlayerView", "Applying forced crop scaling for YouTube playback")
            }

            val selectedState = state
            val previousFinalization = finalHistoryCommit
            resolveVideoJob =
                mainScope.launch {
                    // Capture the execution before suspension; a later setVideo owns another state.
                    try {
                        previousFinalization?.await()
                    } catch (
                        cancelled: kotlinx.coroutines.CancellationException,
                    ) {
                        throw cancelled
                    } catch (_: Exception) {
                        // Previous portion remains quarantined on commit failure.
                    }
                    val playableMedia =
                        try {
                            resolveMediaForPlayback(media, selectedState)
                        } catch (exception: FootageUnavailable) {
                            listener?.onApprovedFootageExhausted()
                            return@launch
                        } catch (exception: kotlinx.coroutines.CancellationException) {
                            kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) {
                                CuratedRepository.get(context).abandon(selectedState.reservationId)
                            }
                            throw exception
                        } catch (exception: Exception) {
                            Timber.e(exception, "Failed to resolve playable media for ${media.uri}")
                            postTerminalError(selectedState)
                            return@launch
                        }

                    try {
                        if (state !== selectedState || isDestroyed) return@launch
                        selectedState.currentMedia = playableMedia
                        if (GeneralPrefs.philipsDolbyVisionFix) {
                            PhilipsMediaCodecAdapterFactory.mediaUrl = playableMedia.uri.toString()
                        }

                        Log.i("VideoPlayerView", "Preparing media source: ${playableMedia.uri}")
                        configureTrackSelection(playableMedia)
                        if (playableMedia.source == AerialMediaSource.YOUTUBE || approved) {
                            val playbackParams =
                                VideoPlayerHelper.calculatePlaybackParameters(
                                    exoPlayer,
                                    playableMedia,
                                    GeneralPrefs,
                                    usePlayerDuration = false,
                                )
                            state.startPosition = playbackParams.first
                            state.endPosition = playbackParams.second
                        }
                        val isCuratedYouTube =
                            playableMedia.source == AerialMediaSource.YOUTUBE &&
                                (playableMedia.metadata.startTimeSeconds > 0 || playableMedia.metadata.endTimeSeconds > 0)
                        val initialStartPositionMs =
                            if (isCuratedYouTube) {
                                state.startPosition
                            } else if (state.startPosition > 0L) {
                                state.startPosition
                            } else {
                                computeInitialYouTubeStartPosition(playableMedia)
                            }
                        if (initialStartPositionMs > 0L) {
                            Log.i(
                                "VideoPlayerView",
                                "Applying initial YouTube start during prepare: ${initialStartPositionMs.milliseconds}",
                            )
                        }
                        VideoPlayerHelper.setupMediaSource(context, exoPlayer, playableMedia, initialStartPositionMs)

                        applyMuteState()

                        // Disable subtitles/text tracks by default
                        VideoPlayerHelper.disableTextTrack(exoPlayer)

                        if (selectedState.reservationId.isNotBlank()) {
                            CuratedRepository.get(context).arm(selectedState.reservationId)
                            selectedState.armed = true
                        }
                        sourceInstalled = true
                        beginQuality(playableMedia)
                        exoPlayer.playWhenReady = startRequested
                        player?.prepare()
                    } catch (exception: kotlinx.coroutines.CancellationException) {
                        kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) {
                            CuratedRepository.get(context).abandon(selectedState.reservationId)
                        }
                        throw exception
                    } catch (exception: Exception) {
                        if (!isDestroyed && state === selectedState) {
                            PlaybackIssue.VIDEO_PREPARATION.report(
                                *PlaybackFailureEvidence.fields(exception, selectedState.currentMedia, rendered = false),
                            )
                        }
                        CuratedRepository.get(context).abandon(selectedState.reservationId)
                        Timber.e(
                            exception,
                            "Failed to prepare media source (source=%s, segment=%s)",
                            playableMedia.source,
                            playableMedia.metadata.approvedSegmentId,
                        )
                        postTerminalError(selectedState)
                    }
                }
        }

        // Use the existing progress evidence; no polling or timers are added. Missing audio is
        // only meaningful for an enabled external audio stream, never a silent film/live source.
        @OptIn(UnstableApi::class)
        private fun observeExpectedAudio() {
            val media = state.currentMedia ?: return
            if (state.audioAbsentReported) return
            val expected =
                !separateAudioFailed && GeneralPrefs.playsVideoAudio && !isMuted && !forcedMuted &&
                    !state.finishSignalled && sourceInstalled && startRequested && exoPlayer.isPlaying &&
                    (media.audioStreamUrl.isNotBlank() || media.audioUri != null) &&
                    C.TRACK_TYPE_AUDIO !in exoPlayer.trackSelectionParameters.disabledTrackTypes
            val absent =
                expected && exoPlayer.currentTracks.isTypeSelected(C.TRACK_TYPE_VIDEO) &&
                    !exoPlayer.currentTracks.isTypeSelected(C.TRACK_TYPE_AUDIO) && exoPlayer.audioFormat == null
            if (absent && state.audioAbsentAtLastProgress) {
                state.audioAbsentReported = true
                PlaybackIssue.AUDIO_OUTPUT.report(DiagnosticField.REASON to MediaObservation.EXPECTED_AUDIO_NOT_SELECTED)
            }
            state.audioAbsentAtLastProgress = absent
        }

        @OptIn(UnstableApi::class)
        private fun beginQuality(media: AerialMedia) {
            qualityObserver?.end()
            waitingForQualityTimeline = media.source == AerialMediaSource.YOUTUBE &&
                (exoPlayer.currentTimeline.isEmpty || exoPlayer.currentMediaItem?.localConfiguration?.uri != media.uri)
            if (waitingForQualityTimeline || media.source != AerialMediaSource.YOUTUBE) return
            val installed = if (separateAudioFailed || !GeneralPrefs.playsVideoAudio) media.copy(audioStreamUrl = "") else media
            qualityObserver?.begin(installed, YouTubeVideoPrefs.quality, display?.mode?.physicalHeight ?: 0, exoPlayer)
        }

        val mutedState: Boolean
            get() = isMuted

        fun setMuteState(
            forcedMute: Boolean,
            muted: Boolean,
        ) {
            forcedMuted = forcedMute
            isMuted = muted
            applyMuteState()
        }

        fun increaseSpeed() = changeSpeed(true)

        fun decreaseSpeed() = changeSpeed(false)

        fun seekForward() = seek()

        fun seekBackward() = seek(true)

        fun toggleMute() {
            cancelVolumeFade()
            if (forcedMuted) {
                applyMuteState()
                return
            }
            if (isMuted) {
                if (GeneralPrefs.muteRemovesAudioTrack) {
                    VideoPlayerHelper.toggleAudioTrack(exoPlayer, false)
                }
                exoPlayer.volume = GeneralPrefs.videoVolume.toFloat() / 100
                isMuted = false
            } else {
                if (GeneralPrefs.muteRemovesAudioTrack) {
                    VideoPlayerHelper.toggleAudioTrack(exoPlayer, true)
                }
                exoPlayer.volume = 0f
                isMuted = true
            }
        }

        fun restart() {
            // Ignore if there is nothing to restart (eg. before the first video, or after it ended)
            if (exoPlayer.playbackState == Player.STATE_IDLE || exoPlayer.playbackState == Player.STATE_ENDED) return
            exoPlayer.seekTo(0)
            // Restart always resumes playback, even if the video was paused
            exoPlayer.playWhenReady = true
            // Recalculate remaining time and restart timer
            setupAlmostFinishedRunnable()
        }

        fun fadeOutAudio(duration: Long) {
            if (isMuted || forcedMuted) return
            volumeHelper.fadeOut(durationMs = duration)
        }

        private fun applyMuteState() {
            val shouldMute = forcedMuted || isMuted
            if (shouldMute) {
                if (GeneralPrefs.muteRemovesAudioTrack) {
                    VideoPlayerHelper.toggleAudioTrack(exoPlayer, true)
                }
                exoPlayer.volume = 0f
            } else {
                if (GeneralPrefs.muteRemovesAudioTrack) {
                    VideoPlayerHelper.toggleAudioTrack(exoPlayer, false)
                }
                exoPlayer.volume = GeneralPrefs.videoVolume.toFloat() / 100
            }
        }

        fun setOnPlayerListener(listener: OnVideoPlayerEventListener?) {
            this.listener = listener
        }

        fun start() {
            startRequested = true
            if (sourceInstalled) {
                checkpoint()
                exoPlayer.playWhenReady = true
            }
        }

        fun pause() {
            state.audioAbsentAtLastProgress = false
            memoryOwner.playing(false)
            watchdog.reset()
            checkpoint(discontinuity = true)
            wasPlaying = startRequested
            startRequested = false
            state.resumeAfterApprovedSeek = false
            state.pendingApprovedSeekJob?.cancel()
            state.pendingApprovedSeekJob = null
            state.progressBarStarted = false
            exoPlayer.playWhenReady = false
            pausedTimestamp = System.currentTimeMillis()
            removeCallbacks(almostFinishedRunnable)
            removeCallbacks(approvedPollRunnable)
        }

        fun resume() {
            if (wasPlaying) {
                start()
                // Recalculate remaining time and restart timer
                if (sourceInstalled) setupAlmostFinishedRunnable()
            }
        }

        fun stop() {
            suspendPlayback()
            exoPlayer.stop()
        }

        fun suspendPlayback(skipped: Boolean = false) {
            waitingForQualityTimeline = false
            qualityObserver?.end()
            memoryOwner.playing(false)
            watchdog.reset(if (sourceInstalled && state.rendered) exoPlayer.currentPosition else null)
            startRequested = false
            sourceInstalled = false
            state.finishSignalled = true
            state.pendingApprovedSeekJob?.cancel()
            state.pendingApprovedSeekJob = null
            state.resumeAfterApprovedSeek = null
            onErrorRunnable?.let { removeCallbacks(it) }
            onErrorRunnable = null
            removeCallbacks(almostFinishedRunnable)
            removeCallbacks(approvedPollRunnable)
            exoPlayer.playWhenReady = false
            resolveVideoJob?.cancel()
            val position = exoPlayer.currentPosition
            if (!state.historyClosed && state.reservationId.isNotBlank()) {
                state.historyClosed = true
                finalHistoryCommit =
                    historyWriter.record(
                        state.reservationId,
                        position,
                        close = true,
                        rendered = state.rendered,
                        skipped = skipped,
                    )
            }
        }

        val currentPosition
            get() = exoPlayer.currentPosition.toInt()

        @OptIn(UnstableApi::class)
        override fun onEvents(
            player: Player,
            events: Player.Events,
        ) {
            if (player !== exoPlayer) return
            if (waitingForQualityTimeline && sourceInstalled && events.contains(Player.EVENT_TIMELINE_CHANGED)) {
                state.currentMedia?.let(::beginQuality)
            }
            val discontinuity = events.contains(Player.EVENT_POSITION_DISCONTINUITY)
            if (discontinuity) watchdog.reset() // A seek is not evidence of playback.
            val finished = state.finishSignalled || player.playbackState == Player.STATE_ENDED
            watchdog.update(
                active = watchdogActive(player),
                buffering = player.playbackState == Player.STATE_BUFFERING,
                playing = player.isPlaying,
                rendered = state.rendered,
                finalRenderedPosition =
                    if (!discontinuity && finished && sourceInstalled &&
                        state.rendered
                    ) {
                        player.currentPosition
                    } else {
                        null
                    },
            )
        }

        @OptIn(UnstableApi::class)
        override fun onPlaybackStateChanged(playbackState: Int) {
            if (!sourceInstalled) return
            when (playbackState) {
                Player.STATE_IDLE -> {
                    Timber.i("Idle...")
                }

                Player.STATE_ENDED -> {
                    Timber.i("Playback ended...")
                    if (exoPlayer.playbackState != Player.STATE_ENDED || exoPlayer.repeatMode != Player.REPEAT_MODE_OFF) return
                    if (VideoPlayerHelper.hasSlidingWindow(exoPlayer, state.currentMedia)) {
                        // A still-moving window has no program end. Rejoin its default live
                        // position once without reloading the item or fading the screen. If it
                        // immediately ends again, use the existing controlled failure path.
                        if (startRequested && exoPlayer.playWhenReady) {
                            if (state.liveEdgeRetried) {
                                PlaybackIssue.VIDEO_PLAYBACK.report(DiagnosticField.RECOVERY to RecoveryAction.LIVE_EDGE_RETRY_EXHAUSTED)
                                postTerminalError(state)
                            } else {
                                state.liveEdgeRetried = true
                                exoPlayer.seekToDefaultPosition()
                            }
                        }
                    } else {
                        if (!state.finishSignalled && state.rendered &&
                            state.currentMedia
                                ?.metadata
                                ?.approvedSegmentId
                                ?.isNotBlank() == true &&
                            PlaybackFailureEvidence.earlyClipEnd(state.endPosition, exoPlayer.duration, exoPlayer.currentPosition)
                        ) {
                            PlaybackIssue.VIDEO_PLAYBACK.report(
                                DiagnosticField.REASON to MediaObservation.CLIPPED_SOURCE_ENDED_BEFORE_EXPECTED,
                            )
                        }
                        signalFinished()
                    }
                }

                Player.STATE_READY -> {}

                Player.STATE_BUFFERING -> {
                    Timber.i("Buffering...")
                    removeCallbacks(almostFinishedRunnable)
                    state.progressBarStarted = false
                    if (progressBar) GlobalBus.post(ProgressBarEvent(ProgressState.PAUSE))
                }
            }

            if (playbackState == Player.STATE_READY) {
                emitTrackMetadata()
            }

            if (!state.prepared && playbackState == Player.STATE_READY) {
                Timber.i("Preparing...")

                // Waiting for... https://youtrack.jetbrains.com/issue/KT-19627/Object-name-based-destructuring
                val currentMedia = state.currentMedia
                if (currentMedia != null) {
                    if (state.endPosition <= 0L) {
                        val result = VideoPlayerHelper.calculatePlaybackParameters(exoPlayer, currentMedia, GeneralPrefs)
                        state.startPosition = result.first
                        state.endPosition = result.second
                    }
                    state.startPosition = adjustYouTubeStartForIntroSkip(state.startPosition, state.endPosition)
                }

                // Dynamically set repeat mode based on whether it's a short video that should loop
                val maxVideoLength = GeneralPrefs.maxVideoLength.toLong() * 1000
                val isLengthLimited = maxVideoLength >= 10000
                val isShortVideo =
                    !VideoPlayerHelper.hasSlidingWindow(exoPlayer, currentMedia) && exoPlayer.duration in 1..<maxVideoLength
                val isCuratedWithTrims =
                    currentMedia?.source == AerialMediaSource.YOUTUBE &&
                        ((currentMedia.metadata.startTimeSeconds > 0) || (currentMedia.metadata.endTimeSeconds > 0))
                player?.repeatMode =
                    if (currentMedia?.metadata?.approvedSegmentId.isNullOrBlank() && !isCuratedWithTrims &&
                        (isShortVideo && isLengthLimited && GeneralPrefs.loopShortVideos)
                    ) {
                        Player.REPEAT_MODE_ALL
                    } else {
                        Player.REPEAT_MODE_OFF
                    }
                state.prepared = true
                if (state.startPosition > 0) {
                    val currentPosition = player?.currentPosition ?: 0L
                    val needsForwardSeek = currentPosition + START_POSITION_SEEK_TOLERANCE_MS < state.startPosition
                    if (needsForwardSeek) {
                        Timber.i("Seeking to ${state.startPosition.milliseconds}")
                        player?.seekTo(state.startPosition)
                        return
                    } else {
                        Timber.i(
                            "Skipping correction seek; current=${currentPosition.milliseconds}, target=${state.startPosition.milliseconds}",
                        )
                        // Keep progress bar timing aligned with actual decoder position.
                        state.startPosition = currentPosition
                    }
                }
            }

            // Video is buffered, ready to play
            handlePlayerReadyAndPlaying()
        }

        override fun onIsPlayingChanged(isPlaying: Boolean) {
            memoryOwner.playing(isPlaying && sourceInstalled && startRequested && !isDestroyed && state.rendered)
            if (!isPlaying) {
                state.livePlayedMs(SystemClock.uptimeMillis(), playing = false)
                removeCallbacks(almostFinishedRunnable)
            } else if (sourceInstalled && exoPlayer.playbackState == Player.STATE_READY) {
                handlePlayerReadyAndPlaying()
            }
        }

        private fun handlePlayerReadyAndPlaying() {
            if (!sourceInstalled || !exoPlayer.playWhenReady || exoPlayer.playbackState != Player.STATE_READY) {
                return
            }
            if (exoPlayer.isPlaying) {
                Timber.i("Ready, Playing...")

                if (GeneralPrefs.refreshRateSwitching &&
                    PermissionHelper.hasSystemOverlayPermission(
                        context,
                    )
                ) {
                    // VideoPlayerHelper.setRefreshRate(context, exoPlayer.videoFormat?.frameRate)
                    refreshRateHelper.setRefreshRate(exoPlayer.videoFormat?.frameRate)
                }

                if (!state.ready) {
                    DreamTiming.mark("video.prepared")
                    listener?.onVideoPrepared()
                    state.ready = true
                }

                setupAlmostFinishedRunnable()
            } else {
                Timber.i("Preparing again...")
            }
        }

        override fun onMediaItemTransition(
            mediaItem: MediaItem?,
            reason: Int,
        ) {
            when (reason) {
                Player.MEDIA_ITEM_TRANSITION_REASON_PLAYLIST_CHANGED -> {
                    Timber.i("Reason: Playlist changed")
                }

                Player.MEDIA_ITEM_TRANSITION_REASON_SEEK -> {
                    Timber.i("Reason: Seek to new media item")
                }

                Player.MEDIA_ITEM_TRANSITION_REASON_AUTO -> {
                    Timber.i("Reason: Auto transition")
                }

                Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT -> {
                    state.loopCount++
                    Timber.i("Reason: Looping video, count: ${state.loopCount}")
                    if (exoPlayer.isPlaying) {
                        setupAlmostFinishedRunnable()
                    }
                }
            }
            super.onMediaItemTransition(mediaItem, reason)
        }

        override fun onPlayerError(error: PlaybackException) {
            super.onPlayerError(error)
            if (!sourceInstalled || isDestroyed || state.finishSignalled) return
            watchdog.reset()
            removeCallbacks(almostFinishedRunnable)
            removeCallbacks(approvedPollRunnable)
            Log.e("VideoPlayerView", "onPlayerError: ${error.errorCodeName}")

            val decoderFailure = DecoderFailureTracker.isDecoderError(error.errorCode)
            val period = PlaybackIssue.contextPeriod
            val baseFields = PlaybackFailureEvidence.fields(error, state.currentMedia, state.rendered)
            if (!decoderFailure && retryWithoutSeparateAudio(period, baseFields)) return

            val rendererMime = (error as? androidx.media3.exoplayer.ExoPlaybackException)?.rendererFormat?.sampleMimeType
            withReportFields(period) { quality ->
                val fields = baseFields + quality
                when {
                    decoderFailure && rendererMime?.startsWith("audio/") != true -> {
                        PlaybackIssue.DECODER_FAILURE.reportDecoder(
                            VideoCodec.fromMime(rendererMime ?: exoPlayer.videoFormat?.sampleMimeType),
                            *fields,
                        )
                    }

                    decoderFailure || error.errorCode == PlaybackException.ERROR_CODE_AUDIO_TRACK_INIT_FAILED ||
                        error.errorCode == PlaybackException.ERROR_CODE_AUDIO_TRACK_WRITE_FAILED -> {
                        PlaybackIssue.AUDIO_OUTPUT.report(*fields)
                    }

                    else -> {
                        PlaybackIssue.VIDEO_PLAYBACK.report(*fields)
                    }
                }
            }
            val captured = state
            if (!decoderFailure) {
                captured.currentMedia?.let { CuratedRepository.get(context).invalidatePlayback(it) }
            }
            if (captured.reservationId.isNotBlank() && !captured.historyClosed) {
                // An error may reset the playback clock before stop captures it. Do not release an
                // allegedly unused tail from incomplete observations; quarantine only this portion.
                captured.historyClosed = true
                finalHistoryCommit = historyWriter.record(captured.reservationId, 0, uncertain = true)
            }

            if (GeneralPrefs.showMediaErrorToasts) {
                mainScope.launch {
                    val errorMessage = error.localizedMessage ?: "Video playback error occurred"
                    ToastHelper.show(context, errorMessage)
                }
            }

            if (!decoderFailure && tryStaleYouTubeUrlRetry()) {
                listener?.onVideoRetry()
                return
            }
            if (!decoderFailure && captured.currentMedia?.source == AerialMediaSource.YOUTUBE) {
                val videoKey = youtubeVideoKey(captured.currentMedia)
                if (videoKey.isNotBlank()) {
                    YouTubeThrottling.noteVideoPlaybackFailure(videoKey)
                }
            }
            postTerminalError(captured, decoderFailure)
        }

        /**
         * Direct googlevideo URLs go stale (~5.5h TTL) while sitting in a built
         * playlist. ExoPlayer surfaces that as a generic playback error. Retry
         * once with a freshly resolved stream before giving up and skipping.
         * Returns true if a retry was launched.
         */
        private fun tryStaleYouTubeUrlRetry(): Boolean {
            val failedMedia = state.currentMedia ?: return false
            if (failedMedia.source != AerialMediaSource.YOUTUBE) {
                return false
            }
            if (failedMedia.metadata.approvedSegmentId.isNotBlank()) {
                return false
            }
            val failedUrl = failedMedia.uri.toString()
            if (isYouTubePageUrl(failedUrl)) {
                return false
            }
            val videoId =
                failedMedia.metadata.exif.description
                    ?.trim()
                    .orEmpty()
            if (videoId.isBlank() || videoId == lastStaleUrlRetryVideoId) {
                return false
            }
            lastStaleUrlRetryVideoId = videoId
            Log.i("VideoPlayerView", "Retrying stale YouTube direct URL with fresh resolve: $videoId")
            val failedState = state
            resolveVideoJob =
                mainScope.launch {
                    var refreshFailure: Exception? = null
                    val resolved =
                        withContext(Dispatchers.IO) {
                            withTimeoutOrNull(YOUTUBE_STREAM_RESOLVE_TIMEOUT_MS) {
                                try {
                                    YouTubeFeature.repository(context).resolveVideoPlayback(
                                        "https://www.youtube.com/watch?v=$videoId",
                                    )
                                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                    throw cancelled
                                } catch (failure: Exception) {
                                    refreshFailure = failure
                                    null
                                }
                            }
                        }
                    if (state !== failedState || isDestroyed) return@launch
                    if (resolved == null) {
                        PlaybackIssue.YOUTUBE_RESOLUTION.report(
                            *YouTubeDiagnosticEvidence.from(refreshFailure, YouTubeDiagnosticStage.RETRY).fields,
                            DiagnosticField.RECOVERY to RecoveryAction.REFRESH_REQUESTED,
                        )
                        postTerminalError(failedState)
                        return@launch
                    }
                    setVideo(
                        failedMedia.copy(
                            uri = resolved.videoUrl.toUri(),
                            streamUrl = resolved.videoUrl,
                            audioStreamUrl = resolved.audioUrl,
                        ),
                    )
                    start()
                }
            return true
        }

        // A broken audio stream fails the whole merged source, so give the video
        // one more chance on its own rather than skipping it entirely
        private fun retryWithoutSeparateAudio(
            period: PlaybackMetrics?,
            baseFields: Array<Pair<DiagnosticField, Enum<*>>>,
        ): Boolean {
            val media = state.currentMedia ?: return false
            val hasSeparateAudio = media.audioUri != null || media.audioStreamUrl.isNotBlank()
            if (separateAudioFailed || !hasSeparateAudio || !GeneralPrefs.playsVideoAudio) {
                return false
            }

            Timber.w("Playback failed with a separate audio stream, retrying video only: ${media.audioUri ?: media.audioStreamUrl}")
            listener?.onVideoRetry()
            withReportFields(period) { quality ->
                PlaybackIssue.SEPARATE_AUDIO_RETRY.report(
                    *baseFields,
                    *quality,
                    DiagnosticField.RECOVERY to RecoveryAction.RETRY_VIDEO_WITHOUT_AUDIO,
                )
            }
            separateAudioFailed = true
            state.prepared = false
            state.loopCount = 0
            VideoPlayerHelper.setupMediaSource(context, exoPlayer, media, includeSeparateAudio = false)
            applyMuteState()
            beginQuality(media)
            exoPlayer.prepare()
            return true
        }

        override fun onPlayerErrorChanged(error: PlaybackException?) {
            super.onPlayerErrorChanged(error)
            error?.let {
                Log.e("VideoPlayerView", "onPlayerErrorChanged: ${it.errorCodeName} ${it.localizedMessage}", it)
                Timber.e(it)
            }
        }

        @Suppress("DEPRECATION")
        @OptIn(UnstableApi::class)
        override fun onVideoSizeChanged(videoSize: VideoSize) {
            super.onVideoSizeChanged(videoSize)

            val w = videoSize.width
            val h = videoSize.height
            Timber.i("Video size: ${w}x$h, unappliedRotationDegrees=${videoSize.unappliedRotationDegrees}")

            // Deferred so the view has been laid out and width/height are measured.
            post { applyPortraitOrientation(w, h) }
        }

        /**
         * Applies the "portrait video rotation fix" for a video the firmware renders sideways.
         *
         * Media3 applies any container rotation itself, so [Format.rotationDegrees] tells us
         * whether it has already done so. It is deprecated but remains the only way to reach
         * that value: `VideoSize.unappliedRotationDegrees` is always 0 because the player
         * pre-applies the rotation before reporting. If Media3 ever drops this field the fix
         * will simply stop engaging for rotated files rather than mis-rotating them.
         */
        @OptIn(UnstableApi::class)
        @Suppress("DEPRECATION")
        private fun applyPortraitOrientation(
            videoW: Int,
            videoH: Int,
        ) {
            val formatRotation = exoPlayer.videoFormat?.rotationDegrees
            val fix =
                PortraitVideoOrientation.resolve(
                    videoWidth = videoW,
                    videoHeight = videoH,
                    containerRotationDegrees = formatRotation,
                    enabledDegrees =
                        PortraitVideoOrientation.parseDegrees(GeneralPrefs.portraitVideoRotationDegrees),
                    videoScale = GeneralPrefs.videoScale,
                    containerWidth = width.toFloat(),
                    containerHeight = height.toFloat(),
                )

            if (fix == null) {
                Timber.i("Portrait rotation fix: not applied for ${videoW}x$videoH (formatRotation=$formatRotation)")
                resetRotation()
                return
            }

            Timber.i(
                "Portrait rotation fix: applying ${fix.rotation}° rotation, scale=${fix.scale} " +
                    "(container ${width}x$height)",
            )

            rotation = fix.rotation
            scaleX = fix.scale
            scaleY = fix.scale
        }

        private fun resetRotation() {
            rotation = 0f
            scaleX = 1f
            scaleY = 1f
        }

        override fun onRenderedFirstFrame() {
            if (!sourceInstalled) return
            DreamTiming.mark("video.firstFrame")
            val media = state.currentMedia ?: return
            val format = exoPlayer.videoFormat
            val audioFormat = exoPlayer.audioFormat
            Timber.i(
                "Rendered first frame: source=%s segment=%s coded=%sx%s mime=%s codecs=%s fps=%s bitrate=%s audioMime=%s audioCodecs=%s view=%sx%s color=%s",
                media.source,
                media.metadata.approvedSegmentId,
                format?.width,
                format?.height,
                format?.sampleMimeType,
                format?.codecs,
                format?.frameRate,
                format?.averageBitrate,
                audioFormat?.sampleMimeType,
                audioFormat?.codecs,
                width,
                height,
                format?.colorInfo,
            )
            val id = state.reservationId
            if (media.source == AerialMediaSource.YOUTUBE) {
                val videoKey = youtubeVideoKey(media)
                if (videoKey.isNotBlank()) {
                    YouTubeThrottling.noteVideoPlaybackSuccess(videoKey)
                }
            }
            if (!state.rendered && id.isBlank() && media.source != AerialMediaSource.YOUTUBE) {
                com.neilturner.aerialviews.data.NonYouTubePlayHistory
                    .recordPlayed(context, media)
            }
            state.rendered = true
            memoryOwner.playing(exoPlayer.isPlaying && startRequested && !isDestroyed)
            listener?.onVideoFirstFrame()
            if (id.isNotBlank()) {
                val position = exoPlayer.currentPosition
                historyWriter.record(id, position)
            }
        }

        private fun emitTrackMetadata() {
            val extractedMetadata = extractVideoMetadataFromTracks(exoPlayer.currentTracks)
            listener?.onVideoMetadataExtracted(extractedMetadata)
        }

        private suspend fun resolveMediaForPlayback(
            media: AerialMedia,
            selectedState: VideoState = state,
        ): AerialMedia =
            withContext(Dispatchers.IO) {
                if (media.metadata.approvedSegmentId.isNotBlank()) {
                    val curated = CuratedRepository.get(context)
                    if (media.source == AerialMediaSource.YOUTUBE) {
                        val resolved =
                            resolveYouTube {
                                withTimeoutOrNull(YOUTUBE_STREAM_RESOLVE_TIMEOUT_MS) {
                                    curated.resolvePlayback(media)
                                } ?: throw IllegalStateException("Timed out resolving catalog YouTube stream")
                            }
                        kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) {
                            selectedState.reservationId = curated.reserve(media)
                        }
                        return@withContext resolved
                    }
                    kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) {
                        selectedState.reservationId = curated.reserve(media)
                    }
                    return@withContext media
                }
                if (media.source != AerialMediaSource.YOUTUBE) {
                    return@withContext media
                }

                val repository = YouTubeFeature.repository(context)
                val youtubeVideoId =
                    media.metadata.exif.description
                        ?.takeIf { it.isNotBlank() }
                val mediaUrl = media.uri.toString()
                if (!isYouTubePageUrl(mediaUrl)) {
                    logFirstYouTubeResolveTiming(
                        durationMs = 0L,
                        mediaUrl = mediaUrl,
                        fromPreResolvedUrl = true,
                    )
                    youtubeVideoId?.let { videoId ->
                        repository.markAsPlayed(videoId)
                    }
                    return@withContext media
                }

                val resolveStartedAt = SystemClock.elapsedRealtime()
                val resolvedPlayback =
                    if (media.streamUrl.isNotBlank()) {
                        Log.i("VideoPlayerView", "Using cached streamUrl directly")
                        YouTubePlaybackUrls(
                            videoUrl = media.streamUrl,
                            audioUrl = media.audioStreamUrl,
                        )
                    } else {
                        resolveYouTube {
                            withTimeoutOrNull(YOUTUBE_STREAM_RESOLVE_TIMEOUT_MS) {
                                repository.resolveVideoPlayback(mediaUrl)
                            } ?: throw IllegalStateException("Timed out resolving YouTube stream URL")
                        }
                    }
                val resolveDurationMs = SystemClock.elapsedRealtime() - resolveStartedAt
                logFirstYouTubeResolveTiming(
                    durationMs = resolveDurationMs,
                    mediaUrl = mediaUrl,
                    fromPreResolvedUrl = false,
                )
                media.copy(
                    uri = resolvedPlayback.videoUrl.toUri(),
                    streamUrl = resolvedPlayback.videoUrl,
                    audioStreamUrl = resolvedPlayback.audioUrl,
                )
            }

        private fun youtubeVideoKey(media: AerialMedia?): String {
            if (media == null) return ""
            return media.metadata.exif.description
                ?.trim()
                ?.takeIf { it.isNotBlank() }
                ?: media.uri.toString()
        }

        private fun isYouTubePageUrl(url: String): Boolean {
            val normalizedUrl = url.lowercase()
            return normalizedUrl.contains("youtube.com/") || normalizedUrl.contains("youtu.be/")
        }

        private fun configureTrackSelection(media: AerialMedia) {
            val builder =
                exoPlayer.trackSelectionParameters
                    .buildUpon()
                    .setMaxVideoSize(Int.MAX_VALUE, Int.MAX_VALUE)
                    .setForceHighestSupportedBitrate(false)
                    .setMaxVideoBitrate(Int.MAX_VALUE)

            if (media.source == AerialMediaSource.YOUTUBE) {
                builder
                    .setForceHighestSupportedBitrate(true)
                    .setMaxVideoBitrate(Int.MAX_VALUE)
                when (YouTubeVideoPrefs.quality.lowercase()) {
                    "720p" -> {
                        builder
                            .setMaxVideoSize(Int.MAX_VALUE, 720)
                    }

                    "1080p" -> {
                        builder
                            .setMaxVideoSize(Int.MAX_VALUE, 1080)
                    }

                    "1440p" -> {
                        builder
                            .setMaxVideoSize(Int.MAX_VALUE, 1440)
                    }

                    "best",
                    "2160p",
                    "4k",
                    -> {
                        builder
                            .setMaxVideoSize(Int.MAX_VALUE, 2160)
                    }
                }
            }

            exoPlayer.trackSelectionParameters = builder.build()
        }

        private fun logFirstYouTubeResolveTiming(
            durationMs: Long,
            mediaUrl: String,
            fromPreResolvedUrl: Boolean,
        ) {
            synchronized(RESOLVE_LOG_LOCK) {
                if (firstYouTubeResolveTimingLogged) {
                    return
                }
                firstYouTubeResolveTimingLogged = true
            }
            val mode = if (fromPreResolvedUrl) "pre-resolved" else "resolved"
            Log.i(
                "VideoPlayerView",
                "YouTube first URL resolution: ${durationMs}ms mode=$mode url=$mediaUrl",
            )
        }

        private fun seek(backward: Boolean = false) {
            val interval = GeneralPrefs.seekInterval.toLong() * 1000
            val position = exoPlayer.currentPosition

            Timber.i("Seeking to $position/$interval (backward: $backward)")

            val approved =
                state.currentMedia
                    ?.metadata
                    ?.approvedSegmentId
                    ?.isNotBlank() == true
            if (approved) {
                if (backward) return // Strict no-repeat includes manual backward seeking.
                val captured = state
                if (captured.resumeAfterApprovedSeek == null) {
                    captured.resumeAfterApprovedSeek = exoPlayer.playWhenReady
                }
                captured.pendingApprovedSeekJob?.cancel()
                val target = (position + interval).coerceIn(0, (captured.endPosition - 1).coerceAtLeast(0))
                exoPlayer.playWhenReady = false
                val committed = historyWriter.record(captured.reservationId, position, discontinuity = true, rendered = captured.rendered)
                captured.pendingApprovedSeekJob =
                    mainScope.launch {
                        try {
                            committed.await()
                        } catch (_: Exception) {
                            if (state === captured) {
                                captured.resumeAfterApprovedSeek = null
                                postTerminalError(captured)
                            }
                            return@launch
                        }
                        if (state !== captured || captured.historyClosed) return@launch
                        exoPlayer.seekTo(target)
                        captured.lastHistoryPositionMs = target
                        captured.progressBarStarted = false
                        // Landing begins a new span, with no inference that the skipped gap was viewed.
                        historyWriter.record(captured.reservationId, target, rendered = captured.rendered)
                        val resume = captured.resumeAfterApprovedSeek ?: false
                        captured.resumeAfterApprovedSeek = null
                        exoPlayer.playWhenReady = resume
                        if (resume) {
                            setupAlmostFinishedRunnable()
                        }
                    }
            } else if (backward) {
                exoPlayer.seekTo(position - interval)
            } else {
                exoPlayer.seekTo(position + interval)
            }
        }

        private fun changeSpeed(increase: Boolean) {
            if (!canChangePlaybackSpeed) return
            if (!exoPlayer.playWhenReady || !exoPlayer.isPlaying) return // Must be playing a video
            if (exoPlayer.currentPosition <= CHANGE_PLAYBACK_START_END_DELAY) return // No speed change at the start of the video
            // No speed changes at the end of video
            if (exoPlayer.duration - exoPlayer.currentPosition <= CHANGE_PLAYBACK_START_END_DELAY) return

            canChangePlaybackSpeed = false
            postDelayed(canChangePlaybackSpeedRunnable, CHANGE_PLAYBACK_SPEED_DELAY)

            val currentSpeed = playbackSpeed
            var speedValues: Array<String>?
            var currentSpeedIdx: Int

            try {
                speedValues = resources.getStringArray(R.array.playback_speed_values)
                currentSpeedIdx = speedValues.indexOf(currentSpeed)
            } catch (ex: Exception) {
                // Track possible issues with playback speed values
                // Might be related to a certain language or locale?
                val (systemLocale, appLocale) = LocaleHelper.systemLanguageAndLocale(context)
                FirebaseHelper.crashlyticsLogKeys("current_system_locale", systemLocale)
                FirebaseHelper.crashlyticsLogKeys("current_app_locale", appLocale)
                FirebaseHelper.crashlyticsLogKeys("current_speed", currentSpeed)
                FirebaseHelper.crashlyticsException(ex)
                Timber.e(ex, "Exception while getting playback speed values")
                return
            }

            if (currentSpeedIdx == -1) {
                // No matching speed, likely a resource error or pref mismatch
                GeneralPrefs.playbackSpeed = "1" // Reset pref
                return
            }

            if (!increase && currentSpeedIdx == 0) return // we are at minimum speed already
            if (increase && currentSpeedIdx == speedValues.size - 1) return // we are at maximum speed already

            val newSpeed =
                if (increase) {
                    speedValues[currentSpeedIdx + 1]
                } else {
                    speedValues[currentSpeedIdx - 1]
                }

            playbackSpeed = newSpeed
            exoPlayer.setPlaybackSpeed(newSpeed.toFloat())
            GeneralPrefs.playbackSpeed = playbackSpeed

            setupAlmostFinishedRunnable()
            listener?.onVideoPlaybackSpeedChanged()
        }

        private fun cancelVolumeFade() {
            volumeHelper.cancel()
        }

        private fun setupAlmostFinishedRunnable() {
            removeCallbacks(almostFinishedRunnable)
            removeCallbacks(approvedPollRunnable)

            if (!sourceInstalled || state.finishSignalled) return
            if (VideoPlayerHelper.hasSlidingWindow(exoPlayer, state.currentMedia)) state.useLiveBudget = true
            if (state.useLiveBudget) {
                // Keep the same budget if ENDLIST arrives; the real ENDED can still finish first.
                // The DVR position can already exceed the cap at the first frame and can
                // move backwards on playlist refresh. Count only active playback of this item.
                if (progressBar) GlobalBus.post(ProgressBarEvent(ProgressState.RESET))
                val selected = state
                val limit = VideoPlayerHelper.liveSkipLimitMs(GeneralPrefs)
                val played = selected.livePlayedMs(SystemClock.uptimeMillis(), exoPlayer.isPlaying)
                if (limit > 0 && !GeneralPrefs.loopUntilSkipped && exoPlayer.isPlaying) {
                    if (played >= limit) {
                        signalFinished()
                    } else {
                        almostFinishedRunnable =
                            Runnable {
                                if (state === selected && exoPlayer.isPlaying) setupAlmostFinishedRunnable()
                            }
                        postDelayed(almostFinishedRunnable, limit - played)
                    }
                }
                return
            }
            // A real ENDED still advances finite clips that never published a duration.
            if (state.endPosition <= state.startPosition) {
                if (progressBar) GlobalBus.post(ProgressBarEvent(ProgressState.RESET))
                return
            }

            if (state.currentMedia
                    ?.metadata
                    ?.approvedSegmentId
                    ?.isNotBlank() == true
            ) {
                val totalDuration = (state.endPosition - state.startPosition).coerceAtLeast(0L)
                val currentProgress = (exoPlayer.currentPosition - state.startPosition).coerceIn(0L, totalDuration)
                if (!state.progressBarStarted && progressBar && exoPlayer.isPlaying && totalDuration > 0L) {
                    state.progressBarStarted = true
                    GlobalBus.post(
                        ProgressBarEvent(
                            ProgressState.START,
                            currentProgress,
                            totalDuration,
                        ),
                    )
                }
                val remaining =
                    (
                        (state.endPosition - exoPlayer.currentPosition).coerceAtLeast(
                            0,
                        ) / exoPlayer.playbackParameters.speed
                    ).toLong()
                val media = state.currentMedia
                if (state.rendered && exoPlayer.isPlaying && media != null &&
                    exoPlayer.currentPosition - state.lastHistoryPositionMs >= 1000
                ) {
                    val id = state.reservationId
                    val position = exoPlayer.currentPosition
                    state.lastHistoryPositionMs = position
                    historyWriter.record(id, position)
                }
                if (exoPlayer.isPlaying && remaining <= GeneralPrefs.mediaFadeOutDuration.toLong()) {
                    signalFinished()
                } else {
                    postDelayed(approvedPollRunnable, 250)
                }
                return
            }

            // Adjust the duration based on the playback speed
            // Take into account the current player position, speed changes, fade in/out

            // Basic duration and progress
            val duration = state.endPosition - state.startPosition

            val loopDuration =
                if (exoPlayer.duration != androidx.media3.common.C.TIME_UNSET && exoPlayer.duration > 0) {
                    state.loopCount * exoPlayer.duration
                } else {
                    0L
                }
            val progress = loopDuration + exoPlayer.currentPosition - state.startPosition
            // Progress is media time but the finish delay is wall-clock time, so the remaining
            // media time has to be converted at the current speed before the fade is removed.
            val speed = GeneralPrefs.playbackSpeed.toDoubleOrNull()?.takeIf { it > 0.0 } ?: 1.0
            val delay =
                PlaybackTiming.finishDelayMs(
                    mediaRemainingMs = duration - progress,
                    speed = speed,
                    fadeOutMs = GeneralPrefs.mediaFadeOutDuration.toLong(),
                )

            Timber.i(
                "Duration: ${duration.milliseconds} (at 1x), Delay: ${delay.milliseconds} (at ${GeneralPrefs.playbackSpeed}x), Curr. position: ${progress.milliseconds}",
            )

            if (progressBar) {
                GlobalBus.post(
                    ProgressBarEvent(
                        ProgressState.START,
                        PlaybackTiming.mediaToWallClock(progress, speed),
                        PlaybackTiming.mediaToWallClock(duration, speed),
                    ),
                )
            }

            val isCuratedWithEndTime =
                state.type == AerialMediaSource.YOUTUBE &&
                    ((state.currentMedia?.metadata?.endTimeSeconds ?: 0) > 0)

            if (GeneralPrefs.loopUntilSkipped && !isCuratedWithEndTime) {
                Timber.i("The video will only finish when skipped manually")
            } else {
                Timber.i("Video will finish in: ${delay.milliseconds}")
                val selected = state
                almostFinishedRunnable =
                    Runnable {
                        if (state === selected && exoPlayer.isPlaying) signalFinished()
                    }
                postDelayed(almostFinishedRunnable, delay)
            }
        }

        /** Re-evaluates the finish timer, for example after the loop-until-skipped toggle changes. */
        fun refreshFinishTimer() {
            if (exoPlayer.playWhenReady) {
                setupAlmostFinishedRunnable()
            }
        }

        private fun adjustYouTubeStartForIntroSkip(
            startPosition: Long,
            endPosition: Long,
        ): Long {
            if (state.type != AerialMediaSource.YOUTUBE) {
                return startPosition
            }

            // Do not apply generic intro skip to curated videos with explicit AI trims
            val isCurated =
                ((state.currentMedia?.metadata?.startTimeSeconds ?: 0) > 0) ||
                    ((state.currentMedia?.metadata?.endTimeSeconds ?: 0) > 0)
            if (isCurated) {
                return startPosition
            }

            val playableDuration = (endPosition - startPosition).coerceAtLeast(0L)
            if (playableDuration < YOUTUBE_INTRO_SKIP_MIN_DURATION_MS) {
                return startPosition
            }

            // If startPosition is already at or past the intro skip threshold,
            // the intro is already bypassed (e.g. by random segment selection).
            if (startPosition >= YOUTUBE_INTRO_SKIP_MS) {
                return startPosition
            }

            val introSkip = YOUTUBE_INTRO_SKIP_MS
            val maxAllowedStart = (endPosition - YOUTUBE_INTRO_SKIP_END_GUARD_MS).coerceAtLeast(startPosition)
            val adjustedStart = (startPosition + introSkip).coerceAtMost(maxAllowedStart)
            if (adjustedStart > startPosition) {
                Log.i("VideoPlayerView", "Skipping YouTube intro segment: +${introSkip.milliseconds}")
            }
            return adjustedStart
        }

        private fun computeInitialYouTubeStartPosition(media: AerialMedia): Long {
            if (media.source != AerialMediaSource.YOUTUBE) {
                return 0L
            }
            if (media.metadata.startTimeSeconds > 0 || media.metadata.endTimeSeconds > 0) {
                return (media.metadata.startTimeSeconds * 1000L).coerceAtLeast(0L)
            }

            val knownDurationMs = (media.metadata.exif.durationSeconds ?: 0).toLong() * 1000L
            if (knownDurationMs <= 0L) {
                // Unknown duration: never blind-seek. A 30s skip into a short
                // clip lands past the end and loops error/skip.
                return 0L
            }
            if (knownDurationMs < YOUTUBE_INTRO_SKIP_MIN_DURATION_MS) {
                return 0L
            }

            val maxAllowedStart = (knownDurationMs - YOUTUBE_INTRO_SKIP_END_GUARD_MS).coerceAtLeast(0L)
            return YOUTUBE_INTRO_SKIP_MS.coerceAtMost(maxAllowedStart)
        }

        interface OnVideoPlayerEventListener {
            fun onVideoAlmostFinished()

            fun onVideoError(isDecoderFailure: Boolean = false)

            fun onVideoStalled() = onVideoError()

            fun onVideoPositionAdvanced() {}

            fun onVideoRenderingAdvanced() {}

            fun onApprovedFootageExhausted() {
                onVideoError()
            }

            fun onVideoRetry() {}

            fun onVideoFirstFrame() {}

            fun onVideoPrepared()

            fun onVideoPlaybackSpeedChanged()

            fun onVideoMetadataExtracted(metadata: ExtractedVideoMetadata)
        }

        companion object {
            const val CHANGE_PLAYBACK_SPEED_DELAY: Long = 2000
            const val CHANGE_PLAYBACK_START_END_DELAY: Long = 4000
            const val YOUTUBE_INTRO_SKIP_MIN_DURATION_MS: Long = 60_000
            const val YOUTUBE_INTRO_SKIP_MS: Long = 30_000
            const val YOUTUBE_INTRO_SKIP_END_GUARD_MS: Long = 20_000
            const val START_POSITION_SEEK_TOLERANCE_MS: Long = 5_000
            const val YOUTUBE_STREAM_RESOLVE_TIMEOUT_MS: Long = 15_000
            private val RESOLVE_LOG_LOCK = Any()

            @Volatile
            private var firstYouTubeResolveTimingLogged = false
        }
    }

data class VideoState(
    var ready: Boolean = false,
    var reservationId: String = "",
    var historyClosed: Boolean = false,
    var armed: Boolean = false,
    var finishSignalled: Boolean = false,
    var liveEdgeRetried: Boolean = false,
    var useLiveBudget: Boolean = false,
    var rendered: Boolean = false,
    var audioAbsentAtLastProgress: Boolean = false,
    var audioAbsentReported: Boolean = false,
    var lastHistoryPositionMs: Long = -1,
    var type: AerialMediaSource = AerialMediaSource.UNKNOWN,
    var prepared: Boolean = false,
    var loopCount: Int = 0,
    var startPosition: Long = 0L,
    var endPosition: Long = 0L,
    var currentMedia: AerialMedia? = null,
    var progressBarStarted: Boolean = false,
    var pendingApprovedSeekJob: Job? = null,
    var resumeAfterApprovedSeek: Boolean? = null,
) {
    private var playedMs = 0L
    private var playingSinceMs: Long? = null

    internal fun livePlayedMs(
        nowMs: Long,
        playing: Boolean,
    ): Long {
        playingSinceMs?.let { playedMs += nowMs - it }
        playingSinceMs = if (playing) nowMs else null
        return playedMs
    }
}
