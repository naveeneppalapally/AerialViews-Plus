package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import android.content.SharedPreferences
import androidx.preference.PreferenceManager
import androidx.work.Data
import androidx.work.ListenableWorker
import androidx.work.WorkerParameters
import com.neilturner.aerialviews.providers.curated.CatalogSyncResult
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.curated.RemoteCatalogUpdater
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.mockk
import io.mockk.mockkObject
import io.mockk.mockkStatic
import io.mockk.unmockkAll
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class YouTubeRefreshWorkerTest {
    @AfterEach
    fun tearDown() {
        unmockkAll()
    }

    @Test
    fun `worker skips remote sync when YouTube source is disabled`() =
        runTest {
            val context = mockk<Context>(relaxed = true)
            val prefs = InMemorySharedPreferences(mutableMapOf(YouTubeSourceRepository.KEY_ENABLED to false))
            mockkStatic(PreferenceManager::class)
            every { PreferenceManager.getDefaultSharedPreferences(context) } returns prefs

            val params = mockk<WorkerParameters>(relaxed = true)
            every { params.inputData } returns Data.EMPTY

            mockkObject(RemoteCatalogUpdater.Companion)
            val worker = YouTubeRefreshWorker(context, params)
            val result = worker.doWork()

            assertEquals(ListenableWorker.Result.success(), result)
            coVerify(exactly = 0) { RemoteCatalogUpdater.get(any()) }
        }

    @Test
    fun `worker runs remote catalog sync and refreshes curated playlist even when remote sync fails gracefully`() =
        runTest {
            val context = mockk<Context>(relaxed = true)
            val prefs = InMemorySharedPreferences(mutableMapOf(YouTubeSourceRepository.KEY_ENABLED to true))
            mockkStatic(PreferenceManager::class)
            every { PreferenceManager.getDefaultSharedPreferences(context) } returns prefs

            val params = mockk<WorkerParameters>(relaxed = true)
            val inputData = mockk<Data>()
            every { inputData.getBoolean(YouTubeRefreshWorker.KEY_FORCE_CATALOG_SYNC, false) } returns true
            every { inputData.getBoolean(YouTubeRefreshWorker.KEY_FORCE_SEARCH_REFRESH, false) } returns false
            every { params.inputData } returns inputData

            val updater = mockk<RemoteCatalogUpdater>()
            coEvery { updater.sync(force = true) } returns CatalogSyncResult.Failed("offline")
            mockkObject(RemoteCatalogUpdater.Companion)
            every { RemoteCatalogUpdater.get(context) } returns updater

            val repo = mockk<CuratedRepository>()
            coEvery { repo.playlist() } returns emptyList()
            mockkObject(CuratedRepository.Companion)
            every { CuratedRepository.get(context) } returns repo

            val worker = YouTubeRefreshWorker(context, params)
            val result = worker.doWork()

            assertEquals(ListenableWorker.Result.success(), result)
            coVerify(exactly = 1) { updater.sync(force = true) }
            coVerify(exactly = 1) { repo.playlist() }
        }
}
