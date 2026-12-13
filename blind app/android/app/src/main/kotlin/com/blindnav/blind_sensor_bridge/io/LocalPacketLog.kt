package com.blindnav.blind_sensor_bridge.io

import android.os.SystemClock
import android.util.Log
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketWriter
import java.io.BufferedOutputStream
import java.io.File
import java.io.FileOutputStream

/**
 * Mirrors every packet to disk in the identical wire format, so a dropped USB
 * connection never costs a walking session. Written from the muxer's writer
 * thread only.
 */
class LocalPacketLog(val file: File) {

    private val fileStream = FileOutputStream(file)
    private val buffered = BufferedOutputStream(fileStream, BUFFER_BYTES)
    private val writer = PacketWriter(buffered)

    @Volatile
    var bytesWritten: Long = 0L
        private set

    @Volatile
    var packetsWritten: Long = 0L
        private set

    private var bytesSinceSync = 0L
    private var lastSyncMs = SystemClock.elapsedRealtime()

    fun write(packet: Packet) {
        writer.write(packet)
        bytesWritten += packet.wireSize
        packetsWritten++
        bytesSinceSync += packet.wireSize
    }

    /**
     * Hands buffered bytes to the OS. Called after every drained batch.
     *
     * Without this the log lives in a 256 KB user-space buffer until it fills,
     * so a low-rate session — or the header alone — can sit in memory
     * indefinitely and be lost entirely if the app is killed. Flushing is a
     * memcpy into the page cache, not disk I/O, so it is cheap enough to do
     * unconditionally; the expensive fsync stays rate-limited below.
     */
    fun flush() {
        try {
            buffered.flush()
        } catch (e: Exception) {
            Log.w(TAG, "log flush failed", e)
            return
        }
        if (bytesSinceSync <= 0) return
        val now = SystemClock.elapsedRealtime()
        // Bound what a power loss can cost: at most SYNC_INTERVAL_MS of walking.
        if (bytesSinceSync >= SYNC_INTERVAL_BYTES || now - lastSyncMs >= SYNC_INTERVAL_MS) {
            sync()
        }
    }

    fun sync() {
        try {
            buffered.flush()
            fileStream.fd.sync()
            bytesSinceSync = 0
            lastSyncMs = SystemClock.elapsedRealtime()
        } catch (e: Exception) {
            Log.w(TAG, "log sync failed", e)
        }
    }

    fun close() {
        try {
            sync()
            buffered.close()
        } catch (e: Exception) {
            Log.w(TAG, "log close failed", e)
        }
    }

    companion object {
        private const val TAG = "LocalPacketLog"
        private const val BUFFER_BYTES = 1 shl 18
        private const val SYNC_INTERVAL_BYTES = 4L shl 20
        private const val SYNC_INTERVAL_MS = 2_000L
    }
}
