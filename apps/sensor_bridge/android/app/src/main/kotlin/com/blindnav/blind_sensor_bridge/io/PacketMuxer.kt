package com.blindnav.blind_sensor_bridge.io

import android.util.Log
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketType
import com.blindnav.blind_sensor_bridge.wire.PacketWriter
import java.io.BufferedOutputStream
import java.net.Socket

data class MuxerStats(
    val clientConnected: Boolean,
    val connectCount: Long,
    val disconnectCount: Long,
    val packetsSent: Long,
    val bytesSent: Long,
    val droppedFrames: Long,
    val droppedAudio: Long,
    val droppedCritical: Long,
    val socketQueueDepth: Int,
    val logQueueDepth: Int,
    val logBytes: Long,
    val logPackets: Long,
    val logDropped: Long,
    val sessionHeaderSent: Boolean,
)

/**
 * Fans every captured packet out to two independent lanes: the TCP socket and
 * the local .bin log.
 *
 * They are deliberately separate queues with separate writer threads. If the
 * laptop stalls or the USB cable is pulled, the socket lane backs up and starts
 * shedding camera frames — but the log lane keeps draining to flash, so the
 * recorded session stays continuous. One shared queue would let a blocked
 * socket write punch holes in the log too.
 */
class PacketMuxer(
    private val log: LocalPacketLog?,
    socketQueueCapacity: Int = SOCKET_QUEUE_CAPACITY,
    logQueueCapacity: Int = LOG_QUEUE_CAPACITY,
) {

    private val socketQueue = PacketQueue("socket", socketQueueCapacity)
    private val logQueue = PacketQueue("log", logQueueCapacity)

    private var socketThread: Thread? = null
    private var logThread: Thread? = null

    @Volatile private var running = false

    /** Set by the server thread; picked up by the socket writer thread. */
    @Volatile private var pendingSocket: Socket? = null
    @Volatile private var connected = false

    /**
     * Retained so every newly accepted connection receives it before anything
     * else. The laptop cannot interpret a single frame without it.
     */
    @Volatile private var sessionHeader: Packet? = null
    @Volatile private var sessionHeaderSent = false

    @Volatile private var packetsSent = 0L
    @Volatile private var bytesSent = 0L
    @Volatile private var connectCount = 0L
    @Volatile private var disconnectCount = 0L

    fun start() {
        if (running) return
        running = true
        logThread = Thread({ logLoop() }, "packet-log-writer").apply {
            priority = Thread.NORM_PRIORITY
            start()
        }
        socketThread = Thread({ socketLoop() }, "packet-socket-writer").apply {
            priority = Thread.NORM_PRIORITY + 1
            start()
        }
    }

    fun stop() {
        running = false
        socketQueue.close()
        logQueue.close()
        socketThread?.join(STOP_JOIN_MS)
        logThread?.join(STOP_JOIN_MS)
        socketThread = null
        logThread = null
        closeConnection(current = activeSocket, reason = "muxer stopped")
        log?.close()
    }

    /** Enqueue on both lanes. Never blocks the calling capture thread. */
    fun offer(packet: Packet) {
        if (!running) return
        socketQueue.offer(packet)
        logQueue.offer(packet)
    }

    /**
     * Publishes the session header: retained for future connections and sent
     * immediately on the current one.
     */
    fun publishSessionHeader(packet: Packet) {
        sessionHeader = packet
        offer(packet)
    }

    fun attachClient(socket: Socket) {
        pendingSocket = socket
    }

    fun stats(): MuxerStats = MuxerStats(
        clientConnected = connected,
        connectCount = connectCount,
        disconnectCount = disconnectCount,
        packetsSent = packetsSent,
        bytesSent = bytesSent,
        droppedFrames = socketQueue.droppedFrames,
        droppedAudio = socketQueue.droppedAudio,
        droppedCritical = socketQueue.droppedCritical,
        socketQueueDepth = socketQueue.depth,
        logQueueDepth = logQueue.depth,
        logBytes = log?.bytesWritten ?: 0L,
        logPackets = log?.packetsWritten ?: 0L,
        logDropped = logQueue.totalDropped,
        sessionHeaderSent = sessionHeaderSent,
    )

    // --- log lane -----------------------------------------------------------

    private fun logLoop() {
        val batch = ArrayList<Packet>(DRAIN_BATCH)
        while (running || logQueue.depth > 0) {
            batch.clear()
            if (logQueue.drainTo(batch, DRAIN_BATCH, DRAIN_TIMEOUT_MS) == 0) continue
            for (packet in batch) {
                try {
                    log?.write(packet)
                } catch (e: Exception) {
                    Log.e(TAG, "local log write failed", e)
                }
            }
            // Push the batch out of user space every time round. A session that
            // produces little data must still reach disk promptly.
            log?.flush()
        }
        log?.sync()
    }

    // --- socket lane --------------------------------------------------------

    private var activeSocket: Socket? = null
    private var activeWriter: PacketWriter? = null

    private fun socketLoop() {
        val batch = ArrayList<Packet>(DRAIN_BATCH)
        while (running || socketQueue.depth > 0) {
            swapConnectionIfPending()

            batch.clear()
            val drained = socketQueue.drainTo(batch, DRAIN_BATCH, DRAIN_TIMEOUT_MS)
            val writer = activeWriter
            if (writer == null || drained == 0) continue

            try {
                for (packet in batch) {
                    writer.write(packet)
                    packetsSent++
                    bytesSent += packet.wireSize
                    if (packet.type == PacketType.SESSION_HEADER) sessionHeaderSent = true
                }
                // Flush once per drained batch: TCP_NODELAY keeps latency low,
                // batching keeps us from paying a syscall per 20-byte packet.
                writer.flush()
            } catch (e: Exception) {
                closeConnection(activeSocket, "write failed: ${e.message}")
            }
        }
    }

    private fun swapConnectionIfPending() {
        val next = pendingSocket ?: return
        pendingSocket = null

        closeConnection(activeSocket, "superseded by new connection")

        try {
            next.tcpNoDelay = true
            val stream = BufferedOutputStream(next.getOutputStream(), SOCKET_BUFFER_BYTES)
            val writer = PacketWriter(stream)
            activeSocket = next
            activeWriter = writer
            connected = true
            connectCount++

            // Re-send the retained header first: a reconnecting laptop has no
            // memory of the previous session's intrinsics.
            val header = sessionHeader
            if (header != null) {
                writer.write(header)
                writer.flush()
                packetsSent++
                bytesSent += header.wireSize
                sessionHeaderSent = true
                Log.i(TAG, "client connected; replayed session header (${header.payload.size} B)")
            } else {
                Log.w(TAG, "client connected before session header was built")
            }
        } catch (e: Exception) {
            Log.w(TAG, "failed to attach client", e)
            closeConnection(next, "attach failed")
        }
    }

    private fun closeConnection(current: Socket?, reason: String) {
        if (current == null) return
        if (current === activeSocket) {
            activeSocket = null
            activeWriter = null
            if (connected) {
                connected = false
                disconnectCount++
                sessionHeaderSent = false
            }
        }
        Log.i(TAG, "closing client connection: $reason")
        try {
            current.close()
        } catch (_: Exception) {
        }
    }

    companion object {
        private const val TAG = "PacketMuxer"
        private const val SOCKET_QUEUE_CAPACITY = 512
        private const val LOG_QUEUE_CAPACITY = 4096
        private const val DRAIN_BATCH = 64
        private const val DRAIN_TIMEOUT_MS = 200L
        private const val SOCKET_BUFFER_BYTES = 1 shl 16
        private const val STOP_JOIN_MS = 1500L
    }
}
