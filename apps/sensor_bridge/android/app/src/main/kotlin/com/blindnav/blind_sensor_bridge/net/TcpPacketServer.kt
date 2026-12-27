package com.blindnav.blind_sensor_bridge.net

import android.util.Log
import com.blindnav.blind_sensor_bridge.io.PacketMuxer
import java.net.ServerSocket
import java.net.Socket

/**
 * The phone listens; the laptop connects through `adb forward tcp:9000 tcp:9000` (wired,
 * default) or directly to the phone's Wi-Fi IP (wireless, opt-in — see [WirelessConfig]).
 *
 * Bound to loopback by default, and *that* default is still the load-bearing security property
 * it always was: adbd reaches it from on-device, so ADB forwarding works, while the stream stays
 * impossible to reach over Wi-Fi. [WirelessConfig.enabled] is what changes the bind address, on
 * explicit request — see that file's docstring for the reasoning and for what replaces the
 * security property this default provided.
 *
 * Accepting a connection never disturbs capture. If the laptop disappears the
 * muxer keeps writing to the local log and we loop back into accept().
 */
class TcpPacketServer(
    private val port: Int,
    private val muxer: PacketMuxer,
) {

    private var thread: Thread? = null
    private var serverSocket: ServerSocket? = null

    @Volatile private var running = false

    fun start() {
        if (running) return
        running = true
        thread = Thread({ acceptLoop() }, "packet-tcp-server").apply { start() }
    }

    fun stop() {
        running = false
        try {
            serverSocket?.close()
        } catch (_: Exception) {
        }
        thread?.join(STOP_JOIN_MS)
        thread = null
        serverSocket = null
    }

    private fun acceptLoop() {
        while (running) {
            try {
                val wirelessEnabled = WirelessConfig.enabled
                val secret = WirelessConfig.sharedSecret
                if (wirelessEnabled && secret.isNullOrBlank()) {
                    Log.e(TAG, "REFUSING wireless bind on 0.0.0.0 without a shared secret (fail closed); binding loopback")
                }
                val bindAddress = if (wirelessEnabled && !secret.isNullOrBlank()) {
                    WirelessConfig.bindAddress()
                } else {
                    java.net.InetAddress.getByName("127.0.0.1")
                }
                val server = ServerSocket().apply {
                    reuseAddress = true
                    bind(java.net.InetSocketAddress(bindAddress, port), BACKLOG)
                }
                serverSocket = server
                Log.i(TAG, "listening on ${bindAddress.hostAddress}:$port" +
                        (if (wirelessEnabled && !secret.isNullOrBlank()) " (wireless)" else " (loopback)"))

                while (running) {
                    val client: Socket = server.accept()
                    Log.i(TAG, "accepted connection from ${client.remoteSocketAddress}")
                    if (WirelessConfig.enabled) {
                        val activeSecret = WirelessConfig.sharedSecret
                        if (activeSecret.isNullOrBlank()) {
                            Log.w(TAG, "rejected wireless connection: secret missing (fail closed)")
                            try { client.close() } catch (_: Exception) {}
                            continue
                        }
                        if (!ConnectionAuthenticator.authenticateServer(client, activeSecret)) {
                            Log.w(TAG, "rejected unauthenticated wireless connection from " +
                                    "${client.remoteSocketAddress}")
                            try { client.close() } catch (_: Exception) {}
                            continue
                        }
                        Log.i(TAG, "wireless connection authenticated: ${client.remoteSocketAddress}")
                    }
                    // Last connection wins. A half-dead socket from a yanked USB
                    // cable must never block the replug from being served.
                    muxer.attachClient(client)
                }
            } catch (e: Exception) {
                if (running) {
                    Log.w(TAG, "accept loop error, retrying in ${RETRY_DELAY_MS}ms", e)
                    try {
                        Thread.sleep(RETRY_DELAY_MS)
                    } catch (ie: InterruptedException) {
                        Thread.currentThread().interrupt()
                        return
                    }
                }
            } finally {
                try {
                    serverSocket?.close()
                } catch (_: Exception) {
                }
            }
        }
        Log.i(TAG, "server stopped")
    }

    companion object {
        private const val TAG = "TcpPacketServer"
        private const val BACKLOG = 2
        private const val RETRY_DELAY_MS = 500L
        private const val STOP_JOIN_MS = 1500L
    }
}
