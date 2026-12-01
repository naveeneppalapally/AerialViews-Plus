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
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.transformLatest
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
    private val reloads = MutableSharedFlow<Boolean>(extraBufferCapacity = 1)
    private val _syncEvents = MutableSharedFlow<CatalogSyncResult>(extraBufferCapacity = 1)
    val syncEvents = _syncEvents.asSharedFlow()

    @OptIn(ExperimentalCoroutinesApi::class)
    val catalogState =
        merge(
            CatalogChanges.observe(application).map { false },
            CuratedRepository.get(application).historyChanges().map { false },
            reloads,
        ).transformLatest { forceRemoteSync ->
            emit(CatalogCountState.Loading)
            try {
                if (forceRemoteSync) {
                    val result = RemoteCatalogUpdater.get(getApplication()).sync(force = true)
                    _syncEvents.tryEmit(result)
                }
                emit(CatalogCountState.Ready(CuratedRepository.get(application).statistics()))
            } catch (exception: CancellationException) {
                throw exception
            } catch (exception: Exception) {
                Timber.e(exception, "Catalog statistics unavailable")
                emit(CatalogCountState.Failed)
            }
        }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(0), CatalogCountState.Loading)

    fun refreshNow() {
        reloads.tryEmit(true)
    }
}
