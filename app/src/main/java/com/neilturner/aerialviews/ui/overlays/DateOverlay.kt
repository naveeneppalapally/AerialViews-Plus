package com.neilturner.aerialviews.ui.overlays

import android.content.Context
import android.util.AttributeSet
import androidx.appcompat.widget.AppCompatTextView
import androidx.core.widget.TextViewCompat
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.enums.DateType
import com.neilturner.aerialviews.ui.helpers.DateHelper

class DateOverlay : AppCompatTextView {
    private var isActive = false
    private val refreshRunnable: Runnable =
        object : Runnable {
            override fun run() {
                if (!isActive) return
                text = DateHelper.formatDate(context, type, custom)
                postDelayed(this, 1000)
            }
        }
    private var type = DateType.COMPACT
    private var custom = ""

    constructor(context: Context) : super(context)
    constructor(context: Context, attrs: AttributeSet?) : super(context, attrs)
    constructor(context: Context, attrs: AttributeSet?, defStyleAttr: Int) : super(context, attrs, defStyleAttr)

    init {
        TextViewCompat.setTextAppearance(this, R.style.OverlayText)
    }

    override fun onDetachedFromWindow() {
        super.onDetachedFromWindow()
        isActive = false
        removeCallbacks(refreshRunnable)
    }

    fun updateFormat(
        type: DateType?,
        custom: String,
    ) {
        if (type == null) {
            this.type = DateType.entries.first()
            this.custom = custom
        } else {
            this.type = type
            this.custom = custom
        }
        refreshDate()
    }

    private fun refreshDate() {
        isActive = true
        removeCallbacks(refreshRunnable)
        postDelayed(refreshRunnable, 1000)
    }
}
