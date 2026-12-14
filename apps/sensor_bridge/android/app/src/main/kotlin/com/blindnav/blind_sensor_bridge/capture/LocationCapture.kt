package com.blindnav.blind_sensor_bridge.capture

import android.annotation.SuppressLint
import android.content.Context
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketType
import com.blindnav.blind_sensor_bridge.wire.PayloadBuffer

/**
 * GPS fixes as type-2 packets.
 *
 * Uses the platform's fused provider rather than the Play Services
 * `FusedLocationProviderClient`. It is the same fusion, exposed by the framework
 * since API 31, and it keeps Google Play Services out of the dependency list —
 * which matters for an app whose whole point is a lean, auditable capture path.
 * Falls back to the raw GPS provider on anything that does not offer it.
 *
 * Timestamps come from `Location.getElapsedRealtimeNanos()`, already in the same
 * clock domain as everything else. The wall-clock `time` field is deliberately
 * not used.
 */
class LocationCapture(
    private val context: Context,
    private val config: CaptureConfig,
    private val sink: (Packet) -> Unit,
) {

    private val locationManager =
        context.getSystemService(Context.LOCATION_SERVICE) as LocationManager

    private var thread: HandlerThread? = null

    @Volatile private var running = false
    @Volatile var fixes = 0L; private set
    @Volatile var provider: String? = null; private set
    @Volatile var lastAccuracyM = Float.NaN; private set
    @Volatile var lastError: String? = null; private set

    private val listener = LocationListener { location -> onLocation(location) }

    @SuppressLint("MissingPermission") // CaptureController refuses to start without location
    fun start() {
        if (running) return
        running = true

        val worker = HandlerThread("location-capture")
        worker.start()
        thread = worker

        val chosen = chooseProvider()
        if (chosen == null) {
            lastError = "no location provider available"
            Log.e(TAG, "no location provider available")
            return
        }
        provider = chosen

        try {
            locationManager.requestLocationUpdates(
                chosen,
                config.gpsIntervalMs,
                0f,
                listener,
                worker.looper,
            )
            Log.i(TAG, "requesting location from '$chosen' every ${config.gpsIntervalMs} ms")
        } catch (e: Exception) {
            lastError = "requestLocationUpdates failed: ${e.message}"
            Log.e(TAG, "requestLocationUpdates failed", e)
        }
    }

    fun stop() {
        if (!running) return
        running = false
        try {
            locationManager.removeUpdates(listener)
        } catch (e: Exception) {
            Log.w(TAG, "removeUpdates failed", e)
        }
        thread?.quitSafely()
        thread = null
        Log.i(TAG, "location capture stopped after $fixes fixes")
    }

    private fun chooseProvider(): String? {
        val preferred = buildList {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) add(LocationManager.FUSED_PROVIDER)
            add(LocationManager.GPS_PROVIDER)
            add(LocationManager.NETWORK_PROVIDER)
        }
        val available = locationManager.allProviders
        return preferred.firstOrNull { available.contains(it) }
    }

    private fun onLocation(location: Location) {
        if (!running) return

        // Anything the fix does not carry goes out as NaN rather than a
        // plausible-looking zero: downstream must be able to tell "no bearing"
        // from "heading due north".
        val payload = PayloadBuffer(36)
            .f64(location.latitude)
            .f64(location.longitude)
            .f64(if (location.hasAltitude()) location.altitude else Double.NaN)
            .f32(if (location.hasAccuracy()) location.accuracy else Float.NaN)
            .f32(if (location.hasBearing()) location.bearing else Float.NaN)
            .f32(if (location.hasSpeed()) location.speed else Float.NaN)
            .build()

        sink(Packet(PacketType.GPS_FIX, location.elapsedRealtimeNanos, payload))
        fixes++
        lastAccuracyM = if (location.hasAccuracy()) location.accuracy else Float.NaN
    }

    fun stats(): Map<String, Any?> = mapOf(
        "fixes" to fixes,
        "provider" to provider,
        "accuracyM" to if (lastAccuracyM.isNaN()) null else lastAccuracyM,
        "error" to lastError,
    )

    companion object {
        private const val TAG = "LocationCapture"
    }
}
