package com.blindnav.blind_sensor_bridge.capture

/**
 * Capture parameters owned by the native side. Flutter may change these, but
 * only ever as values — no capture data flows back the other way.
 */
data class CaptureConfig(
    /** null selects the first back-facing camera. */
    val cameraId: String? = null,
    val width: Int = 640,
    val height: Int = 480,
    val targetFps: Int = 30,
    /** false requests raw YUV_420_888 instead, for latency comparison. */
    val useJpeg: Boolean = true,
    val jpegQuality: Int = 85,
    /**
     * Strip APP1-APP15 and comment segments from each JPEG before framing.
     *
     * On this device those carry a 64 KB EXIF block and a ~36 KB proprietary
     * payload, dwarfing the ~5 KB of actual image data. Everything downstream
     * needs already travels in the session header and per-frame metadata.
     */
    val stripJpegMetadata: Boolean = true,
    val aeLock: Boolean = false,
    val exposureTimeNs: Long = 5_000_000L,
    val sensitivityIso: Int = 400,
    val gyroHz: Int = 200,
    val accelHz: Int = 200,
    val rotationVectorHz: Int = 100,
    val barometerHz: Int = 5,
    /**
     * IMU batching, flushed on whichever limit is reached first.
     *
     * The spec asks for "~20 samples per packet at roughly 10 Hz", but at the
     * target rates those two do not describe the same packet: gyro + accel +
     * rotation vector produce ~500 samples/s, so 20 samples is a 40 ms packet
     * (25 Hz), while 10 Hz packets would hold ~50 samples. Sample count wins
     * here because it bounds how long a sample waits before transmission, and
     * the interval acts as a floor so a quiet stream still gets flushed.
     */
    val imuBatchSamples: Int = 20,
    val imuBatchIntervalMs: Long = 100,
    val gpsIntervalMs: Long = 1000,
    val audioSampleRate: Int = 16000,
    val audioPacketMs: Int = 20,
    val deviceStateIntervalMs: Long = 5000,
) {
    val outputFormat: String get() = if (useJpeg) "JPEG" else "YUV_420_888"

    fun toMap(): Map<String, Any?> = mapOf(
        "cameraId" to cameraId,
        "width" to width,
        "height" to height,
        "targetFps" to targetFps,
        "useJpeg" to useJpeg,
        "jpegQuality" to jpegQuality,
        "stripJpegMetadata" to stripJpegMetadata,
        "aeLock" to aeLock,
        "exposureTimeNs" to exposureTimeNs,
        "sensitivityIso" to sensitivityIso,
        "gyroHz" to gyroHz,
        "accelHz" to accelHz,
        "rotationVectorHz" to rotationVectorHz,
        "barometerHz" to barometerHz,
        "imuBatchSamples" to imuBatchSamples,
        "imuBatchIntervalMs" to imuBatchIntervalMs,
        "gpsIntervalMs" to gpsIntervalMs,
        "audioSampleRate" to audioSampleRate,
        "audioPacketMs" to audioPacketMs,
        "deviceStateIntervalMs" to deviceStateIntervalMs,
    )

    companion object {
        fun fromMap(map: Map<*, *>?): CaptureConfig {
            val defaults = CaptureConfig()
            if (map == null) return defaults
            fun int(key: String, fallback: Int) = (map[key] as? Number)?.toInt() ?: fallback
            fun long(key: String, fallback: Long) = (map[key] as? Number)?.toLong() ?: fallback
            fun bool(key: String, fallback: Boolean) = map[key] as? Boolean ?: fallback
            return CaptureConfig(
                cameraId = map["cameraId"] as? String,
                width = int("width", defaults.width),
                height = int("height", defaults.height),
                targetFps = int("targetFps", defaults.targetFps),
                useJpeg = bool("useJpeg", defaults.useJpeg),
                jpegQuality = int("jpegQuality", defaults.jpegQuality),
                stripJpegMetadata = bool("stripJpegMetadata", defaults.stripJpegMetadata),
                aeLock = bool("aeLock", defaults.aeLock),
                exposureTimeNs = long("exposureTimeNs", defaults.exposureTimeNs),
                sensitivityIso = int("sensitivityIso", defaults.sensitivityIso),
                gyroHz = int("gyroHz", defaults.gyroHz),
                accelHz = int("accelHz", defaults.accelHz),
                rotationVectorHz = int("rotationVectorHz", defaults.rotationVectorHz),
                barometerHz = int("barometerHz", defaults.barometerHz),
                imuBatchSamples = int("imuBatchSamples", defaults.imuBatchSamples),
                imuBatchIntervalMs = long("imuBatchIntervalMs", defaults.imuBatchIntervalMs),
                gpsIntervalMs = long("gpsIntervalMs", defaults.gpsIntervalMs),
                audioSampleRate = int("audioSampleRate", defaults.audioSampleRate),
                audioPacketMs = int("audioPacketMs", defaults.audioPacketMs),
                deviceStateIntervalMs = long("deviceStateIntervalMs", defaults.deviceStateIntervalMs),
            )
        }
    }
}
