package com.neilturner.aerialviews.data.network

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import io.mockk.every
import io.mockk.mockk
import io.mockk.verify
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

internal class NetworkHelperTest {
    private val context = mockk<Context>()
    private val connectivityManager = mockk<ConnectivityManager>()
    private val capabilities = mockk<NetworkCapabilities>()

    @Test
    fun `isOnWifiOrEthernet returns true when on Wifi`() {
        setupNetworkMock(hasWifi = true, hasEthernet = false)
        assertTrue(NetworkHelper.isOnWifiOrEthernet(context))
    }

    @Test
    fun `isOnWifiOrEthernet returns true when on Ethernet`() {
        setupNetworkMock(hasWifi = false, hasEthernet = true)
        assertTrue(NetworkHelper.isOnWifiOrEthernet(context))
    }

    @Test
    fun `isOnWifiOrEthernet returns false when on Cellular only`() {
        setupNetworkMock(hasWifi = false, hasEthernet = false)
        assertFalse(NetworkHelper.isOnWifiOrEthernet(context))
    }

    @Test
    fun `isOnWifiOrEthernet returns false when network capabilities unavailable`() {
        every { context.applicationContext } returns context
        every { context.getSystemService(Context.CONNECTIVITY_SERVICE) } returns connectivityManager
        every { connectivityManager.activeNetwork } returns null

        assertFalse(NetworkHelper.isOnWifiOrEthernet(context))
    }

    @Test
    fun `network lookups use the application context so activities are not retained`() {
        val applicationContext = mockk<Context>()
        every { context.applicationContext } returns applicationContext
        every { applicationContext.getSystemService(Context.CONNECTIVITY_SERVICE) } returns connectivityManager
        every { connectivityManager.activeNetwork } returns null

        assertFalse(NetworkHelper.isOnWifiOrEthernet(context))
        verify(exactly = 0) { context.getSystemService(Context.CONNECTIVITY_SERVICE) }
    }

    @Test
    fun `permission failure is diagnosed without permitting Wi-Fi only playback`() {
        every { context.applicationContext } returns context
        every { context.getSystemService(Context.CONNECTIVITY_SERVICE) } returns connectivityManager
        every { connectivityManager.activeNetwork } throws SecurityException("Restricted ROM")

        assertEquals("Restricted", NetworkHelper.getNetworkType(context))
        assertFalse(NetworkHelper.isOnWifiOrEthernet(context))
        assertFalse(NetworkHelper.isInternetAvailable(context))
        assertFalse(NetworkHelper.isNetworkAvailable(context))
    }

    @Test
    fun `restricted capability lookup is not treated as a disconnected network`() {
        val network = mockk<Network>()
        every { context.applicationContext } returns context
        every { context.getSystemService(Context.CONNECTIVITY_SERVICE) } returns connectivityManager
        every { connectivityManager.activeNetwork } returns network
        every { connectivityManager.getNetworkCapabilities(network) } throws SecurityException("Unavailable")

        assertEquals("Restricted", NetworkHelper.getNetworkType(context))
        assertFalse(NetworkHelper.isOnWifiOrEthernet(context))
    }

    @Test
    fun `missing capabilities stay unknown while an absent network is disconnected`() {
        val network = mockk<Network>()
        every { context.applicationContext } returns context
        every { context.getSystemService(Context.CONNECTIVITY_SERVICE) } returns connectivityManager
        every { connectivityManager.activeNetwork } returns network
        every { connectivityManager.getNetworkCapabilities(network) } returns null

        assertEquals("Unknown", NetworkHelper.getNetworkType(context))
        assertFalse(NetworkHelper.isOnWifiOrEthernet(context))
        every { connectivityManager.activeNetwork } returns null
        assertEquals("Disconnected", NetworkHelper.getNetworkType(context))
    }

    private fun setupNetworkMock(
        hasWifi: Boolean,
        hasEthernet: Boolean,
    ) {
        val mockNetwork = mockk<android.net.Network>()
        every { context.applicationContext } returns context
        every { context.getSystemService(Context.CONNECTIVITY_SERVICE) } returns connectivityManager
        every { connectivityManager.activeNetwork } returns mockNetwork
        every { connectivityManager.getNetworkCapabilities(mockNetwork) } returns capabilities
        every { capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) } returns hasWifi
        every { capabilities.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) } returns hasEthernet
    }
}
