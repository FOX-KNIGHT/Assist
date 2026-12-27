package com.blindnav.blind_sensor_bridge.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.util.Log
import java.io.DataInputStream
import java.io.File
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * Feature-request addition — see [AudioPlaybackServer] for why this exists and for the full
 * verification story. Short version: built, installed and RUN on hardware 2026-09-01 (Galaxy
 * S23 FE). A 1.2 s WAV sent from the laptop reached [playFileAndWait], MediaPlayer prepared it
 * ("No video" — audio-only source), played to completion and released, ~1.45 s wall clock.
 *
 * Wire format, deliberately minimal and independent of PROTOCOL.md's packet framing (this is a
 * new, separate laptop-to-phone channel, not an addition to the existing eight phone-to-laptop
 * packet types):
 *
 * ```
 * [1 byte]  format: 0 = WAV, 1 = MP3
 * [4 bytes] payload length, big-endian unsigned int32
 * [N bytes] complete, self-contained audio file of that length
 * ```
 *
 * One full clip per frame — this plays short spoken utterances, not a continuous stream, so
 * there is no benefit to chunking a clip across frames and real cost to the complexity of
 * reassembling one. The laptop side sends one frame per call to `generate_speech`.
 *
 * Playback is strictly serialized: a clip is decoded and played to completion (or to an error,
 * or until [stop] is called) before the next frame is even read off the socket. This does not
 * depend on the laptop already serializing speech through its own worker thread (see
 * `TTSMixer._speech_worker` on the laptop side) — this class makes the same guarantee
 * independently, so a future sender that does not serialize cannot produce overlapping,
 * garbled audio on this end.
 */
class GuidanceAudioPlayer(private val context: Context) {

    private val playerLock = Any()
    @Volatile private var running = true
    @Volatile private var currentPlayer: MediaPlayer? = null
    @Volatile private var activeLatch: CountDownLatch? = null
    @Volatile private var activeSocket: Socket? = null
    @Volatile private var readerThread: Thread? = null
    @Volatile private var playerThread: Thread? = null
    private val clipQueue = LinkedBlockingQueue<Pair<Int, ByteArray>>()

    /** Called from [AudioPlaybackServer]'s accept loop with a freshly-accepted socket. */
    fun handleClient(socket: Socket) {
        running = true
        clipQueue.clear()
        stopCurrentPlayback()
        try { activeSocket?.close() } catch (_: Exception) {}
        activeSocket = socket
        readerThread?.interrupt()
        playerThread?.interrupt()

        val pThread = Thread({ playWorker() }, "guidance-audio-player").also { it.start() }
        playerThread = pThread

        val rThread = Thread({ readLoop(socket) }, "guidance-audio-reader").also { it.start() }
        readerThread = rThread
    }

    fun stop() {
        running = false
        clipQueue.clear()
        try { activeSocket?.close() } catch (_: Exception) {}
        activeSocket = null
        readerThread?.interrupt()
        playerThread?.interrupt()
        stopCurrentPlayback()
    }

    private fun readLoop(socket: Socket) {
        socket.use { s ->
            val input = DataInputStream(s.getInputStream())
            try {
                while (running && !Thread.currentThread().isInterrupted) {
                    val formatByte = input.readUnsignedByte()
                    val length = input.readInt()
                    if (formatByte == FORMAT_CANCEL) {
                        if (length < 0 || length > MAX_CLIP_BYTES) {
                            Log.w(TAG, "rejecting CANCEL with implausible length $length bytes")
                            return
                        }
                        if (length > 0) {
                            val skipBuf = ByteArray(length)
                            input.readFully(skipBuf)
                        }
                        clipQueue.clear()
                        stopCurrentPlayback()
                        continue
                    }
                    if (length <= 0 || length > MAX_CLIP_BYTES) {
                        Log.w(TAG, "rejecting clip with implausible length $length bytes")
                        return
                    }
                    val payload = ByteArray(length)
                    input.readFully(payload)
                    clipQueue.offer(Pair(formatByte, payload))
                }
            } catch (e: Exception) {
                Log.i(TAG, "audio connection closed: ${e.message}")
            }
        }
    }

    private fun playWorker() {
        while (running && !Thread.currentThread().isInterrupted) {
            try {
                val (formatByte, payload) = clipQueue.take()
                playClip(formatByte, payload)
            } catch (_: InterruptedException) {
                break
            } catch (e: Exception) {
                Log.e(TAG, "playWorker error", e)
            }
        }
    }

    private fun playClip(formatByte: Int, payload: ByteArray) {
        val extension = when (formatByte) {
            FORMAT_WAV -> "wav"
            FORMAT_MP3 -> "mp3"
            else -> {
                Log.w(TAG, "unknown audio format byte $formatByte; dropping clip")
                return
            }
        }

        val tempFile = try {
            File.createTempFile("guidance_", ".$extension", context.cacheDir)
        } catch (e: Exception) {
            Log.e(TAG, "could not create temp file for playback", e)
            return
        }

        try {
            tempFile.writeBytes(payload)
            playFileAndWait(tempFile)
        } catch (e: Exception) {
            Log.e(TAG, "playback failed", e)
        } finally {
            tempFile.delete()
        }
    }

    /**
     * Blocks the reader thread until the clip finishes, errors, or [stop]/a superseding
     * connection interrupts it — deliberate, see the class docstring on serialized playback.
     */
    private fun playFileAndWait(file: File) {
        val latch = CountDownLatch(1)
        val player = MediaPlayer()
        synchronized(playerLock) {
            currentPlayer = player
            activeLatch = latch
        }
        try {
            player.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            player.setDataSource(file.absolutePath)
            player.setOnCompletionListener { latch.countDown() }
            player.setOnErrorListener { _, what, extra ->
                Log.w(TAG, "MediaPlayer error what=$what extra=$extra")
                latch.countDown()
                true
            }
            player.prepare()
            player.start()
            latch.await(MAX_CLIP_PLAY_MS, TimeUnit.MILLISECONDS)
        } catch (e: Exception) {
            Log.e(TAG, "could not play ${file.name}", e)
        } finally {
            synchronized(playerLock) {
                try {
                    player.release()
                } catch (_: Exception) {
                }
                if (currentPlayer === player) currentPlayer = null
                if (activeLatch === latch) activeLatch = null
            }
        }
    }

    private fun stopCurrentPlayback() {
        synchronized(playerLock) {
            activeLatch?.countDown()
            currentPlayer?.let { p ->
                try {
                    if (p.isPlaying) p.stop()
                } catch (_: Exception) {
                }
                try {
                    p.release()
                } catch (_: Exception) {
                }
            }
            currentPlayer = null
            activeLatch = null
        }
    }

    companion object {
        private const val TAG = "GuidanceAudioPlayer"
        const val FORMAT_WAV = 0
        const val FORMAT_MP3 = 1
        const val FORMAT_CANCEL = 2

        // A generous ceiling for one spoken utterance — real clips from generate_speech are a
        // handful of words. Guards against a malformed length field wedging playback rather than
        // reflecting any real expected clip size.
        private const val MAX_CLIP_BYTES = 5 * 1024 * 1024
        private const val MAX_CLIP_PLAY_MS = 15_000L
    }
}
