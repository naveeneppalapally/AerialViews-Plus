package com.neilturner.aerialviews.services.projectivy

import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test
import kotlin.random.Random

@DisplayName("Projectivy Wallpaper Planner Tests")
internal class ProjectivyWallpaperPlannerTest {
    private data class Candidate(
        val segId: String,
        val videoId: String,
    )

    @Test
    @DisplayName("Should prefer segment key over video ID while keeping video ID extractable")
    fun testHistoryKeyForMediaAndUri() {
        val segKey =
            ProjectivyWallpaperPlanner.historyKeyForMedia(
                rawUri = "https://www.youtube.com/watch?v=GElzEYZM-LM",
                approvedSegmentId = "yt_seg_1",
                youtubeVideoId = "GElzEYZM-LM",
            )
        assertEquals("seg:yt_seg_1", segKey)

        val uri = "https://rr3---sn-gwpa.googlevideo.com/videoplayback?id=123#t=30,363&yt=GElzEYZM-LM&seg=yt_seg_1"
        assertEquals("seg:yt_seg_1", ProjectivyWallpaperPlanner.historyKeyForUri(uri))
        assertEquals("GElzEYZM-LM", ProjectivyWallpaperPlanner.extractYouTubeVideoId(uri))
    }

    @Test
    @DisplayName("Should rank unseen segment + unseen video ahead of unseen segment on seen video and seen segments")
    fun testPrioritizeCandidatesPrefersUnseenVideoAndSegment() {
        val cSeenBoth = Candidate("seg_1", "vidA")
        val cUnseenSegSeenVid = Candidate("seg_2", "vidA")
        val cUnseenBoth = Candidate("seg_3", "vidB")

        val (ordered, _) =
            ProjectivyWallpaperPlanner.prioritizeCandidates(
                candidates = listOf(cSeenBoth, cUnseenSegSeenVid, cUnseenBoth),
                historyKeySelector = { "seg:${it.segId}" },
                videoIdSelector = { it.videoId },
                recentHistoryOrder = mapOf("seg:seg_1" to 0),
                recentVideoOrder = mapOf("vidA" to 0),
                rotationCursor = 0,
            )

        assertEquals(listOf(cUnseenBoth, cUnseenSegSeenVid, cSeenBoth), ordered)
    }

    @Test
    @DisplayName("Should rotate seen candidates when everything was served")
    fun testPrioritizeCandidatesRotatesWhenAllSeen() {
        val a = Candidate("seg_a", "vidA")
        val b = Candidate("seg_b", "vidB")
        val c = Candidate("seg_c", "vidC")

        val (ordered, nextCursor) =
            ProjectivyWallpaperPlanner.prioritizeCandidates(
                candidates = listOf(c, a, b),
                historyKeySelector = { "seg:${it.segId}" },
                videoIdSelector = { it.videoId },
                recentHistoryOrder = mapOf("seg:seg_a" to 0, "seg:seg_b" to 1, "seg:seg_c" to 2),
                recentVideoOrder = mapOf("vidA" to 0, "vidB" to 1, "vidC" to 2),
                rotationCursor = 1,
            )

        assertEquals(listOf(b, c, a), ordered)
        assertEquals(2, nextCursor)
    }

    @Test
    @DisplayName("Should advance shallow curated start timestamps past channel intros and put t= first")
    fun testIntroSkipAndTimeFragmentFormatting() {
        val timeFragment =
            ProjectivyWallpaperPlanner.buildTimeFragment(
                approvedSegmentId = "yt_seg_intro",
                approvedStartMs = 5_000L,
                approvedEndMs = 363_000L,
                knownDurationSeconds = 363L,
                playbackLengthMode = "segment",
                playbackMaxMinutes = 8,
            )
        assertEquals("t=30,363", timeFragment)

        val uri =
            ProjectivyWallpaperPlanner.buildWallpaperUri(
                rawUri = "https://rr3---sn-gwpa.googlevideo.com/videoplayback?itag=315",
                isYouTubeVideo = true,
                timeFragment = timeFragment,
                youtubeVideoId = "GElzEYZM-LM",
                approvedSegmentId = "yt_seg_intro",
            )
        assertTrue(
            uri.endsWith("#t=30,363&yt=GElzEYZM-LM&seg=yt_seg_intro"),
            "Unexpected wallpaper URI: $uri",
        )

        assertEquals(
            30L,
            ProjectivyWallpaperPlanner.resolveStartOffsetSeconds(
                approvedSegmentId = "yt_seg_intro",
                approvedStartMs = 5_000L,
                approvedEndMs = 363_000L,
                knownDurationSeconds = 363L,
                playbackLengthMode = "segment",
                playbackMaxMinutes = 8,
            ),
        )
        assertEquals(
            300L,
            ProjectivyWallpaperPlanner.resolveStartOffsetSeconds(
                approvedSegmentId = "yt_seg_mid",
                approvedStartMs = 300_000L,
                approvedEndMs = 600_000L,
                knownDurationSeconds = 1_200L,
                playbackLengthMode = "segment",
                playbackMaxMinutes = 8,
            ),
        )

        val contentUri =
            "content://com.naveen.aerialviewsplus.projectivy.mpd/v1/GElzEYZM-LM_30000_99999.mpd#t=30,363&yt=GElzEYZM-LM&seg=yt_seg_intro"
        assertEquals("seg:yt_seg_intro", ProjectivyWallpaperPlanner.historyKeyForUri(contentUri))
        assertEquals("GElzEYZM-LM", ProjectivyWallpaperPlanner.extractYouTubeVideoId(contentUri))
    }

    @Test
    @DisplayName("Should resolve 5 to 8 minute Projectivy rotation delay for YouTube clips")
    fun testResolveYouTubeRotationDelayMs() {
        // 5m23s curated segment stays within [5m, 8m]
        assertEquals(
            323_000L,
            ProjectivyWallpaperPlanner.resolveYouTubeRotationDelayMs(
                approvedSegmentId = "seg_mid",
                approvedStartMs = 2_461_000L,
                approvedEndMs = 2_784_000L,
                playbackMaxMinutes = 8,
            ),
        )
        // Very short 3m clip clamps up to 5m minimum
        assertEquals(
            300_000L,
            ProjectivyWallpaperPlanner.resolveYouTubeRotationDelayMs(
                approvedSegmentId = "seg_short",
                approvedStartMs = 30_000L,
                approvedEndMs = 210_000L,
                playbackMaxMinutes = 8,
            ),
        )
        // Very long 15m clip caps at playbackMaxMinutes (8m)
        assertEquals(
            480_000L,
            ProjectivyWallpaperPlanner.resolveYouTubeRotationDelayMs(
                approvedSegmentId = "seg_long",
                approvedStartMs = 30_000L,
                approvedEndMs = 930_000L,
                playbackMaxMinutes = 8,
            ),
        )
    }

    @Test
    @DisplayName("Should preserve curated YouTube order when interleaving mixed sources")
    fun testInterleavePreservingCuratedYouTube() {
        data class Item(
            val id: String,
            val source: String,
            val curated: Boolean,
        )
        val yt1 = Item("yt1", "YT", true)
        val yt2 = Item("yt2", "YT", true)
        val yt3 = Item("yt3", "YT", true)
        val amz1 = Item("amz1", "AMZ", false)
        val amz2 = Item("amz2", "AMZ", false)

        val interleaved =
            ProjectivyWallpaperPlanner.interleavePreservingCuratedYouTube(
                candidates = listOf(yt1, yt2, yt3, amz1, amz2),
                sourceSelector = { it.source },
                isCuratedYouTube = { it.curated },
                shuffle = true,
                random = Random(42),
            )

        assertEquals(listOf(yt1, yt2, yt3), interleaved.filter { it.source == "YT" })
        assertEquals(setOf(amz1, amz2), interleaved.filter { it.source == "AMZ" }.toSet())
        assertEquals(5, interleaved.size)
    }

    @Test
    @DisplayName("Should unify AerialViews providers and enforce 1:1, 4:1, and 8:1 YouTube mix levels in Projectivy")
    fun testMixWithYouTubeWeight() {
        data class Item(
            val id: String,
            val source: String,
            val curated: Boolean = source == "YT",
        )
        val youtube = (1..16).map { idx -> Item("yt$idx", "YT") }
        val nonYoutube =
            listOf(
                Item("a1", "APPLE"),
                Item("z1", "AMAZON"),
                Item("c1", "COMM1"),
                Item("c2", "COMM2"),
            )

        val balanced =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = youtube + nonYoutube,
                sourceSelector = { it.source },
                isYouTube = { it.source == "YT" },
                isCuratedYouTube = { it.curated },
                youtubeWeight = 1,
                shuffle = false,
            )
        assertEquals(listOf("YT", "APPLE", "YT", "AMAZON", "YT", "COMM1", "YT", "COMM2"), balanced.take(8).map { it.source })

        val moreYouTube =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = youtube + nonYoutube,
                sourceSelector = { it.source },
                isYouTube = { it.source == "YT" },
                isCuratedYouTube = { it.curated },
                youtubeWeight = 2,
                shuffle = false,
            )
        assertEquals(4, moreYouTube.take(5).count { it.source == "YT" })
        assertEquals(1, moreYouTube.take(5).count { it.source != "YT" })

        val mostlyYouTube =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = youtube + nonYoutube,
                sourceSelector = { it.source },
                isYouTube = { it.source == "YT" },
                isCuratedYouTube = { it.curated },
                youtubeWeight = 3,
                shuffle = false,
            )
        assertEquals(8, mostlyYouTube.take(9).count { it.source == "YT" })
        assertEquals(1, mostlyYouTube.take(9).count { it.source != "YT" })
        assertEquals(youtube.map { it.id }, mostlyYouTube.filter { it.source == "YT" }.map { it.id })
    }

    @Test
    @DisplayName(
        "Should track remaining YouTube count across separate Projectivy serves so cycles start on YouTube and never starve AerialViews",
    )
    fun testRemainingYouTubeBeforeNonYouTubeAndLeadingMix() {
        assertEquals(8, ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(emptyList(), youtubeWeight = 3))
        assertEquals(
            8,
            ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(listOf("seg:1", "https://example.com/a.mov"), youtubeWeight = 3),
        )
        assertEquals(
            5,
            ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(
                listOf("https://example.com/a.mov", "seg:1", "seg:2", "seg:3"),
                youtubeWeight = 3,
            ),
        )
        assertEquals(
            0,
            ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(
                (1..8).map { "seg:$it" },
                youtubeWeight = 3,
            ),
        )

        data class Item(
            val id: String,
            val source: String,
        )
        val youtube = (1..12).map { Item("yt$it", "YT") }
        val nonYoutube = listOf(Item("a1", "APPLE"), Item("z1", "AMAZON"))

        val afterEightYt =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = youtube + nonYoutube,
                sourceSelector = { it.source },
                isYouTube = { it.source == "YT" },
                isCuratedYouTube = { it.source == "YT" },
                youtubeWeight = 3,
                shuffle = false,
                leadingYouTubeCount = 0,
            )
        assertEquals("APPLE", afterEightYt.first().source)
        assertEquals(listOf("APPLE", "YT", "YT", "YT"), afterEightYt.take(4).map { it.source })
    }

    @Test
    @DisplayName("Should avoid consecutive same video, same channel, and same primary theme in Projectivy diversity pass")
    fun testApplyRecentDiversityAvoidsVideoChannelAndThemeClumps() {
        data class Clip(
            val segId: String,
            val videoId: String,
            val creator: String,
            val theme: String,
            val seen: Boolean = false,
        )

        val candidates =
            listOf(
                Clip("seg_same_vid", "vid_last", "Other Channel", "CITIES"),
                Clip("seg_same_ch", "vid_ch", "AquaLife 4K", "FOREST"),
                Clip("seg_same_theme", "vid_theme", "Coral Channel", "OCEAN_BEACH"),
                Clip("seg_fresh", "vid_fresh", "Alpine Drone", "SNOW_MOUNTAINS"),
                Clip("seg_after_1", "vid_next_1", "Alpine Drone", "FOREST"),
                Clip("seg_after_2", "vid_next_2", "Urban Skies", "CITIES"),
            )

        val diversified =
            ProjectivyWallpaperPlanner.applyRecentDiversity(
                candidates = candidates,
                isSeen = { it.seen },
                videoIdSelector = { it.videoId },
                creatorSelector = { it.creator },
                primaryThemeSelector = { it.theme },
                lastServedVideoId = "vid_last",
                recentCreators = listOf("aqualife 4k"),
                recentPrimaryThemes = listOf("OCEAN_BEACH"),
            )

        assertEquals("vid_fresh", diversified[0].videoId)
        assertEquals("vid_next_2", diversified[1].videoId)
    }

    @Test
    @DisplayName("Should stop at uncached YouTube slot so 1:1, 4:1, and 8:1 ratios never pull non-YouTube forward")
    fun testCollectAdditionalReadyBatch() =
        runTest {
            val remaining =
                listOf(
                    "primary",
                    "yt_cached_1",
                    "yt_suppressed",
                    "yt_cached_1",
                    "yt_uncached_stop",
                    "apple_1",
                    "yt_cached_2",
                    "apple_2",
                )
            val cachedSet = setOf("yt_cached_1", "yt_cached_2")

            val (extras, scanned) =
                ProjectivyWallpaperPlanner.collectAdditionalReadyBatch(
                    remainingCandidates = remaining,
                    primaryKey = "primary",
                    historyKeySelector = { it },
                    maxExtraCount = 7,
                    maxLookahead = 16,
                    shouldSkip = { it == "yt_suppressed" },
                ) { item ->
                    if (item.startsWith("yt_") && item !in cachedSet) null else item
                }

            assertEquals(listOf("yt_cached_1"), extras)
            // Consumed duplicate "primary", "yt_cached_1", "yt_suppressed", duplicate "yt_cached_1" -> stopped BEFORE "yt_uncached_stop"
            assertEquals(4, scanned)
        }

    @Test
    @DisplayName("Should preserve contiguous mixed order across 1:1, 4:1, and 8:1 when all leading items are ready")
    fun testCollectAdditionalReadyBatchPreservesAllMixRatiosWhenWarm() =
        runTest {
            for (level in listOf(1, 2, 3)) {
                val mixed =
                    ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                        candidates = (1..10).map { "yt_$it" } + (1..4).map { "apple_$it" },
                        sourceSelector = { if (it.startsWith("yt_")) "YT" else "APPLE" },
                        isYouTube = { it.startsWith("yt_") },
                        isCuratedYouTube = { false },
                        youtubeWeight = level,
                        shuffle = false,
                    )
                val primary = mixed.first()
                val expectedPrefix = mixed.drop(1).take(7)

                // Warm cache: preserves exact 1:1, 4:1, and 8:1 sequence.
                val (warmExtras, warmScanned) =
                    ProjectivyWallpaperPlanner.collectAdditionalReadyBatch(
                        remainingCandidates = mixed.drop(1),
                        primaryKey = primary,
                        historyKeySelector = { it },
                        maxExtraCount = 7,
                    ) { it }
                assertEquals(expectedPrefix, warmExtras)
                assertEquals(7, warmScanned)

                // Partially warm (only first 2 YouTube items cached): stops before uncached YT
                // instead of pulling later apple_* forward across 1:1, 4:1, or 8:1.
                val cachedSet = setOf("yt_1", "yt_2")
                val (partialExtras, _) =
                    ProjectivyWallpaperPlanner.collectAdditionalReadyBatch(
                        remainingCandidates = mixed.drop(1),
                        primaryKey = primary,
                        historyKeySelector = { it },
                        maxExtraCount = 7,
                    ) { item ->
                        if (item.startsWith("yt_") && item !in cachedSet) null else item
                    }
                val batchWithPrimary = listOf(primary) + partialExtras
                val expectedMaxApples =
                    when (level) {
                        1 -> 2

                        // 1:1 warm prefix [yt_1, apple_1, yt_2, apple_2] stops at uncached yt_3
                        else -> 0 // 4:1 & 8:1 stop at uncached yt_3 before apple_1
                    }
                val appleCount = batchWithPrimary.count { it.startsWith("apple_") }
                assertTrue(appleCount <= expectedMaxApples, "level=$level pulled extra apples: $batchWithPrimary")
            }
        }
}
