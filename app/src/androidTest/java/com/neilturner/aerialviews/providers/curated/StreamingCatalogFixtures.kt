package com.neilturner.aerialviews.providers.curated

import android.content.Context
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
    ) = JSONObject()
        .put("videoId", videoId)
        .put("title", "SYNTHETIC TEST ONLY")
        .put("theme", theme)
        .put("startMs", start)
        .put("endMs", end)

    fun generation(
        rows: List<JSONObject>,
        proof: JSONObject = JSONObject().put("segments", JSONObject()),
    ): Map<String, ByteArray> {
        val data = JSONArray(rows).toString().toByteArray()
        val generation = ApprovedCatalog.sha256(data)
        val zip = ByteArrayOutputStream().also { out -> GZIPOutputStream(out).use { it.write(data) } }.toByteArray()
        val evidence = proof.toString().toByteArray()
        val hash = ApprovedCatalog.sha256(evidence)
        val manifest =
            JSONObject()
                .put("generation", generation)
                .put("catalog_sha256", generation)
                .put("gzip_sha256", ApprovedCatalog.sha256(zip))
                .put("evidence_sha256", hash)
                .put("evidence_file", "evidence/$hash.json")
                .put("entries", rows.size)
                .toString()
                .toByteArray()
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
    ) {
        val root = File(context.filesDir, "youtube_catalog")
        root.deleteRecursively()
        generation(rows).forEach { (name, data) -> File(root, name).also { it.parentFile?.mkdirs() }.writeBytes(data) }
    }

    fun remove(context: Context) {
        File(context.filesDir, "youtube_catalog").deleteRecursively()
    }
}
