package com.neilturner.aerialviews.testing

import android.content.Context
import android.content.Context.MODE_PRIVATE
import android.content.SharedPreferences
import androidx.core.content.edit
import com.neilturner.aerialviews.providers.youtube.StreamExtractor
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheEntity
import com.neilturner.aerialviews.providers.youtube.YouTubeDashSpecCodec
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls
import com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.services.projectivy.ProjectivyWallpaperSession
import com.neilturner.aerialviews.youtube.core.YouTubeRequestConfig
import kotlinx.coroutines.runBlocking
import java.util.concurrent.ConcurrentLinkedQueue

object YouTubeInstrumentationFixtures {
    private const val KEY_SOURCE_MODE = "source_mode"
    private const val SOURCE_MODE_YOUTUBE = "youtube"
    private const val KEY_SHUFFLE_VIDEOS = "shuffle_videos"
    private const val KEY_QUALITY_INITIALIZED = "yt_quality_initialized"
    private const val KEY_QUALITY_USER_SELECTED = "yt_quality_user_selected"

    private const val KEY_APPLE_ENABLED = "apple_videos_enabled"
    private const val KEY_AMAZON_ENABLED = "amazon_videos_enabled"
    private const val KEY_COMM1_ENABLED = "comm1_videos_enabled"
    private const val KEY_COMM2_ENABLED = "comm2_videos_enabled"
    private const val KEY_LOCAL_ENABLED = "local_videos_enabled"
    private const val KEY_SAMBA_ENABLED = "samba_videos_enabled"
    private const val KEY_SAMBA2_ENABLED = "samba_videos2_enabled"
    private const val KEY_WEBDAV_ENABLED = "webdav_media_enabled"
    private const val KEY_WEBDAV2_ENABLED = "webdav_media2_enabled"
    private const val KEY_IMMICH_ENABLED = "immich_media_enabled"
    private const val KEY_CUSTOM_ENABLED = "custom_media_enabled"

    private const val KEY_PROJECTIVY_SHARED_PROVIDERS = "projectivy_shared_providers"
    private const val KEY_PROJECTIVY_SHUFFLE_VIDEOS = "projectivy_shuffle_videos"

    private const val PROJECTIVY_STREAM_HOST = "rr1---sn.example.googlevideo.com"
    private const val PLAYABLE_STREAM_URL =
        "http://10.0.2.2:18080/BigBuckBunny.mp4"

    fun resetAppState(
        context: Context,
        database: YouTubeCacheDatabase,
        prefs: SharedPreferences,
    ) {
        ProjectivyWallpaperSession.resetForTest(context)
        YouTubeFeature.resetTestState()
        // Projectivy may prewarm a wallpaper as a previous test ends. An unmapped ID must not
        // fall back to the real extractor, even between tests.
        installProjectivyStreamFixtures(emptyMap())
        YouTubeThrottling.clearForTest()
        com.neilturner.aerialviews.ui.core.YouTubeRecoveryPolicy
            .setRetryDelayOverrideForTest(null)
        runBlocking { database.clearAllTables() }
        prefs.edit(commit = true) {
            clear()
        }
        appPrefs(context).edit(commit = true) {
            clear()
        }
    }

    fun configureYouTubeOnlyPlayback(
        context: Context,
        prefs: SharedPreferences,
        quality: String = "1080p",
    ) {
        val appPrefs = appPrefs(context)
        prefs.edit {
            putString(KEY_SOURCE_MODE, SOURCE_MODE_YOUTUBE)
            putBoolean(KEY_SHUFFLE_VIDEOS, false)
            putStringSet(YouTubeSourceRepository.KEY_APPROVED_THEMES, com.neilturner.aerialviews.providers.curated.FootagePolicy.themes)

            putBoolean(KEY_APPLE_ENABLED, false)
            putBoolean(KEY_AMAZON_ENABLED, false)
            putBoolean(KEY_COMM1_ENABLED, false)
            putBoolean(KEY_COMM2_ENABLED, false)
            putBoolean(KEY_LOCAL_ENABLED, false)
            putBoolean(KEY_SAMBA_ENABLED, false)
            putBoolean(KEY_SAMBA2_ENABLED, false)
            putBoolean(KEY_WEBDAV_ENABLED, false)
            putBoolean(KEY_WEBDAV2_ENABLED, false)
            putBoolean(KEY_IMMICH_ENABLED, false)
            putBoolean(KEY_CUSTOM_ENABLED, false)

            putBoolean(YouTubeSourceRepository.KEY_ENABLED, true)
            putBoolean(YouTubeSourceRepository.KEY_SHUFFLE, false)
            putString(YouTubeSourceRepository.KEY_QUALITY, quality)
            putString(YouTubeSourceRepository.KEY_MIX_WEIGHT, YouTubeSourceRepository.DEFAULT_MIX_WEIGHT)
            putBoolean(KEY_QUALITY_INITIALIZED, true)
            putBoolean(KEY_QUALITY_USER_SELECTED, true)
            putBoolean("yt_first_launch", false)
            putInt("yt_first_launch_index", 0)
            putString(YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE, currentStreamQualitySignature(quality))
        }

        appPrefs.edit {
            putString(KEY_SOURCE_MODE, SOURCE_MODE_YOUTUBE)
            putBoolean(KEY_SHUFFLE_VIDEOS, false)
            putStringSet(YouTubeSourceRepository.KEY_APPROVED_THEMES, com.neilturner.aerialviews.providers.curated.FootagePolicy.themes)

            putBoolean(YouTubeSourceRepository.KEY_ENABLED, true)
            putBoolean(YouTubeSourceRepository.KEY_SHUFFLE, false)
            putString(YouTubeSourceRepository.KEY_QUALITY, quality)
            putString(YouTubeSourceRepository.KEY_MIX_WEIGHT, YouTubeSourceRepository.DEFAULT_MIX_WEIGHT)
            putBoolean(KEY_QUALITY_INITIALIZED, true)
            putBoolean(KEY_QUALITY_USER_SELECTED, true)
            putBoolean("yt_first_launch", false)
            putInt("yt_first_launch_index", 0)
            putString(YouTubeSourceRepository.KEY_STREAM_QUALITY_SIGNATURE, currentStreamQualitySignature(quality))

            putBoolean(KEY_APPLE_ENABLED, false)
            putBoolean(KEY_AMAZON_ENABLED, false)
            putBoolean(KEY_COMM1_ENABLED, false)
            putBoolean(KEY_COMM2_ENABLED, false)
            putBoolean(KEY_LOCAL_ENABLED, false)
            putBoolean(KEY_SAMBA_ENABLED, false)
            putBoolean(KEY_SAMBA2_ENABLED, false)
            putBoolean(KEY_WEBDAV_ENABLED, false)
            putBoolean(KEY_WEBDAV2_ENABLED, false)
            putBoolean(KEY_IMMICH_ENABLED, false)
            putBoolean(KEY_CUSTOM_ENABLED, false)
        }
    }

    fun configureProjectivyForYouTubeOnly(
        context: Context,
        prefs: SharedPreferences,
        quality: String = "1080p",
    ) {
        configureYouTubeOnlyPlayback(
            context = context,
            prefs = prefs,
            quality = quality,
        )
        prefs.edit {
            putStringSet(KEY_PROJECTIVY_SHARED_PROVIDERS, setOf("youtube"))
            putBoolean(KEY_PROJECTIVY_SHUFFLE_VIDEOS, false)
        }
        appPrefs(context).edit {
            putStringSet(KEY_PROJECTIVY_SHARED_PROVIDERS, setOf("youtube"))
            putBoolean(KEY_PROJECTIVY_SHUFFLE_VIDEOS, false)
        }
    }

    fun seedPlayableYouTubeCache(
        database: YouTubeCacheDatabase,
        entryCount: Int,
    ) {
        val now = System.currentTimeMillis()
        runBlocking {
            database.youtubeCacheDao().insertAll(
                (1..entryCount).map { index ->
                    val paddedIndex = index.toString().padStart(3, '0')
                    val videoId = "playable$paddedIndex"
                    require(YouTubeRequestConfig.isValidVideoId(videoId))
                    YouTubeCacheEntity(
                        videoId = videoId,
                        videoPageUrl = "https://www.youtube.com/watch?v=$videoId",
                        streamUrl = "$PLAYABLE_STREAM_URL#video=$videoId",
                        title = "Playable YouTube Video $paddedIndex",
                        uploaderName = "playable-channel-$paddedIndex",
                        durationSeconds = 30,
                        categoryKey = "nature",
                        streamUrlExpiresAt = now + 86_400_000L,
                        searchCachedAt = now,
                        searchQuery = "4K aerial nature ambient",
                        isBad = false,
                        lastPlayedAt = 0L,
                    )
                },
            )
        }
    }

    fun seedProjectivyYouTubeCache(
        database: YouTubeCacheDatabase,
        entryCount: Int,
        itag: Int = 37,
        qualityLabel: String = "1080p",
        videoIdPrefix: String = "project",
        dashMetadataJson: String = "",
    ) {
        val now = System.currentTimeMillis()
        val sanitizedPrefix = videoIdPrefix.trim().ifBlank { "project" }
        val resolvedDashJson =
            dashMetadataJson.ifBlank {
                if (qualityLabel == "2160p" || itag == 266) {
                    defaultDashSpecJson(width = 3840, height = 2160, itag = itag)
                } else {
                    ""
                }
            }
        val entries =
            (1..entryCount).map { index ->
                val paddedIndex = index.toString().padStart(4, '0')
                val videoId = "$sanitizedPrefix$paddedIndex"
                require(YouTubeRequestConfig.isValidVideoId(videoId))
                YouTubeCacheEntity(
                    videoId = videoId,
                    videoPageUrl = "https://www.youtube.com/watch?v=$videoId",
                    streamUrl = "https://$PROJECTIVY_STREAM_HOST/videoplayback?id=$videoId.mp4&itag=$itag&quality_label=$qualityLabel",
                    title = "Ambient Projectivy Video $paddedIndex",
                    uploaderName = "$sanitizedPrefix-channel-$paddedIndex",
                    durationSeconds = 600,
                    categoryKey = "nature",
                    streamUrlExpiresAt = now + 86_400_000L,
                    searchCachedAt = now,
                    searchQuery = "4K ambient nature $sanitizedPrefix",
                    isBad = false,
                    lastPlayedAt = 0L,
                    dashMetadataJson = resolvedDashJson,
                )
            }
        // Cache expiry or a settings change can trigger resolution; serve the same deterministic
        // metadata rather than bypassing the real cache and selection path or using NewPipe.
        installProjectivyStreamFixtures(
            entries.associate { entry ->
                entry.videoId to
                    YouTubePlaybackUrls(
                        videoUrl = entry.streamUrl,
                        dashMediaSpec = YouTubeDashSpecCodec.decodeOrNull(entry.dashMetadataJson),
                    )
            },
        )
        runBlocking { database.youtubeCacheDao().insertAll(entries) }
    }

    fun installProjectivyStreamFixtures(fixtures: Map<String, YouTubePlaybackUrls>): Collection<String> {
        val requestedIds = ConcurrentLinkedQueue<String>()
        YouTubeFeature.testStreamExtractorOverride =
            object : StreamExtractor {
                override suspend fun extractPlaybackStreams(
                    videoPageUrl: String,
                    preferredQuality: String,
                    preferVideoOnly: Boolean,
                    allowAdaptiveManifests: Boolean,
                    preferAdaptiveManifests: Boolean,
                    preferManifests: Boolean,
                ): YouTubePlaybackUrls {
                    val id = requireNotNull(YouTubeRequestConfig.extractVideoId(videoPageUrl)) { "Malformed Projectivy fixture URL" }
                    requestedIds += id
                    return checkNotNull(fixtures[id]) { "No offline Projectivy fixture for $id" }
                }
            }
        return requestedIds
    }

    private fun defaultDashSpecJson(
        width: Int,
        height: Int,
        itag: Int,
    ): String {
        val spec =
            com.neilturner.aerialviews.providers.youtube.YouTubeDashMediaSpec(
                video =
                    com.neilturner.aerialviews.providers.youtube.YouTubeDashTrackSpec(
                        url = "https://$PROJECTIVY_STREAM_HOST/videoplayback?itag=$itag&mime=video%2Fwebm",
                        mimeType = "video/webm",
                        codecs = "vp9",
                        bandwidth = 12_000_000,
                        width = width,
                        height = height,
                        frameRate = 30,
                        initStart = 0,
                        initEnd = 200,
                        indexStart = 201,
                        indexEnd = 1200,
                    ),
                durationMs = 600_000L,
            )
        return com.neilturner.aerialviews.providers.youtube.YouTubeDashSpecCodec
            .encode(spec)
    }

    private fun currentStreamQualitySignature(quality: String): String =
        buildString {
            append(quality.trim().ifBlank { YouTubeSourceRepository.DEFAULT_QUALITY })
            append("|videoOnly=true|selector=v")
            append(YouTubeSourceRepository.STREAM_SELECTION_STRATEGY_VERSION)
        }

    private fun appPrefs(context: Context): SharedPreferences =
        context.getSharedPreferences("${context.packageName}_preferences", MODE_PRIVATE)
}
