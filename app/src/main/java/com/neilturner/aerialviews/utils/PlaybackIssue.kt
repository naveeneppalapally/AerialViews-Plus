package com.neilturner.aerialviews.utils

import kotlinx.coroutines.CancellationException

// No free text, IDs, media locations, exception causes or persistent Crashlytics keys.
internal enum class PlaybackIssue {
    SCREENSAVER_EMPTY_START,
    SCREENSAVER_LOADING_60S,
    YOUTUBE_RESOLUTION,
    PROJECTIVY_YOUTUBE_RESOLUTION,
    PROJECTIVY_NO_WALLPAPER,
    PROJECTIVY_MANIFEST_UNAVAILABLE,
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
    ;

    fun report() = reports.record(this)

    fun reportDecoder(codec: VideoCodec) = reports.record(this, codec)

    companion object {
        private val reports = IssueReporter(System::nanoTime, FirebaseHelper::recordPlaybackIssue)
    }
}

internal class PlaybackDiagnostic(
    val issue: PlaybackIssue,
    val codec: VideoCodec?,
    val totals: PlaybackTotals = PlaybackMetrics.process.totals,
) : Exception(issue.name)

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

    fun record(
        issue: PlaybackIssue,
        codec: VideoCodec? = null,
    ) {
        val key = issue to if (issue == PlaybackIssue.DECODER_FAILURE) (codec ?: VideoCodec.OTHER) else null
        synchronized(last) {
            val now = nowNs()
            val previous = last[key]
            if (previous != null && now - previous < 3_600_000_000_000L) return
            last[key] = now
        }
        // A missing or uninitialized reporting SDK must never interfere with fallback.
        try {
            send(PlaybackFailures.create(issue, codec))
        } catch (_: Exception) {
            // Best effort only.
        }
    }
}

internal suspend fun <T> resolveYouTube(
    report: () -> Unit = PlaybackIssue.YOUTUBE_RESOLUTION::report,
    resolve: suspend () -> T,
): T =
    try {
        resolve()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (failure: Exception) {
        report()
        throw failure
    }
