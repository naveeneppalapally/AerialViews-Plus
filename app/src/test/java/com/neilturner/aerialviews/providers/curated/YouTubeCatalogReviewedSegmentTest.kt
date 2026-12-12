package com.neilturner.aerialviews.providers.curated

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.zip.GZIPOutputStream

class YouTubeCatalogReviewedSegmentTest {
    private fun gzip(bytes: ByteArray): ByteArray =
        ByteArrayOutputStream()
            .apply {
                GZIPOutputStream(this).use { it.write(bytes) }
            }.toByteArray()

    private fun buildGeneration(
        rows: List<JsonObject>,
        evidenceEntries: Map<String, JsonObject>,
    ): Pair<ByteArray, Map<String, ByteArray>> {
        val catalogBytes = JsonArray(rows).toString().toByteArray()
        val gzipBytes = gzip(catalogBytes)
        val generation = ApprovedCatalog.sha256(catalogBytes)
        val gzipHash = ApprovedCatalog.sha256(gzipBytes)
        val evidenceObj =
            buildJsonObject {
                put("segments", JsonObject(evidenceEntries))
                put("revocations", buildJsonArray { })
            }
        val evidenceBytes = evidenceObj.toString().toByteArray()
        val evidenceHash = ApprovedCatalog.sha256(evidenceBytes)
        val evidenceFile = "evidence/$evidenceHash.json"
        val manifestBytes =
            buildJsonObject {
                put("generation", generation)
                put("catalog_sha256", generation)
                put("gzip_sha256", gzipHash)
                put("evidence_sha256", evidenceHash)
                put("evidence_file", evidenceFile)
                put("entries", rows.size)
            }.toString().toByteArray()
        val files =
            mapOf(
                "generations/$generation/catalog.json" to catalogBytes,
                "generations/$generation/catalog.gzip" to gzipBytes,
                evidenceFile to evidenceBytes,
            )
        return manifestBytes to files
    }

    private fun reviewedProof(
        videoId: String,
        startMs: Long,
        endMs: Long,
        themes: List<String>,
        freezeClean: Boolean = true,
        montageClean: Boolean = true,
        reviewMethod: String = "local_audit+ffmpeg_window_check",
    ): JsonObject =
        buildJsonObject {
            put("status", "REVIEWED_SEGMENT")
            put("videoId", videoId)
            put("startMs", startMs)
            put("endMs", endMs)
            put("themes", JsonArray(themes.map { JsonPrimitive(it) }))
            put("review_method", reviewMethod)
            put(
                "checks",
                buildJsonObject {
                    put("freeze_clean", freezeClean)
                    put("montage_clean", montageClean)
                    put("speech_free", true)
                },
            )
        }

    @Test
    fun `reviewed segments are admitted when yt_approved_only is enabled while legacy rows are excluded`() {
        val reviewedRow =
            buildJsonObject {
                put("videoId", "EColTNIbOko")
                put("title", "Forests from Above")
                put("theme", "FOREST,DRONE")
                put("startMs", 30_000L)
                put("endMs", 330_000L)
            }
        val legacyRow =
            buildJsonObject {
                put("videoId", "5MtaQzFseho")
                put("title", "Legacy Norway")
                put("theme", "NATURE")
                put("startMs", 0L)
                put("endMs", 300_000L)
            }
        val reviewedId = YouTubeCatalog.segmentId("EColTNIbOko", 30_000L, 330_000L)
        val legacyId = YouTubeCatalog.segmentId("5MtaQzFseho", 0L, 300_000L)
        val (manifestBytes, files) =
            buildGeneration(
                rows = listOf(reviewedRow, legacyRow),
                evidenceEntries =
                    mapOf(
                        reviewedId to reviewedProof("EColTNIbOko", 30_000L, 330_000L, listOf("FOREST", "DRONE")),
                        legacyId to buildJsonObject { put("status", "LEGACY_REVIEW_REQUIRED") },
                    ),
            )

        val catalog = YouTubeCatalog.readGeneration(manifestBytes) { files.getValue(it) }
        assertEquals(2, catalog.segments.size)

        val reviewedSegment = catalog.segments.single { it.segmentId == reviewedId }
        val legacySegment = catalog.segments.single { it.segmentId == legacyId }

        assertTrue(FootagePolicy.eligible(reviewedSegment, approvedOnly = true))
        assertFalse(FootagePolicy.eligible(legacySegment, approvedOnly = true))
        assertTrue(FootagePolicy.eligible(legacySegment, approvedOnly = false))
    }

    @Test
    fun `catalog parser stays forward compatible with optional future fields like audioLufs and maxSdrHeight`() {
        val futureRow =
            buildJsonObject {
                put("videoId", "hIwyUDzpYfo")
                put("title", "Earth From Space")
                put("theme", "SPACE")
                put("startMs", 15_000L)
                put("endMs", 255_000L)
                put("audioLufs", -24.0)
                put("maxSdrHeight", 2160)
                put("futureObject", buildJsonObject { put("nested", true) })
            }
        val segId = YouTubeCatalog.segmentId("hIwyUDzpYfo", 15_000L, 255_000L)
        val (manifestBytes, files) =
            buildGeneration(
                rows = listOf(futureRow),
                evidenceEntries =
                    mapOf(
                        segId to reviewedProof("hIwyUDzpYfo", 15_000L, 255_000L, listOf("SPACE")),
                    ),
            )

        val catalog = YouTubeCatalog.readGeneration(manifestBytes) { files.getValue(it) }
        assertEquals(1, catalog.segments.size)
        assertTrue(FootagePolicy.eligible(catalog.segments.single(), approvedOnly = true))
    }

    @Test
    fun `reviewed segment proof rejects failed freeze or montage check, mismatched bounds, or invalid themes`() {
        val row =
            buildJsonObject {
                put("videoId", "hIwyUDzpYfo")
                put("title", "Earth From Space")
                put("theme", "SPACE")
                put("startMs", 15_000L)
                put("endMs", 255_000L)
            }
        val segId = YouTubeCatalog.segmentId("hIwyUDzpYfo", 15_000L, 255_000L)

        val badProofs =
            listOf(
                reviewedProof("hIwyUDzpYfo", 15_000L, 255_000L, listOf("SPACE"), freezeClean = false),
                reviewedProof("hIwyUDzpYfo", 15_000L, 255_000L, listOf("SPACE"), montageClean = false),
                reviewedProof("hIwyUDzpYfo", 15_000L, 255_000L, listOf("SPACE"), reviewMethod = "  "),
                reviewedProof("hIwyUDzpYfo", 16_000L, 255_000L, listOf("SPACE")),
                reviewedProof("hIwyUDzpYfo", 15_000L, 255_000L, listOf("NATURE")),
                reviewedProof("OTHER123456", 15_000L, 255_000L, listOf("SPACE")),
            )

        for (badProof in badProofs) {
            val (manifestBytes, files) = buildGeneration(listOf(row), mapOf(segId to badProof))
            assertThrows(IllegalArgumentException::class.java) {
                YouTubeCatalog.readGeneration(manifestBytes) { files.getValue(it) }
            }
        }
    }

    @Test
    fun `reviewed segment rejects sub-180s bounds and overlapping segments on same video`() {
        val shortRow =
            buildJsonObject {
                put("videoId", "hIwyUDzpYfo")
                put("title", "Too Short")
                put("theme", "SPACE")
                put("startMs", 0L)
                put("endMs", 179_999L)
            }
        val shortId = YouTubeCatalog.segmentId("hIwyUDzpYfo", 0L, 179_999L)
        val (shortManifest, shortFiles) =
            buildGeneration(
                listOf(shortRow),
                mapOf(shortId to reviewedProof("hIwyUDzpYfo", 0L, 179_999L, listOf("SPACE"))),
            )
        assertThrows(IllegalArgumentException::class.java) {
            YouTubeCatalog.readGeneration(shortManifest) { shortFiles.getValue(it) }
        }

        val overlapA =
            buildJsonObject {
                put("videoId", "hIwyUDzpYfo")
                put("title", "Space A")
                put("theme", "SPACE")
                put("startMs", 0L)
                put("endMs", 300_000L)
            }
        val overlapB =
            buildJsonObject {
                put("videoId", "hIwyUDzpYfo")
                put("title", "Space B")
                put("theme", "SPACE")
                put("startMs", 250_000L)
                put("endMs", 550_000L)
            }
        val (overlapManifest, overlapFiles) =
            buildGeneration(
                listOf(overlapA, overlapB),
                mapOf(
                    YouTubeCatalog.segmentId("hIwyUDzpYfo", 0L, 300_000L) to reviewedProof("hIwyUDzpYfo", 0L, 300_000L, listOf("SPACE")),
                    YouTubeCatalog.segmentId("hIwyUDzpYfo", 250_000L, 550_000L) to
                        reviewedProof("hIwyUDzpYfo", 250_000L, 550_000L, listOf("SPACE")),
                ),
            )
        assertThrows(IllegalArgumentException::class.java) {
            YouTubeCatalog.readGeneration(overlapManifest) { overlapFiles.getValue(it) }
        }
    }

    @Test
    fun `multiple non-overlapping reviewed segments on a single video parse cleanly`() {
        val seg1 =
            buildJsonObject {
                put("videoId", "hIwyUDzpYfo")
                put("title", "Space Part 1")
                put("theme", "SPACE")
                put("startMs", 15_000L)
                put("endMs", 255_000L)
            }
        val seg2 =
            buildJsonObject {
                put("videoId", "hIwyUDzpYfo")
                put("title", "Space Part 2")
                put("theme", "SPACE,DRONE")
                put("startMs", 300_000L)
                put("endMs", 540_000L)
            }
        val seg1Id = YouTubeCatalog.segmentId("hIwyUDzpYfo", 15_000L, 255_000L)
        val seg2Id = YouTubeCatalog.segmentId("hIwyUDzpYfo", 300_000L, 540_000L)
        val (manifestBytes, files) =
            buildGeneration(
                rows = listOf(seg1, seg2),
                evidenceEntries =
                    mapOf(
                        seg1Id to reviewedProof("hIwyUDzpYfo", 15_000L, 255_000L, listOf("SPACE")),
                        seg2Id to reviewedProof("hIwyUDzpYfo", 300_000L, 540_000L, listOf("SPACE", "DRONE")),
                    ),
            )
        val catalog = YouTubeCatalog.readGeneration(manifestBytes) { files.getValue(it) }
        assertEquals(2, catalog.segments.size)
        assertEquals(1, catalog.sources.size)
        assertTrue(catalog.segments.all { FootagePolicy.eligible(it, approvedOnly = true) })
    }

    @Test
    fun `bundled catalog assets validate generation checksums evidence and reviewed segments`() {
        val root =
            listOf(File("src/main/assets/youtube_catalog"), File("app/src/main/assets/youtube_catalog"))
                .first { it.isDirectory }
        val manifestBytes = File(root, "current.json").readBytes()
        val manifestJson = Json.parseToJsonElement(manifestBytes.decodeToString()).jsonObject
        val expectedEntries =
            manifestJson
                .getValue("entries")
                .jsonPrimitive.content
                .toInt()
        val expectedVideos =
            manifestJson
                .getValue("videos")
                .jsonPrimitive.content
                .toInt()
        val catalog = YouTubeCatalog.readGeneration(manifestBytes) { path -> File(root, path).readBytes() }
        assertTrue(catalog.segments.isNotEmpty() && catalog.sources.isNotEmpty())
        assertEquals(expectedEntries, catalog.segments.size)
        assertEquals(expectedVideos, catalog.sources.size)
        manifestJson["hours"]?.jsonPrimitive?.content?.toIntOrNull()?.let { expectedHours ->
            val actualHours =
                kotlin.math.round(catalog.segments.sumOf { it.endMs - it.startMs } / 3_600_000.0).toInt()
            assertEquals(expectedHours, actualHours)
        }
        assertTrue(catalog.sources.none { it.creatorName == "YouTube" || it.creatorName.isBlank() })
        assertTrue(catalog.sources.none { '—' in it.title })
        assertTrue(catalog.segments.all { it.auditStatus == "REVIEWED_SEGMENT" && !it.legacyShort })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:EhZrM8wR2-I" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:lJ4dl7dKUng" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:1TWTnQJ32W4" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:rI9x6DvOaao" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:C9hk5IRZuMk" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:MnGxrw1Offo" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:UuG1xQtw_yA" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:taejLFZUNnc" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:yMvoe-8OyJg" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:VbzLoL12gF4" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:5uwn0mBAW54" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:OXCmgK1RZ9A" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:1L54moM3GaY" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:4JzALPGjrkE" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:bQlg3RuN3EU" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:AVIuwtIzlSs" })
        val catalogBytes = File(root, "catalog.json").readBytes()
        assertTrue(
            catalogBytes.contentEquals(
                File(
                    root,
                    "generations/${ApprovedCatalog.sha256(catalogBytes)}/catalog.json",
                ).readBytes(),
            ),
        )
    }
}
