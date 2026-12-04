package com.neilturner.aerialviews.providers.youtube

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

class YouTubeFeatureTest {
    @Test
    @DisplayName("Defaults follow the reported display height on TVs")
    fun tvUsesReportedDisplayHeight() {
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(1080))
        assertEquals("2160p", YouTubeFeature.defaultQualityForDisplay(2160))
    }

    @Test
    @DisplayName("Small screens default to 1080p for supersampled quality")
    fun smallScreensDefaultTo1080p() {
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(720))
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(720, supportsUhdDecoding = true))
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(768, supportsUhdDecoding = true))
    }

    @Test
    @DisplayName("UHD-capable 1080p setups default to 1440p while standard 1080p TVs stay on 1080p")
    fun uhdCapable1080pDefaultsTo1440p() {
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(1080, supportsUhdDecoding = false))
        assertEquals("1440p", YouTubeFeature.defaultQualityForDisplay(1080, supportsUhdDecoding = true))
    }

    @Test
    @DisplayName("Non-TV devices still follow the reported display height")
    fun nonTvUsesReportedHeight() {
        assertEquals("2160p", YouTubeFeature.defaultQualityForDisplay(2160))
        assertEquals("2160p", YouTubeFeature.defaultQualityForDisplay(2160, supportsUhdDecoding = true))
        assertEquals("1440p", YouTubeFeature.defaultQualityForDisplay(1440))
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(1080))
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(720))
    }
}
