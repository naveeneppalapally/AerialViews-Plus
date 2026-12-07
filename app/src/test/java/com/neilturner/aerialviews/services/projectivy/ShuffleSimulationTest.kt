package com.neilturner.aerialviews.services.projectivy

import com.neilturner.aerialviews.providers.curated.ApprovedCatalog
import com.neilturner.aerialviews.providers.curated.ApprovedSegment
import com.neilturner.aerialviews.providers.curated.ApprovedSource
import com.neilturner.aerialviews.providers.curated.CuratedQueuePlanner
import com.neilturner.aerialviews.providers.curated.FootageInterval
import com.neilturner.aerialviews.providers.curated.SegmentPlayHistory
import com.neilturner.aerialviews.providers.curated.YouTubeCatalog
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test
import java.io.File
import kotlin.random.Random

@DisplayName("Offline 1,000-Play Shuffle Simulator & Metrics")
internal class ShuffleSimulationTest {
    private data class SimItem(
        val key: String,
        val source: String,
        val videoId: String?,
        val segmentId: String,
        val creatorKey: String,
        val channelLabel: String,
        val primaryTheme: String,
        val allThemes: String,
        val title: String,
        val isCuratedYouTube: Boolean,
    )

    private data class SimMetrics(
        val mode: String,
        val steps: Int,
        val youtubeCount: Int,
        val nonYoutubeCount: Int,
        val consecutiveSameVideo: Int,
        val consecutiveSameCreator: Int,
        val consecutiveSamePrimaryTheme: Int,
        val minCreatorGap: Int,
        val p50CreatorGap: Int,
        val p90CreatorGap: Int,
        val minVideoGap: Int,
        val p50VideoGap: Int,
        val maxThemeStreak: Int,
        val avgUniqueThemesPer10: Double,
        val uniqueVideosAt100: Int,
        val uniqueVideosAt250: Int,
        val uniqueVideosAt500: Int,
        val uniqueVideosAt1000: Int,
        val uniqueSegmentsAt1000: Int,
        val totalCatalogVideos: Int,
        val topCreators: List<Pair<String, Int>>,
        val themeBreakdown: List<Pair<String, Int>>,
    )

    @Test
    @DisplayName("Simulates 1,000 plays across Screensaver and Projectivy modes and verifies metrics")
    fun simulate1000PlaysAcrossModes() {
        val catalog = loadBundledCatalog()
        val sourcesById = catalog.sources.associateBy { it.sourceId }
        val creatorBySourceId = catalog.sources.associateValuesCompat()

        val screensaverTrace = simulateScreensaver(catalog, sourcesById, creatorBySourceId, steps = 1_000, sessionSize = 25, seed = 42L)
        val projectivySingleTrace = simulateProjectivy(catalog, sourcesById, steps = 1_000, batchSize = 1, youtubeWeight = 2, seed = 42L)
        val projectivyBatch8Trace = simulateProjectivy(catalog, sourcesById, steps = 1_000, batchSize = 8, youtubeWeight = 2, seed = 42L)

        assertEquals(1_000, screensaverTrace.size)
        assertEquals(1_000, projectivySingleTrace.size)
        assertEquals(1_000, projectivyBatch8Trace.size)

        val totalVideos = catalog.sources.size
        val mScreensaver = computeMetrics("screensaver_youtube_1000", screensaverTrace, totalVideos)
        val mProjSingle = computeMetrics("projectivy_4to1_single_1000", projectivySingleTrace, totalVideos)
        val mProjBatch8 = computeMetrics("projectivy_4to1_batch8_1000", projectivyBatch8Trace, totalVideos)

        assertTrue(
            mScreensaver.uniqueVideosAt500 >= (minOf(500, totalVideos) * 0.86).toInt(),
            "Expected strong 500-play video coverage in screensaver, got ${mScreensaver.uniqueVideosAt500} of $totalVideos",
        )
        assertTrue(
            mProjSingle.youtubeCount in 780..820,
            "Expected ~4:1 YouTube share in Projectivy single-serve, got ${mProjSingle.youtubeCount}",
        )
        assertEquals(0, mProjSingle.consecutiveSameCreator, "Expected zero consecutive creator repeats")
        assertEquals(0, mProjSingle.consecutiveSameVideo, "Expected zero consecutive video repeats")

        val reportDir =
            (System.getProperty("shuffle.report.dir") ?: System.getenv("SHUFFLE_REPORT_DIR"))
                ?.trim()
                .orEmpty()
        if (reportDir.isNotEmpty()) {
            val outDir = File(reportDir).apply { mkdirs() }
            writeTraceCsv(
                File(outDir, "shuffle_trace_1000.csv"),
                listOf(
                    "screensaver" to screensaverTrace,
                    "projectivy_single" to projectivySingleTrace,
                    "projectivy_batch8" to projectivyBatch8Trace,
                ),
            )
            val reportText = buildMarkdownReport(listOf(mScreensaver, mProjSingle, mProjBatch8))
            File(outDir, "shuffle_metrics_report.md").writeText(reportText)
            println(reportText)
        }
    }

    private fun loadBundledCatalog(): ApprovedCatalog {
        val root =
            listOf(File("src/main/assets/youtube_catalog"), File("app/src/main/assets/youtube_catalog"))
                .first { it.isDirectory }
        val manifestBytes = File(root, "current.json").readBytes()
        return YouTubeCatalog.readGeneration(manifestBytes) { path -> File(root, path).readBytes() }
    }

    private fun List<ApprovedSource>.associateValuesCompat(): Map<String, String> = associate { it.sourceId to it.creatorName }

    private fun simulateScreensaver(
        catalog: ApprovedCatalog,
        sourcesById: Map<String, ApprovedSource>,
        creatorBySourceId: Map<String, String>,
        steps: Int,
        sessionSize: Int,
        seed: Long,
    ): List<SimItem> {
        val random = Random(seed)
        val history = mutableMapOf<String, SegmentPlayHistory>()
        val sourceLastPlayed = mutableMapOf<String, Long>()
        val recentSeeds = ArrayDeque<CuratedQueuePlanner.RecentPlaybackSeed>()
        val trace = ArrayList<SimItem>(steps)
        var nowMs = 1_700_000_000_000L

        while (trace.size < steps) {
            val minPlayCount = catalog.segments.minOf { history[it.segmentId]?.playCount ?: 0 }
            val eligibleCandidates =
                catalog.segments
                    .filter { (history[it.segmentId]?.playCount ?: 0) == minPlayCount }
                    .map { seg -> seg to FootageInterval(seg.startMs, seg.endMs) }

            val planned =
                CuratedQueuePlanner.orderWithSourceDiversity(
                    candidates = eligibleCandidates,
                    historyBySegmentId = history,
                    allHistoryBySourceId = sourceLastPlayed,
                    shuffle = true,
                    random = random,
                    creatorBySourceId = creatorBySourceId,
                    recentSeeds = recentSeeds.toList(),
                )

            val sessionCount = minOf(sessionSize, planned.size, steps - trace.size)
            for (i in 0 until sessionCount) {
                val seg = planned[i].segment
                val src = sourcesById.getValue(seg.sourceId)
                nowMs += 300_000L
                val prevCount = history[seg.segmentId]?.playCount ?: 0
                history[seg.segmentId] =
                    SegmentPlayHistory(
                        segmentId = seg.segmentId,
                        sourceId = seg.sourceId,
                        lastPlayedAt = nowMs,
                        playCount = prevCount + 1,
                    )
                sourceLastPlayed[seg.sourceId] = nowMs

                val themes = CuratedQueuePlanner.parsedThemes(seg.themes)
                val primary = CuratedQueuePlanner.primaryThemeOf(seg.themes)
                val creatorKey = CuratedQueuePlanner.normalizeCreatorKey(src.creatorName)
                recentSeeds.addLast(
                    CuratedQueuePlanner.RecentPlaybackSeed(
                        primaryTheme = primary,
                        themes = themes,
                        creatorKey = creatorKey,
                    ),
                )
                while (recentSeeds.size > 8) {
                    recentSeeds.removeFirst()
                }

                trace +=
                    SimItem(
                        key = "seg:${seg.segmentId}",
                        source = "YOUTUBE",
                        videoId = src.externalId.ifBlank { src.sourceId.removePrefix("youtube:") },
                        segmentId = seg.segmentId,
                        creatorKey = creatorKey,
                        channelLabel = src.creatorName,
                        primaryTheme = primary,
                        allThemes = seg.themes,
                        title = src.title,
                        isCuratedYouTube = true,
                    )
            }
        }
        return trace
    }

    private fun simulateProjectivy(
        catalog: ApprovedCatalog,
        sourcesById: Map<String, ApprovedSource>,
        steps: Int,
        batchSize: Int,
        youtubeWeight: Int,
        seed: Long,
    ): List<SimItem> {
        val random = Random(seed)
        val youtubeItems = catalog.segments.map { seg -> toSimItem(seg, sourcesById.getValue(seg.sourceId)) }
        val builtInBatches =
            listOf(
                "AppleMediaProvider" to buildBuiltInItems("APPLE", 139),
                "AmazonMediaProvider" to buildBuiltInItems("AMAZON", 85),
                "Comm1MediaProvider" to buildBuiltInItems("COMM1", 20),
                "Comm2MediaProvider" to buildBuiltInItems("COMM2", 18),
            )

        val servedKeys = ArrayDeque<String>()
        val servedVideos = ArrayDeque<String>()
        val servedCreators = ArrayDeque<String>()
        val servedThemes = ArrayDeque<String>()
        var rotationCursor = 0
        val trace = ArrayList<SimItem>(steps)

        while (trace.size < steps) {
            val keyOrder = servedKeys.withIndex().associate { it.value to it.index }
            val videoOrder = servedVideos.withIndex().associate { it.value to it.index }
            val creatorWindow = servedCreators.toList()
            val themeWindow = servedThemes.toList()
            val lastVideoId = servedVideos.lastOrNull()
            val historyKeysSnapshot = servedKeys.toList()

            val providerBatches = builtInBatches + ("YouTubeMediaProvider" to youtubeItems)
            val orderedBuckets =
                providerBatches.map { (name, items) ->
                    val isYt = name == "YouTubeMediaProvider"
                    val prepared = if (!isYt && items.size > 1) items.shuffled(random) else items
                    val (prioritized, _) =
                        ProjectivyWallpaperPlanner.prioritizeCandidates(
                            candidates = prepared,
                            historyKeySelector = { it.key },
                            videoIdSelector = { it.videoId },
                            recentHistoryOrder = keyOrder,
                            recentVideoOrder = videoOrder,
                            rotationCursor = rotationCursor,
                        )
                    if (isYt) {
                        ProjectivyWallpaperPlanner.applyRecentDiversity(
                            candidates = prioritized,
                            isSeen = { it.key in keyOrder || (it.videoId != null && it.videoId in videoOrder) },
                            videoIdSelector = { it.videoId },
                            creatorSelector = { it.creatorKey },
                            primaryThemeSelector = { it.primaryTheme },
                            lastServedVideoId = lastVideoId,
                            recentCreators = creatorWindow,
                            recentPrimaryThemes = themeWindow,
                        )
                    } else {
                        prioritized
                    }
                }

            val leadingYt =
                ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(
                    recentHistoryKeysInOrder = historyKeysSnapshot,
                    youtubeWeight = youtubeWeight,
                )
            val fairPool =
                ProjectivyWallpaperPlanner
                    .mixWithYouTubeWeight(
                        candidates = orderedBuckets.flatten(),
                        sourceSelector = { it.source },
                        isYouTube = { it.source == "YOUTUBE" },
                        isCuratedYouTube = { it.isCuratedYouTube },
                        youtubeWeight = youtubeWeight,
                        shuffle = true,
                        random = random,
                        leadingYouTubeCount = leadingYt,
                    ).take(120)

            val (noveltyOrdered, nextCursor) =
                ProjectivyWallpaperPlanner.prioritizeCandidates(
                    candidates = fairPool,
                    historyKeySelector = { it.key },
                    videoIdSelector = { it.videoId },
                    recentHistoryOrder = keyOrder,
                    recentVideoOrder = videoOrder,
                    rotationCursor = rotationCursor,
                )
            rotationCursor = nextCursor

            val diversifiedYt =
                ArrayDeque(
                    ProjectivyWallpaperPlanner.applyRecentDiversity(
                        candidates = noveltyOrdered.filter { it.source == "YOUTUBE" },
                        isSeen = { it.key in keyOrder || (it.videoId != null && it.videoId in videoOrder) },
                        videoIdSelector = { it.videoId },
                        creatorSelector = { it.creatorKey },
                        primaryThemeSelector = { it.primaryTheme },
                        lastServedVideoId = lastVideoId,
                        recentCreators = creatorWindow,
                        recentPrimaryThemes = themeWindow,
                    ),
                )
            val finalCandidates =
                noveltyOrdered.map { item ->
                    if (item.source == "YOUTUBE") diversifiedYt.removeFirst() else item
                }
            val leadingYtServe =
                ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(
                    recentHistoryKeysInOrder = historyKeysSnapshot,
                    youtubeWeight = youtubeWeight,
                )
            val finalMixed =
                ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                    candidates = finalCandidates,
                    sourceSelector = { it.source },
                    isYouTube = { it.source == "YOUTUBE" },
                    isCuratedYouTube = { it.isCuratedYouTube },
                    youtubeWeight = youtubeWeight,
                    shuffle = true,
                    random = random,
                    leadingYouTubeCount = leadingYtServe,
                )

            val batch = finalMixed.take(batchSize).take(steps - trace.size)
            batch.forEach { served ->
                servedKeys.remove(served.key)
                servedKeys.addLast(served.key)
                while (servedKeys.size > 1_000) servedKeys.removeFirst()

                if (!served.videoId.isNullOrBlank()) {
                    servedVideos.remove(served.videoId)
                    servedVideos.addLast(served.videoId)
                    while (servedVideos.size > 1_000) servedVideos.removeFirst()
                }
                if (served.creatorKey.isNotEmpty()) {
                    servedCreators.remove(served.creatorKey)
                    servedCreators.addLast(served.creatorKey)
                    while (servedCreators.size > 32) servedCreators.removeFirst()
                }
                if (served.primaryTheme.isNotEmpty()) {
                    servedThemes.addLast(served.primaryTheme)
                    while (servedThemes.size > 8) servedThemes.removeFirst()
                }
                trace += served
            }
        }
        return trace
    }

    private fun toSimItem(
        seg: ApprovedSegment,
        src: ApprovedSource,
    ): SimItem {
        val primary = CuratedQueuePlanner.primaryThemeOf(seg.themes)
        val creatorKey = CuratedQueuePlanner.normalizeCreatorKey(src.creatorName)
        return SimItem(
            key = "seg:${seg.segmentId}",
            source = "YOUTUBE",
            videoId = src.externalId.ifBlank { src.sourceId.removePrefix("youtube:") },
            segmentId = seg.segmentId,
            creatorKey = creatorKey,
            channelLabel = src.creatorName,
            primaryTheme = primary,
            allThemes = seg.themes,
            title = src.title,
            isCuratedYouTube = true,
        )
    }

    private fun buildBuiltInItems(
        source: String,
        count: Int,
    ): List<SimItem> =
        (1..count).map { index ->
            SimItem(
                key = "${source.lowercase()}_$index",
                source = source,
                videoId = null,
                segmentId = "",
                creatorKey = source.lowercase(),
                channelLabel = source,
                primaryTheme = "",
                allThemes = "",
                title = "$source Clip #$index",
                isCuratedYouTube = false,
            )
        }

    private fun computeMetrics(
        mode: String,
        trace: List<SimItem>,
        totalCatalogVideos: Int,
    ): SimMetrics {
        val ytOnly = trace.withIndex().filter { it.value.source == "YOUTUBE" }
        val creatorGaps = mutableListOf<Int>()
        val lastCreatorPos = mutableMapOf<String, Int>()
        val videoGaps = mutableListOf<Int>()
        val lastVideoPos = mutableMapOf<String, Int>()
        var consecutiveSameCreator = 0
        var consecutiveSameVideo = 0
        var consecutiveSameTheme = 0
        var prevYt: SimItem? = null
        var curStreak = 0
        var maxStreak = 0
        var prevTheme = ""

        ytOnly.forEach { (globalIdx, item) ->
            val prev = prevYt
            if (prev != null) {
                if (prev.creatorKey.isNotEmpty() && prev.creatorKey == item.creatorKey) {
                    consecutiveSameCreator += 1
                }
                if (!prev.videoId.isNullOrBlank() && prev.videoId == item.videoId) {
                    consecutiveSameVideo += 1
                }
            }
            if (item.creatorKey.isNotEmpty()) {
                lastCreatorPos[item.creatorKey]?.let { prevPos -> creatorGaps += (globalIdx - prevPos) }
                lastCreatorPos[item.creatorKey] = globalIdx
            }
            if (!item.videoId.isNullOrBlank()) {
                lastVideoPos[item.videoId]?.let { prevPos -> videoGaps += (globalIdx - prevPos) }
                lastVideoPos[item.videoId] = globalIdx
            }
            if (item.primaryTheme.isNotEmpty()) {
                if (item.primaryTheme == prevTheme) {
                    consecutiveSameTheme += 1
                    curStreak += 1
                } else {
                    curStreak = 1
                }
                if (curStreak > maxStreak) maxStreak = curStreak
                prevTheme = item.primaryTheme
            }
            prevYt = item
        }

        val sortedCreatorGaps = creatorGaps.sorted()
        val sortedVideoGaps = videoGaps.sorted()
        val ytThemes = ytOnly.mapNotNull { it.value.primaryTheme.takeIf(String::isNotEmpty) }
        val windowUniques =
            if (ytThemes.size >= 10) {
                (0..ytThemes.size - 10).map { start -> ytThemes.subList(start, start + 10).toSet().size }.average()
            } else {
                ytThemes.toSet().size.toDouble()
            }

        fun uniqueVideosInFirst(limit: Int): Int =
            trace
                .take(limit)
                .mapNotNull { it.videoId }
                .toSet()
                .size

        val creatorCounts =
            ytOnly
                .map { it.value.channelLabel }
                .groupingBy { it }
                .eachCount()
                .entries
                .sortedByDescending { it.value }
                .take(8)
                .map { it.key to it.value }

        val themeCounts =
            ytThemes
                .groupingBy { it }
                .eachCount()
                .entries
                .sortedByDescending { it.value }
                .map { it.key to it.value }

        return SimMetrics(
            mode = mode,
            steps = trace.size,
            youtubeCount = ytOnly.size,
            nonYoutubeCount = trace.size - ytOnly.size,
            consecutiveSameVideo = consecutiveSameVideo,
            consecutiveSameCreator = consecutiveSameCreator,
            consecutiveSamePrimaryTheme = consecutiveSameTheme,
            minCreatorGap = sortedCreatorGaps.firstOrNull() ?: 0,
            p50CreatorGap = percentile(sortedCreatorGaps, 0.50),
            p90CreatorGap = percentile(sortedCreatorGaps, 0.90),
            minVideoGap = sortedVideoGaps.firstOrNull() ?: 0,
            p50VideoGap = percentile(sortedVideoGaps, 0.50),
            maxThemeStreak = maxStreak,
            avgUniqueThemesPer10 = windowUniques,
            uniqueVideosAt100 = uniqueVideosInFirst(100),
            uniqueVideosAt250 = uniqueVideosInFirst(250),
            uniqueVideosAt500 = uniqueVideosInFirst(500),
            uniqueVideosAt1000 = uniqueVideosInFirst(1_000),
            uniqueSegmentsAt1000 =
                ytOnly
                    .map { it.value.segmentId }
                    .toSet()
                    .size,
            totalCatalogVideos = totalCatalogVideos,
            topCreators = creatorCounts,
            themeBreakdown = themeCounts,
        )
    }

    private fun percentile(
        sorted: List<Int>,
        fraction: Double,
    ): Int {
        if (sorted.isEmpty()) return 0
        val idx = ((sorted.size - 1) * fraction).toInt().coerceIn(0, sorted.lastIndex)
        return sorted[idx]
    }

    private fun writeTraceCsv(
        file: File,
        runs: List<Pair<String, List<SimItem>>>,
    ) {
        val sb = StringBuilder(200_000)
        sb.appendLine("mode,step,source,video_id,segment_id,channel,primary_theme,themes,title")
        runs.forEach { (mode, trace) ->
            trace.forEachIndexed { idx, item ->
                sb
                    .append(mode)
                    .append(',')
                    .append(idx + 1)
                    .append(',')
                    .append(item.source)
                    .append(',')
                    .append(item.videoId.orEmpty())
                    .append(',')
                    .append(item.segmentId)
                    .append(',')
                    .append(csvEscape(item.channelLabel))
                    .append(',')
                    .append(item.primaryTheme)
                    .append(',')
                    .append(csvEscape(item.allThemes))
                    .append(',')
                    .append(csvEscape(item.title))
                    .append('\n')
            }
        }
        file.writeText(sb.toString())
    }

    private fun csvEscape(value: String): String {
        val clean = value.replace('"', '\'')
        return if (clean.contains(',') || clean.contains('\n')) "\"$clean\"" else clean
    }

    private fun buildMarkdownReport(metricsList: List<SimMetrics>): String {
        val sb = StringBuilder()
        sb.appendLine("# 1,000-Play Offline Shuffle Simulation Report (seed=42)")
        sb.appendLine()
        sb.appendLine("| Metric | Screensaver YT | Projectivy 4:1 (Single) | Projectivy 4:1 (Batch=8) |")
        sb.appendLine("|---|---:|---:|---:|")

        fun row(
            label: String,
            selector: (SimMetrics) -> String,
        ) {
            sb.append("| ").append(label).append(" | ")
            sb.append(metricsList.joinToString(" | ") { selector(it) })
            sb.appendLine(" |")
        }

        row("YouTube / Built-in plays") { "${it.youtubeCount} / ${it.nonYoutubeCount}" }
        row("Consecutive same videoId") { "${it.consecutiveSameVideo}" }
        row("Consecutive same channel") { "${it.consecutiveSameCreator}" }
        row("Creator gap (min / p50 / p90)") { "${it.minCreatorGap} / ${it.p50CreatorGap} / ${it.p90CreatorGap}" }
        row("Video gap (min / p50)") { "${it.minVideoGap} / ${it.p50VideoGap}" }
        row("Consecutive same theme") { "${it.consecutiveSamePrimaryTheme}" }
        row("Max theme streak") { "${it.maxThemeStreak}" }
        row("Avg unique themes / 10-clip window") { "%.2f".format(it.avgUniqueThemesPer10) }
        row("Unique YouTube videos @ 100") { "${it.uniqueVideosAt100}" }
        row("Unique YouTube videos @ 250") { "${it.uniqueVideosAt250}" }
        row("Unique YouTube videos @ 500") { "${it.uniqueVideosAt500}" }
        row("Unique YouTube videos @ 1,000") { "${it.uniqueVideosAt1000} / ${it.totalCatalogVideos}" }
        row("Unique segments @ 1,000") { "${it.uniqueSegmentsAt1000}" }

        sb.appendLine()
        metricsList.forEach { m ->
            sb.appendLine("## ${m.mode}")
            sb.appendLine("- **Top creators in 1,000 plays:** " + m.topCreators.joinToString(", ") { "${it.first} (${it.second})" })
            sb.appendLine("- **Primary theme counts:** " + m.themeBreakdown.joinToString(", ") { "${it.first}=${it.second}" })
            sb.appendLine()
        }
        return sb.toString()
    }
}
