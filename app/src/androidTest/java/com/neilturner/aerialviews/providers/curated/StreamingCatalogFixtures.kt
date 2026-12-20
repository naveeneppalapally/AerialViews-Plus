package com.neilturner.aerialviews.providers.curated

import android.content.Context
import com.neilturner.aerialviews.youtube.core.YouTubeRequestConfig
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.zip.GZIPOutputStream

// Only installed into the disposable emulator's private data by tests.
object StreamingCatalogFixtures {
    fun row(
        videoId: String = "ABCDEFGHIJK",
        start: Long = 1000,
        end: Long = 301000,
        theme: String = "FOREST",
    ): JSONObject {
        require(YouTubeRequestConfig.isValidVideoId(videoId)) { "Invalid playback fixture video ID: $videoId" }
        return JSONObject()
            .put("videoId", videoId)
            .put("title", "SYNTHETIC TEST ONLY")
            .put("theme", theme)
            .put("startMs", start)
            .put("endMs", end)
    }

    fun reviewedProof(rows: List<JSONObject>): JSONObject {
        val segments = JSONObject()
        for (row in rows) {
            val videoId = row.getString("videoId")
            val startMs = row.getLong("startMs")
            val endMs = row.getLong("endMs")
            val theme = row.getString("theme")
            val segId = YouTubeCatalog.segmentId(videoId, startMs, endMs)
            val themes = JSONArray(theme.split(','))
            segments.put(
                segId,
                JSONObject()
                    .put("status", "REVIEWED_SEGMENT")
                    .put("videoId", videoId)
                    .put("startMs", startMs)
                    .put("endMs", endMs)
                    .put("themes", themes)
                    .put("review_method", "synthetic_instrumentation_fixture")
                    .put(
                        "checks",
                        JSONObject()
                            .put("freeze_clean", true)
                            .put("montage_clean", true)
                            .put("speech_free", true),
                    ),
            )
        }
        return JSONObject()
            .put("segments", segments)
            .put("revocations", JSONArray())
    }

    fun generation(
        rows: List<JSONObject>,
        proof: JSONObject = JSONObject().put("segments", JSONObject()),
        publishedAtMs: Long? = null,
    ): Map<String, ByteArray> {
        val data = JSONArray(rows).toString().toByteArray()
        val generation = ApprovedCatalog.sha256(data)
        val zip = ByteArrayOutputStream().also { out -> GZIPOutputStream(out).use { it.write(data) } }.toByteArray()
        val evidence = proof.toString().toByteArray()
        val hash = ApprovedCatalog.sha256(evidence)
        val manifestJson =
            JSONObject()
                .put("generation", generation)
                .put("catalog_sha256", generation)
                .put("gzip_sha256", ApprovedCatalog.sha256(zip))
                .put("evidence_sha256", hash)
                .put("evidence_file", "evidence/$hash.json")
                .put("entries", rows.size)
        if (publishedAtMs != null) {
            manifestJson.put("published_at_ms", publishedAtMs)
        }
        val manifest = manifestJson.toString().toByteArray()
        return mapOf(
            "current.json" to manifest,
            "generations/$generation/catalog.json" to data,
            "generations/$generation/catalog.gzip" to zip,
            "evidence/$hash.json" to evidence,
        )
    }

    fun install(
        context: Context,
        rows: List<JSONObject>,
        reviewed: Boolean = false,
    ) {
        val root = File(context.filesDir, "youtube_catalog")
        root.deleteRecursively()
        val proof = if (reviewed) reviewedProof(rows) else JSONObject().put("segments", JSONObject())
        val publishedAtMs = if (reviewed) System.currentTimeMillis() + 60_000L else null
        generation(rows, proof = proof, publishedAtMs = publishedAtMs).forEach { (name, data) ->
            File(root, name).also { it.parentFile?.mkdirs() }.writeBytes(data)
        }
    }

    fun remove(context: Context) {
        File(context.filesDir, "youtube_catalog").deleteRecursively()
    }
}
