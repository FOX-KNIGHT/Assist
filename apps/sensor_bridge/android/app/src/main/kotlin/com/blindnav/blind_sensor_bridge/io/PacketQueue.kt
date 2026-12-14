package com.blindnav.blind_sensor_bridge.io

import android.util.Log
import com.blindnav.blind_sensor_bridge.wire.DropTier
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketType

/**
 * Bounded packet queue with tiered eviction.
 *
 * When full, the oldest sacrificial packet is evicted to make room rather than
 * blocking the producer — capture threads must never stall behind a slow
 * consumer. Camera frames go first, then audio; IMU / GPS / barometer /
 * device state / session header are never evicted. If the queue is somehow full
 * of un-droppable packets the newest arrival is refused and counted as a
 * critical drop, which is logged loudly because it means the pipeline is broken.
 */
class PacketQueue(private val name: String, private val capacity: Int) {

    private val deque = ArrayDeque<Packet>()
    private val lock = Object()

    @Volatile private var closed = false

    @Volatile
    var droppedFrames = 0L
        private set

    @Volatile
    var droppedAudio = 0L
        private set

    @Volatile
    var droppedCritical = 0L
        private set

    @Volatile
    var highWaterMark = 0
        private set

    val depth: Int get() = synchronized(lock) { deque.size }

    val totalDropped: Long get() = droppedFrames + droppedAudio + droppedCritical

    fun offer(packet: Packet): Boolean {
        synchronized(lock) {
            if (closed) return false
            if (deque.size >= capacity && !evictFor(packet)) {
                countDrop(packet.type)
                return false
            }
            deque.addLast(packet)
            if (deque.size > highWaterMark) highWaterMark = deque.size
            lock.notifyAll()
            return true
        }
    }

    /** Caller holds [lock]. Returns true if room was made for [incoming]. */
    private fun evictFor(incoming: Packet): Boolean {
        val incomingTier = DropTier.of(incoming.type)
        var victim = indexOfOldest(DropTier.FIRST)
        if (victim < 0) victim = indexOfOldest(DropTier.LAST_RESORT)
        if (victim < 0) return false

        val victimTier = DropTier.of(deque[victim].type)
        // Never evict something more important than what is arriving.
        if (victimTier < incomingTier) return false

        countDrop(deque[victim].type)
        deque.removeAt(victim)
        return true
    }

    /** Caller holds [lock]. */
    private fun indexOfOldest(tier: Int): Int {
        for (i in deque.indices) {
            if (DropTier.of(deque[i].type) == tier) return i
        }
        return -1
    }

    private fun countDrop(type: Byte) {
        when (DropTier.of(type)) {
            DropTier.FIRST -> {
                droppedFrames++
                if (droppedFrames % DROP_LOG_INTERVAL == 1L) {
                    Log.w(TAG, "$name: dropping camera packets under backpressure (total=$droppedFrames)")
                }
            }
            DropTier.LAST_RESORT -> {
                droppedAudio++
                if (droppedAudio % DROP_LOG_INTERVAL == 1L) {
                    Log.w(TAG, "$name: dropping audio under backpressure (total=$droppedAudio)")
                }
            }
            else -> {
                droppedCritical++
                Log.e(
                    TAG,
                    "$name: DROPPED ${PacketType.name(type)} — queue full of un-droppable " +
                        "packets (total=$droppedCritical). The motion trace now has a gap."
                )
            }
        }
    }

    /**
     * Blocks up to [timeoutMs] for at least one packet, then moves everything
     * currently queued (up to [max]) into [out]. Returns the number moved.
     */
    fun drainTo(out: MutableList<Packet>, max: Int, timeoutMs: Long): Int {
        synchronized(lock) {
            if (deque.isEmpty() && !closed) {
                try {
                    lock.wait(timeoutMs)
                } catch (e: InterruptedException) {
                    Thread.currentThread().interrupt()
                    return 0
                }
            }
            var moved = 0
            while (deque.isNotEmpty() && moved < max) {
                out.add(deque.removeFirst())
                moved++
            }
            return moved
        }
    }

    fun close() {
        synchronized(lock) {
            closed = true
            lock.notifyAll()
        }
    }

    fun isClosed(): Boolean = closed

    companion object {
        private const val TAG = "PacketQueue"
        private const val DROP_LOG_INTERVAL = 60L
    }
}
