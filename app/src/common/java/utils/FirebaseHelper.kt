package com.neilturner.aerialviews.utils

import android.content.Context
import android.os.Bundle
import android.util.Log
import com.google.firebase.Firebase
import com.google.firebase.FirebaseApp
import com.google.firebase.FirebaseOptions
import com.google.firebase.analytics.FirebaseAnalytics
import com.google.firebase.analytics.analytics
import com.google.firebase.crashlytics.CustomKeysAndValues
import com.google.firebase.crashlytics.crashlytics
import com.google.firebase.perf.FirebasePerformance
import com.neilturner.aerialviews.BuildConfig

object FirebaseHelper {
    private val gate = PlaybackMetrics.reporting

    internal val acceptsPlaybackIssues: Boolean get() = BuildConfig.DEBUG || gate.crashes

    internal fun initialize(context: Context) {
        val official = OfficialDiagnostics.allowed(context)
        val usage = official && DiagnosticsSettings.read(context, DiagnosticsSettings.USAGE)
        gate.update(
            official,
            official && DiagnosticsSettings.read(context, DiagnosticsSettings.CRASH),
            usage,
        ) {
            // On cold start an old runtime override could win before initializeApp returns.
            if (DiagnosticsSettings.store(context).canOpenSdk(usage)) connect(context.applicationContext) else null
        }
    }

    private fun connect(context: Context): DiagnosticsBackend? {
        val options = FirebaseOptions.fromResource(context) ?: return null
        if (options.projectId != "aerialviews-plus") return null
        val app =
            FirebaseApp.getApps(context).firstOrNull { it.name == FirebaseApp.DEFAULT_APP_NAME }
                ?: FirebaseApp.initializeApp(context, options)
        if (app.options != options) return null
        return object : DiagnosticsBackend {
            private var identified = false

            override fun crashes(enabled: Boolean) {
                val sdk = Firebase.crashlytics
                if (enabled && !identified) {
                    // Do this only after the gate retains its revocation handle. If a setter fails,
                    // disabling this backend never requires successful identification.
                    sdk.setCustomKey("official_version", BuildConfig.VERSION_NAME)
                    sdk.setCustomKey("official_code", BuildConfig.VERSION_CODE)
                    sdk.setCustomKey("source_commit", BuildConfig.DIAGNOSTICS_COMMIT)
                    sdk.setCustomKey("distribution", BuildConfig.FLAVOR)
                    sdk.setCustomKey("extractor_version", BuildConfig.NEWPIPE_VERSION)
                    identified = true
                }
                sdk.setCrashlyticsCollectionEnabled(enabled)
                if (!enabled) sdk.deleteUnsentReports()
            }

            override fun usage(enabled: Boolean) {
                setUsageCollection(
                    enabled,
                    consent = { allow ->
                        val value = if (allow) FirebaseAnalytics.ConsentStatus.GRANTED else FirebaseAnalytics.ConsentStatus.DENIED
                        Firebase.analytics.setConsent(mapOf(FirebaseAnalytics.ConsentType.ANALYTICS_STORAGE to value))
                    },
                    analytics = { Firebase.analytics.setAnalyticsCollectionEnabled(it) },
                    performance = { FirebasePerformance.getInstance().isPerformanceCollectionEnabled = it },
                )
                if (!enabled) DiagnosticsSettings.store(context).confirmUsageDisabled()
            }
        }
    }

    internal fun recordPlaybackIssue(diagnostic: PlaybackDiagnostic) {
        if (BuildConfig.DEBUG) {
            Log.d("PlaybackDiagnostic", diagnostic.issue.name)
            return
        }
        gate.ifCurrent(diagnostic.period) {
            val sdk = Firebase.crashlytics
            if (!sdk.isCrashlyticsCollectionEnabled) return@ifCurrent
            val keys =
                CustomKeysAndValues
                    .Builder()
                    .putString("playback_issue", diagnostic.issue.name)
                    .putLong("process_starts", diagnostic.totals.starts)
                    .putLong("process_mean_startup_ms", diagnostic.totals.meanStartupMs)
                    .putLong("process_playback_errors", diagnostic.totals.failures)
                    .putLong("process_recoveries", diagnostic.totals.recoveries)
                    .apply {
                        diagnostic.codec?.let { putString("video_codec", it.name) }
                        if (diagnostic.totals.recoveries > 0) {
                            putString("process_mean_recovery_time", diagnostic.totals.meanRecoveryTime.name)
                            putString("process_last_confirmed_recovery", diagnostic.totals.lastRecovery.name)
                        }
                        diagnostic.fields.forEach { (key, value) -> putString(key.name.lowercase(), value) }
                    }.build()
            sdk.recordException(diagnostic, keys)
        }
    }

    fun analyticsScreenView(
        screenName: String,
        screenClass: Any,
    ) = gate.ifUsageEnabled {
        val parameters =
            Bundle().apply {
                putString(FirebaseAnalytics.Param.SCREEN_NAME, screenName)
                putString(FirebaseAnalytics.Param.SCREEN_CLASS, screenClass::class.java.simpleName)
            }
        Firebase.analytics.logEvent(FirebaseAnalytics.Event.SCREEN_VIEW, parameters)
    }

    // Legacy open-ended helpers formerly had a date window. No raw errors, text, keys or bundles
    // can enter Firebase even on devices with an incorrect clock. Keep call sites source-compatible.
    @Suppress("UNUSED_PARAMETER")
    fun analyticsEvent(
        eventName: String,
        parameters: Bundle,
        alwaysLog: Boolean = false,
    ) = Unit

    @Suppress("UNUSED_PARAMETER")
    fun crashlyticsException(
        ex: Throwable?,
        alwaysLog: Boolean = false,
    ) = Unit

    @Suppress("UNUSED_PARAMETER")
    fun crashlyticsLogMessage(
        error: String,
        alwaysLog: Boolean = false,
    ) = Unit

    @Suppress("UNUSED_PARAMETER")
    fun <T> crashlyticsLogKeys(
        key: String,
        value: T,
        alwaysLog: Boolean = false,
    ) = Unit
}
