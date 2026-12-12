package com.neilturner.aerialviews.utils

import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test
import java.io.IOException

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
    @DisplayName("API check picks exact canonical APK without fetching update-metadata.json")
    fun testApiCheckSkipsMetadataDownloadAndSelectsCanonicalApk() =
        runTest {
            val requestedUrls = mutableListOf<String>()
            val apiJson =
                """
                {
                  "tag_name": "v1.5.3",
                  "body": "## What's changed\nFixed YouTube playback",
                  "assets": [
                    {
                      "name": "other-debug.apk",
                      "browser_download_url": "https://github.com/naveeneppalapally/AerialViews-Plus/releases/download/v1.5.3/other-debug.apk"
                    },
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
    @DisplayName("Network exception and malformed JSON on API fall back cleanly to redirect path")
    fun testApiExceptionAndMalformedJsonFallBackToRedirect() =
        runTest {
            val exceptionResult =
                UpdateCheckerHelper.checkForUpdateInternal(
                    currentVersion = "1.5.2",
                    httpGet = { url, _, followRedirects ->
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
                                throw IOException("Transient network timeout")
                            }
                        }
                    },
                )
            assertTrue(exceptionResult is UpdateCheckResult.Available)
            assertEquals("v1.5.3", (exceptionResult as UpdateCheckResult.Available).updateInfo.tagName)

            val malformedResult =
                UpdateCheckerHelper.checkForUpdateInternal(
                    currentVersion = "1.5.2",
                    httpGet = { url, _, followRedirects ->
                        when {
                            url.contains("/releases/latest") && !followRedirects -> {
                                UpdateCheckerHelper.HttpFetchResult(
                                    code = 302,
                                    location = "https://github.com/naveeneppalapally/AerialViews-Plus/releases/tag/v1.5.2",
                                )
                            }

                            else -> {
                                UpdateCheckerHelper.HttpFetchResult(code = 200, body = "{not valid json")
                            }
                        }
                    },
                )
            assertEquals(UpdateCheckResult.UpToDate, malformedResult)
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
    @DisplayName("Tampered or malformed update-metadata.json is rejected and falls back to canonical APK URL")
    fun testRedirectFallbackRejectsMismatchedMetadata() =
        runTest {
            val tamperedMetadata =
                """
                {
                  "tagName": "v1.5.3",
                  "downloadUrl": "https://evil.example.com/fake.apk",
                  "releaseNotes": "Spoofed"
                }
                """.trimIndent()
            val result =
                UpdateCheckerHelper.checkForUpdateInternal(
                    currentVersion = "1.5.2",
                    httpGet = { url, _, followRedirects ->
                        when {
                            url.contains("/releases/latest") && !followRedirects -> {
                                UpdateCheckerHelper.HttpFetchResult(
                                    code = 302,
                                    location = "https://github.com/naveeneppalapally/AerialViews-Plus/releases/tag/v1.5.3",
                                )
                            }

                            url.endsWith("update-metadata.json") -> {
                                UpdateCheckerHelper.HttpFetchResult(code = 200, body = tamperedMetadata)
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
            assertEquals("", info.releaseNotes)

            // Reject mismatched versionName or apkFileName even when tagName & downloadUrl look valid
            val badVersionMeta =
                """
                {
                  "tagName": "v1.5.3",
                  "versionName": "1.5.2",
                  "apkFileName": "AerialViews-Plus-v1.5.3.apk",
                  "downloadUrl": "https://github.com/naveeneppalapally/AerialViews-Plus/releases/download/v1.5.3/AerialViews-Plus-v1.5.3.apk",
                  "releaseNotes": "Wrong version"
                }
                """.trimIndent()
            assertEquals(null, UpdateCheckerHelper.parseReleaseMetadataJson(badVersionMeta, "v1.5.3"))

            val badFilenameMeta =
                """
                {
                  "tagName": "v1.5.3",
                  "versionName": "1.5.3",
                  "apkFileName": "other.apk",
                  "downloadUrl": "https://github.com/naveeneppalapally/AerialViews-Plus/releases/download/v1.5.3/AerialViews-Plus-v1.5.3.apk",
                  "releaseNotes": "Wrong filename"
                }
                """.trimIndent()
            assertEquals(null, UpdateCheckerHelper.parseReleaseMetadataJson(badFilenameMeta, "v1.5.3"))
        }
}
