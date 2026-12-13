package com.neilturner.aerialviews.utils

import android.os.Bundle
import android.util.Log
import com.google.firebase.Firebase
import com.google.firebase.FirebaseApp
import com.google.firebase.analytics.FirebaseAnalytics
import com.google.firebase.analytics.analytics
import com.google.firebase.crashlytics.CustomKeysAndValues
import com.google.firebase.crashlytics.crashlytics
import com.neilturner.aerialviews.BuildConfig
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Locale

object FirebaseHelper {
    internal fun recordPlaybackIssue(diagnostic: PlaybackDiagnostic) {
        if (BuildConfig.DEBUG) {
            Log.d("PlaybackDiagnostic", "${diagnostic.issue} codec=${diagnostic.codec} totals=${diagnostic.totals}")
            return
        }
        if (FirebaseApp.getInstance().options.projectId != "aerialviews-plus") return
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
        if (isWithinLoggingPeriod() || alwaysLog) {
            Firebase.analytics.logEvent(eventName, parameters)
        }
    }

    fun crashlyticsException(
        ex: Throwable?,
        alwaysLog: Boolean = false,
    ) {
        if (isWithinLoggingPeriod() || alwaysLog) {
            ex?.let {
                Firebase.crashlytics.recordException(ex)
            }
        }
    }

    fun crashlyticsLogMessage(
        error: String,
        alwaysLog: Boolean = false,
    ) {
        if (isWithinLoggingPeriod() || alwaysLog) {
            Firebase.crashlytics.log(error)
        }
    }

    fun <T> crashlyticsLogKeys(
        key: String,
        value: T,
        alwaysLog: Boolean = false,
    ) {
        if (isWithinLoggingPeriod() || alwaysLog) {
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
