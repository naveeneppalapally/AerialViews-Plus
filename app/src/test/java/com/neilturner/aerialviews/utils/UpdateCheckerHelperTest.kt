package com.neilturner.aerialviews.utils

import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

@DisplayName("Update Checker Helper Tests")
internal class UpdateCheckerHelperTest {
    @Test
    @DisplayName("Should treat beta suffix as same base version")
    fun testBetaSuffixVersionComparison() {
        assertFalse(UpdateCheckerHelper.isNewerVersion("v1.3.6", "1.3.6-beta12"))
    }

    @Test
    @DisplayName("Should detect newer patch version from beta install")
    fun testNewerPatchVersionComparisonFromBetaInstall() {
        assertTrue(UpdateCheckerHelper.isNewerVersion("v1.3.7", "1.3.6-beta12"))
    }

    @Test
    @DisplayName("Should treat 1.0 and v1.0.0 as the same version")
    fun testEquivalentSemanticVersions() {
        assertTrue(UpdateCheckerHelper.isSameVersion("v1.0.0", "1.0"))
    }

    @Test
    @DisplayName("Should clean up downloaded APK only when version is already installed")
    fun testShouldCleanupInstalledDownload() {
        assertTrue(UpdateCheckerHelper.shouldCleanupInstalledDownload(42L, "v1.5.1", "1.5.1"))
        assertTrue(UpdateCheckerHelper.shouldCleanupInstalledDownload(42L, "v1.5.1", "1.5.2"))
        assertFalse(UpdateCheckerHelper.shouldCleanupInstalledDownload(42L, "v1.5.2", "1.5.1"))
        assertFalse(UpdateCheckerHelper.shouldCleanupInstalledDownload(-1L, "v1.5.1", "1.5.1"))
        assertFalse(UpdateCheckerHelper.shouldCleanupInstalledDownload(42L, "", "1.5.1"))
    }

    @Test
    @DisplayName("API check uses GitHub release JSON directly without fetching update-metadata.json")
    fun testApiCheckSkipsMetadataDownload() =
        runTest {
            val requestedUrls = mutableListOf<String>()
            val apiJson =
                """
                {
                  "tag_name": "v1.5.3",
                  "body": "## What's changed\nFixed YouTube playback",
                  "assets": [
                    {
                      "name": "update-metadata.json",
                      "browser_download_url": "https://example.invalid/update-metadata.json"
                    },
                    {
                      "name": "AerialViews-Plus-v1.5.3.apk",
                      "browser_download_url": "https://github.com/naveeneppalapally/AerialViews-Plus/releases/download/v1.5.3/AerialViews-Plus-v1.5.3.apk"
                    }
                  ]
                }
                """.trimIndent()
            val result =
                UpdateCheckerHelper.checkForUpdateInternal(
                    currentVersion = "1.5.2",
                    httpGet = { url, _, _ ->
                        requestedUrls.add(url)
                        UpdateCheckerHelper.HttpFetchResult(code = 200, body = apiJson)
                    },
                )
            assertTrue(result is UpdateCheckResult.Available)
            val info = (result as UpdateCheckResult.Available).updateInfo
            assertEquals("v1.5.3", info.tagName)
            assertEquals(
                "https://github.com/naveeneppalapally/AerialViews-Plus/releases/download/v1.5.3/AerialViews-Plus-v1.5.3.apk",
                info.downloadUrl,
            )
            assertTrue(info.releaseNotes.contains("Fixed YouTube playback"))
            assertEquals(1, requestedUrls.size)
            assertTrue(requestedUrls.none { it.endsWith("update-metadata.json") })
        }

    @Test
    @DisplayName("Redirect fallback skips update-metadata.json when already up to date")
    fun testRedirectFallbackSkipsMetadataWhenUpToDate() =
        runTest {
            val requestedUrls = mutableListOf<String>()
            val result =
                UpdateCheckerHelper.checkForUpdateInternal(
                    currentVersion = "1.5.2",
                    httpGet = { url, _, followRedirects ->
                        requestedUrls.add(url)
                        when {
                            url.contains("/releases/latest") && !followRedirects -> {
                                UpdateCheckerHelper.HttpFetchResult(
                                    code = 302,
                                    location = "https://github.com/naveeneppalapally/AerialViews-Plus/releases/tag/v1.5.2",
                                )
                            }

                            else -> {
                                UpdateCheckerHelper.HttpFetchResult(code = 403)
                            }
                        }
                    },
                )
            assertEquals(UpdateCheckResult.UpToDate, result)
            assertEquals(2, requestedUrls.size)
            assertTrue(requestedUrls.none { it.endsWith("update-metadata.json") })
        }

    @Test
    @DisplayName("Redirect fallback still uses update-metadata.json or APK naming fallback when newer release exists")
    fun testRedirectFallbackPreservesUpgradeBehavior() =
        runTest {
            val requestedUrls = mutableListOf<String>()
            val result =
                UpdateCheckerHelper.checkForUpdateInternal(
                    currentVersion = "1.5.2",
                    httpGet = { url, _, followRedirects ->
                        requestedUrls.add(url)
                        when {
                            url.contains("/releases/latest") && !followRedirects -> {
                                UpdateCheckerHelper.HttpFetchResult(
                                    code = 302,
                                    location = "https://github.com/naveeneppalapally/AerialViews-Plus/releases/tag/v1.5.3",
                                )
                            }

                            url.endsWith("update-metadata.json") -> {
                                UpdateCheckerHelper.HttpFetchResult(code = 404)
                            }

                            else -> {
                                UpdateCheckerHelper.HttpFetchResult(code = 403)
                            }
                        }
                    },
                )
            assertTrue(result is UpdateCheckResult.Available)
            val info = (result as UpdateCheckResult.Available).updateInfo
            assertEquals("v1.5.3", info.tagName)
            assertEquals(
                "https://github.com/naveeneppalapally/AerialViews-Plus/releases/download/v1.5.3/AerialViews-Plus-v1.5.3.apk",
                info.downloadUrl,
            )
            assertEquals(3, requestedUrls.size)
            assertTrue(requestedUrls.last().endsWith("/v1.5.3/update-metadata.json"))
        }
}
