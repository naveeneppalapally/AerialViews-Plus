package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.graphics.drawable.Animatable
import android.graphics.drawable.Drawable
import android.net.Uri
import android.os.Build
import android.util.AttributeSet
import android.widget.FrameLayout
import android.widget.ImageView
import androidx.appcompat.widget.AppCompatImageView
import coil3.ImageLoader
import coil3.asDrawable
import coil3.network.okhttp.OkHttpNetworkFetcherFactory
import coil3.request.Disposable
import coil3.request.ImageRequest
import coil3.request.allowHardware
import com.hierynomus.protocol.transport.TransportException
import com.hierynomus.smbj.common.SMBRuntimeException
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.AspectRatio
import com.neilturner.aerialviews.models.enums.PhotoScale
import com.neilturner.aerialviews.models.enums.ProgressBarLocation
import com.neilturner.aerialviews.models.enums.ProgressBarType
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.services.InputStreamFetcher
import com.neilturner.aerialviews.ui.controls.ProgressBarEvent
import com.neilturner.aerialviews.ui.controls.ProgressState
import com.neilturner.aerialviews.ui.core.ImagePlayerHelper.buildGifDecoder
import com.neilturner.aerialviews.ui.core.ImagePlayerHelper.buildOkHttpClient
import com.neilturner.aerialviews.ui.helpers.BitmapHelper
import com.neilturner.aerialviews.utils.FirebaseHelper
import com.neilturner.aerialviews.utils.filename
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import me.kosert.flowbus.GlobalBus
import timber.log.Timber
import java.io.BufferedInputStream
import java.io.InputStream
import java.io.PushbackInputStream
import kotlin.time.Duration.Companion.milliseconds

class ImagePlayerView : FrameLayout {
    constructor(context: Context) : super(context)
    constructor(context: Context, attrs: AttributeSet?) : super(context, attrs)
    constructor(context: Context, attrs: AttributeSet?, defStyleAttr: Int) : super(context, attrs, defStyleAttr)

    private var listener: OnImagePlayerEventListener? = null
    private var finishedRunnable = Runnable { listener?.onImageFinished() }
    private var errorRunnable = Runnable { listener?.onImageError() }

    private val ioJob = SupervisorJob()
    private val mainJob = SupervisorJob()
    private val ioScope = CoroutineScope(Dispatchers.IO + ioJob)
    private val mainScope = CoroutineScope(Dispatchers.Main + mainJob)

    private var pausedTimestamp: Long = 0
    private var timerStartedAtMs: Long = 0
    private var pausedBeforePrepared: Boolean = false
    private var totalDuration: Long = 0
    private var remainingDuration: Long = 0
    private var loadJob: Job? = null
    private var currentDisposable: Disposable? = null

    @Volatile
    private var activeRequestToken: Long = 0L

    /**
     * Two-token sync gate: ensures [runSetupFinishedRunnable] fires only after *both*
     * the foreground image load (Coil onSuccess) and the background blur (potentially
     * async on pre-S devices) have completed for the same image request.
     *
     * - [backgroundReadyToken] is set by [markBackgroundReady] when [BackgroundBlurHelper]
     *   reports its background job is done.
     * - [pendingSetupToken] is set by [setupFinishedRunnable] when the foreground load
     *   finishes but the background isn't ready yet.
     * - [runSetupFinishedRunnable] fires when both tokens agree on the same value.
     */
    private var backgroundReadyToken: Long = -1
    private var pendingSetupToken: Long = -1

    private val foregroundImageView =
        AppCompatImageView(context).apply {
            layoutParams = LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT)
        }
    private val backgroundImageView =
        AppCompatImageView(context).apply {
            layoutParams = LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT)
            scaleType = ImageView.ScaleType.CENTER_CROP
            visibility = GONE
        }
    private val progressBar =
        GeneralPrefs.progressBarLocation != ProgressBarLocation.DISABLED &&
            GeneralPrefs.progressBarType != ProgressBarType.VIDEOS

    private val blurHelper =
        BackgroundBlurHelper(
            backgroundImageView = backgroundImageView,
            ioScope = ioScope,
            mainScope = mainScope,
            resolveTargetSize = ::resolveTargetSize,
            onReady = ::markBackgroundReady,
        )

    init {
        addView(backgroundImageView)
        addView(foregroundImageView)
    }

    fun release() {
        activeRequestToken++
        loadJob?.cancel()
        loadJob = null
        currentDisposable?.dispose()
        currentDisposable = null
        setForegroundDrawable(null)
        blurHelper.cancel()
        imageLoader.shutdown()
        ioJob.cancel()
        mainJob.cancel()
        removeCallbacks(finishedRunnable)
        removeCallbacks(errorRunnable)
        listener = null
    }

    private val imageLoader =
        ImageLoader
            .Builder(context)
            // Don't use caching at all
            // Might add options for this in future?
            .memoryCache(null)
            .diskCache(null)
            // .logger(logger)
            .components {
                add(OkHttpNetworkFetcherFactory(buildOkHttpClient()))
                add(InputStreamFetcher.Factory())
                add(buildGifDecoder())
            }.build()

    fun setImage(media: AerialMedia) {
        val requestToken = ++activeRequestToken
        loadJob?.cancel()
        currentDisposable?.dispose()
        currentDisposable = null
        pausedTimestamp = 0
        timerStartedAtMs = 0
        pausedBeforePrepared = false
        totalDuration = 0
        remainingDuration = 0
        loadJob =
            ioScope.launch {
                val baseStream = ImagePlayerHelper.streamFromMedia(context, media)
                if (!isActive || activeRequestToken != requestToken) {
                    runCatching { baseStream?.close() }
                    return@launch
                }
                if (baseStream == null) {
                    loadImage(media, stripCredentialsForCoil(media), requestToken)
                    return@launch
                }

                if (
                    (media.source == AerialMediaSource.IMMICH) ||
                    (media.source == AerialMediaSource.NCMEMORIES)
                ) {
                    loadImage(media, baseStream, requestToken)
                    return@launch
                }

                val totalStartTime = System.currentTimeMillis()
                val stream =
                    PushbackInputStream(
                        BufferedInputStream(baseStream, STREAM_BUFFER_SIZE),
                        BitmapHelper.HEADER_BUFFER_SIZE,
                    )

                try {
                    val headerBytes = ByteArray(BitmapHelper.HEADER_BUFFER_SIZE)
                    val headerLength = readUpTo(stream, headerBytes, headerBytes.size)
                    if (!isActive || activeRequestToken != requestToken) {
                        stream.close()
                        return@launch
                    }
                    if (headerLength <= 0) {
                        stream.close()
                        loadImage(media, stripCredentialsForCoil(media), requestToken)
                        return@launch
                    }
                    stream.unread(headerBytes, 0, headerLength)

                    val exifMetadata = BitmapHelper.extractExifMetadataFromHeader(headerBytes, headerLength)

                    if (media.source != AerialMediaSource.IMMICH) {
                        media.metadata.exif.date = exifMetadata.date
                        media.metadata.exif.offset = exifMetadata.offset
                        media.metadata.exif.latitude = exifMetadata.latitude
                        media.metadata.exif.longitude = exifMetadata.longitude
                        media.metadata.exif.description = exifMetadata.description
                    }

                    Timber.d(
                        "ImagePlayerView: Extracted EXIF in ${System.currentTimeMillis() - totalStartTime}ms...",
                    )

                    if (!isActive || activeRequestToken != requestToken) {
                        stream.close()
                        return@launch
                    }
                    loadImage(media, stream, requestToken)
                } catch (e: CancellationException) {
                    runCatching { stream.close() }
                    throw e
                } catch (e: TransportException) {
                    Timber.e(e, "SMB transport dropped while reading image header")
                    runCatching { stream.close() }
                    if (activeRequestToken == requestToken) onPlayerError()
                } catch (e: SMBRuntimeException) {
                    Timber.e(e, "SMB runtime error while reading image header")
                    runCatching { stream.close() }
                    if (activeRequestToken == requestToken) onPlayerError()
                } catch (e: Exception) {
                    Timber.e(e, "Unexpected error reading image stream")
                    runCatching { stream.close() }
                    if (activeRequestToken == requestToken) onPlayerError()
                }
            }
    }

    private fun loadImage(
        media: AerialMedia,
        data: Any?,
        requestToken: Long,
    ) {
        if (activeRequestToken != requestToken) {
            if (data is InputStream) runCatching { data.close() }
            return
        }
        // Errors from the actual async network/disk load are delivered via onError, not here.
        try {
            val (targetWidth, targetHeight) = resolveTargetSize()
            val request =
                ImageRequest
                    .Builder(context)
                    .data(data)
                    .size(targetWidth, targetHeight)
                    // The pre-S blurred background is a CPU bitmap operation. Coil hardware
                    // bitmaps cannot be drawn into the software canvas used by Drawable.toBitmap().
                    .allowHardware(Build.VERSION.SDK_INT >= Build.VERSION_CODES.S || !GeneralPrefs.photoBackgroundBlurEnabled)
                    .target(
                        onStart = {
                            // resetImageTransforms()
                        },
                        onSuccess = { image ->
                            if (activeRequestToken != requestToken) return@target
                            val drawable = image.asDrawable(resources)
                            blurHelper.update(drawable.takeIf { shouldShowBlurBackground(media, it) })
                            setForegroundDrawable(drawable)
                        },
                    ).listener(
                        onSuccess = { _, result ->
                            if (activeRequestToken != requestToken) return@listener
                            setScaleMode(result.image.width, result.image.height)
                            setupFinishedRunnable()
                        },
                        onError = { _, result ->
                            if (activeRequestToken != requestToken) return@listener
                            handleImageError(result.throwable)
                        },
                    ).build()
            val disposable = imageLoader.enqueue(request)
            if (activeRequestToken != requestToken) {
                disposable.dispose()
            } else {
                currentDisposable = disposable
            }
        } catch (ex: Exception) {
            Timber.e(ex, "Exception while trying to load image: ${ex.message}")

            if (data is InputStream) {
                try {
                    data.close()
                } catch (_: Exception) {
                    // ignore
                }
            }

            if (activeRequestToken == requestToken) {
                listener?.onImageError()
            }
        }
    }

    private fun readUpTo(
        stream: InputStream,
        buffer: ByteArray,
        maxBytes: Int,
    ): Int {
        var total = 0
        val limit = minOf(maxBytes, buffer.size)
        while (total < limit) {
            val read = stream.read(buffer, total, limit - total)
            if (read <= 0) break
            total += read
        }
        return total
    }

    private fun setForegroundDrawable(drawable: Drawable?) {
        (foregroundImageView.drawable as? Animatable)?.stop()
        foregroundImageView.setImageDrawable(drawable)
        (drawable as? Animatable)?.start()
    }

    private fun shouldSkipBlurBackground(
        media: AerialMedia,
        drawable: Drawable,
    ): Boolean = media.uri.filename.endsWith(".gif", ignoreCase = true) || drawable is Animatable

    private fun shouldShowBlurBackground(
        media: AerialMedia,
        drawable: Drawable,
    ): Boolean {
        if (shouldSkipBlurBackground(media, drawable)) {
            return false
        }

        val imageWidth = drawable.intrinsicWidth
        val imageHeight = drawable.intrinsicHeight
        if (imageWidth <= 0 || imageHeight <= 0) {
            return false
        }

        val (containerWidth, containerHeight) = resolveTargetSize()
        if (containerWidth <= 0 || containerHeight <= 0) {
            return false
        }

        val scale =
            minOf(
                containerWidth.toFloat() / imageWidth.toFloat(),
                containerHeight.toFloat() / imageHeight.toFloat(),
            )
        val displayedWidth = imageWidth * scale
        val displayedHeight = imageHeight * scale
        val epsilon = 0.5f

        return displayedWidth < containerWidth - epsilon || displayedHeight < containerHeight - epsilon
    }

    private fun stripCredentialsForCoil(media: AerialMedia): Uri {
        if (media.source != AerialMediaSource.WEBDAV) {
            return media.uri
        }
        return ImagePlayerHelper.stripUserinfoFromUri(media.uri)
    }

    companion object {
        private const val STREAM_BUFFER_SIZE = 64 * 1024 // 64KB - helps reduce network round-trips
    }

    private fun resolveTargetSize(): Pair<Int, Int> {
        val width = if (this.width > 0) this.width else resources.displayMetrics.widthPixels
        val height = if (this.height > 0) this.height else resources.displayMetrics.heightPixels
        return Pair(width, height)
    }

    private fun handleImageError(throwable: Throwable) {
        Timber.e(throwable, "Exception while loading image: ${throwable.message}")
        FirebaseHelper.crashlyticsException(throwable)

        onPlayerError()
    }

    fun stop() {
        activeRequestToken++
        loadJob?.cancel()
        loadJob = null
        currentDisposable?.dispose()
        currentDisposable = null
        removeCallbacks(finishedRunnable)
        setForegroundDrawable(null)
        pausedTimestamp = 0
        timerStartedAtMs = 0
        pausedBeforePrepared = false
        totalDuration = 0
        remainingDuration = 0
        blurHelper.cancel()
    }

    fun pauseTimer() {
        if (pausedTimestamp > 0L) return
        val now = System.currentTimeMillis()
        pausedTimestamp = now
        removeCallbacks(finishedRunnable)
        if (timerStartedAtMs > 0L) {
            val elapsed = (now - timerStartedAtMs).coerceAtLeast(0L)
            remainingDuration = maxOf(0L, remainingDuration - elapsed)
            timerStartedAtMs = 0L
        } else {
            pausedBeforePrepared = true
        }
    }

    fun resumeTimer(
        @Suppress("UNUSED_PARAMETER") pauseDuration: Long = 0L,
    ) {
        if (pausedTimestamp == 0L) return
        pausedTimestamp = 0L
        if (pausedBeforePrepared && totalDuration == 0L) {
            return
        }
        pausedBeforePrepared = false
        if (remainingDuration > 0L) {
            timerStartedAtMs = System.currentTimeMillis()
            postDelayed(finishedRunnable, remainingDuration)
        } else {
            // If viewing time had already elapsed, finish immediately
            listener?.onImageFinished()
        }
    }

    private fun setScaleMode(
        width: Int,
        height: Int,
    ) {
        foregroundImageView.scaleType = resolveForegroundScaleType(width, height)
    }

    private fun resolveForegroundScaleType(
        width: Int,
        height: Int,
    ): ImageView.ScaleType {
        val aspect = AspectRatio.fromDimensions(width, height)
        Timber.i("Aspect ratio: $aspect")
        return when (aspect) {
            AspectRatio.SQUARE, AspectRatio.PORTRAIT -> getScaleType(GeneralPrefs.photoScalePortrait)
            AspectRatio.LANDSCAPE -> getScaleType(GeneralPrefs.photoScaleLandscape)
        }
    }

    private fun getScaleType(scale: PhotoScale?): ImageView.ScaleType =
        try {
            ImageView.ScaleType.valueOf(scale.toString())
        } catch (e: Exception) {
            Timber.e(e)
            ImageView.ScaleType.valueOf(PhotoScale.CENTER_CROP.toString())
        }

    private fun setupFinishedRunnable() {
        removeCallbacks(finishedRunnable)
        val token = blurHelper.currentToken
        if (backgroundReadyToken == token) {
            runSetupFinishedRunnable()
        } else {
            pendingSetupToken = token
        }
    }

    private fun runSetupFinishedRunnable() {
        listener?.onImagePrepared()

        val duration = GeneralPrefs.slideshowSpeed.toLong() * 1000
        val fadeDuration = GeneralPrefs.mediaFadeOutDuration.toLong()
        val durationMinusFade = (duration - fadeDuration).coerceAtLeast(0L)

        totalDuration = duration
        remainingDuration = durationMinusFade

        Timber.i("Delay: ${durationMinusFade.milliseconds}")
        if (progressBar) {
            GlobalBus.post(ProgressBarEvent(ProgressState.START, 0, duration))
            if (pausedTimestamp > 0L) {
                GlobalBus.post(ProgressBarEvent(ProgressState.PAUSE))
            }
        }
        if (pausedTimestamp == 0L) {
            pausedBeforePrepared = false
            timerStartedAtMs = System.currentTimeMillis()
            postDelayed(finishedRunnable, durationMinusFade)
        }
    }

    private fun markBackgroundReady(token: Long) {
        backgroundReadyToken = token
        if (pendingSetupToken == token) {
            pendingSetupToken = -1
            runSetupFinishedRunnable()
        }
    }

    private fun onPlayerError() {
        removeCallbacks(finishedRunnable)
        // Notify immediately; the single error backoff is applied by
        // ScreenController.handleError(). Delaying here too would double it.
        post(errorRunnable)
    }

    fun setOnPlayerListener(listener: ScreenController) {
        this.listener = listener
    }

    interface OnImagePlayerEventListener {
        fun onImageFinished()

        fun onImageError()

        fun onImagePrepared()
    }
}
