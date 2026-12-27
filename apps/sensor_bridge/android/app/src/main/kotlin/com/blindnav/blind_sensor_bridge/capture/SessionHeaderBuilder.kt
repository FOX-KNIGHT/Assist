package com.blindnav.blind_sensor_bridge.capture

import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Rect
import android.hardware.Sensor
import android.hardware.SensorManager
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.os.Build
import android.util.Log
import android.util.Size
import android.util.SizeF
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketType
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID

/**
 * Outcome of building the header, surfaced to the UI so the operator can see —
 * before walking anywhere — whether this session carries real intrinsics.
 */
data class SessionHeaderResult(
    val packet: Packet,
    val json: JSONObject,
    val sessionId: String,
    val cameraId: String,
    val intrinsicsAvailable: Boolean,
    val intrinsicsDerived: Boolean,
    val clockCheck: ClockCheck,
    val warnings: List<String>,
)

/**
 * Builds the type-6 session header.
 *
 * This is the most important packet in the protocol. Without camera intrinsics
 * the laptop cannot turn a bounding-box pixel height into a metric distance, and
 * the time-to-collision math downstream runs on a guessed focal length without
 * ever announcing that it is guessing. Everything here is therefore reported
 * explicitly, including how each number was obtained.
 */
class SessionHeaderBuilder(private val context: Context) {

    private val cameraManager =
        context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    private val sensorManager =
        context.getSystemService(Context.SENSOR_SERVICE) as SensorManager

    fun build(
        config: CaptureConfig,
        sessionId: String = UUID.randomUUID().toString(),
        startWallClockMs: Long = System.currentTimeMillis(),
        startElapsedNs: Long = ClockDomain.nowNs(),
    ): SessionHeaderResult {
        val warnings = ArrayList<String>()

        val cameraId = resolveCameraId(config, warnings)
        val ch = cameraManager.getCameraCharacteristics(cameraId)
        val clockCheck = ClockDomain.check(ch, cameraId)
        if (!clockCheck.isRealtime) {
            warnings += "Camera timestamp source is ${clockCheck.cameraTimestampSourceName}, " +
                "not REALTIME — frame and IMU timestamps are in different clock domains."
        }

        val activeArray = ch.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE)
        val preCorrectionArray =
            ch.get(CameraCharacteristics.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE)
        val pixelArray = ch.get(CameraCharacteristics.SENSOR_INFO_PIXEL_ARRAY_SIZE)
        val physicalSize = ch.get(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE)
        val focalLengths = ch.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)

        // LENS_INTRINSIC_CALIBRATION is defined against the pre-correction active
        // array, so that is the reference frame we report intrinsics in.
        val reference = preCorrectionArray ?: activeArray
        if (reference == null) {
            warnings += "Camera reports neither active array nor pre-correction active array size."
        }

        val intrinsics = buildIntrinsics(ch, reference, pixelArray, physicalSize, focalLengths, warnings)

        val root = JSONObject()
        root.put("protocol", protocolBlock())
        root.put("session", sessionBlock(sessionId, startWallClockMs, startElapsedNs))
        root.put("device", deviceBlock())
        root.put("clock", clockBlock(clockCheck))
        root.put(
            "camera",
            cameraBlock(ch, cameraId, config, activeArray, preCorrectionArray, pixelArray, physicalSize, focalLengths)
        )
        root.put("intrinsics", intrinsics.json)
        root.put(
            "intrinsics_output",
            outputIntrinsicsBlock(intrinsics, reference, config, warnings)
        )
        root.put("distortion", distortionBlock(ch))
        root.put("sensors", sensorsBlock(config, warnings))
        root.put("warnings", JSONArray(warnings))

        val payload = root.toString().toByteArray(Charsets.UTF_8)
        val packet = Packet(PacketType.SESSION_HEADER, startElapsedNs, payload)

        if (!intrinsics.available) {
            Log.e(TAG, "SESSION HEADER HAS NO USABLE INTRINSICS — downstream distance math will be wrong")
        } else if (intrinsics.derived) {
            Log.w(
                TAG,
                "LENS_INTRINSIC_CALIBRATION unavailable; intrinsics DERIVED from focal length " +
                    "and physical sensor size (fx=${intrinsics.fx} fy=${intrinsics.fy}). " +
                    "Flagged derived:true on the wire."
            )
        } else {
            Log.i(TAG, "Session header carries factory-calibrated intrinsics (fx=${intrinsics.fx})")
        }

        return SessionHeaderResult(
            packet = packet,
            json = root,
            sessionId = sessionId,
            cameraId = cameraId,
            intrinsicsAvailable = intrinsics.available,
            intrinsicsDerived = intrinsics.derived,
            clockCheck = clockCheck,
            warnings = warnings,
        )
    }

    // --- camera selection ---------------------------------------------------

    private fun resolveCameraId(config: CaptureConfig, warnings: MutableList<String>): String {
        val ids = cameraManager.cameraIdList
        if (ids.isEmpty()) throw IllegalStateException("device reports no cameras")

        config.cameraId?.let { requested ->
            if (ids.contains(requested)) return requested
            warnings += "Requested camera '$requested' not present; falling back to default."
        }

        for (id in ids) {
            val facing = cameraManager.getCameraCharacteristics(id)
                .get(CameraCharacteristics.LENS_FACING)
            if (facing == CameraCharacteristics.LENS_FACING_BACK) return id
        }
        warnings += "No back-facing camera found; using camera '${ids[0]}'."
        return ids[0]
    }

    // --- intrinsics ---------------------------------------------------------

    private class Intrinsics(
        val fx: Float,
        val fy: Float,
        val cx: Float,
        val cy: Float,
        val skew: Float,
        val available: Boolean,
        val derived: Boolean,
        val json: JSONObject,
    )

    private fun buildIntrinsics(
        ch: CameraCharacteristics,
        reference: Rect?,
        pixelArray: Size?,
        physicalSize: SizeF?,
        focalLengths: FloatArray?,
        warnings: MutableList<String>,
    ): Intrinsics {
        val json = JSONObject()
        json.put("reference_frame", if (ch.get(CameraCharacteristics.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE) != null) "pre_correction_active_array" else "active_array")
        json.put("units", "pixels")

        val calibration = ch.get(CameraCharacteristics.LENS_INTRINSIC_CALIBRATION)
        if (calibration != null && calibration.size >= 5 && calibration[0] > 0f) {
            // [f_x, f_y, c_x, c_y, s]
            json.put("derived", false)
            json.put("source", "LENS_INTRINSIC_CALIBRATION")
            putNum(json, "fx", calibration[0])
            putNum(json, "fy", calibration[1])
            putNum(json, "cx", calibration[2])
            putNum(json, "cy", calibration[3])
            putNum(json, "skew", calibration[4])
            return Intrinsics(
                calibration[0], calibration[1], calibration[2], calibration[3], calibration[4],
                available = true, derived = false, json = json,
            )
        }

        // Derivation fallback. PHYSICAL_SIZE describes the full pixel array, so the
        // mm-to-pixel ratio must come from the pixel array — but the resulting focal
        // length in pixels is valid in the active-array frame too, since cropping the
        // array does not change the pixel pitch.
        val focal = focalLengths?.firstOrNull()
        val mmSource = physicalSize
        val pxSource = pixelArray ?: reference?.let { Size(it.width(), it.height()) }

        if (focal == null || focal <= 0f || mmSource == null || pxSource == null ||
            mmSource.width <= 0f || mmSource.height <= 0f || reference == null
        ) {
            warnings += "Cannot determine camera intrinsics: LENS_INTRINSIC_CALIBRATION is null " +
                "and the focal-length/physical-size fallback is incomplete " +
                "(focal=$focal physical=$mmSource pixelArray=$pxSource)."
            json.put("derived", true)
            json.put("source", "unavailable")
            json.put("fx", JSONObject.NULL)
            json.put("fy", JSONObject.NULL)
            json.put("cx", JSONObject.NULL)
            json.put("cy", JSONObject.NULL)
            json.put("skew", JSONObject.NULL)
            return Intrinsics(0f, 0f, 0f, 0f, 0f, available = false, derived = true, json = json)
        }

        val fx = focal * (pxSource.width.toFloat() / mmSource.width)
        val fy = focal * (pxSource.height.toFloat() / mmSource.height)
        val cx = reference.width() / 2f
        val cy = reference.height() / 2f

        json.put("derived", true)
        json.put("source", "LENS_INFO_AVAILABLE_FOCAL_LENGTHS + SENSOR_INFO_PHYSICAL_SIZE")
        putNum(json, "fx", fx)
        putNum(json, "fy", fy)
        putNum(json, "cx", cx)
        putNum(json, "cy", cy)
        putNum(json, "skew", 0f)
        putNum(json, "derivation_focal_length_mm", focal)
        json.put("derivation_pixel_array", sizeJson(pxSource))
        json.put("derivation_physical_size_mm", sizeFJson(mmSource))
        json.put(
            "derivation_note",
            "Principal point assumed at the centre of the reference frame; " +
                "no factory calibration was available."
        )

        return Intrinsics(fx, fy, cx, cy, 0f, available = true, derived = true, json = json)
    }

    /**
     * Intrinsics rescaled to the configured output resolution.
     *
     * The laptop must rescale when the active array and the output differ, and a
     * naive width ratio is wrong whenever the aspect ratios differ — the camera
     * centre-crops the array to the output aspect before scaling. This block does
     * that properly and flags [aspect_match] so the receiver knows whether the
     * simple interpretation would have held.
     */
    private fun outputIntrinsicsBlock(
        intrinsics: Intrinsics,
        reference: Rect?,
        config: CaptureConfig,
        warnings: MutableList<String>,
    ): JSONObject {
        val json = JSONObject()
        json.put("width", config.width)
        json.put("height", config.height)

        if (!intrinsics.available || reference == null || reference.width() <= 0 || reference.height() <= 0) {
            json.put("valid", false)
            json.put("reason", "no usable intrinsics or reference array size")
            return json
        }

        val refW = reference.width().toFloat()
        val refH = reference.height().toFloat()
        val refAspect = refW / refH
        val outAspect = config.width.toFloat() / config.height.toFloat()

        val cropW: Float
        val cropH: Float
        if (outAspect > refAspect) {
            cropW = refW
            cropH = refW / outAspect
        } else {
            cropH = refH
            cropW = refH * outAspect
        }
        val cropX = (refW - cropW) / 2f
        val cropY = (refH - cropH) / 2f
        val scale = config.width / cropW

        val aspectMatch = kotlin.math.abs(outAspect - refAspect) < 1e-3f
        if (!aspectMatch) {
            warnings += "Output ${config.width}x${config.height} does not match the sensor array " +
                "aspect ratio; the camera centre-crops before scaling and the intrinsics are " +
                "adjusted accordingly."
        }

        json.put("valid", true)
        putNum(json, "fx", intrinsics.fx * scale)
        putNum(json, "fy", intrinsics.fy * scale)
        putNum(json, "cx", (intrinsics.cx - cropX) * scale)
        putNum(json, "cy", (intrinsics.cy - cropY) * scale)
        putNum(json, "skew", intrinsics.skew * scale)
        putNum(json, "scale", scale)
        json.put("aspect_match", aspectMatch)
        json.put("derived", intrinsics.derived)
        json.put(
            "crop_from_reference",
            JSONObject().apply {
                putNum(this, "x", cropX)
                putNum(this, "y", cropY)
                putNum(this, "width", cropW)
                putNum(this, "height", cropH)
            }
        )
        json.put(
            "note",
            "Centre-crop-then-scale model. Recompute from `intrinsics` if the " +
                "configured output resolution changes mid-session."
        )
        return json
    }

    private fun distortionBlock(ch: CameraCharacteristics): JSONObject {
        val json = JSONObject()
        val distortion = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            ch.get(CameraCharacteristics.LENS_DISTORTION)
        } else {
            null
        }

        if (distortion != null && distortion.size >= 5) {
            json.put("available", true)
            json.put("model", "brown_conrady")
            json.put("source", "LENS_DISTORTION")
            putNum(json, "k1", distortion[0])
            putNum(json, "k2", distortion[1])
            putNum(json, "k3", distortion[2])
            putNum(json, "p1", distortion[3])
            putNum(json, "p2", distortion[4])
            return json
        }

        @Suppress("DEPRECATION")
        val radial = ch.get(CameraCharacteristics.LENS_RADIAL_DISTORTION)
        if (radial != null && radial.isNotEmpty()) {
            json.put("available", true)
            json.put("model", "legacy_radial")
            json.put("source", "LENS_RADIAL_DISTORTION")
            json.put("coefficients", JSONArray().apply { radial.forEach { put(it.toDouble()) } })
            return json
        }

        json.put("available", false)
        json.put("source", "none")
        json.put("note", "Device reports no distortion model; treat the lens as pinhole.")
        return json
    }

    // --- descriptive blocks -------------------------------------------------

    private fun protocolBlock(): JSONObject = JSONObject().apply {
        put("version", PROTOCOL_VERSION)
        put("endian", "little")
        put("packet_header_bytes", Packet.HEADER_BYTES)
        put("timestamp_domain", "elapsedRealtimeNanos")
    }

    private fun sessionBlock(sessionId: String, wallClockMs: Long, elapsedNs: Long): JSONObject =
        JSONObject().apply {
            put("id", sessionId)
            put("wall_clock_utc_ms", wallClockMs)
            put("wall_clock_utc_iso", ISO_FORMAT.format(Date(wallClockMs)))
            put("elapsed_realtime_ns", elapsedNs)
            put("timezone", TimeZone.getDefault().id)
            put(
                "note",
                "Pair wall_clock_utc_ms with elapsed_realtime_ns to map the monotonic " +
                    "device clock onto absolute time."
            )
        }

    private fun deviceBlock(): JSONObject = JSONObject().apply {
        put("platform", "android")
        put("manufacturer", Build.MANUFACTURER)
        put("model", Build.MODEL)
        put("device", Build.DEVICE)
        put("hardware", Build.HARDWARE)
        put("os_version", Build.VERSION.RELEASE)
        put("android_release", Build.VERSION.RELEASE)
        put("sdk_int", Build.VERSION.SDK_INT)
        put("app_version", appVersionName())
        put("app_build", appVersionCode())
        put("package", context.packageName)
    }

    private fun clockBlock(check: ClockCheck): JSONObject = JSONObject().apply {
        put("sensor_timestamp_domain", "elapsedRealtimeNanos")
        put("camera_timestamp_source", check.cameraTimestampSourceName)
        put("camera_matches_sensors", check.isRealtime)
        put("realtime_minus_uptime_ns", check.realtimeMinusUptimeNs)
        if (!check.isRealtime) {
            put(
                "correction_note",
                "Camera timestamps are on the uptime clock. Add realtime_minus_uptime_ns " +
                    "to bring them into the sensor domain; the offset grows with deep sleep."
            )
        }
    }

    private fun cameraBlock(
        ch: CameraCharacteristics,
        cameraId: String,
        config: CaptureConfig,
        activeArray: Rect?,
        preCorrectionArray: Rect?,
        pixelArray: Size?,
        physicalSize: SizeF?,
        focalLengths: FloatArray?,
    ): JSONObject = JSONObject().apply {
        put("id", cameraId)
        put("lens_facing", lensFacingName(ch.get(CameraCharacteristics.LENS_FACING)))
        put("sensor_orientation", ch.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: JSONObject.NULL)
        put("hardware_level", hardwareLevelName(ch.get(CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL)))
        put("active_array_size", rectJson(activeArray))
        put("pre_correction_active_array_size", rectJson(preCorrectionArray))
        put("pixel_array_size", sizeJson(pixelArray))
        put("physical_size_mm", sizeFJson(physicalSize))
        put("available_focal_lengths_mm", JSONArray().apply {
            focalLengths?.forEach { put(it.toDouble()) }
        })
        put("configured_output", JSONObject().apply {
            put("width", config.width)
            put("height", config.height)
            put("target_fps", config.targetFps)
            put("format", config.outputFormat)
        })
        put("available_camera_ids", JSONArray().apply {
            cameraManager.cameraIdList.forEach { put(it) }
        })
    }

    private fun sensorsBlock(config: CaptureConfig, warnings: MutableList<String>): JSONArray {
        val requested = listOf(
            Triple(Sensor.TYPE_GYROSCOPE, "gyroscope", config.gyroHz),
            Triple(Sensor.TYPE_ACCELEROMETER, "accelerometer", config.accelHz),
            Triple(Sensor.TYPE_ROTATION_VECTOR, "rotation_vector", config.rotationVectorHz),
            Triple(Sensor.TYPE_PRESSURE, "barometer", config.barometerHz),
        )

        val array = JSONArray()
        for ((type, label, targetHz) in requested) {
            val sensor = sensorManager.getDefaultSensor(type)
            if (sensor == null) {
                warnings += "Device has no $label; that stream will be absent."
                array.put(JSONObject().apply {
                    put("stream", label)
                    put("present", false)
                })
                continue
            }

            val maxHz = if (sensor.minDelay > 0) 1_000_000.0 / sensor.minDelay else 0.0
            if (maxHz > 0 && targetHz > maxHz) {
                warnings += "Requested ${targetHz} Hz $label but the HAL caps out at " +
                    "${"%.1f".format(maxHz)} Hz."
            }

            array.put(JSONObject().apply {
                put("stream", label)
                put("present", true)
                put("name", sensor.name)
                put("vendor", sensor.vendor)
                put("version", sensor.version)
                put("android_type", sensor.type)
                putNum(this, "resolution", sensor.resolution)
                putNum(this, "max_range", sensor.maximumRange)
                putNum(this, "power_ma", sensor.power)
                put("min_delay_us", sensor.minDelay)
                put("max_delay_us", sensor.maxDelay)
                put("max_rate_hz", if (maxHz > 0) maxHz else JSONObject.NULL)
                put("requested_rate_hz", targetHz)
                put("fifo_reserved_event_count", sensor.fifoReservedEventCount)
                put("fifo_max_event_count", sensor.fifoMaxEventCount)
                put("reporting_mode", reportingModeName(sensor.reportingMode))
                put(
                    "note",
                    "Registered with requested samplingPeriodUs matching requested_rate_hz " +
                        "and decimated in software when the HAL delivers faster."
                )
            })
        }
        return array
    }

    // --- helpers ------------------------------------------------------------

    private fun appVersionName(): String = try {
        context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "unknown"
    } catch (e: PackageManager.NameNotFoundException) {
        "unknown"
    }

    private fun appVersionCode(): Long = try {
        val info = context.packageManager.getPackageInfo(context.packageName, 0)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode
        else @Suppress("DEPRECATION") info.versionCode.toLong()
    } catch (e: PackageManager.NameNotFoundException) {
        -1L
    }

    private fun putNum(json: JSONObject, key: String, value: Float) {
        if (value.isNaN() || value.isInfinite()) json.put(key, JSONObject.NULL)
        else json.put(key, value.toDouble())
    }

    private fun rectJson(rect: Rect?): Any = rect?.let {
        JSONObject().apply {
            put("left", it.left)
            put("top", it.top)
            put("width", it.width())
            put("height", it.height())
        }
    } ?: JSONObject.NULL

    private fun sizeJson(size: Size?): Any = size?.let {
        JSONObject().apply {
            put("width", it.width)
            put("height", it.height)
        }
    } ?: JSONObject.NULL

    private fun sizeFJson(size: SizeF?): Any = size?.let {
        JSONObject().apply {
            put("width", it.width.toDouble())
            put("height", it.height.toDouble())
        }
    } ?: JSONObject.NULL

    private fun lensFacingName(facing: Int?): String = when (facing) {
        CameraCharacteristics.LENS_FACING_FRONT -> "FRONT"
        CameraCharacteristics.LENS_FACING_BACK -> "BACK"
        CameraCharacteristics.LENS_FACING_EXTERNAL -> "EXTERNAL"
        else -> "UNKNOWN"
    }

    private fun hardwareLevelName(level: Int?): String = when (level) {
        CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL_LEGACY -> "LEGACY"
        CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL_LIMITED -> "LIMITED"
        CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL_FULL -> "FULL"
        CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL_3 -> "LEVEL_3"
        CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL_EXTERNAL -> "EXTERNAL"
        else -> "UNKNOWN"
    }

    private fun reportingModeName(mode: Int): String = when (mode) {
        Sensor.REPORTING_MODE_CONTINUOUS -> "CONTINUOUS"
        Sensor.REPORTING_MODE_ON_CHANGE -> "ON_CHANGE"
        Sensor.REPORTING_MODE_ONE_SHOT -> "ONE_SHOT"
        Sensor.REPORTING_MODE_SPECIAL_TRIGGER -> "SPECIAL_TRIGGER"
        else -> "UNKNOWN"
    }

    companion object {
        private const val TAG = "SessionHeader"
        const val PROTOCOL_VERSION = 1

        private val ISO_FORMAT = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US).apply {
            timeZone = TimeZone.getTimeZone("UTC")
        }
    }
}
