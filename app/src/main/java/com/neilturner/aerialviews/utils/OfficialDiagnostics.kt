package com.neilturner.aerialviews.utils

import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import com.neilturner.aerialviews.BuildConfig
import java.security.MessageDigest

internal object OfficialDiagnostics {
    fun allowed(context: Context): Boolean =
        eligible(
            context.packageName,
            BuildConfig.FLAVOR,
            BuildConfig.BUILD_TYPE,
            BuildConfig.DEBUG || BuildConfig.TEST_CONFIG,
            BuildConfig.DIAGNOSTICS_COMMIT,
            BuildConfig.OFFICIAL_SIGNER,
        ) { currentSigners(context) }

    internal fun eligible(
        packageName: String,
        flavor: String,
        buildType: String,
        testing: Boolean,
        commit: String,
        expectedSigner: String,
        signers: () -> List<ByteArray>,
    ): Boolean {
        if (testing || flavor != "github" || buildType != "release" ||
            packageName != "com.naveen.aerialviewsplus" || !commit.matches(Regex("[0-9a-f]{40}"))
        ) {
            return false
        }

        return try {
            val signer = signers().singleOrNull() ?: return false
            signer.isNotEmpty() && MessageDigest.getInstance("SHA-256").digest(signer).toHexString() == expectedSigner
        } catch (_: Exception) {
            false
        }
    }

    // Compare only the current signer. A historical certificate is insufficient.
    @Suppress("DEPRECATION")
    private fun currentSigners(context: Context): List<ByteArray> {
        val pm = context.packageManager
        val signatures =
            if (Build.VERSION.SDK_INT >= 28) {
                pm
                    .getPackageInfo(context.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
                    .signingInfo
                    ?.apkContentsSigners
            } else {
                pm.getPackageInfo(context.packageName, PackageManager.GET_SIGNATURES).signatures
            }
        return signatures.orEmpty().map { it.toByteArray() }
    }
}
