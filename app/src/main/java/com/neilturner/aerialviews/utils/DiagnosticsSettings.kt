package com.neilturner.aerialviews.utils

import android.content.Context
import android.content.SharedPreferences
import com.neilturner.aerialviews.BuildConfig

/** Deliberately outside ordinary preferences: importing or restoring a settings file is not consent. */
internal object DiagnosticsSettings {
    const val CRASH = "send_crash_diagnostics"
    const val USAGE = "share_usage_metrics"

    internal fun store(context: Context) =
        DiagnosticsChoices(context.getSharedPreferences("local_diagnostics_choices", Context.MODE_PRIVATE), BuildConfig.CRASH_DEFAULT_ON)

    fun read(
        context: Context,
        key: String,
    ) = store(context).read(key)

    @Synchronized
    fun set(
        context: Context,
        key: String,
        value: Boolean,
    ): Boolean {
        if (!OfficialDiagnostics.allowed(context)) return false
        // Revoke reportable history before a possibly interrupted disk write or SDK reconfiguration.
        if (key == CRASH && !value) PlaybackMetrics.reporting.revoke()
        val saved = store(context).set(key, value)
        // SharedPreferences commits update memory even if the disk write fails. Never keep the
        // current process authorized after a failed opt-out, and do not report that it was saved.
        if (saved || !value) FirebaseHelper.initialize(context.applicationContext)
        return saved
    }
}

internal class DiagnosticsChoices(
    private val store: SharedPreferences,
    private val defaultCrashOn: Boolean,
) {
    fun read(key: String): Boolean =
        try {
            store.getBoolean(key, key == DiagnosticsSettings.CRASH && defaultCrashOn)
        } catch (_: ClassCastException) {
            false
        }

    fun set(
        key: String,
        value: Boolean,
    ): Boolean {
        if (key != DiagnosticsSettings.CRASH && key != DiagnosticsSettings.USAGE) return false
        if (key == DiagnosticsSettings.USAGE && value && !read(DiagnosticsSettings.CRASH)) return false
        val change = store.edit().putBoolean(key, value)
        if (key == DiagnosticsSettings.CRASH && !value) change.putBoolean(DiagnosticsSettings.USAGE, false)
        // Persist the fence atomically with consent BEFORE a third-party SDK may persist its own override.
        // Only explicit changes in Settings do synchronous writes; never a playback callback.
        if ((key == DiagnosticsSettings.USAGE && value) || read(DiagnosticsSettings.USAGE)) {
            change.putBoolean(USAGE_MAY_BE_ON, true)
        }
        return change.commit()
    }

    fun canOpenSdk(usageRequested: Boolean): Boolean = usageRequested || !store.contains(USAGE_MAY_BE_ON)

    fun confirmUsageDisabled() {
        // An enable failure may have just rolled back at the SDK while the user still opts in.
        // Preserve the fence for the next process's retry; it could succeed without a settings edit.
        if (!read(DiagnosticsSettings.USAGE) && store.contains(USAGE_MAY_BE_ON)) {
            store.edit().remove(USAGE_MAY_BE_ON).apply()
        }
    }

    private companion object {
        const val USAGE_MAY_BE_ON = "usage_sdk_may_be_on"
    }
}

/** Separate crash and usage collection: optional SDK failure cannot suppress real crashes. */
internal interface DiagnosticsBackend {
    fun crashes(enabled: Boolean)

    fun usage(enabled: Boolean)
}

/** Only an eligible, permitted process opens the SDK. An opt-out never creates a connection. */
internal class DiagnosticsGate {
    @Volatile
    var reportingPeriod: PlaybackMetrics? = null
        private set
    val crashes: Boolean get() = reportingPeriod != null
    private var usage = false
    private var backend: DiagnosticsBackend? = null

    @Synchronized
    fun update(
        official: Boolean,
        crashOpt: Boolean,
        usageOpt: Boolean,
        connect: () -> DiagnosticsBackend?,
    ) {
        val allowed = official && crashOpt
        if (!allowed) reportingPeriod = null
        usage = false
        val sink = backend ?: if (allowed) runCatchingSdk(connect)?.also { backend = it } else null
        if (sink == null) return
        if (runCatchingSdk { sink.crashes(allowed) } != null) {
            if (allowed && reportingPeriod == null) reportingPeriod = PlaybackMetrics()
        } else {
            reportingPeriod = null
            runCatchingSdk { sink.crashes(false) }
        }
        val extras = crashes && usageOpt
        if (runCatchingSdk { sink.usage(extras) } != null) {
            usage = extras
        } else {
            runCatchingSdk { sink.usage(false) }
        }
    }

    @Synchronized
    fun revoke() {
        reportingPeriod = null
        usage = false
    }

    @Synchronized
    fun ifEnabled(record: () -> Unit) {
        if (crashes) runCatchingSdk(record)
    }

    @Synchronized
    fun ifCurrent(
        period: PlaybackMetrics?,
        record: () -> Unit,
    ) {
        if (period != null && period === reportingPeriod) runCatchingSdk(record)
    }

    @Synchronized
    fun ifUsageEnabled(record: () -> Unit) {
        if (usage) runCatchingSdk(record)
    }

    private inline fun <T> runCatchingSdk(block: () -> T): T? =
        try {
            block()
        } catch (_: Exception) {
            null
        }
}

// The SDKs persist settings independently. A failed Analytics call must not leave Performance enabled.
// Enabling is sequential (no collection after failed consent); disabling always attempts every control.
internal fun setUsageCollection(
    enabled: Boolean,
    consent: (Boolean) -> Unit,
    analytics: (Boolean) -> Unit,
    performance: (Boolean) -> Unit,
) {
    if (enabled) {
        consent(true)
        analytics(true)
        performance(true)
        return
    }
    var completed = true
    for (disable in listOf(consent, analytics, performance)) {
        try {
            disable(false)
        } catch (_: Exception) {
            completed = false
        }
    }
    check(completed) { "Optional collection shutdown incomplete" }
}
