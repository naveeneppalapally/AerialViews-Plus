package com.neilturner.aerialviews.providers.curated

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import timber.log.Timber

/** One ordered writer per renderer, independent of its cancellable stream-resolution scope. */
class PlaybackHistoryQueue(
    private val repository: CuratedRepository,
) {
    private data class Event(
        val id: String,
        val position: Long,
        val discontinuity: Boolean,
        val close: Boolean,
        val rendered: Boolean,
        val uncertain: Boolean,
        val skipped: Boolean,
        val done: CompletableDeferred<Unit>,
    )

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val events = Channel<Event>(64)

    init {
        scope.launch {
            for (event in events) {
                try {
                    if (event.uncertain) {
                        repository.abandon(event.id)
                    } else {
                        repository.progress(event.id, event.position, event.discontinuity, event.close, event.rendered, event.skipped)
                    }
                    event.done.complete(Unit)
                } catch (error: Exception) {
                    // Never release a portion after an earlier checkpoint failed.
                    runCatching { repository.abandon(event.id) }
                    Timber.e(error, "Playback history commit failed; selected portion quarantined")
                    event.done.completeExceptionally(error)
                }
            }
            scope.coroutineContext[kotlinx.coroutines.Job]?.cancel()
        }
    }

    fun record(
        id: String,
        position: Long,
        discontinuity: Boolean = false,
        close: Boolean = false,
        rendered: Boolean = true,
        uncertain: Boolean = false,
        skipped: Boolean = false,
    ): CompletableDeferred<Unit> {
        val done = CompletableDeferred<Unit>()
        if (id.isBlank()) {
            done.complete(Unit)
            return done
        }
        if (!events.trySend(Event(id, position, discontinuity, close, rendered, uncertain, skipped, done)).isSuccess) {
            scope.launch { repository.abandon(id) }
            done.completeExceptionally(IllegalStateException("History writer unavailable"))
        }
        return done
    }

    fun finish() {
        events.close()
    } // Drains accepted finalization even after the player scope is cancelled.
}
