package com.neilturner.aerialviews.ui.overlays.state

import com.neilturner.aerialviews.models.enums.MetadataType
import com.neilturner.aerialviews.models.enums.OverlayType
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test

internal class OverlayStateStoreTest {
    @Test
    fun `clearMessage removes expired message so subsequent state updates do not re-emit it`() {
        val store = OverlayStateStore()
        val message = MessageOverlayState(text = "Hello TV", duration = 5)
        store.setMessage(OverlayType.MESSAGE1, message)
        assertEquals(message, store.uiState.value.message[OverlayType.MESSAGE1])

        store.clearMessage(OverlayType.MESSAGE1)
        assertNull(store.uiState.value.message[OverlayType.MESSAGE1])

        store.resetForNextMedia()
        store.setMetadata(OverlayType.METADATA1, "Alps", emptyMap(), MetadataType.STATIC)
        assertNull(store.uiState.value.message[OverlayType.MESSAGE1])
    }
}
