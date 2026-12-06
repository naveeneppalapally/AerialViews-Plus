package com.neilturner.aerialviews.utils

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
}
