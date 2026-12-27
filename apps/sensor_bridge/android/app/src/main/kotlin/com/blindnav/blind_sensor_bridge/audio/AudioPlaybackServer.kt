package com.blindnav.blind_sensor_bridge.audio

import android.util.Log
import com.blindnav.blind_sensor_bridge.net.ConnectionAuthenticator
import com.blindnav.blind_sensor_bridge.net.WirelessConfig
import java.net.ServerSocket
import java.net.Socket

/**
 * Feature-request addition: STRICT PHONE AUDIO ROUTING. This app's own README lists "audio
 * output, spatial audio, TTS" under Non-goals — "The phone captures and transmits; all
 * intelligence lives on the laptop" was a deliberate design boundary, not an oversight. This
 * server is what changes that boundary, on explicit, repeated request, so it is kept
 * deliberately separate from everything [TcpPacketServer] does rather than folded into it:
 *
 * - A stall or bug in audio playback must not touch the sensor-streaming path in any way — the
 *   same reasoning INTEGRATION.md gives for keeping `receiver.py` out of the orchestrator process
 *   applies here in the opposite direction: a new, less-proven feature must not be able to
 *   regress the extensively hardware-verified one.
 * - It is a genuinely separate concern (laptop-to-phone, not phone-to-laptop) on a separate port,
 *   so [PacketMuxer]'s framing, drop policy and local-log guarantees for the existing eight
 *   packet types are untouched by this file's existence.
 *
 * Bound to loopback by default (wired: `adb forward tcp:9001 tcp:9001`) or, per
 * [WirelessConfig], to all interfaces for direct Wi-Fi access — same toggle, same
 * authentication requirement as [TcpPacketServer], so this port doesn't quietly become the one
 * hole in an otherwise-authenticated wireless setup.
 *
 * VERIFICATION STATUS — this is now RUN CODE, verified on hardware 2026-09-01 (Galaxy S23 FE,
 * SM-S711B). Built with `flutter build apk --release`, installed, and exercised end to end from
 * the laptop: this class logged `accepted audio connection from /127.0.0.1:...` and
 * [GuidanceAudioPlayer] drove MediaPlayer through a full 1.2 s clip. The older note here said it
 * had never been compiled or run; that was true for as long as no Android SDK was available, and
 * is no longer true.
 *
 * The reason this history is worth keeping rather than deleting: for one whole session the
 * laptop reported the audio link healthy while the APK actually installed on the phone contained
 * no copy of this class at all — the source existed, nothing had ever built it. Source being
 * present is not the same as the device running it. `tools/audio_loopback_check.py` plus phone
 * logcat is what settled it, and PhoneAudioClient._verify_peer_held (AUDIO-11) is what stops the
 * laptop asserting a link it has not established.
 */
class AudioPlaybackServer(
    private val port: Int,
    private val player: GuidanceAudioPlayer,
) {

    private var thread: Thread? = null
    private var serverSocket: ServerSocket? = null

    @Volatile private var running = false

    fun start() {
        if (running) return
        running = true
        thread = Thread({ acceptLoop() }, "audio-playback-tcp-server").apply { start() }
    }

    fun stop() {
        running = false
        try {
            serverSocket?.close()
        } catch (_: Exception) {
        }
        player.stop()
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
                    Log.e(TAG, "REFUSING wireless audio bind on 0.0.0.0 without a shared secret (fail closed); binding loopback")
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
                    Log.i(TAG, "accepted audio connection from ${client.remoteSocketAddress}")
                    if (WirelessConfig.enabled) {
                        val activeSecret = WirelessConfig.sharedSecret
                        if (activeSecret.isNullOrBlank()) {
                            Log.w(TAG, "rejected wireless audio connection: secret missing (fail closed)")
                            try { client.close() } catch (_: Exception) {}
                            continue
                        }
                        if (!ConnectionAuthenticator.authenticateServer(client, activeSecret)) {
                            Log.w(TAG, "rejected unauthenticated wireless audio connection from " +
                                    "${client.remoteSocketAddress}")
                            try { client.close() } catch (_: Exception) {}
                            continue
                        }
                    }
                    // One guidance client at a time, same "last connection wins" rule as the
                    // sensor server: a stale half-open socket from a dropped laptop process must
                    // never block a fresh one from taking over.
                    player.handleClient(client)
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
        private const val TAG = "AudioPlaybackServer"
        private const val BACKLOG = 2
        private const val RETRY_DELAY_MS = 500L
        private const val STOP_JOIN_MS = 1500L
    }
}
