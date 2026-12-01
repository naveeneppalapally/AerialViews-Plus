package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import com.neilturner.aerialviews.models.enums.ProviderSourceType
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.MediaProvider
import com.neilturner.aerialviews.providers.ProviderFetchResult
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import kotlinx.coroutines.CancellationException
import timber.log.Timber

// Cloud-discovered IDs/bounds are resolved on demand. No device-side search bootstrap.
class YouTubeMediaProvider private constructor(
    context: Context,
    private val enabledOverride: (() -> Boolean)?,
    private val settingsHashOverride: (() -> String)?,
    private val playlistLoader: (suspend () -> List<AerialMedia>)?,
    private val unavailableMessageLoader: (suspend () -> String)?,
) : MediaProvider(context) {
    constructor(context: Context) : this(context, null, null, null, null)

    override val type = ProviderSourceType.REMOTE
    override val enabled: Boolean get() = enabledOverride?.invoke() ?: YouTubeVideoPrefs.enabled

    override fun settingsHash(): String = settingsHashOverride?.invoke() ?: (YouTubeVideoPrefs.settingsHash() + "|youtube-catalog-v1")

    override suspend fun fetch(): ProviderFetchResult {
        YouTubeThrottling.unavailableReason()?.let { reason ->
            Timber.w("Skipping YouTube catalog fetch while unavailable: %s", reason)
            return ProviderFetchResult.Error(reason)
        }

        val rawMedia =
            try {
                playlistLoader?.invoke() ?: CuratedRepository.get(context).playlist()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (exception: Exception) {
                Timber.w(exception, "Failed to load YouTube catalog playlist")
                return ProviderFetchResult.Error(
                    exception.message?.takeIf { it.isNotBlank() }
                        ?: "YouTube catalog could not be loaded.",
                )
            }

        if (rawMedia.isEmpty()) {
            val message =
                runCatching {
                    unavailableMessageLoader?.invoke() ?: CuratedRepository.get(context).unavailableMessage()
                }.getOrDefault("YouTube catalog unavailable.")
            return ProviderFetchResult.Error(message)
        }

        val availableMedia =
            rawMedia.filterNot { item ->
                YouTubeThrottling.isVideoSuppressed(item.uri.toString()) ||
                    YouTubeThrottling.isVideoSuppressed(
                        item.metadata.exif.description
                            .orEmpty(),
                    )
            }

        if (availableMedia.isEmpty()) {
            return ProviderFetchResult.Error(
                "All available YouTube catalog videos are temporarily suppressed after recent extraction failures.",
            )
        }

        if (availableMedia.size < rawMedia.size) {
            Timber.i(
                "Filtered %d temporarily suppressed YouTube video(s); %d remain",
                rawMedia.size - availableMedia.size,
                availableMedia.size,
            )
        }

        return ProviderFetchResult.Success(availableMedia, "${availableMedia.size} unseen catalog segments")
    }

    override suspend fun fetchMetadata(media: List<AerialMedia>): List<AerialMedia> = media

    internal companion object {
        internal fun forTest(
            context: Context,
            enabled: () -> Boolean = { true },
            settingsHash: () -> String = { "test" },
            playlistLoader: suspend () -> List<AerialMedia>,
            unavailableMessageLoader: suspend () -> String = { "YouTube catalog unavailable." },
        ): YouTubeMediaProvider =
            YouTubeMediaProvider(
                context = context,
                enabledOverride = enabled,
                settingsHashOverride = settingsHash,
                playlistLoader = playlistLoader,
                unavailableMessageLoader = unavailableMessageLoader,
            )
    }
}
