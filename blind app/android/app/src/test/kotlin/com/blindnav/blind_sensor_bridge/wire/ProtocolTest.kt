package com.blindnav.blind_sensor_bridge.wire

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream

/**
 * Pins the wire format from the producing side.
 *
 * The expected byte sequences here are written out by hand from PROTOCOL.md
 * rather than generated from the code, so a change to the encoder that
 * contradicts the spec fails instead of quietly redefining the protocol. The
 * IMU fixture matches the one in tests/test_receiver.py — if both suites pass,
 * the Kotlin writer and the Python parser genuinely agree.
 */
class ProtocolTest {

    private fun write(packet: Packet): ByteArray {
        val out = ByteArrayOutputStream()
        PacketWriter(out).apply {
            write(packet)
            flush()
        }
        return out.toByteArray()
    }

    @Test
    fun `packet header is 13 little-endian bytes followed by the payload`() {
        val bytes = write(Packet(PacketType.SESSION_HEADER, 1_000L, byteArrayOf(0x68, 0x69)))

        assertArrayEquals(
            byteArrayOf(
                0x06,                                                     // u8  type
                0xE8.toByte(), 0x03, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,  // u64 timestamp = 1000
                0x02, 0x00, 0x00, 0x00,                                   // u32 length = 2
                0x68, 0x69,                                               // payload
            ),
            bytes,
        )
        assertEquals(Packet.HEADER_BYTES, 13)
    }

    @Test
    fun `wire size accounts for header and payload`() {
        val packet = Packet(PacketType.CAMERA_FRAME, 42L, ByteArray(1024))
        assertEquals(1024 + 13, packet.wireSize)
        assertEquals(packet.wireSize, write(packet).size)
    }

    @Test
    fun `empty payload still produces a full header`() {
        val bytes = write(Packet(PacketType.BAROMETER, 0L, ByteArray(0)))
        assertEquals(13, bytes.size)
        assertEquals(0x03, bytes[0].toInt())
    }

    @Test
    fun `payload buffer encodes little-endian`() {
        val bytes = PayloadBuffer()
            .u16(1)
            .u8(0xAB)
            .u32(0x01020304)
            .f32(1.0f)
            .build()

        assertArrayEquals(
            byteArrayOf(
                0x01, 0x00,                         // u16 = 1
                0xAB.toByte(),                      // u8
                0x04, 0x03, 0x02, 0x01,             // u32 = 0x01020304
                0x00, 0x00, 0x80.toByte(), 0x3F,    // f32 = 1.0
            ),
            bytes,
        )
    }

    @Test
    fun `payload buffer grows past its initial capacity`() {
        val buffer = PayloadBuffer(initialCapacity = 4)
        repeat(100) { buffer.f64(it.toDouble()) }
        assertEquals(800, buffer.build().size)
    }

    @Test
    fun `imu batch layout is 21 bytes per sample and 25 for a rotation vector`() {
        val batch = PayloadBuffer()
            .u16(2)
            .u8(0).u64(1_900L).f32(0.01f).f32(-0.02f).f32(0.03f)          // gyro
            .u8(2).u64(1_980L).f32(0.1f).f32(0.2f).f32(0.3f).f32(0.927f)  // rotation vector
            .build()

        // 2 (count) + 21 (gyro) + 25 (rotation vector)
        assertEquals(48, batch.size)
        assertEquals(2, batch[0].toInt())
        assertEquals(0, batch[2].toInt())   // first sensor_id
        assertEquals(2, batch[23].toInt())  // second sensor_id, after a 21-byte sample
    }

    @Test
    fun `camera packets are shed before audio, and never imu or gps`() {
        assertEquals(DropTier.FIRST, DropTier.of(PacketType.CAMERA_FRAME))
        assertEquals(DropTier.FIRST, DropTier.of(PacketType.FRAME_METADATA))
        assertEquals(DropTier.LAST_RESORT, DropTier.of(PacketType.AUDIO))

        for (type in listOf(
            PacketType.IMU_BATCH,
            PacketType.GPS_FIX,
            PacketType.BAROMETER,
            PacketType.DEVICE_STATE,
            PacketType.SESSION_HEADER,
        )) {
            assertEquals("${PacketType.name(type)} must never be dropped", DropTier.NEVER, DropTier.of(type))
        }

        assertTrue(DropTier.FIRST > DropTier.LAST_RESORT)
        assertTrue(DropTier.LAST_RESORT > DropTier.NEVER)
    }

    @Test
    fun `packet type values match the protocol table`() {
        assertEquals(0, PacketType.CAMERA_FRAME.toInt())
        assertEquals(1, PacketType.IMU_BATCH.toInt())
        assertEquals(2, PacketType.GPS_FIX.toInt())
        assertEquals(3, PacketType.BAROMETER.toInt())
        assertEquals(4, PacketType.AUDIO.toInt())
        assertEquals(5, PacketType.DEVICE_STATE.toInt())
        assertEquals(6, PacketType.SESSION_HEADER.toInt())
        assertEquals(7, PacketType.FRAME_METADATA.toInt())
    }
}
