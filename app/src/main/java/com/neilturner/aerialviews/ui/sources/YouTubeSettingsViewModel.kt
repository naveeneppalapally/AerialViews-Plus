package com.neilturner.aerialviews.ui.sources

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.neilturner.aerialviews.providers.curated.CatalogChanges
import com.neilturner.aerialviews.providers.curated.CatalogStatistics
import com.neilturner.aerialviews.providers.curated.CatalogSyncResult
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.RemoteCatalogUpdater
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.transformLatest
import kotlinx.coroutines.launch
import timber.log.Timber

sealed interface CatalogCountState {
    data object Loading : CatalogCountState

    data class Ready(
        val statistics: CatalogStatistics,
    ) : CatalogCountState

    data object Failed : CatalogCountState
}

class YouTubeSettingsViewModel(
    application: Application,
) : AndroidViewModel(application) {
    private val reloads = MutableSharedFlow<Unit>(extraBufferCapacity = 1)
    private val _syncEvents = Channel<CatalogSyncResult>(Channel.BUFFERED)
    val syncEvents = _syncEvents.receiveAsFlow()
    private val _isRefreshing = MutableStateFlow(false)
    val isRefreshing: StateFlow<Boolean> = _isRefreshing.asStateFlow()
    private var refreshJob: Job? = null

    @OptIn(ExperimentalCoroutinesApi::class)
    val catalogState =
        merge(
            CatalogChanges.observe(application),
            CuratedRepository.get(application).historyChanges(),
            reloads,
        ).transformLatest {
            try {
                emit(CatalogCountState.Ready(CuratedRepository.get(application).statistics()))
            } catch (exception: CancellationException) {
                throw exception
            } catch (exception: Exception) {
                Timber.e(exception, "Catalog statistics unavailable")
                emit(CatalogCountState.Failed)
            }
        }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), CatalogCountState.Loading)

    fun refreshNow() {
        if (refreshJob?.isActive == true) return
        _isRefreshing.value = true
        refreshJob =
            viewModelScope.launch {
                try {
                    val result =
                        try {
                            RemoteCatalogUpdater.get(getApplication()).sync(force = true, emitUpdateNotice = false)
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (exception: Exception) {
                            Timber.e(exception, "Remote catalog refresh failed")
                            CatalogSyncResult.Failed(exception.message ?: exception.javaClass.simpleName, exception)
                        }
                    _syncEvents.send(result)
                    reloads.tryEmit(Unit)
                } finally {
                    _isRefreshing.value = false
                }
            }
    }
}
