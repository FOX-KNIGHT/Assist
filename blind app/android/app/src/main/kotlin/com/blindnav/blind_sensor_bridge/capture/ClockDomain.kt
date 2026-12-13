package com.blindnav.blind_sensor_bridge.capture

import android.hardware.camera2.CameraCharacteristics
import android.os.Build
import android.os.SystemClock
import android.util.Log

/**
 * Result of verifying that camera frames and IMU samples share a clock.
 *
 * `SensorEvent.timestamp` is elapsedRealtimeNanos. Camera2 frame timestamps are
 * only in that same domain when `SENSOR_INFO_TIMESTAMP_SOURCE == REALTIME`;
 * otherwise they come from the uptime clock, which stops during deep sleep and
 * therefore drifts from the sensor clock by exactly the accumulated sleep time.
 */
data class ClockCheck(
    val cameraTimestampSource: Int,
    val cameraTimestampSourceName: String,
    val isRealtime: Boolean,
    val elapsedRealtimeNs: Long,
    val uptimeNs: Long,
) {
    /**
     * elapsedRealtime − uptime. Zero on a device that has never slept. If
     * [isRealtime] is false the laptop must add this to camera timestamps to
     * bring them into the sensor clock domain — and it is only valid for as long
     * as the device stays awake, which is why a non-REALTIME device is a
     * problem rather than an inconvenience.
     */
    val realtimeMinusUptimeNs: Long get() = elapsedRealtimeNs - uptimeNs
}

object ClockDomain {

    private const val TAG = "ClockDomain"

    /** The one clock. Every timestamp on the wire originates here. */
    fun nowNs(): Long = SystemClock.elapsedRealtimeNanos()

    fun uptimeNs(): Long =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            SystemClock.uptimeNanos()
        } else {
            SystemClock.uptimeMillis() * 1_000_000L
        }

    /**
     * Verifies the camera clock at runtime and logs loudly if it is not REALTIME.
     * Never silently assumes the domains match.
     */
    fun check(characteristics: CameraCharacteristics, cameraId: String): ClockCheck {
        val source = characteristics.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE)
            ?: CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_UNKNOWN

        val isRealtime = source == CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME
        val name = when (source) {
            CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME -> "REALTIME"
            CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_UNKNOWN -> "UNKNOWN"
            else -> "UNRECOGNIZED($source)"
        }

        val check = ClockCheck(
            cameraTimestampSource = source,
            cameraTimestampSourceName = name,
            isRealtime = isRealtime,
            elapsedRealtimeNs = nowNs(),
            uptimeNs = uptimeNs(),
        )

        if (isRealtime) {
            Log.i(TAG, "camera $cameraId timestamp source = REALTIME; frames and IMU share a clock")
        } else {
            Log.e(
                TAG,
                "################################################################\n" +
                    "CLOCK DOMAIN MISMATCH: camera $cameraId reports " +
                    "SENSOR_INFO_TIMESTAMP_SOURCE = $name, not REALTIME.\n" +
                    "Camera frame timestamps are NOT in the elapsedRealtimeNanos domain " +
                    "used by SensorEvent. Fusing them without correction will produce a " +
                    "silently wrong pose. Offset at session start = " +
                    "${check.realtimeMinusUptimeNs} ns (grows with every deep sleep).\n" +
                    "################################################################"
            )
        }
        return check
    }
}
