package com.neilturner.aerialviews.ui.core

import timber.log.Timber
import java.io.FilterInputStream
import java.io.InputStream

/** The image decoder owns the whole SMB session until it closes its stream. */
internal class SambaImageResources private constructor() {
    private val handles = ArrayDeque<AutoCloseable>()

    fun <T : AutoCloseable> own(handle: T): T {
        handles.addFirst(handle)
        return handle
    }

    @Synchronized
    private fun finish(primary: Throwable?) {
        var failure = primary
        while (handles.isNotEmpty()) {
            try {
                handles.removeFirst().close()
            } catch (ex: Throwable) {
                if (failure == null) {
                    failure = ex
                } else if (failure !== ex) {
                    failure.addSuppressed(ex)
                }
            }
        }
        if (primary == null && failure != null) throw failure
    }

    companion object {
        fun open(acquire: SambaImageResources.() -> InputStream): InputStream {
            val resources = SambaImageResources()
            try {
                val input = resources.own(resources.acquire())
                return object : FilterInputStream(input) {
                    override fun close() {
                        try {
                            resources.finish(null)
                        } catch (ex: Exception) {
                            // Preserve a successful image when only the SMB teardown failed.
                            Timber.w("Could not fully close SMB image resources (%s)", ex.javaClass.simpleName)
                        }
                    }
                }
            } catch (ex: Throwable) {
                resources.finish(ex)
                throw ex
            }
        }
    }
}
