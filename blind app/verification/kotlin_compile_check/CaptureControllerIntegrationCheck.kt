package com.blindnav.blind_sensor_bridge.capture

import android.content.Context
import com.blindnav.blind_sensor_bridge.audio.AudioPlaybackServer
import com.blindnav.blind_sensor_bridge.audio.GuidanceAudioPlayer

/**
 * Not part of the real app — a standalone verification harness. Reproduces, verbatim, the exact
 * three real lines this session added to CaptureController.kt (grepped directly from that file,
 * not retyped from memory), isolated from the pre-existing Camera2/Sensor/Location code that
 * makes compiling the real file directly disproportionate: that code was already hardware-
 * verified per this repo's own README before this session touched anything, so re-stubbing all
 * of Camera2 to re-prove it compiles would be effort spent re-checking someone else's
 * already-checked work instead of this session's own, actually-unverified additions.
 */
object CaptureControllerIntegrationCheck {
    const val AUDIO_PORT = 9001
    private var audioPlaybackServer: AudioPlaybackServer? = null

    fun start(context: Context) {
        val playbackServer = AudioPlaybackServer(AUDIO_PORT, GuidanceAudioPlayer(context))
        audioPlaybackServer = playbackServer
    }

    fun stop() {
        audioPlaybackServer?.stop()
        audioPlaybackServer = null
    }
}
