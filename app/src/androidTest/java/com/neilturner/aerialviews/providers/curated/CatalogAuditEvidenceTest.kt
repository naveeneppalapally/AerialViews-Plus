package com.neilturner.aerialviews.providers.curated

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class CatalogAuditEvidenceTest {
    private fun fixture() =
        JSONObject(
            InstrumentationRegistry
                .getInstrumentation()
                .context.assets
                .open("SYNTHETIC-audit-contract.json")
                .bufferedReader()
                .use { it.readText() },
        )

    private fun read(test: JSONObject): ApprovedCatalog {
        val row = test.getJSONObject("row")
        val id = YouTubeCatalog.segmentId(row.getString("videoId"), row.getLong("startMs"), row.getLong("endMs"))
        val proof =
            JSONObject()
                .put(
                    "segments",
                    JSONObject().put(id, test.getJSONObject("proof")),
                ).put("revocations", JSONArray().put("retired-segment"))
        val files = StreamingCatalogFixtures.generation(listOf(row), proof)
        return YouTubeCatalog.readGeneration(files.getValue("current.json"), files::getValue)
    }

    @Test fun completedExactAuditRetainsCanonicalMappingCreatorRevisionThemesAndRevocations() {
        val catalog = read(fixture())
        val segment = catalog.segments.single()
        assertTrue(FootagePolicy.eligible(segment, true))
        assertEquals("FOREST,OCEAN_BEACH", segment.themes)
        assertEquals("synthetic-family", segment.footageId)
        assertEquals(0L, segment.footageStartMs)
        assertEquals("synthetic-revision", segment.sourceRevision)
        assertEquals("SYNTHETIC-CREATOR", catalog.sources.single().creatorId)
        assertEquals(2160, catalog.sources.single().height)
        assertEquals(setOf("retired-segment"), catalog.revocations)
    }

    @Test fun contradictionsWrongCoordinatesUsageCoverageIdentityAndFixtureFlagNeverBecomeApprovals() {
        val mutations =
            listOf<(JSONObject) -> Unit>(
                { it.getJSONObject("candidate").put("fixture", true) },
                { it.getJSONObject("candidate").put("candidate_id", "wrong") },
                { it.getJSONArray("audits").getJSONObject(0).remove("request_identity_json") },
                {
                    it
                        .getJSONArray("audits")
                        .getJSONObject(0)
                        .getJSONObject("completion")
                        .put("finish_reason", "MAX_TOKENS")
                },
                {
                    it
                        .getJSONArray("audits")
                        .getJSONObject(0)
                        .getJSONObject("completion")
                        .getJSONObject("usage")
                        .put("total_tokens", 1)
                },
                {
                    it
                        .getJSONArray("audits")
                        .getJSONObject(0)
                        .getJSONObject("report")
                        .put("time_basis", "RELATIVE_CLIP_SECONDS")
                },
                {
                    it
                        .getJSONArray("audits")
                        .getJSONObject(0)
                        .getJSONObject("report")
                        .put("audio", "UNCERTAIN")
                },
                {
                    it
                        .getJSONArray("audits")
                        .getJSONObject(0)
                        .getJSONObject("report")
                        .put("quality_tier", "ORDINARY")
                },
                {
                    it
                        .getJSONArray("audits")
                        .getJSONObject(0)
                        .getJSONObject("report")
                        .getJSONArray("evidence")
                        .getJSONObject(0)
                        .put("at_s", 1)
                },
                {
                    it
                        .getJSONArray("audits")
                        .getJSONObject(0)
                        .getJSONObject("report")
                        .put("eligible_themes", JSONArray().put("SPACE"))
                },
                {
                    it
                        .getJSONArray("audits")
                        .getJSONObject(0)
                        .getJSONObject("request")
                        .getJSONObject("bounds")
                        .put("start_ms", 3700001)
                },
            )
        for (mutate in mutations) {
            val test = fixture()
            mutate(test.getJSONObject("proof"))
            assertThrows(Exception::class.java) { read(test) }
        }
    }
}
