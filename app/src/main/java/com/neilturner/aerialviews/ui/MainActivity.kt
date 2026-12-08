package com.neilturner.aerialviews.ui

import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Bundle
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.isVisible
import androidx.fragment.app.commit
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.preference.Preference
import androidx.preference.PreferenceFragmentCompat
import com.neilturner.aerialviews.BuildConfig
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.databinding.MainActivityBinding
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.UpdatePrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.curated.CatalogUpdateNotice
import com.neilturner.aerialviews.providers.curated.RemoteCatalogUpdater
import com.neilturner.aerialviews.ui.helpers.CatalogUpdateToastHelper
import com.neilturner.aerialviews.ui.helpers.PreferenceHelper
import com.neilturner.aerialviews.ui.helpers.ToastHelper
import com.neilturner.aerialviews.ui.screensaver.TestActivity
import com.neilturner.aerialviews.ui.settings.ImportExportFragment
import com.neilturner.aerialviews.utils.HomeUpdatePromptHelper
import com.neilturner.aerialviews.utils.UpdateCheckResult
import com.neilturner.aerialviews.utils.UpdateCheckerHelper
import com.neilturner.aerialviews.utils.UpdateDownloadSnapshot
import com.neilturner.aerialviews.utils.UpdateDownloadStatus
import com.neilturner.aerialviews.utils.UpdateInfo
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import timber.log.Timber

class MainActivity :
    AppCompatActivity(),
    PreferenceFragmentCompat.OnPreferenceStartFragmentCallback {
    private lateinit var binding: MainActivityBinding
    private lateinit var resultLauncher: ActivityResultLauncher<Intent>
    private var fromScreensaver = false
    private var updateDownloadId: Long = -1L
    private var startupUpdatePromptHandled = false
    private var isDownloadReceiverRegistered = false
    private var bannerDismissJob: Job? = null
    private var downloadProgressJob: Job? = null
    private var catalogOpenSyncJob: Job? = null
    private var lastAnnouncedCatalogGeneration: String? = null
    private var activeUpdateDialogHandle: HomeUpdatePromptHelper.UpdateDialogHandle? = null
    private var activeBannerView: View? = null

    private val downloadReceiver =
        object : BroadcastReceiver() {
            override fun onReceive(
                context: Context,
                intent: Intent,
            ) {
                val id = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1L)
                if (id <= 0L || id != updateDownloadId) return
                handleCompletedDownload(id)
            }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = MainActivityBinding.inflate(layoutInflater)
        setContentView(binding.root)

        if (savedInstanceState == null) {
            supportFragmentManager.commit {
                replace(binding.container.id, MainFragment())
            }
        } else {
            title = savedInstanceState.getCharSequence("TITLE_TAG")
        }

        supportFragmentManager.addOnBackStackChangedListener {
            if (supportFragmentManager.backStackEntryCount == 0) {
                setTitle(R.string.app_name)
            }
        }

        supportActionBar?.setDisplayHomeAsUpEnabled(false)

        resultLauncher =
            registerForActivityResult(
                ActivityResultContracts.StartActivityForResult(),
            ) { result ->
                if (result.resultCode == RESULT_OK) {
                    val exitApp = result.data?.getBooleanExtra("exit_app", false)
                    Timber.i("Exit app now? $exitApp")
                    if (exitApp == true) {
                        fromScreensaver = false
                        finishAndRemoveTask()
                    } else {
                        fromScreensaver = true
                    }
                }
            }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                RemoteCatalogUpdater.catalogUpdateNotices.collect { notice ->
                    withContext(Dispatchers.IO) {
                        RemoteCatalogUpdater.get(this@MainActivity).clearPendingUpdateNotice()
                    }
                    showCatalogUpdateNoticeToast(notice)
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        registerDownloadReceiver()
        syncActiveDownloadOnResume()
        lifecycleScope.launch {
            val shouldShowStartupPrompt = handleCustomLaunching()
            if (shouldShowStartupPrompt) {
                maybeShowStartupUpdatePrompt()
                checkCatalogUpdatesOnOpen()
            }
        }
    }

    override fun onPause() {
        super.onPause()
        downloadProgressJob?.cancel()
        downloadProgressJob = null
        unregisterDownloadReceiver()
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (event.action == KeyEvent.ACTION_DOWN && binding.updateBannerSlot.isVisible) {
            val focused = currentFocus
            when (event.keyCode) {
                KeyEvent.KEYCODE_DPAD_RIGHT -> {
                    if (focused == null || isDescendantOf(focused, binding.container)) {
                        val target = binding.updateBannerSlot.findViewById<View>(R.id.update_banner_details)
                        if (target != null && target.isVisible && target.isEnabled && target.requestFocus()) {
                            return true
                        }
                    }
                }

                KeyEvent.KEYCODE_DPAD_LEFT -> {
                    val leftButton = binding.updateBannerSlot.findViewById<View>(R.id.update_banner_details)
                    if (focused === leftButton) {
                        binding.container.requestFocus()
                        return true
                    }
                }

                KeyEvent.KEYCODE_DPAD_UP -> {
                    if (focused != null && isDescendantOf(focused, binding.updateBannerSlot)) {
                        binding.container.requestFocus()
                        return true
                    }
                }
            }
        }
        return super.dispatchKeyEvent(event)
    }

    private fun isDescendantOf(
        child: View,
        parent: ViewGroup,
    ): Boolean {
        var current: Any? = child
        while (current is View) {
            if (current === parent) return true
            current = current.parent
        }
        return false
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putCharSequence("TITLE_TAG", title)
    }

    private fun handleCustomLaunching(): Boolean {
        val fromAppRestart = intent.getBooleanExtra("from_app_restart", false)
        val hasIntentUri = intent.data != null
        val hasValidIntentAndData = hasIntentUri && intent.action == Intent.ACTION_VIEW
        val shouldExitApp =
            GeneralPrefs.startScreensaverOnLaunch &&
                PreferenceHelper.isExitToSettingSet() &&
                !hasIntentUri &&
                !fromAppRestart &&
                !fromScreensaver

        Timber.i(
            "isExitToSettingSet: ${PreferenceHelper.isExitToSettingSet()}, fromScreensaver:$fromScreensaver fromAppRestart:$fromAppRestart, hasIntentUri:$hasIntentUri, startScreensaverOnLaunch:${GeneralPrefs.startScreensaverOnLaunch}",
        )

        if (shouldExitApp) {
            startScreensaver()
            fromScreensaver = false
            return false
        } else if (hasValidIntentAndData) {
            val bundle =
                Bundle().apply {
                    putParcelable("dataUri", intent.data)
                }
            intent.data = null
            intent.action = null
            supportFragmentManager.commit {
                replace(
                    binding.container.id,
                    ImportExportFragment().apply {
                        arguments = bundle
                    },
                ).addToBackStack(null)
            }
            fromScreensaver = false
            return false
        }
        fromScreensaver = false
        return true
    }

    private suspend fun checkCatalogUpdatesOnOpen() {
        val (updater, pendingNotice) =
            withContext(Dispatchers.IO) {
                val instance = RemoteCatalogUpdater.get(this@MainActivity)
                instance to instance.consumePendingUpdateNotice()
            }
        pendingNotice?.let { showCatalogUpdateNoticeToast(it) }
        if (!YouTubeVideoPrefs.enabled) return
        catalogOpenSyncJob?.cancel()
        catalogOpenSyncJob =
            lifecycleScope.launch {
                try {
                    withContext(Dispatchers.IO) { updater.syncIfDue() }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (error: Exception) {
                    Timber.w(error, "Background catalog check on open failed")
                }
            }
    }

    private suspend fun showCatalogUpdateNoticeToast(notice: CatalogUpdateNotice) {
        if (lastAnnouncedCatalogGeneration == notice.generation) return
        lastAnnouncedCatalogGeneration = notice.generation
        val message = CatalogUpdateToastHelper.formatMessage(this, notice)
        ToastHelper.show(this, message, Toast.LENGTH_LONG)
    }

    fun openUpdateFromAbout(fallbackReleaseUrl: String) {
        val activeInfo = UpdateCheckerHelper.activeUpdateInfo()
        if (activeInfo != null) {
            openUpdateDetails(activeInfo)
            return
        }
        lifecycleScope.launch {
            when (val result = UpdateCheckerHelper.checkForUpdate(BuildConfig.VERSION_NAME)) {
                is UpdateCheckResult.Available -> {
                    openUpdateDetails(result.updateInfo)
                }

                else -> {
                    val uri = android.net.Uri.parse(fallbackReleaseUrl.ifBlank { UpdateCheckerHelper.RELEASES_LATEST_FALLBACK_URL })
                    runCatching { startActivity(Intent(Intent.ACTION_VIEW, uri)) }
                        .onFailure { ToastHelper.show(this@MainActivity, R.string.about_update_open_error) }
                }
            }
        }
    }

    /**
     * Startup banner: non-modal, bottom-right, auto-dismisses after
     * [UPDATE_BANNER_TIMEOUT_MS] without persisting dismissal. DPAD_RIGHT moves focus to it.
     */
    fun showUpdateBanner(updateInfo: UpdateInfo) {
        if (UpdatePrefs.activeUpdateDownloadId > 0L) {
            return
        }
        bannerDismissJob?.cancel()
        val banner = inflateCornerCard()
        val cleanNew = updateInfo.tagName.removePrefix("v")
        val cleanCurrent = BuildConfig.VERSION_NAME.removePrefix("v")

        banner.findViewById<TextView>(R.id.update_banner_title).text =
            getString(R.string.home_update_banner_title, cleanNew)
        banner.findViewById<TextView>(R.id.update_banner_subtitle).apply {
            visibility = View.VISIBLE
            text = getString(R.string.home_update_banner_subtitle, cleanCurrent)
        }
        banner.findViewById<View>(R.id.update_banner_pct).visibility = View.GONE
        banner.findViewById<View>(R.id.update_banner_progress).visibility = View.GONE

        banner.findViewById<android.widget.Button>(R.id.update_banner_details).apply {
            text = getString(R.string.home_update_details)
            setOnClickListener {
                dismissUpdateBanner()
                openUpdateDetails(updateInfo)
            }
        }
        banner.findViewById<android.widget.Button>(R.id.update_banner_dismiss).apply {
            visibility = View.VISIBLE
            text = getString(R.string.home_update_dismiss)
            setOnClickListener {
                UpdatePrefs.homeUpdatePromptDismissedTag = updateInfo.tagName
                dismissUpdateBanner()
            }
        }

        // Deliberately no requestFocus(): never steal d-pad focus on startup.
        bannerDismissJob =
            lifecycleScope.launch {
                delay(UPDATE_BANNER_TIMEOUT_MS)
                dismissUpdateBanner()
            }
    }

    private fun showBackgroundDownloadPill(
        updateInfo: UpdateInfo,
        snapshot: UpdateDownloadSnapshot,
    ) {
        bannerDismissJob?.cancel()
        val pill = activeBannerView ?: inflateCornerCard()
        val cleanNew = updateInfo.tagName.removePrefix("v")
        val titleView = pill.findViewById<TextView>(R.id.update_banner_title)
        val subtitleView = pill.findViewById<TextView>(R.id.update_banner_subtitle)
        val pctView = pill.findViewById<TextView>(R.id.update_banner_pct)
        val progressBar = pill.findViewById<ProgressBar>(R.id.update_banner_progress)
        val primaryButton = pill.findViewById<android.widget.Button>(R.id.update_banner_details)
        val secondaryButton = pill.findViewById<android.widget.Button>(R.id.update_banner_dismiss)

        subtitleView.visibility = View.GONE
        progressBar.visibility = View.VISIBLE

        if (snapshot.status == UpdateDownloadStatus.SUCCESSFUL) {
            titleView.text = getString(R.string.home_update_pill_ready, cleanNew)
            pctView.visibility = View.VISIBLE
            pctView.text = getString(R.string.home_update_downloading_pct, 100)
            progressBar.progress = 100
            primaryButton.text = getString(R.string.home_update_pill_install)
            primaryButton.setOnClickListener {
                val activeId = UpdatePrefs.activeUpdateDownloadId
                if (activeId > 0L && !UpdateCheckerHelper.installDownloadedApk(this, activeId)) {
                    lifecycleScope.launch {
                        ToastHelper.show(this@MainActivity, R.string.home_update_download_failed)
                    }
                }
            }
            secondaryButton.visibility = View.VISIBLE
            secondaryButton.text = getString(R.string.home_update_pill_details)
            secondaryButton.setOnClickListener { openUpdateDetails(updateInfo) }
        } else {
            titleView.text = getString(R.string.home_update_pill_downloading, cleanNew)
            pctView.visibility = View.VISIBLE
            pctView.text = getString(R.string.home_update_downloading_pct, snapshot.percent)
            progressBar.progress = snapshot.percent
            primaryButton.text = getString(R.string.home_update_pill_details)
            primaryButton.setOnClickListener { openUpdateDetails(updateInfo) }
            secondaryButton.visibility = View.VISIBLE
            secondaryButton.text = getString(R.string.home_update_pill_cancel)
            secondaryButton.setOnClickListener { cancelActiveUpdateDownload() }
        }
    }

    private fun inflateCornerCard(): View {
        val slot = binding.updateBannerSlot
        slot.removeAllViews()
        val view = layoutInflater.inflate(R.layout.update_banner, slot, false)
        slot.addView(view)
        slot.visibility = View.VISIBLE
        activeBannerView = view
        return view
    }

    fun openUpdateDetails(updateInfo: UpdateInfo) {
        activeUpdateDialogHandle?.dialog?.dismiss()
        dismissUpdateBanner()

        val handle =
            HomeUpdatePromptHelper.show(
                context = this,
                currentVersion = BuildConfig.VERSION_NAME,
                updateInfo = updateInfo,
                onDownload = { dlgHandle ->
                    UpdatePrefs.homeUpdatePromptDismissedTag = ""
                    val downloadId =
                        runCatching {
                            UpdateCheckerHelper.enqueueDownload(this, updateInfo)
                        }.getOrElse { exception ->
                            Timber.e(exception, "UpdateChecker: failed to enqueue home-screen update download")
                            dlgHandle.showFailed()
                            lifecycleScope.launch {
                                ToastHelper.show(this@MainActivity, R.string.home_update_download_failed)
                            }
                            return@show
                        }
                    updateDownloadId = downloadId
                    dlgHandle.showDownloading(0)
                    startPollingDownload(downloadId, updateInfo)
                },
                onLater = {
                    // Closing before download simply hides dialog without nagging again right away.
                },
                onSkipVersion = {
                    UpdatePrefs.homeUpdatePromptDismissedTag = updateInfo.tagName
                },
                onCancelDownload = { dlgHandle ->
                    cancelActiveUpdateDownload()
                    dlgHandle.showIdle()
                },
                onBackground = {
                    val snapshot = UpdateCheckerHelper.queryDownloadProgress(this, UpdatePrefs.activeUpdateDownloadId)
                    if (snapshot.status == UpdateDownloadStatus.RUNNING || snapshot.status == UpdateDownloadStatus.SUCCESSFUL) {
                        showBackgroundDownloadPill(updateInfo, snapshot)
                    }
                    lifecycleScope.launch {
                        ToastHelper.show(
                            this@MainActivity,
                            getString(R.string.home_update_download_started, updateInfo.tagName.removePrefix("v")),
                        )
                    }
                },
                onInstallNow = {
                    val activeId = UpdatePrefs.activeUpdateDownloadId
                    if (activeId > 0L && !UpdateCheckerHelper.installDownloadedApk(this, activeId)) {
                        lifecycleScope.launch {
                            ToastHelper.show(this@MainActivity, R.string.home_update_download_failed)
                        }
                    }
                },
                onInstallLater = {
                    val activeId = UpdatePrefs.activeUpdateDownloadId
                    val snapshot = UpdateCheckerHelper.queryDownloadProgress(this, activeId)
                    if (snapshot.status == UpdateDownloadStatus.SUCCESSFUL) {
                        showBackgroundDownloadPill(updateInfo, snapshot)
                    }
                },
            )

        activeUpdateDialogHandle = handle
        handle.dialog.setOnDismissListener {
            if (activeUpdateDialogHandle === handle) {
                activeUpdateDialogHandle = null
            }
        }

        // Sync dialog state with any active or already-finished download for this release.
        val activeId = UpdatePrefs.activeUpdateDownloadId
        if (activeId > 0L && UpdateCheckerHelper.isSameVersion(UpdatePrefs.activeUpdateTagName, updateInfo.tagName)) {
            updateDownloadId = activeId
            val snapshot = UpdateCheckerHelper.queryDownloadProgress(this, activeId)
            when (snapshot.status) {
                UpdateDownloadStatus.RUNNING -> {
                    handle.showDownloading(snapshot.percent)
                    startPollingDownload(activeId, updateInfo)
                }

                UpdateDownloadStatus.SUCCESSFUL -> {
                    handle.showReady()
                }

                UpdateDownloadStatus.FAILED,
                UpdateDownloadStatus.NONE,
                -> {
                    UpdateCheckerHelper.clearActiveDownload()
                    updateDownloadId = -1L
                    handle.showIdle()
                }
            }
        }
    }

    private fun cancelActiveUpdateDownload() {
        downloadProgressJob?.cancel()
        downloadProgressJob = null
        val activeId = UpdatePrefs.activeUpdateDownloadId.takeIf { it > 0L } ?: updateDownloadId
        UpdateCheckerHelper.cancelDownload(this, activeId)
        updateDownloadId = -1L
        dismissUpdateBanner()
        lifecycleScope.launch {
            ToastHelper.show(this@MainActivity, R.string.home_update_download_cancelled)
        }
    }

    private fun syncActiveDownloadOnResume() {
        val activeId = UpdatePrefs.activeUpdateDownloadId
        val activeInfo = UpdateCheckerHelper.activeUpdateInfo()
        if (activeId <= 0L || activeInfo == null) {
            updateDownloadId = -1L
            return
        }
        if (UpdateCheckerHelper.cleanupInstalledUpdateDownload(this)) {
            updateDownloadId = -1L
            dismissUpdateBanner()
            return
        }
        updateDownloadId = activeId
        val snapshot = UpdateCheckerHelper.queryDownloadProgress(this, activeId)
        when (snapshot.status) {
            UpdateDownloadStatus.RUNNING -> {
                if (activeUpdateDialogHandle == null) {
                    showBackgroundDownloadPill(activeInfo, snapshot)
                }
                startPollingDownload(activeId, activeInfo)
            }

            UpdateDownloadStatus.SUCCESSFUL -> {
                activeUpdateDialogHandle?.showReady() ?: showBackgroundDownloadPill(activeInfo, snapshot)
                if (UpdatePrefs.installerLaunchedForDownloadId != activeId) {
                    UpdateCheckerHelper.installDownloadedApk(this, activeId)
                }
            }

            UpdateDownloadStatus.FAILED,
            UpdateDownloadStatus.NONE,
            -> {
                UpdateCheckerHelper.clearActiveDownload()
                updateDownloadId = -1L
                dismissUpdateBanner()
            }
        }
    }

    private fun startPollingDownload(
        downloadId: Long,
        updateInfo: UpdateInfo,
    ) {
        downloadProgressJob?.cancel()
        downloadProgressJob =
            lifecycleScope.launch {
                while (true) {
                    currentCoroutineContext().ensureActive()
                    val snapshot = UpdateCheckerHelper.queryDownloadProgress(this@MainActivity, downloadId)
                    when (snapshot.status) {
                        UpdateDownloadStatus.SUCCESSFUL -> {
                            handleCompletedDownload(downloadId, updateInfo)
                            break
                        }

                        UpdateDownloadStatus.FAILED,
                        UpdateDownloadStatus.NONE,
                        -> {
                            UpdateCheckerHelper.clearActiveDownload()
                            updateDownloadId = -1L
                            activeUpdateDialogHandle?.showFailed()
                            dismissUpdateBanner()
                            ToastHelper.show(this@MainActivity, R.string.home_update_download_failed)
                            break
                        }

                        UpdateDownloadStatus.RUNNING -> {
                            activeUpdateDialogHandle?.setProgress(snapshot.percent)
                            if (activeUpdateDialogHandle == null && binding.updateBannerSlot.isVisible) {
                                showBackgroundDownloadPill(updateInfo, snapshot)
                            }
                            delay(DOWNLOAD_PROGRESS_POLL_MS)
                        }
                    }
                }
            }
    }

    private fun handleCompletedDownload(
        downloadId: Long,
        updateInfo: UpdateInfo? = UpdateCheckerHelper.activeUpdateInfo(),
    ) {
        downloadProgressJob?.cancel()
        downloadProgressJob = null
        activeUpdateDialogHandle?.showReady()
        if (activeUpdateDialogHandle == null && updateInfo != null) {
            showBackgroundDownloadPill(updateInfo, UpdateDownloadSnapshot(UpdateDownloadStatus.SUCCESSFUL, 100))
        }
        if (UpdatePrefs.installerLaunchedForDownloadId != downloadId) {
            val didLaunchInstaller = UpdateCheckerHelper.installDownloadedApk(this, downloadId)
            if (!didLaunchInstaller) {
                lifecycleScope.launch {
                    ToastHelper.show(this@MainActivity, R.string.home_update_download_failed)
                }
            }
        }
    }

    private fun dismissUpdateBanner() {
        bannerDismissJob?.cancel()
        bannerDismissJob = null
        activeBannerView = null
        binding.updateBannerSlot.removeAllViews()
        binding.updateBannerSlot.visibility = View.GONE
    }

    private fun maybeShowStartupUpdatePrompt() {
        if (BuildConfig.FLAVOR != "github" || startupUpdatePromptHandled) return

        binding.container.post {
            val mainFragment = supportFragmentManager.findFragmentById(binding.container.id) as? MainFragment ?: return@post
            startupUpdatePromptHandled = true
            mainFragment.maybeShowStartupUpdatePrompt()
        }
    }

    private fun registerDownloadReceiver() {
        if (isDownloadReceiverRegistered) return
        ContextCompat.registerReceiver(
            this,
            downloadReceiver,
            IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE),
            ContextCompat.RECEIVER_EXPORTED,
        )
        isDownloadReceiverRegistered = true
    }

    private fun unregisterDownloadReceiver() {
        if (!isDownloadReceiverRegistered) return
        runCatching { unregisterReceiver(downloadReceiver) }
        isDownloadReceiverRegistered = false
    }

    companion object {
        private const val UPDATE_BANNER_TIMEOUT_MS = 15_000L
        private const val DOWNLOAD_PROGRESS_POLL_MS = 500L
    }

    fun startScreensaver() {
        fromScreensaver = false
        try {
            val intent = Intent(this, TestActivity::class.java)
            resultLauncher.launch(intent)
        } catch (ex: Exception) {
            Timber.e(ex)
        }
    }

    override fun onSupportNavigateUp(): Boolean {
        if (supportFragmentManager.popBackStackImmediate()) {
            return true
        }
        return super.onSupportNavigateUp()
    }

    override fun onPreferenceStartFragment(
        caller: PreferenceFragmentCompat,
        pref: Preference,
    ): Boolean {
        val fragment =
            supportFragmentManager.fragmentFactory
                .instantiate(
                    classLoader,
                    pref.fragment.toString(),
                ).apply {
                    arguments = pref.extras
                }

        supportFragmentManager
            .commit {
                setCustomAnimations(
                    R.anim.slide_in,
                    R.anim.fade_out,
                    R.anim.fade_in,
                    R.anim.slide_out,
                )
                replace(binding.container.id, fragment)
                    .addToBackStack(null)
            }.apply {
                title = pref.title
            }

        return true
    }
}
