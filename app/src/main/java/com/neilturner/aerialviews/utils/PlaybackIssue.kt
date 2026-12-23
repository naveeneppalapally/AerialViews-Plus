package com.neilturner.aerialviews.utils

import com.neilturner.aerialviews.BuildConfig
import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import kotlinx.coroutines.CancellationException
import java.util.Collections
import java.util.EnumMap

// No free text, IDs, media locations, exception causes or persistent Crashlytics keys.
internal enum class PlaybackIssue {
    SCREENSAVER_EMPTY_START,
    SCREENSAVER_LOADING_60S,
    YOUTUBE_RESOLUTION,
    PROJECTIVY_YOUTUBE_RESOLUTION,
    PROJECTIVY_NO_WALLPAPER,
    PROJECTIVY_MANIFEST_UNAVAILABLE,
    PROJECTIVY_DELIVERY,
    VIDEO_PREPARATION,
    VIDEO_PLAYBACK,
    DECODER_FAILURE,
    AUDIO_OUTPUT,
    SEPARATE_AUDIO_RETRY,
    MUSIC_PLAYBACK,
    MUSIC_ABANDONED,
    BUFFERING_30S,
    NO_FIRST_FRAME_15S,
    CATALOG_UPDATE,
    FROZEN_VIDEO,
    FAILURE_LOOP,
    EXCESSIVE_FRAME_DROPS,
    MEMORY_PRESSURE,
    STALE_CATALOG,
    QUALITY_DEGRADATION,
    QUALITY_OSCILLATION,
    ;

    fun report() = record(null, emptyArray())

    fun report(vararg fields: Pair<DiagnosticField, Enum<*>>) = record(null, fields)

    fun reportDecoder(
        codec: VideoCodec,
        vararg fields: Pair<DiagnosticField, Enum<*>>,
    ) = record(codec, fields)

    private fun record(
        codec: VideoCodec?,
        fields: Array<out Pair<DiagnosticField, Enum<*>>>,
    ) {
        val local = testReporter
        if (local != null) {
            local.reporter.record(this, codec, *fields)
        } else if (BuildConfig.DEBUG && FirebaseHelper.acceptsPlaybackIssues) {
            reports.record(this, codec, *fields) // Local log only.
        } else {
            // Claim the existing rate limit, snapshot counters and submit in the same permission
            // period. A stale callback must not spend the new period's first eligible occurrence.
            val period = PlaybackMetrics.reporting.reportingPeriod
            PlaybackMetrics.reporting.ifCurrent(period) { reports.record(this, codec, *fields) }
        }
    }

    internal val highPriority: Boolean
        get() =
            when (this) {
                SCREENSAVER_EMPTY_START, SCREENSAVER_LOADING_60S, YOUTUBE_RESOLUTION, PROJECTIVY_YOUTUBE_RESOLUTION,
                DECODER_FAILURE, VIDEO_PLAYBACK, FROZEN_VIDEO, FAILURE_LOOP, NO_FIRST_FRAME_15S,
                -> true

                else -> false
            }

    companion object {
        private val reports = IssueReporter(System::nanoTime, FirebaseHelper::recordPlaybackIssue)

        @Volatile
        private var testReporter: TestSink? = null

        private class TestSink(
            val reporter: IssueReporter,
            val period: PlaybackMetrics = PlaybackMetrics(),
        )

        internal val contextPeriod: PlaybackMetrics?
            get() = testReporter?.period ?: PlaybackMetrics.reporting.reportingPeriod

        internal fun ifCurrentPeriod(
            period: PlaybackMetrics?,
            record: () -> Unit,
        ) {
            if (period == null) return
            if (BuildConfig.DEBUG && testReporter != null) {
                synchronized(this) { if (testReporter?.period === period) record() }
            } else {
                PlaybackMetrics.reporting.ifCurrent(period, record)
            }
        }

        /** Debug instrumentation only: production call sites, isolated budget, no Firebase sink. */
        @Synchronized
        internal fun recordForTest(sink: (PlaybackDiagnostic) -> Unit): AutoCloseable {
            check(BuildConfig.DEBUG && testReporter == null)
            val installed = TestSink(IssueReporter(System::nanoTime, sink))
            testReporter = installed
            return AutoCloseable {
                synchronized(this) {
                    if (testReporter === installed) testReporter = null
                }
            }
        }
    }
}

// Values come only from reviewed source enums. Never serialize toString() or arbitrary strings.
internal interface DiagnosticValue

internal enum class DiagnosticField {
    REASON,
    STAGE,
    SURFACE,
    HTTP_STATUS,
    FALLBACK,
    RECOVERY,
    RETRY_COUNT,
    MEMORY_PRESSURE,
    RECOVERY_TIME,
    QUALITY_REQUEST,
    DISPLAY_HEIGHT,
    AVAILABLE_HEIGHT,
    INITIAL_HEIGHT,
    INPUT_HEIGHT,
    PREVIOUS_HEIGHT,
    LOWEST_HEIGHT,
    CODEC,
    VIDEO_BITRATE,
    BANDWIDTH,
    FRAME_RATE,
    DYNAMIC_RANGE,
    STREAM_TYPE,
    SELECTION_MODE,
    QUALITY_SWITCHES,
    DEGRADATION_DURATION,
    QUALITY_RECOVERY,
    STARTUP_DURATION,
    REBUFFER_COUNT,
    REBUFFER_TOTAL,
    REBUFFER_LONGEST,
    REBUFFER_RATIO,
    NETWORK_TRANSPORT,
    NETWORK_EVIDENCE,
}

internal class PlaybackDiagnostic(
    val issue: PlaybackIssue,
    val codec: VideoCodec?,
) : Exception(issue.name) {
    val period = PlaybackIssue.contextPeriod
    val totals = period?.totals ?: PlaybackTotals()
    var fields: Map<DiagnosticField, String> = emptyMap()
        private set

    internal fun withFields(input: Array<out Pair<DiagnosticField, Enum<*>>>): PlaybackDiagnostic {
        if (input.isNotEmpty()) {
            val values = EnumMap<DiagnosticField, String>(DiagnosticField::class.java)
            for ((field, value) in input) {
                if (value is DiagnosticValue || value is VideoCodec || value is YouTubeFailureCategory) {
                    values[field] = value.name
                }
            }
            fields = Collections.unmodifiableMap(values)
        }
        return this
    }
}

// Crashlytics uses stack frames to group non-fatals. Give each bounded failure
// its own real creation site and retain the caller stack for investigation.
private object PlaybackFailures {
    fun create(
        issue: PlaybackIssue,
        codec: VideoCodec?,
    ): PlaybackDiagnostic =
        when (issue) {
            PlaybackIssue.SCREENSAVER_EMPTY_START -> {
                screensaverEmptyStart()
            }

            PlaybackIssue.SCREENSAVER_LOADING_60S -> {
                screensaverLoading60S()
            }

            PlaybackIssue.YOUTUBE_RESOLUTION -> {
                youtubeResolution()
            }

            PlaybackIssue.PROJECTIVY_YOUTUBE_RESOLUTION -> {
                projectivyYoutubeResolution()
            }

            PlaybackIssue.PROJECTIVY_NO_WALLPAPER -> {
                projectivyNoWallpaper()
            }

            PlaybackIssue.PROJECTIVY_MANIFEST_UNAVAILABLE -> {
                projectivyManifestUnavailable()
            }

            PlaybackIssue.PROJECTIVY_DELIVERY -> {
                projectivyDelivery()
            }

            PlaybackIssue.QUALITY_DEGRADATION -> {
                qualityDegradation()
            }

            PlaybackIssue.QUALITY_OSCILLATION -> {
                qualityOscillation()
            }

            PlaybackIssue.VIDEO_PREPARATION -> {
                videoPreparation()
            }

            PlaybackIssue.VIDEO_PLAYBACK -> {
                videoPlayback()
            }

            PlaybackIssue.DECODER_FAILURE -> {
                when (codec ?: VideoCodec.OTHER) {
                    VideoCodec.AVC -> decoderAvc()
                    VideoCodec.HEVC -> decoderHevc()
                    VideoCodec.VP9 -> decoderVp9()
                    VideoCodec.AV1 -> decoderAv1()
                    VideoCodec.DOLBY_VISION -> decoderDolbyVision()
                    VideoCodec.OTHER -> decoderOther()
                }
            }

            PlaybackIssue.AUDIO_OUTPUT -> {
                audioOutput()
            }

            PlaybackIssue.SEPARATE_AUDIO_RETRY -> {
                separateAudioRetry()
            }

            PlaybackIssue.MUSIC_PLAYBACK -> {
                musicPlayback()
            }

            PlaybackIssue.MUSIC_ABANDONED -> {
                musicAbandoned()
            }

            PlaybackIssue.BUFFERING_30S -> {
                buffering30S()
            }

            PlaybackIssue.NO_FIRST_FRAME_15S -> {
                noFirstFrame15S()
            }

            PlaybackIssue.CATALOG_UPDATE -> {
                catalogUpdate()
            }

            PlaybackIssue.FROZEN_VIDEO -> {
                frozenVideo()
            }

            PlaybackIssue.FAILURE_LOOP -> {
                failureLoop()
            }

            PlaybackIssue.EXCESSIVE_FRAME_DROPS -> {
                excessiveFrameDrops()
            }

            PlaybackIssue.MEMORY_PRESSURE -> {
                memoryPressure()
            }

            PlaybackIssue.STALE_CATALOG -> {
                staleCatalog()
            }
        }

    private fun projectivyDelivery() = PlaybackDiagnostic(PlaybackIssue.PROJECTIVY_DELIVERY, null)

    private fun qualityDegradation() = PlaybackDiagnostic(PlaybackIssue.QUALITY_DEGRADATION, null)

    private fun qualityOscillation() = PlaybackDiagnostic(PlaybackIssue.QUALITY_OSCILLATION, null)

    private fun screensaverEmptyStart() = PlaybackDiagnostic(PlaybackIssue.SCREENSAVER_EMPTY_START, null)

    private fun screensaverLoading60S() = PlaybackDiagnostic(PlaybackIssue.SCREENSAVER_LOADING_60S, null)

    private fun youtubeResolution() = PlaybackDiagnostic(PlaybackIssue.YOUTUBE_RESOLUTION, null)

    private fun projectivyYoutubeResolution() = PlaybackDiagnostic(PlaybackIssue.PROJECTIVY_YOUTUBE_RESOLUTION, null)

    private fun projectivyNoWallpaper() = PlaybackDiagnostic(PlaybackIssue.PROJECTIVY_NO_WALLPAPER, null)

    private fun projectivyManifestUnavailable() = PlaybackDiagnostic(PlaybackIssue.PROJECTIVY_MANIFEST_UNAVAILABLE, null)

    private fun videoPreparation() = PlaybackDiagnostic(PlaybackIssue.VIDEO_PREPARATION, null)

    private fun videoPlayback() = PlaybackDiagnostic(PlaybackIssue.VIDEO_PLAYBACK, null)

    private fun decoderAvc() = PlaybackDiagnostic(PlaybackIssue.DECODER_FAILURE, VideoCodec.AVC)

    private fun decoderHevc() = PlaybackDiagnostic(PlaybackIssue.DECODER_FAILURE, VideoCodec.HEVC)

    private fun decoderVp9() = PlaybackDiagnostic(PlaybackIssue.DECODER_FAILURE, VideoCodec.VP9)

    private fun decoderAv1() = PlaybackDiagnostic(PlaybackIssue.DECODER_FAILURE, VideoCodec.AV1)

    private fun decoderDolbyVision() = PlaybackDiagnostic(PlaybackIssue.DECODER_FAILURE, VideoCodec.DOLBY_VISION)

    private fun decoderOther() = PlaybackDiagnostic(PlaybackIssue.DECODER_FAILURE, VideoCodec.OTHER)

    private fun audioOutput() = PlaybackDiagnostic(PlaybackIssue.AUDIO_OUTPUT, null)

    private fun separateAudioRetry() = PlaybackDiagnostic(PlaybackIssue.SEPARATE_AUDIO_RETRY, null)

    private fun musicPlayback() = PlaybackDiagnostic(PlaybackIssue.MUSIC_PLAYBACK, null)

    private fun musicAbandoned() = PlaybackDiagnostic(PlaybackIssue.MUSIC_ABANDONED, null)

    private fun buffering30S() = PlaybackDiagnostic(PlaybackIssue.BUFFERING_30S, null)

    private fun noFirstFrame15S() = PlaybackDiagnostic(PlaybackIssue.NO_FIRST_FRAME_15S, null)

    private fun catalogUpdate() = PlaybackDiagnostic(PlaybackIssue.CATALOG_UPDATE, null)

    private fun frozenVideo() = PlaybackDiagnostic(PlaybackIssue.FROZEN_VIDEO, null)

    private fun failureLoop() = PlaybackDiagnostic(PlaybackIssue.FAILURE_LOOP, null)

    private fun excessiveFrameDrops() = PlaybackDiagnostic(PlaybackIssue.EXCESSIVE_FRAME_DROPS, null)

    private fun memoryPressure() = PlaybackDiagnostic(PlaybackIssue.MEMORY_PRESSURE, null)

    private fun staleCatalog() = PlaybackDiagnostic(PlaybackIssue.STALE_CATALOG, null)
}

internal class IssueReporter(
    private val nowNs: () -> Long,
    private val send: (PlaybackDiagnostic) -> Unit,
) {
    private val last = mutableMapOf<Pair<PlaybackIssue, VideoCodec?>, Long>()

    private val mediumBurst = ArrayDeque<Long>(2)
    private var sent = 0
    private var mediumSent = 0

    fun record(
        issue: PlaybackIssue,
        codec: VideoCodec? = null,
        vararg fields: Pair<DiagnosticField, Enum<*>>,
    ) {
        val key = issue to if (issue == PlaybackIssue.DECODER_FAILURE) (codec ?: VideoCodec.OTHER) else null
        synchronized(last) {
            val now = nowNs()
            val previous = last[key]
            if (previous != null && now - previous < 3_600_000_000_000L) return
            // Crashlytics retains eight nonfatals per session. Reserve at least half for high priority.
            if (sent >= 8) return
            if (!issue.highPriority) {
                if (mediumSent >= 4) return
                while (mediumBurst.isNotEmpty() && now - mediumBurst.first() >= 60_000_000_000L) mediumBurst.removeFirst()
                if (mediumBurst.size >= 2) return
                mediumBurst.addLast(now)
                mediumSent++
            }
            sent++
            last[key] = now
        }
        // A missing or uninitialized reporting SDK must never interfere with fallback.
        try {
            send(PlaybackFailures.create(issue, codec).withFields(fields))
        } catch (_: Exception) {
            // Best effort only.
        }
    }
}

internal suspend fun <T> resolveYouTube(
    report: (() -> Unit)? = null,
    resolve: suspend () -> T,
): T =
    try {
        resolve()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (failure: Exception) {
        report?.invoke() ?: reportYouTubeFailure(PlaybackIssue.YOUTUBE_RESOLUTION, failure)
        throw failure
    }
