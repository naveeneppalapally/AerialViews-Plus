package com.neilturner.aerialviews.utils

import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class OfficialDiagnosticsTest {
    private val certificate = "abc".encodeToByteArray()

    private fun eligible(
        name: String = "com.naveen.aerialviewsplus",
        flavor: String = "github",
        type: String = "release",
        testing: Boolean = false,
        commit: String = "a".repeat(40),
        signers: () -> List<ByteArray> = { listOf(certificate) },
    ) = OfficialDiagnostics.eligible(
        name,
        flavor,
        type,
        testing,
        commit,
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        signers,
    )

    @Test
    fun exactReleaseAndSignerAreEligible() = assertTrue(eligible())

    @Test
    fun rejectsReSignedOrAmbiguousPackages() {
        assertFalse(eligible { listOf("xyz".encodeToByteArray()) })
        assertFalse(eligible { listOf(certificate, certificate) })
        assertFalse(eligible { emptyList() })
        assertFalse(eligible { throw SecurityException() })
    }

    @Test
    fun ignoresOtherBuildsBeforeSignerLookup() {
        val unexpected = { throw AssertionError("unexpected signer lookup") }
        assertFalse(eligible(commit = "", signers = unexpected))
        assertFalse(eligible(commit = "not-a-commit", signers = unexpected))
        assertFalse(eligible(name = "other", signers = unexpected))
        assertFalse(eligible(flavor = "beta", signers = unexpected))
        assertFalse(eligible(type = "debug", signers = unexpected))
        assertFalse(eligible(type = "nonMinifiedRelease", signers = unexpected))
        assertFalse(eligible(testing = true, signers = unexpected))
    }
}
