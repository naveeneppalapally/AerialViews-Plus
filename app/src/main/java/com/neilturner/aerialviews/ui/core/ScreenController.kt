package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.SystemClock
import android.view.Gravity
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.TextView
import androidx.core.net.toUri
import androidx.core.view.isVisible
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.data.PlaylistCacheRepository
import com.neilturner.aerialviews.databinding.AerialActivityBinding
import com.neilturner.aerialviews.databinding.ImageViewBinding
import com.neilturner.aerialviews.databinding.OverlayViewBinding
import com.neilturner.aerialviews.databinding.VideoViewBinding
import com.neilturner.aerialviews.models.LoadingStatus
import com.neilturner.aerialviews.models.MediaPlaylist
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.AerialMediaType
import com.neilturner.aerialviews.models.enums.MetadataType
import com.neilturner.aerialviews.models.enums.OverlayType
import com.neilturner.aerialviews.models.enums.ProgressBarLocation
import com.neilturner.aerialviews.models.music.MusicPlaylist
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.SonosPrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.services.KtorServer
import com.neilturner.aerialviews.services.MediaService
import com.neilturner.aerialviews.services.MusicPlayer
import com.neilturner.aerialviews.services.NowPlayingService
import com.neilturner.aerialviews.services.sonos.SonosService
import com.neilturner.aerialviews.services.weather.WeatherService
import com.neilturner.aerialviews.ui.controls.ProgressBar
import com.neilturner.aerialviews.ui.controls.ProgressBarEvent
import com.neilturner.aerialviews.ui.controls.ProgressState
import com.neilturner.aerialviews.ui.core.ImagePlayerView.OnImagePlayerEventListener
import com.neilturner.aerialviews.ui.core.VideoPlayerView.OnVideoPlayerEventListener
import com.neilturner.aerialviews.ui.helpers.ColourHelper
import com.neilturner.aerialviews.ui.helpers.FontHelper
import com.neilturner.aerialviews.ui.helpers.GradientHelper
import com.neilturner.aerialviews.ui.helpers.NotificationHelper
import com.neilturner.aerialviews.ui.helpers.OverlayHelper
import com.neilturner.aerialviews.ui.helpers.OverlayOpacityHelper
import com.neilturner.aerialviews.ui.helpers.PermissionHelper
import com.neilturner.aerialviews.ui.helpers.RefreshRateHelper
import com.neilturner.aerialviews.ui.helpers.WindowHelper
import com.neilturner.aerialviews.ui.overlays.MessageOverlay
import com.neilturner.aerialviews.ui.overlays.MetadataOverlay
import com.neilturner.aerialviews.ui.overlays.NowPlayingOverlay
import com.neilturner.aerialviews.ui.overlays.WeatherForecastOverlay
import com.neilturner.aerialviews.ui.overlays.WeatherNowOverlay
import com.neilturner.aerialviews.ui.overlays.state.MessageOverlayState
import com.neilturner.aerialviews.ui.overlays.state.OverlayEventBridge
import com.neilturner.aerialviews.ui.overlays.state.OverlayStateStore
import com.neilturner.aerialviews.ui.overlays.state.OverlayUiState
import com.neilturner.aerialviews.utils.DreamTiming
import com.neilturner.aerialviews.utils.PlaybackIssue
import com.neilturner.aerialviews.utils.PlaybackSession
import com.neilturner.aerialviews.utils.RecoveryAction
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import me.kosert.flowbus.GlobalBus
import timber.log.Timber
import kotlin.math.abs
import kotlin.time.Duration.Companion.milliseconds

enum class BlackOutSource {
    NONE,
    USER,
    SLEEP_TIMER,
    SCHEDULED,
}

class ScreenController(
    val context: Context,
) : OnVideoPlayerEventListener,
    OnImagePlayerEventListener {
    private val mainScope = CoroutineScope(Dispatchers.Main)
    private lateinit var playlist: MediaPlaylist
    private var overlayHelper: OverlayHelper
    private val resources by lazy { context.resources }
    private var isStopped = false
    private var videoGeneration = 0
    private val playbackSession = PlaybackSession(SystemClock::elapsedRealtime)
    private val decoderFailureTracker = DecoderFailureTracker()
    private val stallFailureTracker = ConsecutivePlaybackFailures(3)

    private var nowPlayingService: NowPlayingService? = null
    private var sonosService: SonosService? = null
    private var weatherService: WeatherService? = null
    private var musicPlayer: MusicPlayer? = null
    private val overlayStateStore = OverlayStateStore()
    private val overlayEventBridge = OverlayEventBridge(overlayStateStore)
    private val metadataResolver = MetadataResolver()

    private val shouldAlternateOverlays = GeneralPrefs.alternateTextPosition
    private val overlayVisibilityMode = GeneralPrefs.overlayVisibility
    private val overlayVisibilityDelay = GeneralPrefs.overlayVisibilityDelay.toLong()
    private val overlayRevealTimeout = GeneralPrefs.overlayRevealTimeout.toLong()
    private val overlayFadeOut: Long = GeneralPrefs.overlayFadeOutDuration.toLong()
    private val overlayFadeIn: Long = GeneralPrefs.overlayFadeInDuration.toLong()
    private val mediaFadeIn = GeneralPrefs.mediaFadeInDuration.toLong()
    private val mediaFadeOut = GeneralPrefs.mediaFadeOutDuration.toLong()
    private val overlayVisibleAlpha = OverlayOpacityHelper.visibleAlpha(context)
    private val backgroundVideosColour = ColourHelper.colourFromString(GeneralPrefs.backgroundVideos)

    private var canShowOverlays = false
    private var alternate = false
    private var previousItem = false
    private var explicitSkip = false
    private var canSkip = false
    private var isPaused = false
    private var loopUntilSkipped = GeneralPrefs.loopUntilSkipped
    private var pauseStartTime: Long = 0
    private var sleepTimerJob: Job? = null
    private var preloadJob: Job? = null
    private var upcomingPreloadTriggered = false
    private var playlistRefreshJob: Job? = null
    private var youtubeRecoveryJob: Job? = null
    private var burnInShiftJob: Job? = null
    private var youtubeRecoveryAttempt = 0
    private var lastMixedRecoveryRefreshAtMs = 0L
    private var showOverlaysAfterDelayJob: Job? = null
    private var hideOverlaysJob: Job? = null
    private var lastTinyPlaylistPrebuildAt = 0L
    private val metadataJobs = mutableMapOf<OverlayType, Job>()
    private var currentMedia: AerialMedia? = null
    private var pendingVideoFinish = false
    private var preloadedNextMedia: AerialMedia? = null
    private var preloadedNextSourceUri: String? = null
    private var pendingPlaylist: MediaPlaylist? = null
    private var waitingForTransitionBlackout = false
    private var pendingFadeInAfterTransition = false
    private var forcedMuteVideo = false
    private var userMutedVideo = !GeneralPrefs.playsVideoAudio
    private val cacheRepository = PlaylistCacheRepository(context.applicationContext ?: context)
    private val playlistCacheActive: Boolean
        get() = GeneralPrefs.playlistCache && !com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs.enabled
    private lateinit var videoViewBinding: VideoViewBinding
    private val imageViewBinding: ImageViewBinding
    private val overlayViewBinding: OverlayViewBinding
    private val loadingView: View
    private val overlayView: View
    private var loadingText: TextView
    private var loadingSpinner: View
    private var loadingContainer: View
    private lateinit var videoPlayer: VideoPlayerView
    private var imagePlayer: ImagePlayerView
    private val brightnessView: View
    private val gradientTopView: View
    private val gradientBottomView: View
    private val progressBarView: ProgressBar
    private val notificationContainer: ViewGroup
    val view: View

    private val topLeftIds: List<Int>
    private val topRightIds: List<Int>
    private val bottomLeftIds: List<Int>
    private val bottomRightIds: List<Int>

    var blackOutMode = false
        private set
    var blackOutSource: BlackOutSource = BlackOutSource.NONE
        private set
    private var scheduledBlackoutJob: Job? = null
    private var wasInScheduledBlackoutWindow: Boolean? = null
    private var lastFetchErrorSummary: String? = null
    private var youtubeUnavailableNotified = false

    init {
        val inflater = LayoutInflater.from(context)
        val binding = AerialActivityBinding.inflate(inflater)

        val backgroundLoading = ColourHelper.colourFromString(GeneralPrefs.backgroundLoading)
        val backgroundPhotos = ColourHelper.colourFromString(GeneralPrefs.backgroundPhotos)

        // Setup binding for all views and controls
        view = binding.root
        loadingView = binding.loadingView.root
        loadingView.setBackgroundColor(backgroundLoading)
        loadingText = binding.loadingView.loadingText
        loadingSpinner = binding.loadingView.loadingSpinner
        loadingContainer = binding.loadingView.loadingContainer

        overlayViewBinding = binding.overlayView
        overlayView = overlayViewBinding.root
        gradientTopView = overlayViewBinding.gradientTop
        gradientBottomView = overlayViewBinding.gradientBottom

        val initialVideoRoot = binding.videoView.root
        val videoParent = initialVideoRoot.parent as? ViewGroup
        val videoRoot =
            if (videoParent != null) {
                val index = videoParent.indexOfChild(initialVideoRoot)
                // The player from the inflated layout is discarded here, so release it. Otherwise its
                // ExoPlayer is kept alive by the DefaultBandwidthMeter singleton, which retains the
                // discarded view hierarchy and the Activity for the life of the process.
                binding.videoView.videoPlayer.release()
                videoParent.removeView(initialVideoRoot)
                val replacementVideoRoot = LayoutInflater.from(context).inflate(R.layout.video_view, videoParent, false)
                videoParent.addView(replacementVideoRoot, index)
                replacementVideoRoot
            } else {
                initialVideoRoot
            }

        installVideoView(videoRoot)

        imageViewBinding = binding.imageView
        imageViewBinding.root.setBackgroundColor(backgroundPhotos)
        imagePlayer = imageViewBinding.imagePlayer
        imagePlayer.setOnPlayerListener(this)

        brightnessView = binding.brightnessView
        progressBarView = binding.progressBar
        notificationContainer = view.findViewById(R.id.notification_container)

        // Setup loading message or hide it
        if (GeneralPrefs.showLoadingText) {
            loadingText.apply {
                textSize = GeneralPrefs.loadingTextSize.toFloat()
                typeface = FontHelper.getTypeface(context, GeneralPrefs.fontTypeface, GeneralPrefs.loadingTextWeight)
                includeFontPadding = false
                val offset = FontHelper.getFontVerticalOffset(context, GeneralPrefs.fontTypeface, textSize)
                setPadding(0, offset, 0, -offset)
            }
        } else {
            loadingContainer.visibility = View.INVISIBLE
        }

        // Setup overlays and set initial positions
        overlayHelper = OverlayHelper(context, GeneralPrefs)
        val overlayIds = overlayHelper.buildOverlaysAndIds(overlayViewBinding)
        this.bottomLeftIds = overlayIds.bottomLeftIds
        this.bottomRightIds = overlayIds.bottomRightIds
        this.topLeftIds = overlayIds.topLeftIds
        this.topRightIds = overlayIds.topRightIds
        bindOverlayState()
        overlayEventBridge.start()

        // Setup progress bar
        if (GeneralPrefs.progressBarLocation != ProgressBarLocation.DISABLED) {
            val gravity = if (GeneralPrefs.progressBarLocation == ProgressBarLocation.TOP) Gravity.TOP else Gravity.BOTTOM
            (progressBarView.layoutParams as FrameLayout.LayoutParams).gravity = gravity

            val alpha = GeneralPrefs.progressBarOpacity.toFloat() / 100
            progressBarView.alpha = alpha
            Timber.i("Progress bar: $alpha, ${GeneralPrefs.progressBarLocation}")

            progressBarView.visibility = View.VISIBLE
        }

        // Setup brightness/dimness
        if (GeneralPrefs.videoBrightness != "100") {
            val view = brightnessView
            view.setBackgroundColor(Color.BLACK)
            view.alpha = abs((GeneralPrefs.videoBrightness.toFloat() - 100) / 100)
            view.visibility = View.VISIBLE
        }

        // Reset animation speed if needed
        if (GeneralPrefs.ignoreAnimationScale) {
            WindowHelper.resetSystemAnimationDuration(context)
        }

        // Gradients - set up backgrounds but visibility will be managed with overlays
        if (GeneralPrefs.showTopGradient) {
            gradientTopView.background = GradientHelper.smoothBackgroundAlt(GradientDrawable.Orientation.TOP_BOTTOM)
            gradientTopView.visibility = View.VISIBLE
        }

        if (GeneralPrefs.showBottomGradient) {
            gradientBottomView.background = GradientHelper.smoothBackgroundAlt(GradientDrawable.Orientation.BOTTOM_TOP)
            gradientBottomView.visibility = View.VISIBLE
        }

        DreamTiming.mark("screen.built")

        mainScope.launch {
            // Launch if we have permission
            // Used for a) Skip music tracks b) music info widget
            if (PermissionHelper.hasNotificationListenerPermission(context)) {
                nowPlayingService = NowPlayingService(context)
            }

            if (SonosPrefs.enabled && SonosPrefs.ipAddress.isNotEmpty()) {
                if (PermissionHelper.hasLocalNetworkPermission(context)) {
                    sonosService = SonosService(SonosPrefs.ipAddress, SonosPrefs.pollInterval).also { it.start() }
                } else {
                    Timber.w("SonosService not started: ACCESS_LOCAL_NETWORK permission not granted")
                }
            }

            if (overlayHelper.findOverlay<MessageOverlay>().isNotEmpty() && GeneralPrefs.messageApiEnabled) {
                KtorServer.start(context) { messageEvent ->
                    GlobalBus.post(messageEvent)
                }
            }

            // Build playlist and start screensaver
            val mediaService = MediaService(context)
            val startupDeadline =
                launch {
                    delay(60_000L)
                    if (!blackOutMode) PlaybackIssue.SCREENSAVER_LOADING_60S.report()
                }
            val mediaResult =
                try {
                    mediaService.fetchMedia { status ->
                        mainScope.launch {
                            loadingText.text =
                                when (status) {
                                    LoadingStatus.RESUMING -> resources.getString(R.string.loading_resuming)
                                    LoadingStatus.BUILDING -> resources.getString(R.string.loading_building)
                                    LoadingStatus.LOADING -> resources.getString(R.string.loading_title)
                                }
                            loadingSpinner.visibility = View.VISIBLE
                        }
                    }
                } finally {
                    startupDeadline.cancel()
                }
            lastFetchErrorSummary = mediaService.lastFetchErrorSummary
            playlist = mediaResult.mediaPlaylist
            DreamTiming.mark("playlist.resolved", "size=${playlist.size};cached=${mediaResult.isFromCache}")
            if (playlist.size > 0) {
                Timber.i("Playlist size: ${playlist.size}")
                var startPlayback = true
                if (mediaResult.isFromCache) {
                    Timber.i("Playlist restored from cache - delaying ${CACHE_RESUME_DELAY}ms before starting playback")
                    delay(CACHE_RESUME_DELAY.milliseconds)
                    // stop() cancels mainScope, so a stopped session cannot be observed here;
                    // only a blackout entered while waiting should defer playback. Music, weather
                    // and scheduled blackout must still be set up.
                    startPlayback = !blackOutMode
                    if (!startPlayback) {
                        Timber.i("Blackout entered during cache resume delay, deferring playback start")
                    }
                }
                if (startPlayback) {
                    DreamTiming.mark("playback.start", "cached=${mediaResult.isFromCache}")
                    loadNextItem()
                    scheduleSleepTimer()
                }
                scheduleScheduledBlackout()
            } else {
                PlaybackIssue.SCREENSAVER_EMPTY_START.report()
                showLoadingError(lastFetchErrorSummary)
            }

            // Setup music service
            setupMusicPlayer(mediaResult.musicPlaylist, mediaResult.musicResumeIndex)

            // Setup weather service
            val hasWeatherNowOverlay = overlayHelper.findOverlay<WeatherNowOverlay>().isNotEmpty()
            val hasForecastOverlay = overlayHelper.findOverlay<WeatherForecastOverlay>().isNotEmpty()
            if (hasWeatherNowOverlay || hasForecastOverlay) {
                weatherService =
                    WeatherService(context).apply {
                        startUpdates(
                            fetchCurrentWeather = hasWeatherNowOverlay,
                            fetchForecast = hasForecastOverlay,
                        )
                    }
            }
        }
        // 1. Load playlist
        // 2. load video, setup location/POI, start playback call
        // 3. playback started callback, fade out loading text, fade out loading view
        // 4. when video is almost finished - or skip - fade in loading view
        // 5. goto 2
    }

    private fun scheduleSleepTimer() {
        sleepTimerJob?.cancel()
        val minutes = GeneralPrefs.sleepTimer.toLongOrNull() ?: 0L
        if (minutes <= 0L) {
            Timber.i("Sleep timer disabled")
            return
        }
        Timber.i("Scheduling sleep timer for $minutes minute(s)")
        sleepTimerJob =
            mainScope.launch {
                delay((minutes * 60_000L).milliseconds)
                if (!blackOutMode) {
                    Timber.i("Sleep timer finished - toggling blackout mode")
                    toggleBlackOutMode(BlackOutSource.SLEEP_TIMER)
                }
            }
    }

    private fun scheduleScheduledBlackout() {
        scheduledBlackoutJob?.cancel()
        wasInScheduledBlackoutWindow = null
        if (!GeneralPrefs.scheduledBlackoutEnabled) {
            Timber.i("Scheduled blackout disabled")
            return
        }
        Timber.i("Scheduling blackout check ticker")
        scheduledBlackoutJob =
            mainScope.launch {
                while (true) {
                    checkScheduledBlackout()
                    delay(15_000L.milliseconds)
                }
            }
    }

    private fun checkScheduledBlackout() {
        if (!GeneralPrefs.scheduledBlackoutEnabled) return

        val startTime = parseLocalTime(GeneralPrefs.scheduledBlackoutStart) ?: return
        val endTime = parseLocalTime(GeneralPrefs.scheduledBlackoutEnd) ?: return
        val now = java.time.LocalTime.now()

        val isNowInWindow = ScheduledBlackoutWindow.contains(startTime, endTime, now)

        if (wasInScheduledBlackoutWindow == null) {
            wasInScheduledBlackoutWindow = isNowInWindow
            if (isNowInWindow && !blackOutMode) {
                Timber.i("Initial check: inside scheduled blackout window ($startTime to $endTime)")
                enterBlackOutMode(BlackOutSource.SCHEDULED)
            }
        } else if (isNowInWindow != wasInScheduledBlackoutWindow) {
            wasInScheduledBlackoutWindow = isNowInWindow
            if (isNowInWindow && !blackOutMode) {
                Timber.i("Scheduled blackout window started ($startTime to $endTime)")
                enterBlackOutMode(BlackOutSource.SCHEDULED)
            } else if (!isNowInWindow && blackOutMode && blackOutSource == BlackOutSource.SCHEDULED) {
                Timber.i("Scheduled blackout window ended ($startTime to $endTime)")
                exitBlackOutMode()
            }
        }
    }

    private fun parseLocalTime(timeStr: String): java.time.LocalTime? =
        try {
            val parts = timeStr.split(":")
            if (parts.size == 2) {
                java.time.LocalTime.of(parts[0].trim().toInt(), parts[1].trim().toInt())
            } else {
                null
            }
        } catch (e: Exception) {
            null
        }

    private fun setVideoForcedMute(enabled: Boolean) {
        forcedMuteVideo = enabled
        videoPlayer.setMuteState(forcedMuteVideo, userMutedVideo)
    }

    private fun setupMusicPlayer(
        musicPlaylist: MusicPlaylist?,
        resumeIndex: Int = 0,
    ) {
        val backgroundMusicSelected = GeneralPrefs.playsBackgroundMusic

        if (!backgroundMusicSelected) {
            Timber.i("MusicPlayer: background music not selected, skipping")
            setVideoForcedMute(false)
            return
        }

        if (musicPlaylist == null || musicPlaylist.size == 0) {
            Timber.i("MusicPlayer: no music playlist available, skipping")
            setVideoForcedMute(false)
            return
        }

        setVideoForcedMute(true)

        musicPlayer = MusicPlayer(context, musicPlaylist)
        musicPlayer?.onMediaItemChanged = { saveMusicTrackPosition() }
        musicPlayer?.onPlaybackFailed = { handleMusicPlaybackFailed() }
        musicPlayer?.createPlayer()
        musicPlayer?.load(resumeIndex)
        if (blackOutMode) {
            musicPlayer?.pause()
            Timber.i("MusicPlayer: not starting while blackout is active")
        } else {
            musicPlayer?.play()
            Timber.i("MusicPlayer: playing ${musicPlaylist.size} tracks")
        }
    }

    /**
     * Background music could not recover from a playback error. Release it and stay silent: the
     * user asked for background music, so video audio is not restored over the top of it.
     */
    private fun handleMusicPlaybackFailed() {
        Timber.i("MusicPlayer: playback abandoned, staying silent")
        musicPlayer?.release()
        musicPlayer = null
    }

    private fun loadItem(media: AerialMedia) {
        val mediaToLoad = consumePreloadedMedia(media) ?: media

        // Reset pause state and recovery overlays when loading new item
        isPaused = false
        pauseStartTime = 0
        upcomingPreloadTriggered = false
        youtubeRecoveryJob?.cancel()
        youtubeRecoveryJob = null
        burnInShiftJob?.cancel()
        burnInShiftJob = null
        youtubeRecoveryAttempt = 0
        loadingContainer.translationX = 0f
        loadingContainer.translationY = 0f
        loadingText.alpha = 1f
        if (mediaToLoad.source == AerialMediaSource.YOUTUBE) {
            youtubeUnavailableNotified = false
        }
        pendingVideoFinish = false
        currentMedia = mediaToLoad
        overlayStateStore.resetForNextMedia()

        if (mediaToLoad.uri.toString().contains("smb://")) {
            val pattern = Regex("(smb://)([^:]+):([^@]+)@([\\d.]+)/")
            val replacement = "$1****:****@****/"
            val url = pattern.replace(mediaToLoad.uri.toString(), replacement)
            Timber.i("Loading: ${mediaToLoad.metadata.shortDescription} - $url (${mediaToLoad.metadata.pointsOfInterest})")
        } else {
            Timber.i("Loading: ${mediaToLoad.metadata.shortDescription} - ${mediaToLoad.uri} (${mediaToLoad.metadata.pointsOfInterest})")
        }

        updateMetadataOverlayData(mediaToLoad)

        // Set overlay positions
        overlayHelper.assignOverlaysAndIds(
            overlayViewBinding.flowBottomLeft,
            overlayViewBinding.flowBottomRight,
            bottomLeftIds,
            bottomRightIds,
            alternate,
        )

        overlayHelper.assignOverlaysAndIds(
            overlayViewBinding.flowTopLeft,
            overlayViewBinding.flowTopRight,
            topLeftIds,
            topRightIds,
            alternate,
        )

        if (shouldAlternateOverlays) {
            alternate = !alternate
        }

        // Videos
        if (mediaToLoad.type == AerialMediaType.VIDEO) {
            videoPlayer.setVideo(mediaToLoad)
            videoViewBinding.root.visibility = View.VISIBLE
            imageViewBinding.root.visibility = View.INVISIBLE
        }

        // Images
        if (mediaToLoad.type == AerialMediaType.IMAGE) {
            // A video that was skipped, trimmed or looping would otherwise keep playing behind the
            // photo, and its finish callbacks would advance the photo before its timer elapses.
            videoPlayer.suspendPlayback()
            imagePlayer.setImage(mediaToLoad)
            imageViewBinding.root.visibility = View.VISIBLE
            videoViewBinding.root.visibility = View.INVISIBLE
        }

        // Best to rest progress bar (if enabled) before media playback
        if (GeneralPrefs.progressBarLocation != ProgressBarLocation.DISABLED) {
            GlobalBus.post(ProgressBarEvent(ProgressState.RESET))
        }

        // Defer next-video preload until playback prepares so Video #1 never competes
        // with a concurrent stream extraction during cold start.
        if (mediaToLoad.type != AerialMediaType.VIDEO) {
            upcomingPreloadTriggered = true
            preloadUpcomingMedia()
        } else {
            preloadJob?.cancel()
            preloadJob = null
        }
        // Only a video has playback to start here: starting for a photo would resume the video
        // that was suspended above.
        if (mediaToLoad.type == AerialMediaType.VIDEO) {
            videoPlayer.start()
        }
        prebuildUpcomingPlaylist()
    }

    private fun consumePreloadedMedia(media: AerialMedia): AerialMedia? {
        if (media.metadata.approvedSegmentId.isNotBlank()) {
            return null
        }

        val requestedUri = media.uri.toString()
        if (preloadedNextSourceUri != requestedUri) {
            if (media.source == AerialMediaSource.YOUTUBE && media.type == AerialMediaType.VIDEO) {
                Timber.i(
                    "YouTube preload miss for next transition (requested=%s, cached=%s)",
                    requestedUri,
                    preloadedNextSourceUri,
                )
            }
            return null
        }

        val preloaded = preloadedNextMedia
        preloadedNextMedia = null
        preloadedNextSourceUri = null
        if (preloaded != null && media.source == AerialMediaSource.YOUTUBE && media.type == AerialMediaType.VIDEO) {
            Timber.i("Using preloaded YouTube media for next transition: %s", requestedUri)
        }
        return preloaded
    }

    private fun preloadUpcomingMedia(delayBeforePreloadMs: Long = 0L) {
        preloadJob?.cancel()
        preloadedNextMedia = null
        preloadedNextSourceUri = null

        if (YouTubeThrottling.isYouTubeUnavailable()) {
            return
        }

        if (!this::playlist.isInitialized || playlist.size <= 1) {
            return
        }

        val upcomingMedia =
            if (previousItem) {
                playlist.peekPreviousItem()
            } else {
                peekUpcomingMedia()
            }

        if (upcomingMedia == null || upcomingMedia.type != AerialMediaType.VIDEO || upcomingMedia.source != AerialMediaSource.YOUTUBE) {
            return
        }

        if (upcomingMedia.metadata.approvedSegmentId.isNotBlank()) {
            preloadJob =
                mainScope.launch {
                    if (delayBeforePreloadMs > 0L) {
                        delay(delayBeforePreloadMs)
                    }
                    try {
                        kotlinx.coroutines.withTimeout(25_000) {
                            com.neilturner.aerialviews.providers.curated.CuratedRepository
                                .get(context)
                                .preloadPlayback(upcomingMedia)
                        }
                    } catch (exception: kotlinx.coroutines.CancellationException) {
                        throw exception
                    } catch (exception: Exception) {
                        Timber.w(exception, "Catalog stream preload failed for segment=%s", upcomingMedia.metadata.approvedSegmentId)
                    }
                }
            return
        }

        val sourceUri = upcomingMedia.uri.toString()
        if (!isYouTubePageUrl(sourceUri)) {
            preloadedNextSourceUri = sourceUri
            preloadedNextMedia = upcomingMedia
            Timber.i("Next YouTube media already has direct playback URL: %s", sourceUri)
            return
        }

        preloadJob =
            mainScope.launch {
                if (delayBeforePreloadMs > 0L) {
                    delay(delayBeforePreloadMs)
                }
                val resolvedPlayback =
                    withContext(Dispatchers.IO) {
                        YouTubeFeature.repository(context).preloadVideoPlayback(sourceUri)
                    }

                if (resolvedPlayback == null) {
                    Timber.w("Failed to preload next YouTube media URL before transition: %s", sourceUri)
                    return@launch
                }

                preloadedNextSourceUri = sourceUri
                preloadedNextMedia =
                    upcomingMedia.copy(
                        uri = resolvedPlayback.videoUrl.toUri(),
                        streamUrl = resolvedPlayback.videoUrl,
                        audioStreamUrl = resolvedPlayback.audioUrl,
                    )
                Timber.i("Preloaded next YouTube media URL for seamless transition: %s", sourceUri)
            }
    }

    private fun isYouTubePageUrl(url: String): Boolean {
        val normalizedUrl = url.lowercase()
        return normalizedUrl.contains("youtube.com/") || normalizedUrl.contains("youtu.be/")
    }

    private fun prebuildUpcomingPlaylist() {
        if (!this::playlist.isInitialized) {
            return
        }

        // Tiny playlists (cold-start bootstrap) must upgrade mid-session as
        // the background refresh lands entries — otherwise the dream loops a
        // handful of videos until the next restart. Cooldown prevents a
        // rebuild storm on every wrap of a 2-item list.
        if (playlist.size <= PLAYLIST_PREBUILD_MIN_SIZE) {
            if (pendingPlaylist != null || playlistRefreshJob != null) {
                return
            }
            if (SystemClock.elapsedRealtime() - lastTinyPlaylistPrebuildAt < TINY_PLAYLIST_PREBUILD_COOLDOWN_MS) {
                return
            }
            lastTinyPlaylistPrebuildAt = SystemClock.elapsedRealtime()
        } else {
            val prebuildThreshold =
                PLAYLIST_PREBUILD_REMAINING_ITEMS
                    .coerceAtMost((playlist.size - 2).coerceAtLeast(1))
            if (playlist.remainingUntilWrap() > prebuildThreshold) {
                return
            }

            if (pendingPlaylist != null || playlistRefreshJob != null) {
                return
            }
        }

        playlistRefreshJob =
            mainScope
                .launch {
                    val refreshedPlaylist =
                        withContext(Dispatchers.IO) {
                            runCatching {
                                MediaService(context).fetchMedia().mediaPlaylist
                            }.onFailure { exception ->
                                Timber.w(exception, "Failed to prebuild next playlist")
                            }.getOrNull()
                        } ?: return@launch

                    if (refreshedPlaylist.size == 0) {
                        return@launch
                    }

                    pendingPlaylist = refreshedPlaylist
                    Timber.i("Prepared next playlist in background: ${refreshedPlaylist.size} items")
                }.also { job ->
                    job.invokeOnCompletion {
                        playlistRefreshJob = null
                    }
                }
    }

    private fun peekUpcomingMedia(): AerialMedia? =
        if (playlist.remainingUntilWrap() == 0 && pendingPlaylist != null) {
            pendingPlaylist!!.peekNextItem()
        } else {
            playlist.peekNextItem()
        }

    private fun nextPlaylistItem(avoidSameAs: AerialMedia? = null): AerialMedia? {
        if (playlist.remainingUntilWrap() == 0) {
            pendingPlaylist?.let { nextPlaylist ->
                playlist = nextPlaylist
                pendingPlaylist = null
                Timber.i("Swapped to prebuilt playlist with %s items", playlist.size)
            }
        }

        val skipYouTube = YouTubeThrottling.isYouTubeUnavailable()
        if (skipYouTube && !playlist.hasAnyOtherSourceInWindow(AerialMediaSource.YOUTUBE)) {
            return null
        }
        maybeRefreshPlaylistAfterYouTubeRecovery(skipYouTube)

        var candidate = playlist.nextItem() ?: return null
        val avoidVideoId =
            avoidSameAs
                ?.metadata
                ?.exif
                ?.description
                ?.takeIf { it.isNotBlank() }
        val avoidSegmentId =
            avoidSameAs
                ?.metadata
                ?.approvedSegmentId
                ?.takeIf { it.isNotBlank() }

        var attempts = 1
        while (attempts < playlist.size &&
            (
                (skipYouTube && candidate.source == AerialMediaSource.YOUTUBE) ||
                    isCandidateSuppressed(candidate) ||
                    (
                        avoidSameAs != null &&
                            (
                                (avoidSegmentId != null && candidate.metadata.approvedSegmentId == avoidSegmentId) ||
                                    (avoidVideoId != null && candidate.metadata.exif.description == avoidVideoId) ||
                                    candidate.uri == avoidSameAs.uri
                            )
                    )
            )
        ) {
            candidate = playlist.nextItem() ?: return null
            attempts++
        }

        if ((skipYouTube && candidate.source == AerialMediaSource.YOUTUBE) || isCandidateSuppressed(candidate)) {
            return null
        }
        return candidate
    }

    private fun isCandidateSuppressed(media: AerialMedia): Boolean {
        if (media.source != AerialMediaSource.YOUTUBE) {
            return false
        }
        val videoKey =
            media.metadata.exif.description
                ?.takeIf { it.isNotBlank() }
                ?: media.uri.toString()
        return YouTubeThrottling.isVideoSuppressed(videoKey)
    }

    private fun maybeRefreshPlaylistAfterYouTubeRecovery(skipYouTube: Boolean) {
        if (!this::playlist.isInitialized) return
        val nowElapsedMs = SystemClock.elapsedRealtime()
        val shouldRefresh =
            YouTubeRecoveryPolicy.shouldRefreshPlaylistOnYouTubeRecovery(
                youtubeEnabled = YouTubeVideoPrefs.enabled,
                youtubeCurrentlyUnavailable = skipYouTube,
                playlistHasYouTube = playlist.hasSourceInWindow(AerialMediaSource.YOUTUBE),
                lastRefreshAttemptElapsedMs = lastMixedRecoveryRefreshAtMs,
                nowElapsedMs = nowElapsedMs,
            )
        if (!shouldRefresh || pendingPlaylist != null || playlistRefreshJob != null) {
            return
        }
        lastMixedRecoveryRefreshAtMs = nowElapsedMs.coerceAtLeast(1L)
        playlistRefreshJob =
            mainScope
                .launch {
                    val refreshedPlaylist =
                        withContext(Dispatchers.IO) {
                            runCatching {
                                MediaService(context).fetchMedia().mediaPlaylist
                            }.onFailure { exception ->
                                Timber.w(exception, "Failed to refresh playlist after YouTube cooldown recovery")
                            }.getOrNull()
                        } ?: return@launch

                    if (refreshedPlaylist.size > 0 && refreshedPlaylist.hasSourceInWindow(AerialMediaSource.YOUTUBE)) {
                        pendingPlaylist = refreshedPlaylist
                        youtubeUnavailableNotified = false
                        Timber.i("Prepared recovered mixed playlist in background: %d items", refreshedPlaylist.size)
                    }
                }.also { job ->
                    job.invokeOnCompletion {
                        playlistRefreshJob = null
                    }
                }
    }

    private fun fadeOutLoadingText() {
        // Fade out container (text + spinner)
        loadingContainer
            .animate()
            .alpha(0f)
            .setDuration(LOADING_FADE_OUT)
            .withEndAction {
                loadingContainer.visibility = View.GONE
            }.start()
    }

    private fun fadeInNextItem() {
        if (blackOutMode) return

        savePlaybackPosition()

        showOverlaysAfterDelayJob?.cancel()
        showOverlaysAfterDelayJob = null
        hideOverlaysJob?.cancel()
        hideOverlaysJob = null
        canShowOverlays = false
        var startDelay: Long = 0
        val overlayDelay = (overlayVisibilityDelay * 1000) + mediaFadeIn

        // If first video (ie. screensaver startup), fade out 'loading...' text/spinner
        if (loadingContainer.isVisible) {
            fadeOutLoadingText()
            startDelay = LOADING_DELAY
        }

        // Reset any overlay animations
        overlayHelper.getOverlaysToFade().forEach { view ->
            view.animate()?.cancel()
            view.clearAnimation()
        }

        when (overlayVisibilityMode) {
            "ALWAYS_VISIBLE" -> {
                overlayHelper.isHidden = false
                setOverlayInstancesHidden(false)
                // Overlays stay visible, no hiding
                overlayHelper.getOverlaysToFade().forEach { it.alpha = overlayVisibleAlpha }
                if (GeneralPrefs.showTopGradient && overlayHelper.hasTopOverlaysToFade()) {
                    gradientTopView.alpha = 1f
                }
                if (GeneralPrefs.showBottomGradient && overlayHelper.hasBottomOverlaysToFade()) {
                    gradientBottomView.alpha = 1f
                }
                canShowOverlays = true
            }

            "ALWAYS_HIDDEN" -> {
                overlayHelper.isHidden = true
                setOverlayInstancesHidden(true)
                // Hide overlays immediately, only show on user reveal
                overlayHelper.getOverlaysToFade().forEach { it.alpha = 0f }
                if (GeneralPrefs.showTopGradient && overlayHelper.hasTopOverlaysToFade() && !overlayHelper.hasTopPersistentOverlays()) {
                    gradientTopView.alpha = 0f
                }
                if (GeneralPrefs.showBottomGradient && overlayHelper.hasBottomOverlaysToFade() &&
                    !overlayHelper.hasBottomPersistentOverlays()
                ) {
                    gradientBottomView.alpha = 0f
                }
                canShowOverlays = true
            }

            "HIDE_AFTER_DELAY" -> {
                overlayHelper.isHidden = false
                setOverlayInstancesHidden(false)
                // Show overlays, then hide after delay
                overlayHelper.getOverlaysToFade().forEach { it.alpha = overlayVisibleAlpha }
                if (GeneralPrefs.showTopGradient && overlayHelper.hasTopOverlaysToFade()) {
                    gradientTopView.alpha = 1f
                }
                if (GeneralPrefs.showBottomGradient && overlayHelper.hasBottomOverlaysToFade()) {
                    gradientBottomView.alpha = 1f
                }
                hideOverlays(overlayDelay)
            }

            "SHOW_AFTER_DELAY" -> {
                overlayHelper.isHidden = true
                setOverlayInstancesHidden(true)
                // Hide overlays initially, show after delay, stay visible
                overlayHelper.getOverlaysToFade().forEach { it.alpha = 0f }
                if (GeneralPrefs.showTopGradient && overlayHelper.hasTopOverlaysToFade() && !overlayHelper.hasTopPersistentOverlays()) {
                    gradientTopView.alpha = 0f
                }
                if (GeneralPrefs.showBottomGradient && overlayHelper.hasBottomOverlaysToFade() &&
                    !overlayHelper.hasBottomPersistentOverlays()
                ) {
                    gradientBottomView.alpha = 0f
                }
                showOverlaysAfterDelayJob =
                    mainScope.launch {
                        delay(overlayDelay.milliseconds)
                        if (blackOutMode) return@launch
                        overlayHelper.isHidden = false
                        setOverlayInstancesHidden(false)
                        val overlaysToFade = overlayHelper.getOverlaysToFade()
                        overlaysToFade.forEachIndexed { index, view ->
                            val animator =
                                view
                                    .animate()
                                    .alpha(overlayVisibleAlpha)
                                    .setStartDelay(0)
                                    .setDuration(overlayFadeIn)
                            if (index == overlaysToFade.lastIndex) {
                                animator.withEndAction { canShowOverlays = true }
                            }
                            animator.start()
                        }
                        if (GeneralPrefs.showTopGradient && overlayHelper.hasTopOverlaysToFade()) {
                            gradientTopView
                                .animate()
                                .alpha(1f)
                                .setStartDelay(0)
                                .setDuration(overlayFadeIn)
                                .start()
                        }
                        if (GeneralPrefs.showBottomGradient && overlayHelper.hasBottomOverlaysToFade()) {
                            gradientBottomView
                                .animate()
                                .alpha(1f)
                                .setStartDelay(0)
                                .setDuration(overlayFadeIn)
                                .start()
                        }
                    }
            }
        }

        // Fade out LoadingView
        // Video should be playing underneath
        val fadingIn = currentMedia
        loadingView.animate().cancel()
        loadingView
            .animate()
            .alpha(0f)
            .setStartDelay(startDelay)
            .setDuration(mediaFadeIn)
            .withEndAction {
                if (isStopped || blackOutMode || currentMedia !== fadingIn) return@withEndAction
                loadingView.alpha = 0f
                loadingView.visibility = View.INVISIBLE
                canSkip = true
                if (pendingVideoFinish) {
                    pendingVideoFinish = false
                    fadeOutCurrentItem()
                }
            }.start()
    }

    private fun fadeOutCurrentItem() {
        if (!canSkip) {
            explicitSkip = false
            previousItem = false
            return
        }
        canSkip = false
        showOverlaysAfterDelayJob?.cancel()
        showOverlaysAfterDelayJob = null
        hideOverlaysJob?.cancel()
        hideOverlaysJob = null

        overlayHelper.findOverlay<MetadataOverlay>().forEach {
            it.isFadingOutMedia = true
        }

        if (currentMedia?.type == AerialMediaType.VIDEO) {
            videoPlayer.fadeOutAudio(mediaFadeOut)
        }

        // Decide the upcoming item up front so it can preload during the fade-out.
        val wasExplicitSkip = explicitSkip
        val nextMedia =
            when {
                wasExplicitSkip && previousItem -> playlist.previousItem()

                !wasExplicitSkip && GeneralPrefs.loopUntilSkipped && currentMedia != null &&
                    currentMedia!!.metadata.approvedSegmentId.isBlank() -> currentMedia!!

                else -> nextPlaylistItem(avoidSameAs = if (wasExplicitSkip) currentMedia else null)
            } ?: run {
                explicitSkip = false
                previousItem = false
                showLoadingError()
                return
            }
        explicitSkip = false
        previousItem = false
        waitingForTransitionBlackout = true
        pendingFadeInAfterTransition = false

        // Fade in LoadView (ie. black screen) smoothly over the outgoing item
        loadingView.animate().cancel()
        loadingView.visibility = View.VISIBLE
        loadingView.alpha = 0f
        loadingView
            .animate()
            .alpha(1f)
            .setDuration(mediaFadeOut)
            .withEndAction {
                loadingView.alpha = 1f
                waitingForTransitionBlackout = false
                pendingFadeInAfterTransition = false

                if (!blackOutMode) {
                    Timber.i("Loading next media after fade-out: %s", nextMedia.uri)
                    videoViewBinding.root.visibility = View.INVISIBLE
                    videoViewBinding.videoPlayer.suspendPlayback(skipped = wasExplicitSkip)

                    imageViewBinding.root.visibility = View.INVISIBLE
                    imageViewBinding.imagePlayer.stop()

                    // Reset pause state when transitioning between items
                    isPaused = false
                    pauseStartTime = 0

                    loadItem(nextMedia)
                } else {
                    explicitSkip = false
                    previousItem = false
                }
            }.start()
    }

    private fun showLoadingError(
        fetchSummary: String? = lastFetchErrorSummary,
        overrideMessage: String? = null,
    ) {
        loadingView.animate().cancel()
        loadingView.alpha = 1f
        loadingView.visibility = View.VISIBLE
        loadingContainer.animate().cancel()
        loadingContainer.alpha = 1f
        loadingContainer.visibility = View.VISIBLE
        if (overrideMessage != null) {
            youtubeRecoveryJob?.cancel()
            youtubeRecoveryJob = null
            burnInShiftJob?.cancel()
            burnInShiftJob = null
            loadingContainer.translationX = 0f
            loadingContainer.translationY = 0f
            loadingText.alpha = 1f
            loadingText.text = overrideMessage
            loadingSpinner.visibility = View.GONE
            return
        }
        val fallbackMessage = resources.getString(R.string.loading_error)
        val throttlingReason = YouTubeThrottling.unavailableReason()
        loadingText.alpha = YouTubeRecoveryPolicy.UNAVAILABLE_TEXT_ALPHA
        loadingText.text =
            YouTubeThrottling.resolvePlaybackBlockedMessage(
                throttlingReason = throttlingReason,
                fetchSummary = fetchSummary,
                curatedUnavailableMessage = null,
                fallbackMessage = fallbackMessage,
            )
        if (throttlingReason == null && YouTubeFeature.isOnlyYouTubeSourceEnabled()) {
            mainScope.launch {
                val curatedMessage =
                    runCatching {
                        com.neilturner.aerialviews.providers.curated.CuratedRepository
                            .get(context)
                            .unavailableMessage()
                    }.getOrDefault("Catalog unavailable. Reload a valid catalog generation.")
                loadingText.text =
                    YouTubeThrottling.resolvePlaybackBlockedMessage(
                        throttlingReason = YouTubeThrottling.unavailableReason(),
                        fetchSummary = fetchSummary,
                        curatedUnavailableMessage = curatedMessage,
                        fallbackMessage = fallbackMessage,
                    )
            }
        }
        loadingSpinner.visibility = View.GONE
        startBurnInProtection()
        scheduleYouTubePlaybackRecovery()
    }

    private fun startBurnInProtection() {
        if (burnInShiftJob != null) return
        burnInShiftJob =
            mainScope.launch {
                var tick = 0
                val density = resources.displayMetrics.density
                while (true) {
                    val (dx, dy) = YouTubeRecoveryPolicy.burnInShiftPx(tick, density)
                    loadingContainer.translationX = dx
                    loadingContainer.translationY = dy
                    tick++
                    delay(YouTubeRecoveryPolicy.BURN_IN_SHIFT_INTERVAL_MS.milliseconds)
                }
            }
    }

    private fun scheduleYouTubePlaybackRecovery() {
        if (!YouTubeVideoPrefs.enabled || youtubeRecoveryJob != null) return
        youtubeRecoveryJob =
            mainScope
                .launch {
                    while (true) {
                        val delayMs =
                            YouTubeRecoveryPolicy.nextRetryDelayMs(
                                attempt = youtubeRecoveryAttempt,
                                throttlingCooldownRemainingMs = YouTubeThrottling.activeCooldownRemainingMs(),
                            )
                        Timber.i("YouTube recovery retry scheduled in %dms (attempt=%d)", delayMs, youtubeRecoveryAttempt + 1)
                        delay(delayMs.milliseconds)
                        youtubeRecoveryAttempt++
                        val mediaService = MediaService(context)
                        val refreshed =
                            withContext(Dispatchers.IO) {
                                runCatching { mediaService.fetchMedia() }.getOrNull()
                            }
                        lastFetchErrorSummary = mediaService.lastFetchErrorSummary
                        val refreshedPlaylist = refreshed?.mediaPlaylist
                        val youtubeAvailable = !YouTubeThrottling.isYouTubeUnavailable()
                        val hasPlayableOther =
                            refreshedPlaylist != null && refreshedPlaylist.hasAnyOtherSourceInWindow(AerialMediaSource.YOUTUBE)
                        if (refreshedPlaylist != null && refreshedPlaylist.size > 0 && (youtubeAvailable || hasPlayableOther)) {
                            playlist = refreshedPlaylist
                            youtubeUnavailableNotified = false
                            youtubeRecoveryJob = null
                            burnInShiftJob?.cancel()
                            burnInShiftJob = null
                            loadingContainer.translationX = 0f
                            loadingContainer.translationY = 0f
                            loadingText.alpha = 1f
                            Timber.i("YouTube recovery succeeded; resuming playback with %d items", refreshedPlaylist.size)
                            loadNextItem()
                            return@launch
                        }
                        loadingText.text =
                            YouTubeThrottling.resolvePlaybackBlockedMessage(
                                throttlingReason = YouTubeThrottling.unavailableReason(),
                                fetchSummary = lastFetchErrorSummary,
                                curatedUnavailableMessage = null,
                                fallbackMessage = resources.getString(R.string.loading_error),
                            )
                    }
                }.also { job ->
                    job.invokeOnCompletion {
                        youtubeRecoveryJob = null
                    }
                }
    }

    private fun hideOverlays(delay: Long = 0L) {
        val overlaysToFade = overlayHelper.getOverlaysToFade()

        if (overlaysToFade.isEmpty()) {
            canShowOverlays = true
            return
        }

        hideOverlaysJob?.cancel()
        hideOverlaysJob = null
        if (delay > 0L) {
            hideOverlaysJob =
                mainScope.launch {
                    delay(delay)
                    hideOverlays(0L)
                }
            return
        }

        overlayHelper.isHidden = true
        setOverlayInstancesHidden(true)

        overlaysToFade.forEachIndexed { index, view ->
            val animator =
                view
                    .animate()
                    .alpha(0f)
                    .setStartDelay(0)
                    .setDuration(overlayFadeOut)

            // Only set the end action on the last overlay
            if (index == overlaysToFade.lastIndex) {
                animator.withEndAction { canShowOverlays = true }
            }
            animator.start()
        }

        // Fade out gradients if their corresponding region has fading overlays
        // AND no persistent overlays (otherwise gradient should stay visible)
        if (GeneralPrefs.showTopGradient && overlayHelper.hasTopOverlaysToFade() && !overlayHelper.hasTopPersistentOverlays()) {
            gradientTopView
                .animate()
                .alpha(0f)
                .setStartDelay(0)
                .setDuration(overlayFadeOut)
                .start()
        }
        if (GeneralPrefs.showBottomGradient && overlayHelper.hasBottomOverlaysToFade() && !overlayHelper.hasBottomPersistentOverlays()) {
            gradientBottomView
                .animate()
                .alpha(0f)
                .setStartDelay(0)
                .setDuration(overlayFadeOut)
                .start()
        }
    }

    private fun setOverlayInstancesHidden(hidden: Boolean) {
        overlayHelper.findOverlay<MetadataOverlay>().forEach { it.isHidden = hidden }
        overlayHelper.findOverlay<NowPlayingOverlay>().forEach { it.isHidden = hidden }
        overlayHelper.findOverlay<WeatherNowOverlay>().forEach { it.isHidden = hidden }
        overlayHelper.findOverlay<WeatherForecastOverlay>().forEach { it.isHidden = hidden }
    }

    private fun renderMetadataOverlays(state: OverlayUiState) {
        overlayHelper.findOverlay<MetadataOverlay>().forEach { overlay ->
            state.metadata[overlay.type]?.let { overlay.render(it, videoPlayer) }
        }
    }

    fun showOverlays() {
        // Only allow reveal when overlays can be hidden
        if (overlayVisibilityMode == "ALWAYS_VISIBLE") return

        // If blackout mode is on, exit
        if (blackOutMode) return

        // If media fading in/out
        if (!canSkip) return

        // Are overlays already visible
        if (!canShowOverlays) return

        val overlaysToFade = overlayHelper.getOverlaysToFade()

        if (overlaysToFade.isEmpty()) return

        canShowOverlays = false
        hideOverlaysJob?.cancel()
        hideOverlaysJob = null
        overlayHelper.isHidden = false
        setOverlayInstancesHidden(false)

        overlaysToFade.forEachIndexed { index, view ->
            val animator =
                view
                    .animate()
                    .alpha(overlayVisibleAlpha)
                    .setStartDelay(0)
                    .setDuration(overlayFadeIn)

            // Only set the end action on the last overlay
            if (index == overlaysToFade.lastIndex) {
                animator.withEndAction { hideOverlays(overlayRevealTimeout * 1000) }
            }
            animator.start()
        }

        // Fade in gradients if their corresponding region has fading overlays
        if (GeneralPrefs.showTopGradient && overlayHelper.hasTopOverlaysToFade()) {
            gradientTopView
                .animate()
                .alpha(1f)
                .setStartDelay(0)
                .setDuration(overlayFadeIn)
                .start()
        }
        if (GeneralPrefs.showBottomGradient && overlayHelper.hasBottomOverlaysToFade()) {
            gradientBottomView
                .animate()
                .alpha(1f)
                .setStartDelay(0)
                .setDuration(overlayFadeIn)
                .start()
        }
    }

    private fun loadNextItem(
        previous: Boolean = false,
        avoidSameAs: AerialMedia? = null,
    ) {
        if (!this::playlist.isInitialized || playlist.size == 0) {
            Timber.w("ScreenController: Cannot load an item from an empty playlist")
            showLoadingError()
            return
        }

        val media =
            if (previous) {
                playlist.previousItem()
            } else {
                nextPlaylistItem(avoidSameAs = avoidSameAs)
            }

        if (media == null) {
            Timber.e("ScreenController: Playlist could not supply an item")
            showLoadingError()
            return
        }

        loadItem(media)
    }

    private fun savePlaybackPosition() {
        if (this::playlist.isInitialized && playlistCacheActive) {
            mainScope.launch {
                Timber.d("PlaylistCache: Saving playback position: ${playlist.currentPosition}")
                cacheRepository.saveMediaPosition(playlist.currentPosition)
            }
        }
    }

    private fun saveMusicTrackPosition() {
        if (playlistCacheActive) {
            mainScope.launch {
                musicPlayer?.let {
                    cacheRepository.saveMusicTrackIndex(it.getCurrentTrackIndex())
                }
            }
        }
    }

    fun stop() {
        Timber.d("Screensaver process metrics %s", com.neilturner.aerialviews.utils.PlaybackMetrics.process.totals)
        if (isStopped) return
        isStopped = true

        if (playlistCacheActive) {
            // ExoPlayer must be accessed on the main thread
            val trackIndex = musicPlayer?.getCurrentTrackIndex() ?: 0
            runBlocking(Dispatchers.IO) {
                cacheRepository.saveMusicTrackIndex(trackIndex)
            }
        }
        RefreshRateHelper.restoreOriginalMode(context)
        overlayEventBridge.stop()
        // Release before detaching: View.removeCallbacks() does nothing once mAttachInfo is null,
        // which would leave pending delayed messages holding the view and the Activity alive.
        videoPlayer.release()
        // Remove video view from parent to break context reference chain
        val videoParent = videoViewBinding.root.parent as? ViewGroup
        videoParent?.removeView(videoViewBinding.root)
        imagePlayer.release()
        NotificationHelper.clear()
        KtorServer.stop()
        nowPlayingService?.stop()
        sonosService?.stop()
        weatherService?.stop()
        musicPlayer?.pause()
        musicPlayer?.release()
        sleepTimerJob?.cancel()
        preloadJob?.cancel()
        playlistRefreshJob?.cancel()
        youtubeRecoveryJob?.cancel()
        burnInShiftJob?.cancel()
        showOverlaysAfterDelayJob?.cancel()
        hideOverlaysJob?.cancel()
        scheduledBlackoutJob?.cancel()
        metadataJobs.values.forEach { it.cancel() }
        metadataJobs.clear()
        mainScope.cancel()
    }

    fun skipItem(previous: Boolean = false) {
        if (isStopped) return
        playbackSession.reset() // A manual skip is not automatic recovery evidence.
        decoderFailureTracker.reset()
        stallFailureTracker.reset()
        explicitSkip = true
        previousItem = previous
        fadeOutCurrentItem()
    }

    fun toggleBlackOutMode(source: BlackOutSource = BlackOutSource.USER) {
        if (!this::playlist.isInitialized || playlist.size == 0) {
            return
        }

        if (!blackOutMode) {
            enterBlackOutMode(source)
        } else if (
            blackOutSource != BlackOutSource.SCHEDULED || source == BlackOutSource.SCHEDULED
        ) {
            exitBlackOutMode()
        }
    }

    /**
     * Enters blackout immediately, including during initial media preparation. The normal
     * fade-out path intentionally requires a fully displayed item, which made scheduled
     * blackout ineffective when the first item was still loading.
     */
    private fun enterBlackOutMode(source: BlackOutSource) {
        playbackSession.reset()
        blackOutMode = true
        blackOutSource = source
        pendingVideoFinish = false
        sleepTimerJob?.cancel()
        canSkip = false

        loadingView.animate().cancel()
        loadingView.setBackgroundColor(Color.BLACK)
        loadingContainer.visibility = View.GONE
        loadingView.alpha = 1f
        loadingView.visibility = View.VISIBLE

        videoViewBinding.root.visibility = View.INVISIBLE
        videoViewBinding.videoPlayer.stop()
        imageViewBinding.root.visibility = View.INVISIBLE
        imageViewBinding.imagePlayer.stop()

        // The loading view sits below these layers, so hide them for a true blackout.
        overlayView.visibility = View.INVISIBLE
        progressBarView.visibility = View.INVISIBLE
        brightnessView.visibility = View.INVISIBLE
        notificationContainer.visibility = View.INVISIBLE
        musicPlayer?.pause()
    }

    private fun exitBlackOutMode() {
        blackOutMode = false
        blackOutSource = BlackOutSource.NONE
        loadingView.setBackgroundColor(ColourHelper.colourFromString(GeneralPrefs.backgroundLoading))
        overlayView.visibility = View.VISIBLE
        progressBarView.visibility =
            if (GeneralPrefs.progressBarLocation == ProgressBarLocation.DISABLED) View.GONE else View.VISIBLE
        brightnessView.visibility =
            if (GeneralPrefs.videoBrightness == "100") View.GONE else View.VISIBLE
        notificationContainer.visibility = View.VISIBLE
        loadNextItem()
        musicPlayer?.resume()
        scheduleSleepTimer()
    }

    fun nextTrack() {
        val music = musicPlayer
        if (music != null && music.hasMusic()) {
            music.nextTrack()
            saveMusicTrackPosition()
        } else {
            nowPlayingService?.nextTrack()
        }
    }

    fun previousTrack() {
        val music = musicPlayer
        if (music != null && music.hasMusic()) {
            music.previousTrack()
            saveMusicTrackPosition()
        } else {
            nowPlayingService?.previousTrack()
        }
    }

    fun increaseSpeed() {
        if (blackOutMode) {
            return
        }
        videoPlayer.increaseSpeed()
    }

    fun decreaseSpeed() {
        if (blackOutMode) {
            return
        }
        videoPlayer.decreaseSpeed()
    }

    fun seekForward() {
        if (blackOutMode) {
            return
        }
        videoPlayer.seekForward()
    }

    fun seekBackward() {
        if (blackOutMode) {
            return
        }
        videoPlayer.seekBackward()
    }

    fun togglePause() {
        if (isPaused) {
            resumeMedia()
        } else {
            pauseMedia()
        }
    }

    fun toggleLooping() {
        loopUntilSkipped = !loopUntilSkipped
        // Persist the toggle so the player and the next launch agree on the current state
        GeneralPrefs.loopUntilSkipped = loopUntilSkipped
        videoPlayer.refreshFinishTimer()
        val message =
            if (loopUntilSkipped) {
                resources.getString(
                    R.string.playlist_loop_enabled,
                )
            } else {
                resources.getString(R.string.playlist_loop_disabled)
            }
        NotificationHelper.show(notificationContainer, message)
    }

    fun restartVideo() {
        if (blackOutMode) return
        if (currentMedia?.type != AerialMediaType.VIDEO) return
        // Restart resumes playback, so clear any paused state
        if (isPaused) resumeMedia()
        videoPlayer.restart()
    }

    fun increaseBrightness() = changeBrightness(true)

    fun decreaseBrightness() = changeBrightness(false)

    private fun changeBrightness(increase: Boolean) {
        if (blackOutMode) return

        val brightnessValues = resources.getStringArray(R.array.percentage1_values)
        val currentBrightness = GeneralPrefs.videoBrightness
        val currentIndex = brightnessValues.indexOf(currentBrightness)

        if (currentIndex == -1) return

        if (increase && currentIndex == brightnessValues.size - 1) return
        if (!increase && currentIndex == 0) return

        val newIndex = if (increase) currentIndex + 1 else currentIndex - 1
        val newBrightness = brightnessValues[newIndex]

        GeneralPrefs.videoBrightness = newBrightness

        // Update view
        val view = brightnessView
        if (newBrightness == "100") {
            view.visibility = View.GONE
        } else {
            view.setBackgroundColor(Color.BLACK)
            view.alpha = abs((newBrightness.toFloat() - 100) / 100)
            view.visibility = View.VISIBLE
        }

        // Show notification
        NotificationHelper.show(notificationContainer, resources.getString(R.string.brightness_notification, newBrightness))
    }

    fun toggleMute() {
        videoPlayer.toggleMute()
        userMutedVideo = videoPlayer.mutedState
    }

    private fun pauseMedia() {
        if (isPaused) return

        isPaused = true
        pauseStartTime = System.currentTimeMillis()

        // Pause video if currently showing
        if (videoViewBinding.root.isVisible) {
            videoPlayer.pause()
        }

        // Pause image timer if currently showing
        if (imageViewBinding.root.isVisible) {
            imagePlayer.pauseTimer()
        }

        // Pause progress bar
        if (GeneralPrefs.progressBarLocation != ProgressBarLocation.DISABLED) {
            GlobalBus.post(ProgressBarEvent(ProgressState.PAUSE))
        }
    }

    private fun resumeMedia() {
        if (!isPaused) return

        isPaused = false
        val pauseDuration = System.currentTimeMillis() - pauseStartTime

        // Resume video if currently showing
        if (videoViewBinding.root.isVisible) {
            videoPlayer.resume()
        }

        // Resume image timer if currently showing
        if (imageViewBinding.root.isVisible) {
            imagePlayer.resumeTimer(pauseDuration)
        }

        // Resume progress bar
        if (GeneralPrefs.progressBarLocation != ProgressBarLocation.DISABLED) {
            GlobalBus.post(ProgressBarEvent(ProgressState.RESUME))
        }
    }

    private fun recordPlaybackFailure(
        action: RecoveryAction,
        exhausted: Boolean = false,
    ) {
        playbackSession.failure(
            action,
            exhausted = exhausted,
            player = videoGeneration,
            youtube = currentMedia?.let { it.source == AerialMediaSource.YOUTUBE },
        )
    }

    private fun handleError(
        isDecoderFailure: Boolean = false,
        stalled: Boolean = false,
    ) {
        if (isStopped || blackOutMode) return
        if (stalled && stallFailureTracker.recordFailure()) {
            recordPlaybackFailure(RecoveryAction.STALL_BUDGET_EXHAUSTED, exhausted = true)
            Timber.w("Stopping playback after consecutive stalls without progress")
            videoPlayer.stop()
            videoViewBinding.root.visibility = View.INVISIBLE
            showLoadingError(overrideMessage = resources.getString(R.string.loading_error_stalled))
            return
        }
        if (isDecoderFailure) {
            if (decoderFailureTracker.recordFailure()) {
                recordPlaybackFailure(RecoveryAction.DECODER_BUDGET_EXHAUSTED, exhausted = true)
                Timber.e("Stopping playback after consecutive hardware decoder failures")
                videoPlayer.stop()
                videoViewBinding.root.visibility = View.INVISIBLE
                showLoadingError(overrideMessage = resources.getString(R.string.loading_error_decoder_busy))
                return
            }
        } else {
            decoderFailureTracker.reset()
        }

        recordPlaybackFailure(RecoveryAction.RECREATE_AND_ADVANCE_REQUESTED)
        recreateVideoPlayer()

        mainScope.launch {
            delay(ERROR_DELAY.milliseconds)
            val youtubeUnavailableReason = YouTubeThrottling.unavailableReason()
            if (youtubeUnavailableReason != null) {
                val hasOtherSources =
                    !YouTubeFeature.isOnlyYouTubeSourceEnabled() &&
                        this@ScreenController::playlist.isInitialized &&
                        playlist.hasAnyOtherSourceInWindow(AerialMediaSource.YOUTUBE)
                if (!hasOtherSources) {
                    videoPlayer.stop()
                    videoViewBinding.root.visibility = View.INVISIBLE
                    showLoadingError()
                    return@launch
                }
                if (!youtubeUnavailableNotified) {
                    youtubeUnavailableNotified = true
                    NotificationHelper.show(notificationContainer, youtubeUnavailableReason)
                }
            } else {
                youtubeUnavailableNotified = false
            }
            if (loadingView.isVisible) {
                loadNextItem(avoidSameAs = currentMedia)
            } else {
                explicitSkip = true
                fadeOutCurrentItem()
            }
        }
    }

    private fun installVideoView(
        root: View,
        visibility: Int = View.VISIBLE,
    ) {
        videoViewBinding = VideoViewBinding.bind(root)
        videoViewBinding.root.setBackgroundColor(backgroundVideosColour)
        videoViewBinding.root.visibility = visibility
        videoPlayer = videoViewBinding.videoPlayer
        videoGeneration++
        videoPlayer.setOnPlayerListener(this)
        videoPlayer.setMuteState(forcedMuteVideo, userMutedVideo)
    }

    private fun recreateVideoPlayer() {
        val oldRoot = videoViewBinding.root
        val videoParent = oldRoot.parent as? ViewGroup ?: return
        val index = videoParent.indexOfChild(oldRoot)
        val previousVisibility = oldRoot.visibility
        videoPlayer.release()
        videoParent.removeView(oldRoot)

        val replacement = LayoutInflater.from(context).inflate(R.layout.video_view, videoParent, false)
        videoParent.addView(replacement, index)
        installVideoView(replacement, previousVisibility)

        // The metadata overlays hold a reference to the old player for POI timings.
        renderMetadataOverlays(overlayStateStore.uiState.value)
    }

    private fun handlePlaybackSpeedChanged() {
        val message = resources.getString(R.string.playlist_playback_speed_changed, GeneralPrefs.playbackSpeed + "x")
        NotificationHelper.show(notificationContainer, message)
    }

    override fun onVideoPlaybackSpeedChanged() = handlePlaybackSpeedChanged()

    override fun onVideoAlmostFinished() {
        // A video can still report a finish after the screen has moved on to a photo.
        if (isStopped || blackOutMode || !PlaybackCallbacks.videoEventAppliesTo(currentMedia?.type)) return
        // The clip can really end during the loading fade, before skipping is allowed. Carry
        // that one signal into the fade completion instead of dropping it or restarting playback.
        if (canSkip) fadeOutCurrentItem() else pendingVideoFinish = true
    }

    override fun onVideoRetry() {
        if (!isStopped && !blackOutMode &&
            PlaybackCallbacks.videoEventAppliesTo(currentMedia?.type)
        ) {
            recordPlaybackFailure(RecoveryAction.RETRY_ATTEMPTED)
        }
    }

    override fun onVideoFirstFrame() {
        if (!isStopped && !blackOutMode && PlaybackCallbacks.videoEventAppliesTo(currentMedia?.type)) {
            playbackSession.firstFrame(videoGeneration, currentMedia?.let { it.source == AerialMediaSource.YOUTUBE })
        }
    }

    override fun onVideoPrepared() {
        if (blackOutMode || !PlaybackCallbacks.videoEventAppliesTo(currentMedia?.type)) return
        decoderFailureTracker.reset()

        if (!upcomingPreloadTriggered) {
            upcomingPreloadTriggered = true
            preloadUpcomingMedia(delayBeforePreloadMs = PRELOAD_AFTER_PREPARED_DELAY_MS)
        }

        if (waitingForTransitionBlackout) {
            pendingFadeInAfterTransition = true
            Timber.i("Deferring fade-in until blackout finishes for prepared video")
            return
        }

        fadeInNextItem()
    }

    override fun onApprovedFootageExhausted() {
        mainScope.launch {
            val result = withContext(Dispatchers.IO) { MediaService(context).fetchMedia() }
            if (result.mediaPlaylist.size > 0) {
                playlist = result.mediaPlaylist
                loadNextItem()
            } else {
                videoPlayer.stop()
                videoViewBinding.root.visibility = View.INVISIBLE
                loadingView.animate().cancel()
                loadingView.alpha = 1f
                loadingView.visibility = View.VISIBLE
                loadingContainer.animate().cancel()
                loadingContainer.alpha = 1f
                loadingContainer.visibility = View.VISIBLE
                loadingText.text =
                    runCatching {
                        com.neilturner.aerialviews.providers.curated.CuratedRepository
                            .get(context)
                            .unavailableMessage()
                    }.getOrDefault("Catalog unavailable. Reload a valid catalog generation.")
                loadingSpinner.visibility = View.GONE
            }
        }
    }

    override fun onVideoStalled() {
        if (PlaybackCallbacks.videoEventAppliesTo(currentMedia?.type)) handleError(stalled = true)
    }

    override fun onVideoPositionAdvanced() {
        stallFailureTracker.reset()
    }

    override fun onVideoRenderingAdvanced() {
        if (!isStopped && !blackOutMode && !isPaused &&
            PlaybackCallbacks.videoEventAppliesTo(currentMedia?.type)
        ) {
            playbackSession.progressed()
        }
    }

    override fun onVideoError(isDecoderFailure: Boolean) {
        // A late error from a video must not skip the photo that replaced it.
        if (!PlaybackCallbacks.videoEventAppliesTo(currentMedia?.type)) return
        handleError(isDecoderFailure)
    }

    override fun onVideoMetadataExtracted(metadata: ExtractedVideoMetadata) {
        // A late metadata report from the previous video must not overwrite the photo's details.
        val media = currentMedia?.takeIf { PlaybackCallbacks.videoEventAppliesTo(it.type) } ?: return
        Timber.i("Video metadata: %s", formatVideoMetadataForLog(metadata))
        val changed = applyVideoMetadataToMedia(media, metadata)

        if (changed) {
            updateMetadataOverlayData(media)
        }
    }

    override fun onImageFinished() {
        if (currentMedia?.type != AerialMediaType.IMAGE) return
        stallFailureTracker.reset()
        fadeOutCurrentItem()
    }

    override fun onImageError() {
        if (currentMedia?.type != AerialMediaType.IMAGE) return
        handleError()
    }

    private fun updateMetadataOverlayData(media: AerialMedia) {
        val metadataSlots = listOf(OverlayType.METADATA1, OverlayType.METADATA2, OverlayType.METADATA3, OverlayType.METADATA4)

        metadataSlots.forEach { slot ->
            metadataJobs[slot]?.cancel()
            metadataJobs[slot] =
                mainScope.launch {
                    try {
                        val preferences = getMetadataPreferences(slot)
                        val resolved = metadataResolver.resolve(context, media, preferences)
                        if (currentMedia !== media) return@launch

                        overlayStateStore.setMetadata(
                            slot,
                            resolved.text,
                            resolved.poi,
                            resolved.metadataType,
                        )
                    } catch (e: Exception) {
                        Timber.e(e, "Metadata slot $slot resolver failed")
                        if (currentMedia === media) {
                            overlayStateStore.setMetadata(slot, "", emptyMap(), MetadataType.STATIC)
                        }
                    }
                }
        }
    }

    private fun getMetadataPreferences(slot: OverlayType): MetadataResolver.Preferences =
        when (slot) {
            OverlayType.METADATA1 -> {
                MetadataResolver.Preferences(
                    videoSelection = GeneralPrefs.overlayMetadata1Videos,
                    videoFolderDepth = GeneralPrefs.overlayMetadata1VideosFolderLevel.toIntOrNull() ?: 1,
                    videoLocationType =
                        GeneralPrefs.overlayMetadata1VideosLocationType
                            ?: com.neilturner.aerialviews.models.enums.LocationType.CITY_COUNTRY,
                    photoSelection = GeneralPrefs.overlayMetadata1Photos,
                    photoFolderDepth = GeneralPrefs.overlayMetadata1PhotosFolderLevel.toIntOrNull() ?: 1,
                    photoLocationType =
                        GeneralPrefs.overlayMetadata1PhotosLocationType
                            ?: com.neilturner.aerialviews.models.enums.LocationType.CITY_COUNTRY,
                    photoDateType =
                        GeneralPrefs.overlayMetadata1PhotosDateType
                            ?: com.neilturner.aerialviews.models.enums.DateType.COMPACT,
                    photoDateCustom = GeneralPrefs.overlayMetadata1PhotosDateCustom,
                )
            }

            OverlayType.METADATA2 -> {
                MetadataResolver.Preferences(
                    videoSelection = GeneralPrefs.overlayMetadata2Videos,
                    videoFolderDepth = GeneralPrefs.overlayMetadata2VideosFolderLevel.toIntOrNull() ?: 1,
                    videoLocationType =
                        GeneralPrefs.overlayMetadata2VideosLocationType
                            ?: com.neilturner.aerialviews.models.enums.LocationType.CITY_COUNTRY,
                    photoSelection = GeneralPrefs.overlayMetadata2Photos,
                    photoFolderDepth = GeneralPrefs.overlayMetadata2PhotosFolderLevel.toIntOrNull() ?: 1,
                    photoLocationType =
                        GeneralPrefs.overlayMetadata2PhotosLocationType
                            ?: com.neilturner.aerialviews.models.enums.LocationType.CITY_COUNTRY,
                    photoDateType =
                        GeneralPrefs.overlayMetadata2PhotosDateType
                            ?: com.neilturner.aerialviews.models.enums.DateType.COMPACT,
                    photoDateCustom = GeneralPrefs.overlayMetadata2PhotosDateCustom,
                )
            }

            OverlayType.METADATA3 -> {
                MetadataResolver.Preferences(
                    videoSelection = GeneralPrefs.overlayMetadata3Videos,
                    videoFolderDepth = GeneralPrefs.overlayMetadata3VideosFolderLevel.toIntOrNull() ?: 1,
                    videoLocationType =
                        GeneralPrefs.overlayMetadata3VideosLocationType
                            ?: com.neilturner.aerialviews.models.enums.LocationType.CITY_COUNTRY,
                    photoSelection = GeneralPrefs.overlayMetadata3Photos,
                    photoFolderDepth = GeneralPrefs.overlayMetadata3PhotosFolderLevel.toIntOrNull() ?: 1,
                    photoLocationType =
                        GeneralPrefs.overlayMetadata3PhotosLocationType
                            ?: com.neilturner.aerialviews.models.enums.LocationType.CITY_COUNTRY,
                    photoDateType =
                        GeneralPrefs.overlayMetadata3PhotosDateType
                            ?: com.neilturner.aerialviews.models.enums.DateType.COMPACT,
                    photoDateCustom = GeneralPrefs.overlayMetadata3PhotosDateCustom,
                )
            }

            else -> {
                MetadataResolver.Preferences(
                    videoSelection = GeneralPrefs.overlayMetadata4Videos,
                    videoFolderDepth = GeneralPrefs.overlayMetadata4VideosFolderLevel.toIntOrNull() ?: 1,
                    videoLocationType =
                        GeneralPrefs.overlayMetadata4VideosLocationType
                            ?: com.neilturner.aerialviews.models.enums.LocationType.CITY_COUNTRY,
                    photoSelection = GeneralPrefs.overlayMetadata4Photos,
                    photoFolderDepth = GeneralPrefs.overlayMetadata4PhotosFolderLevel.toIntOrNull() ?: 1,
                    photoLocationType =
                        GeneralPrefs.overlayMetadata4PhotosLocationType
                            ?: com.neilturner.aerialviews.models.enums.LocationType.CITY_COUNTRY,
                    photoDateType =
                        GeneralPrefs.overlayMetadata4PhotosDateType
                            ?: com.neilturner.aerialviews.models.enums.DateType.COMPACT,
                    photoDateCustom = GeneralPrefs.overlayMetadata4PhotosDateCustom,
                )
            }
        }

    override fun onImagePrepared() {
        Timber.d("onImagePrepared")
        if (isStopped || blackOutMode || currentMedia?.type != AerialMediaType.IMAGE) return
        playbackSession.imageDisplayed()
        currentMedia
            ?.takeIf { it.type == AerialMediaType.IMAGE }
            ?.let { updateMetadataOverlayData(it) }
        if (waitingForTransitionBlackout) {
            pendingFadeInAfterTransition = true
            Timber.i("Deferring fade-in until blackout finishes for prepared image")
            return
        }
        fadeInNextItem()
    }

    private fun bindOverlayState() {
        mainScope.launch {
            overlayStateStore.uiState.collectLatest { state ->
                renderOverlayState(state)
            }
        }
    }

    private fun renderOverlayState(state: OverlayUiState) {
        renderMetadataOverlays(state)

        overlayHelper.findOverlay<NowPlayingOverlay>().forEach {
            it.render(state.nowPlaying)
        }

        overlayHelper.findOverlay<WeatherNowOverlay>().forEach {
            it.render(state.weather)
        }

        overlayHelper.findOverlay<WeatherForecastOverlay>().forEach {
            it.render(state.forecast)
        }

        overlayHelper.findOverlay<MessageOverlay>().forEach { overlay ->
            overlay.onAutoCleared = overlayStateStore::clearMessage
            overlay.render(state.message[overlay.type] ?: MessageOverlayState())
        }

        progressBarView.render(state.progress)
    }

    companion object {
        const val PLAYLIST_PREBUILD_MIN_SIZE: Int = 8
        const val PLAYLIST_PREBUILD_REMAINING_ITEMS: Int = 11
        const val TINY_PLAYLIST_PREBUILD_COOLDOWN_MS: Long = 60_000
        const val LOADING_FADE_OUT: Long = 300 // Fade out loading text
        const val LOADING_DELAY: Long = 100 // Delay before fading out loading view
        const val PRELOAD_AFTER_PREPARED_DELAY_MS: Long = 2_000 // Wait until transition fade-in settles before Rhino extraction
        const val ERROR_DELAY: Long = 1000 // Delay before loading next item, after error
        const val CACHE_RESUME_DELAY: Long = 1000 // Delay before starting playback when restoring from cache
    }
}
