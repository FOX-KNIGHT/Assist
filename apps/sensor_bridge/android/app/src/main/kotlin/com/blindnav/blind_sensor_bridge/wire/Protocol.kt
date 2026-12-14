package com.blindnav.blind_sensor_bridge.wire

import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Wire packet types. Byte values are frozen — see PROTOCOL.md.
 */
object PacketType {
    const val CAMERA_FRAME: Byte = 0
    const val IMU_BATCH: Byte = 1
    const val GPS_FIX: Byte = 2
    const val BAROMETER: Byte = 3
    const val AUDIO: Byte = 4
    const val DEVICE_STATE: Byte = 5
    const val SESSION_HEADER: Byte = 6
    const val FRAME_METADATA: Byte = 7

    fun name(type: Byte): String = when (type) {
        CAMERA_FRAME -> "camera_frame"
        IMU_BATCH -> "imu_batch"
        GPS_FIX -> "gps_fix"
        BAROMETER -> "barometer"
        AUDIO -> "audio"
        DEVICE_STATE -> "device_state"
        SESSION_HEADER -> "session_header"
        FRAME_METADATA -> "frame_metadata"
        else -> "unknown($type)"
    }
}

/**
 * What may be sacrificed when the outbound queue backs up.
 *
 * A missed frame is recoverable; a gap in the motion trace is not. Camera frames
 * (and their paired metadata) go first, audio only if that was not enough, and
 * IMU / GPS / barometer / device state / session header are never dropped.
 */
object DropTier {
    const val NEVER = 0
    const val LAST_RESORT = 1
    const val FIRST = 2

    fun of(type: Byte): Int = when (type) {
        PacketType.CAMERA_FRAME, PacketType.FRAME_METADATA -> FIRST
        PacketType.AUDIO -> LAST_RESORT
        else -> NEVER
    }
}

/**
 * One framed packet: [u8 type][u64 timestamp_ns][u32 payload_length][payload].
 *
 * [timestampNs] is always device clock in the elapsedRealtimeNanos domain. Nothing
 * downstream may re-stamp a packet at receipt time.
 */
class Packet(
    @JvmField val type: Byte,
    @JvmField val timestampNs: Long,
    @JvmField val payload: ByteArray,
) {
    val wireSize: Int get() = HEADER_BYTES + payload.size

    companion object {
        const val HEADER_BYTES = 13
    }
}

/**
 * Serializes packets to a stream, little-endian. Not thread-safe: exactly one
 * writer thread owns an instance.
 */
class PacketWriter(private val out: OutputStream) {
    private val headerBytes = ByteArray(Packet.HEADER_BYTES)
    private val header: ByteBuffer =
        ByteBuffer.wrap(headerBytes).order(ByteOrder.LITTLE_ENDIAN)

    fun write(packet: Packet) {
        header.clear()
        header.put(packet.type)
        header.putLong(packet.timestampNs)
        header.putInt(packet.payload.size)
        out.write(headerBytes)
        out.write(packet.payload)
    }

    fun flush() = out.flush()
}

/**
 * Growable little-endian payload builder, for the binary packet bodies.
 */
class PayloadBuffer(initialCapacity: Int = 256) {
    private var buf: ByteBuffer =
        ByteBuffer.allocate(initialCapacity).order(ByteOrder.LITTLE_ENDIAN)

    val size: Int get() = buf.position()

    private fun ensure(extra: Int) {
        if (buf.remaining() >= extra) return
        var capacity = buf.capacity()
        while (capacity - buf.position() < extra) capacity *= 2
        val grown = ByteBuffer.allocate(capacity).order(ByteOrder.LITTLE_ENDIAN)
        buf.flip()
        grown.put(buf)
        buf = grown
    }

    fun u8(value: Int): PayloadBuffer = apply { ensure(1); buf.put((value and 0xFF).toByte()) }
    fun u16(value: Int): PayloadBuffer = apply { ensure(2); buf.putShort((value and 0xFFFF).toShort()) }
    fun u32(value: Int): PayloadBuffer = apply { ensure(4); buf.putInt(value) }
    fun u64(value: Long): PayloadBuffer = apply { ensure(8); buf.putLong(value) }
    fun f32(value: Float): PayloadBuffer = apply { ensure(4); buf.putFloat(value) }
    fun f64(value: Double): PayloadBuffer = apply { ensure(8); buf.putDouble(value) }

    fun bytes(value: ByteArray): PayloadBuffer = apply {
        ensure(value.size)
        buf.put(value)
    }

    fun build(): ByteArray {
        val out = ByteArray(buf.position())
        buf.flip()
        buf.get(out)
        buf.position(out.size)
        buf.limit(buf.capacity())
        return out
    }

    fun reset(): PayloadBuffer = apply { buf.clear() }
}
