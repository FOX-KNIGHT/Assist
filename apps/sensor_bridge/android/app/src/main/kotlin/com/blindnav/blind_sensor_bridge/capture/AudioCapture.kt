package com.blindnav.blind_sensor_bridge.capture

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTimestamp
import android.media.MediaRecorder
import android.util.Log
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketType

/**
 * 16 kHz mono PCM from the VOICE_RECOGNITION source, framed as type-4 packets of
 * about 20 ms each.
 *
 * Packet timestamps are derived from the audio clock, not from when the read
 * returned. `AudioRecord.getTimestamp` maps a frame position onto BOOTTIME —
 * the same domain as everything else on the wire — so each packet can be
 * stamped with the true capture time of its first sample. Stamping at read time
 * would fold the buffer depth and scheduler jitter into the timestamp, which is
 * exactly the sort of receipt-time stamping the design forbids.
 */
class AudioCapture(
    private val config: CaptureConfig,
    private val sink: (Packet) -> Unit,
) {

    private var record: AudioRecord? = null
    private var thread: Thread? = null

    @Volatile private var running = false
    @Volatile var packets = 0L; private set
    @Volatile var framesCaptured = 0L; private set
    @Volatile var overruns = 0L; private set
    @Volatile var usingAudioClock = false; private set
    @Volatile var resyncs = 0L; private set
    @Volatile var lastError: String? = null; private set

    private val sampleRate get() = config.audioSampleRate
    private val framesPerPacket get() = sampleRate * config.audioPacketMs / 1000
    private val bytesPerPacket get() = framesPerPacket * BYTES_PER_FRAME

    private val timestamp = AudioTimestamp()
    private var anchorFrame = 0L
    private var anchorNanos = 0L
    private var haveAnchor = false

    @SuppressLint("MissingPermission") // CaptureController refuses to start without RECORD_AUDIO
    fun start() {
        if (running) return

        val minBuffer = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuffer <= 0) {
            lastError = "unsupported audio configuration (${sampleRate} Hz mono PCM16)"
            Log.e(TAG, lastError!!)
            return
        }

        val bufferBytes = maxOf(minBuffer, bytesPerPacket * BUFFER_PACKETS)
        val recorder = try {
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                sampleRate,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                bufferBytes,
            )
        } catch (e: Exception) {
            lastError = "AudioRecord construction failed: ${e.message}"
            Log.e(TAG, lastError!!, e)
            return
        }

        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            lastError = "AudioRecord failed to initialise"
            Log.e(TAG, lastError!!)
            recorder.release()
            return
        }

        record = recorder
        running = true
        try {
            recorder.startRecording()
        } catch (e: Exception) {
            lastError = "startRecording failed: ${e.message}"
            Log.e(TAG, lastError!!, e)
            running = false
            recorder.release()
            record = null
            return
        }

        thread = Thread({ readLoop(recorder) }, "audio-capture").apply {
            priority = Thread.MAX_PRIORITY
            start()
        }
        Log.i(
            TAG,
            "recording ${sampleRate} Hz mono PCM16, ${config.audioPacketMs} ms packets " +
                "($framesPerPacket frames), buffer $bufferBytes B"
        )
    }

    fun stop() {
        if (!running) return
        running = false
        thread?.join(STOP_JOIN_MS)
        thread = null
        record?.let {
            try {
                it.stop()
            } catch (e: Exception) {
                Log.w(TAG, "stop failed", e)
            }
            it.release()
        }
        record = null
        Log.i(TAG, "audio capture stopped after $packets packets")
    }

    private fun readLoop(recorder: AudioRecord) {
        val buffer = ByteArray(bytesPerPacket)
        var lastAnchorAtFrame = Long.MIN_VALUE

        while (running) {
            var offset = 0
            while (offset < bytesPerPacket && running) {
                val read = recorder.read(buffer, offset, bytesPerPacket - offset)
                if (read <= 0) {
                    if (read == AudioRecord.ERROR_INVALID_OPERATION || read == AudioRecord.ERROR_BAD_VALUE) {
                        lastError = "AudioRecord.read returned $read"
                        Log.e(TAG, lastError!!)
                        return
                    }
                    overruns++
                    break
                }
                offset += read
            }
            if (!running) return
            if (offset < bytesPerPacket) {
                // Advance frame counter by any bytes discarded during an overrun so extrapolated
                // timestamps stay aligned with AudioRecord.getTimestamp().framePosition.
                val droppedFrames = offset / (2 * 1)
                if (droppedFrames > 0) framesCaptured += droppedFrames
                continue
            }

            if (framesCaptured - lastAnchorAtFrame >= sampleRate.toLong()) {
                refreshAnchor(recorder)
                lastAnchorAtFrame = framesCaptured
            }

            sink(Packet(PacketType.AUDIO, timestampForFrame(framesCaptured), buffer.copyOf()))
            packets++
            framesCaptured += framesPerPacket
        }
    }

    /**
     * Re-anchors only when the audio clock has genuinely drifted away from our
     * extrapolation.
     *
     * Replacing the anchor on every refresh makes each packet's timestamp jump
     * by the current sampling error, so nominally 20 ms gaps come out anywhere
     * between 5 and 35 ms even though the underlying capture is perfectly
     * regular. Holding the anchor keeps the spacing smooth and lets the sample
     * count carry the timing, while a threshold still catches real drift.
     */
    private fun refreshAnchor(recorder: AudioRecord) {
        val status = try {
            recorder.getTimestamp(timestamp, AudioTimestamp.TIMEBASE_BOOTTIME)
        } catch (e: Exception) {
            AudioRecord.ERROR
        }
        if (status != AudioRecord.SUCCESS) {
            if (!haveAnchor) usingAudioClock = false
            return
        }

        if (!haveAnchor) {
            anchorFrame = timestamp.framePosition
            anchorNanos = timestamp.nanoTime
            haveAnchor = true
            usingAudioClock = true
            Log.i(TAG, "anchored to the audio clock (BOOTTIME)")
            return
        }

        val predicted = anchorNanos +
            (timestamp.framePosition - anchorFrame) * 1_000_000_000L / sampleRate
        val errorNs = timestamp.nanoTime - predicted
        if (kotlin.math.abs(errorNs) > ANCHOR_RESYNC_NS) {
            anchorFrame = timestamp.framePosition
            anchorNanos = timestamp.nanoTime
            resyncs++
            Log.i(TAG, "audio clock drifted ${errorNs / 1_000_000} ms; re-anchored")
        }
    }

    private fun timestampForFrame(frame: Long): Long {
        if (haveAnchor) {
            return anchorNanos + (frame - anchorFrame) * 1_000_000_000L / sampleRate
        }
        // Fallback: the packet just read ends about now, so its first sample was
        // one packet-length ago. Less exact, but still device-side and still in
        // the right clock domain.
        return ClockDomain.nowNs() - framesPerPacket.toLong() * 1_000_000_000L / sampleRate
    }

    fun stats(): Map<String, Any?> = mapOf(
        "packets" to packets,
        "frames" to framesCaptured,
        "sampleRate" to sampleRate,
        "packetMs" to config.audioPacketMs,
        "overruns" to overruns,
        "audioClock" to usingAudioClock,
        "resyncs" to resyncs,
        "error" to lastError,
    )

    companion object {
        private const val TAG = "AudioCapture"
        private const val BYTES_PER_FRAME = 2
        private const val BUFFER_PACKETS = 16
        private const val STOP_JOIN_MS = 1000L
        /** Re-anchor only past this much accumulated error. */
        private const val ANCHOR_RESYNC_NS = 20_000_000L
    }
}
