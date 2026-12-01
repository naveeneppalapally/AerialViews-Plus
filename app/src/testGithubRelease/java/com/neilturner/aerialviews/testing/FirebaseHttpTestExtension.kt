package com.neilturner.aerialviews.testing

import com.google.firebase.perf.network.FirebasePerfOkHttpClient
import io.mockk.every
import io.mockk.mockkStatic
import okhttp3.Call
import okhttp3.Callback
import org.junit.jupiter.api.extension.BeforeAllCallback
import org.junit.jupiter.api.extension.BeforeEachCallback
import org.junit.jupiter.api.extension.ExtensionContext

/** Release bytecode records Android performance metrics around HTTP. JVM tests exercise the real HTTP call. */
class FirebaseHttpTestExtension :
    BeforeAllCallback,
    BeforeEachCallback {
    override fun beforeAll(context: ExtensionContext) {
        stubFirebasePerf()
    }

    override fun beforeEach(context: ExtensionContext) {
        stubFirebasePerf()
    }

    private fun stubFirebasePerf() {
        mockkStatic(FirebasePerfOkHttpClient::class)
        every { FirebasePerfOkHttpClient.execute(any()) } answers { firstArg<Call>().execute() }
        every { FirebasePerfOkHttpClient.enqueue(any(), any()) } answers {
            firstArg<Call>().enqueue(secondArg<Callback>())
        }
    }
}
