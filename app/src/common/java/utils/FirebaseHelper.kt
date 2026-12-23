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
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Locale

object FirebaseHelper {
    @Volatile
    private var enabled = false

    internal fun initialize(context: Context) {
        try {
            if (!OfficialDiagnostics.allowed(context)) return
            val options = FirebaseOptions.fromResource(context) ?: return
            if (options.projectId != "aerialviews-plus") return
            FirebaseApp.initializeApp(context, options)
            val sdk = Firebase.crashlytics
            sdk.setCustomKey("official_version", BuildConfig.VERSION_NAME)
            sdk.setCustomKey("official_code", BuildConfig.VERSION_CODE)
            sdk.setCustomKey("source_commit", BuildConfig.DIAGNOSTICS_COMMIT)
            sdk.setCustomKey("distribution", BuildConfig.FLAVOR)
            sdk.setCrashlyticsCollectionEnabled(true)
            enabled = true
            Firebase.analytics.setAnalyticsCollectionEnabled(true)
            FirebasePerformance.getInstance().isPerformanceCollectionEnabled = true
        } catch (_: Exception) {
            Log.w("FirebaseHelper", "Diagnostics initialization incomplete")
        }
    }

    internal fun recordPlaybackIssue(diagnostic: PlaybackDiagnostic) {
        if (BuildConfig.DEBUG) {
            Log.d("PlaybackDiagnostic", "${diagnostic.issue} codec=${diagnostic.codec} totals=${diagnostic.totals}")
            return
        }
        if (!enabled) return
        val sdk = Firebase.crashlytics
        if (!sdk.isCrashlyticsCollectionEnabled) return
        val keys =
            CustomKeysAndValues
                .Builder()
                .putString("playback_issue", diagnostic.issue.name)
                .putLong("process_starts", diagnostic.totals.starts)
                .putLong("process_mean_startup_ms", diagnostic.totals.meanStartupMs)
                .putLong("process_playback_errors", diagnostic.totals.failures)
                .putLong("process_recoveries", diagnostic.totals.recoveries)
                .apply { diagnostic.codec?.let { putString("video_codec", it.name) } }
                .build()
        sdk.recordException(diagnostic, keys)
    }

    private const val LOGGING_END_DATE = "2026-11-01"

    private fun isWithinLoggingPeriod(): Boolean {
        val simpleDateFormat = SimpleDateFormat("yyyy-MM-dd", Locale.getDefault())
        val endDate = simpleDateFormat.parse(LOGGING_END_DATE)
        val currentDate = Calendar.getInstance().time
        return currentDate.before(endDate)
    }

    fun analyticsScreenView(
        screenName: String,
        screenClass: Any,
    ) {
        if (!enabled) return
        val parameters =
            Bundle().apply {
                putString(FirebaseAnalytics.Param.SCREEN_NAME, screenName)
                putString(FirebaseAnalytics.Param.SCREEN_CLASS, screenClass::class.java.simpleName)
            }
        Firebase.analytics.logEvent(FirebaseAnalytics.Event.SCREEN_VIEW, parameters)
    }

    fun analyticsEvent(
        eventName: String,
        parameters: Bundle,
        alwaysLog: Boolean = false,
    ) {
        if (enabled && (isWithinLoggingPeriod() || alwaysLog)) {
            Firebase.analytics.logEvent(eventName, parameters)
        }
    }

    fun crashlyticsException(
        ex: Throwable?,
        alwaysLog: Boolean = false,
    ) {
        if (enabled && (isWithinLoggingPeriod() || alwaysLog)) {
            ex?.let {
                Firebase.crashlytics.recordException(ex)
            }
        }
    }

    fun crashlyticsLogMessage(
        error: String,
        alwaysLog: Boolean = false,
    ) {
        if (enabled && (isWithinLoggingPeriod() || alwaysLog)) {
            Firebase.crashlytics.log(error)
        }
    }

    fun <T> crashlyticsLogKeys(
        key: String,
        value: T,
        alwaysLog: Boolean = false,
    ) {
        if (enabled && (isWithinLoggingPeriod() || alwaysLog)) {
            when (value) {
                is String -> Firebase.crashlytics.setCustomKey(key, value)
                is Int -> Firebase.crashlytics.setCustomKey(key, value)
                is Long -> Firebase.crashlytics.setCustomKey(key, value)
                is Float -> Firebase.crashlytics.setCustomKey(key, value)
                is Double -> Firebase.crashlytics.setCustomKey(key, value)
                is Boolean -> Firebase.crashlytics.setCustomKey(key, value)
                else -> Firebase.crashlytics.setCustomKey(key, value.toString())
            }
        }
    }
}
