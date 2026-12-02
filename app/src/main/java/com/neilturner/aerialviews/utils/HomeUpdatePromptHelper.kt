package com.neilturner.aerialviews.utils

import android.content.Context
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.view.LayoutInflater
import android.view.View
import androidx.appcompat.app.AlertDialog
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.databinding.DialogUpdatePromptBinding

/**
 * Single-column AppCompat dark update dialog matching AerialViews+'s native TV UI.
 * Supports idle (skip/later/download), downloading (cancel/background + live progress),
 * and ready-to-install (install later/install now) states in a single dialog.
 */
object HomeUpdatePromptHelper {
    class UpdateDialogHandle(
        val dialog: AlertDialog,
        private val binding: DialogUpdatePromptBinding,
        private val newVersion: String,
    ) {
        fun showIdle() {
            binding.updatePromptProgressRow.visibility = View.GONE
            binding.updatePromptFooterIdle.visibility = View.VISIBLE
            binding.updatePromptFooterDownloading.visibility = View.GONE
            binding.updatePromptFooterReady.visibility = View.GONE
            binding.updatePromptDownload.requestFocus()
        }

        fun showDownloading(percent: Int = 0) {
            binding.updatePromptProgressRow.visibility = View.VISIBLE
            binding.updatePromptFooterIdle.visibility = View.GONE
            binding.updatePromptFooterDownloading.visibility = View.VISIBLE
            binding.updatePromptFooterReady.visibility = View.GONE
            setProgress(percent)
            binding.updatePromptBackground.requestFocus()
        }

        fun setProgress(percent: Int) {
            val clamped = percent.coerceIn(0, 100)
            val context = binding.root.context
            binding.updatePromptProgress.progress = clamped
            binding.updatePromptProgressText.text =
                context.getString(R.string.home_update_downloading, newVersion)
            binding.updatePromptProgressPct.text =
                context.getString(R.string.home_update_downloading_pct, clamped)
        }

        fun showReady() {
            val context = binding.root.context
            binding.updatePromptProgressRow.visibility = View.VISIBLE
            binding.updatePromptProgress.progress = 100
            binding.updatePromptProgressText.text =
                context.getString(R.string.home_update_downloaded)
            binding.updatePromptProgressPct.text =
                context.getString(R.string.home_update_downloading_pct, 100)
            binding.updatePromptFooterIdle.visibility = View.GONE
            binding.updatePromptFooterDownloading.visibility = View.GONE
            binding.updatePromptFooterReady.visibility = View.VISIBLE
            binding.updatePromptInstallNow.text =
                context.getString(R.string.home_update_install_now, newVersion)
            binding.updatePromptInstallNow.requestFocus()
        }

        fun showFailed() {
            showIdle()
        }
    }

    fun show(
        context: Context,
        currentVersion: String,
        updateInfo: UpdateInfo,
        onDownload: (UpdateDialogHandle) -> Unit,
        onLater: () -> Unit,
        onSkipVersion: () -> Unit,
        onCancelDownload: (UpdateDialogHandle) -> Unit,
        onBackground: (UpdateDialogHandle) -> Unit,
        onInstallNow: (UpdateDialogHandle) -> Unit,
        onInstallLater: (UpdateDialogHandle) -> Unit,
    ): UpdateDialogHandle {
        val binding = DialogUpdatePromptBinding.inflate(LayoutInflater.from(context))
        val cleanNew = updateInfo.tagName.removePrefix("v")
        val cleanCurrent = currentVersion.removePrefix("v")

        binding.updatePromptTitle.text =
            context.getString(R.string.home_update_dialog_title, cleanNew)
        binding.updatePromptSubtitle.text =
            context.getString(R.string.home_update_dialog_subtitle, cleanCurrent)
        binding.updatePromptNotes.text = formatReleaseNotes(context, updateInfo.releaseNotes)
        binding.updatePromptInstallNow.text =
            context.getString(R.string.home_update_install_now, cleanNew)

        val dialog = AlertDialog.Builder(context).setView(binding.root).create()
        val handle = UpdateDialogHandle(dialog, binding, cleanNew)
        dialog.setOnCancelListener { onLater() }
        dialog.setCanceledOnTouchOutside(false)

        binding.updatePromptDownload.setOnClickListener { onDownload(handle) }
        binding.updatePromptLater.setOnClickListener {
            onLater()
            dialog.dismiss()
        }
        binding.updatePromptSkip.setOnClickListener {
            onSkipVersion()
            dialog.dismiss()
        }
        binding.updatePromptCancel.setOnClickListener { onCancelDownload(handle) }
        binding.updatePromptBackground.setOnClickListener {
            onBackground(handle)
            dialog.dismiss()
        }
        binding.updatePromptInstallNow.setOnClickListener { onInstallNow(handle) }
        binding.updatePromptInstallLater.setOnClickListener {
            onInstallLater(handle)
            dialog.dismiss()
        }

        dialog.show()
        dialog.window?.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        val targetWidth =
            (context.resources.displayMetrics.widthPixels * 0.56f)
                .toInt()
                .coerceAtMost((560 * context.resources.displayMetrics.density).toInt())
        dialog.window?.setLayout(
            targetWidth,
            android.view.ViewGroup.LayoutParams.WRAP_CONTENT,
        )
        binding.updatePromptDownload.requestFocus()
        return handle
    }

    private fun formatReleaseNotes(
        context: Context,
        releaseNotes: String,
    ): String {
        val formatted =
            releaseNotes
                .replace("\\n", "\n")
                .lineSequence()
                .filter { it.isNotBlank() }
                .map { line ->
                    when {
                        line.startsWith("## ") -> line.removePrefix("## ").trim()
                        line.startsWith("# ") -> line.removePrefix("# ").trim()
                        line.startsWith("- ") -> "• ${line.removePrefix("- ").trim()}"
                        line.startsWith("* ") -> "• ${line.removePrefix("* ").trim()}"
                        line.startsWith("• ") -> line.trim()
                        else -> "• ${line.trim()}"
                    }
                }.joinToString("\n")
                .trim()

        return formatted.ifBlank { context.getString(R.string.home_update_empty_notes) }
    }
}
