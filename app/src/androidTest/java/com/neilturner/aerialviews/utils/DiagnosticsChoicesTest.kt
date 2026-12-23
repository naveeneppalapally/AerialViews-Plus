package com.neilturner.aerialviews.utils

import android.content.Context
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DiagnosticsChoicesTest {
    @Test
    fun savedChoiceOverridesReleaseDefaultButNeverOptsInToUsageOnUpgrade() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val prefs = context.getSharedPreferences("diagnostics_choices_fixture", Context.MODE_PRIVATE)
        assertTrue(prefs.edit().clear().commit())
        try {
            val normal = DiagnosticsChoices(prefs, true)
            assertTrue(normal.read(DiagnosticsSettings.CRASH))
            assertFalse(normal.read(DiagnosticsSettings.USAGE))
            val strict = DiagnosticsChoices(prefs, false)
            assertFalse(strict.read(DiagnosticsSettings.CRASH))
            assertFalse(strict.set(DiagnosticsSettings.USAGE, true))
            assertTrue(strict.set(DiagnosticsSettings.CRASH, true))
            assertTrue(strict.set(DiagnosticsSettings.USAGE, true))
            assertTrue(DiagnosticsChoices(prefs, false).read(DiagnosticsSettings.USAGE))
            assertTrue(normal.set(DiagnosticsSettings.CRASH, false))
            val upgrade = DiagnosticsChoices(prefs, true)
            assertFalse(upgrade.read(DiagnosticsSettings.CRASH))
            assertFalse(upgrade.read(DiagnosticsSettings.USAGE))
            // SDK permission may have survived process death between app opt-out and SDK revocation.
            assertFalse(upgrade.canOpenSdk(usageRequested = false))
            upgrade.confirmUsageDisabled()
            assertTrue(DiagnosticsChoices(prefs, true).canOpenSdk(usageRequested = false))
            assertTrue(prefs.edit().putString(DiagnosticsSettings.CRASH, "invalid").commit())
            assertFalse(upgrade.read(DiagnosticsSettings.CRASH))
        } finally {
            assertTrue(prefs.edit().clear().commit())
        }
    }

    @Test
    fun failedOptInRetryCannotMakeAnInterruptedRevocationLookSafe() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val prefs = context.getSharedPreferences("diagnostics_choices_retry_fixture", Context.MODE_PRIVATE)
        assertTrue(prefs.edit().clear().commit())
        try {
            val choices = DiagnosticsChoices(prefs, true)
            assertTrue(choices.set(DiagnosticsSettings.USAGE, true))
            val gate = DiagnosticsGate()
            var fail = true
            val backend =
                object : DiagnosticsBackend {
                    override fun crashes(enabled: Boolean) = Unit

                    override fun usage(enabled: Boolean) {
                        if (enabled && fail) error("unavailable")
                        if (!enabled) choices.confirmUsageDisabled()
                    }
                }
            gate.update(true, true, true) { backend } // enable fails, automatic rollback
            assertFalse(choices.canOpenSdk(false))
            fail = false
            DiagnosticsGate().update(true, true, true) { backend } // subsequent process succeeds, without a settings edit
            assertTrue(choices.set(DiagnosticsSettings.USAGE, false)) // process dies before applying the SDK revocation
            val restart = DiagnosticsChoices(prefs, true)
            assertFalse(restart.canOpenSdk(restart.read(DiagnosticsSettings.USAGE)))
        } finally {
            assertTrue(prefs.edit().clear().commit())
        }
    }
}
