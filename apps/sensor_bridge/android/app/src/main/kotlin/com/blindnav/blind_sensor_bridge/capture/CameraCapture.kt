package com.blindnav.blind_sensor_bridge.capture

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.CameraAccessException
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.hardware.camera2.CaptureFailure
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.CaptureResult
import android.hardware.camera2.TotalCaptureResult
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.SessionConfiguration
import android.media.Image
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import android.util.Range
import android.util.Size
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketType
import org.json.JSONObject
import java.util.concurrent.Executor

/**
 * Camera2 capture straight to an ImageReader.
 *
 * Hardware JPEG (or raw YUV_420_888 when configured) — the encoded bytes come
 * out of the camera pipeline already formed, so nothing is ever routed through
 * Bitmap.compress. TEMPLATE_PREVIEW keeps the pipeline in its low-latency mode.
 *
 * Every callback lands on one dedicated thread, so the pairing state below needs
 * no locking.
 */
class CameraCapture(
    private val context: Context,
    private val config: CaptureConfig,
    private val cameraId: String,
    private val sink: (Packet) -> Unit,
) {

    private val cameraManager =
        context.getSystemService(Context.CAMERA_SERVICE) as CameraManager

    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    private var device: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var reader: ImageReader? = null

    @Volatile private var running = false
    /**
     * False whenever the camera is not actually delivering: never opened, lost
     * to another app, or errored. A stream that has silently stopped must be
     * distinguishable from one that is merely quiet.
     */
    @Volatile var cameraAlive = false; private set
    @Volatile var reopenAttempts = 0L; private set
    @Volatile var lastStopReason: String? = null; private set
    @Volatile var framesEmitted = 0L; private set
    @Volatile var bytesEmitted = 0L; private set
    @Volatile var framesDroppedByHal = 0L; private set
    @Volatile var orphanedImages = 0L; private set
    @Volatile var orphanedResults = 0L; private set
    @Volatile var captureFailures = 0L; private set
    @Volatile var fps = 0.0; private set
    @Volatile var lastError: String? = null; private set

    private var configuredSize: Size = Size(config.width, config.height)
    private var lastFrameNumber = -1L
    private var framesAtLastTick = 0L

    private var characteristics: CameraCharacteristics? = null
    private var requestBuilder: CaptureRequest.Builder? = null

    // Exposure is live-adjustable, so it lives here rather than being read back
    // out of the immutable config on every request rebuild.
    @Volatile private var aeLock = config.aeLock
    @Volatile private var exposureTimeNs = config.exposureTimeNs
    @Volatile private var sensitivityIso = config.sensitivityIso

    /**
     * An image and its CaptureResult arrive on separate callbacks and not
     * necessarily in that order, so both halves are parked here until the pair
     * is complete. They are matched on SENSOR_TIMESTAMP, which both sides carry
     * and which is the same value that goes on the wire.
     */
    private val pendingImages = LinkedHashMap<Long, ByteArray>()
    private val pendingResults = LinkedHashMap<Long, TotalCaptureResult>()

    private val rateRunnable = object : Runnable {
        override fun run() {
            fps = (framesEmitted - framesAtLastTick).toDouble()
            framesAtLastTick = framesEmitted
            handler?.postDelayed(this, RATE_WINDOW_MS)
        }
    }

    @SuppressLint("MissingPermission") // CaptureController refuses to start without CAMERA
    fun start() {
        if (running) return
        running = true

        val worker = HandlerThread("camera-capture", android.os.Process.THREAD_PRIORITY_URGENT_DISPLAY)
        worker.start()
        val workerHandler = Handler(worker.looper)
        thread = worker
        handler = workerHandler

        try {
            val characteristics = cameraManager.getCameraCharacteristics(cameraId)
            this.characteristics = characteristics
            val format = if (config.useJpeg) ImageFormat.JPEG else ImageFormat.YUV_420_888
            configuredSize = chooseSize(characteristics, format)

            val imageReader = ImageReader.newInstance(
                configuredSize.width,
                configuredSize.height,
                format,
                MAX_IMAGES,
            )
            imageReader.setOnImageAvailableListener({ onImageAvailable(it) }, workerHandler)
            reader = imageReader

            cameraManager.openCamera(cameraId, deviceCallback, workerHandler)
            workerHandler.postDelayed(rateRunnable, RATE_WINDOW_MS)
        } catch (e: Exception) {
            fail("failed to open camera $cameraId", e)
        }
    }

    fun stop() {
        if (!running) return
        running = false
        cameraAlive = false
        handler?.removeCallbacksAndMessages(null)
        try {
            session?.close()
        } catch (_: Exception) {
        }
        try {
            device?.close()
        } catch (_: Exception) {
        }
        try {
            reader?.close()
        } catch (_: Exception) {
        }
        session = null
        device = null
        reader = null
        pendingImages.clear()
        pendingResults.clear()
        thread?.quitSafely()
        try {
            thread?.join(STOP_JOIN_MS)
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
        }
        thread = null
        handler = null
        Log.i(TAG, "camera capture stopped after $framesEmitted frames")
    }

    // --- camera lifecycle ---------------------------------------------------

    private val deviceCallback = object : CameraDevice.StateCallback() {
        override fun onOpened(camera: CameraDevice) {
            device = camera
            if (!running) {
                camera.close()
                return
            }
            configureSession(camera)
        }

        override fun onDisconnected(camera: CameraDevice) {
            // Almost always another app taking the camera. Recoverable: it may
            // hand it back, so keep trying rather than ending the session.
            markCameraLost("camera disconnected — another app has taken it")
            camera.close()
            device = null
            scheduleReopen()
        }

        override fun onError(camera: CameraDevice, error: Int) {
            markCameraLost("camera error $error (${cameraErrorName(error)})")
            camera.close()
            device = null
            scheduleReopen()
        }
    }

    private fun markCameraLost(reason: String) {
        val wasAlive = cameraAlive
        cameraAlive = false
        session = null
        requestBuilder = null
        lastStopReason = reason
        lastError = reason
        if (wasAlive) {
            Log.e(
                TAG,
                "################ CAMERA STREAM STOPPED ################\n" +
                    "$reason\n" +
                    "Frames will stop arriving. Delivered $framesEmitted frames before this.\n" +
                    "######################################################"
            )
        }
    }

    /**
     * Retries opening the camera after it is lost. An eviction by another app is
     * usually temporary, and a walking session should survive one without the
     * operator having to notice and restart.
     */
    private fun scheduleReopen() {
        if (!running) return
        handler?.postDelayed({
            if (!running || cameraAlive) return@postDelayed
            reopenAttempts++
            Log.i(TAG, "attempting to reopen camera $cameraId (attempt $reopenAttempts)")
            try {
                @SuppressLint("MissingPermission")
                cameraManager.openCamera(cameraId, deviceCallback, handler)
            } catch (e: Exception) {
                Log.w(TAG, "reopen failed", e)
                scheduleReopen()
            }
        }, REOPEN_DELAY_MS)
    }

    private fun cameraErrorName(error: Int): String = when (error) {
        CameraDevice.StateCallback.ERROR_CAMERA_IN_USE -> "IN_USE"
        CameraDevice.StateCallback.ERROR_MAX_CAMERAS_IN_USE -> "MAX_CAMERAS_IN_USE"
        CameraDevice.StateCallback.ERROR_CAMERA_DISABLED -> "DISABLED"
        CameraDevice.StateCallback.ERROR_CAMERA_DEVICE -> "DEVICE"
        CameraDevice.StateCallback.ERROR_CAMERA_SERVICE -> "SERVICE"
        else -> "UNKNOWN"
    }

    private fun configureSession(camera: CameraDevice) {
        val surface = reader?.surface ?: return
        val executor = Executor { command -> handler?.post(command) ?: command.run() }

        val sessionCallback = object : CameraCaptureSession.StateCallback() {
            override fun onConfigured(configured: CameraCaptureSession) {
                session = configured
                if (!running) {
                    configured.close()
                    return
                }
                startRepeating(camera, configured, surface)
            }

            override fun onConfigureFailed(configured: CameraCaptureSession) {
                markCameraLost("capture session configuration failed")
                scheduleReopen()
            }

            override fun onClosed(closed: CameraCaptureSession) {
                if (running && cameraAlive) {
                    markCameraLost("capture session was closed unexpectedly")
                    scheduleReopen()
                }
            }
        }

        try {
            camera.createCaptureSession(
                SessionConfiguration(
                    SessionConfiguration.SESSION_REGULAR,
                    listOf(OutputConfiguration(surface)),
                    executor,
                    sessionCallback,
                )
            )
        } catch (e: CameraAccessException) {
            fail("createCaptureSession failed", e)
        }
    }

    private fun startRepeating(camera: CameraDevice, session: CameraCaptureSession, surface: android.view.Surface) {
        try {
            val characteristics = cameraManager.getCameraCharacteristics(cameraId)
            val builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW)
            builder.addTarget(surface)

            builder.set(
                CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE,
                chooseFpsRange(characteristics),
            )
            builder.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_PICTURE)
            if (config.useJpeg) {
                builder.set(CaptureRequest.JPEG_QUALITY, config.jpegQuality.toByte())
                // Ask the HAL not to build the EXIF thumbnail at all. It does not
                // always honour this, which is why the encoded bytes are also
                // stripped after the fact.
                builder.set(CaptureRequest.JPEG_THUMBNAIL_SIZE, Size(0, 0))
            }

            applyExposure(builder, characteristics)
            requestBuilder = builder

            session.setRepeatingRequest(builder.build(), captureCallback, handler)
            cameraAlive = true
            lastError = null
            Log.i(
                TAG,
                "streaming ${configuredSize.width}x${configuredSize.height} " +
                    "${if (config.useJpeg) "JPEG" else "YUV_420_888"} at ${config.targetFps} fps"
            )
        } catch (e: Exception) {
            markCameraLost("setRepeatingRequest failed: ${e.message}")
            scheduleReopen()
        }
    }

    /**
     * Auto-exposure hunting across indoor/outdoor transitions is a known problem
     * for the downstream detector, so the operator can pin exposure and gain.
     */
    private fun applyExposure(builder: CaptureRequest.Builder, characteristics: CameraCharacteristics) {
        if (aeLock) {
            val exposure = clampExposure(characteristics, exposureTimeNs)
            val iso = clampSensitivity(characteristics, sensitivityIso)
            builder.set(CaptureRequest.CONTROL_AE_MODE, CameraMetadata.CONTROL_AE_MODE_OFF)
            builder.set(CaptureRequest.SENSOR_EXPOSURE_TIME, exposure)
            builder.set(CaptureRequest.SENSOR_SENSITIVITY, iso)
            Log.i(TAG, "AE locked: exposure=${exposure}ns iso=$iso")
        } else {
            builder.set(CaptureRequest.CONTROL_AE_MODE, CameraMetadata.CONTROL_AE_MODE_ON)
            Log.i(TAG, "AE automatic")
        }
    }

    /**
     * Changes exposure on the running session without tearing it down, so the
     * operator can tune against a live scene instead of restarting to try a
     * value. Resolution, frame rate and pixel format cannot be changed this way
     * — those need a new capture session.
     */
    fun updateExposure(lock: Boolean, exposureNs: Long, iso: Int) {
        aeLock = lock
        exposureTimeNs = exposureNs
        sensitivityIso = iso
        handler?.post {
            // A dead session must not be written to. Without this guard a slider
            // drag throws once per tick against a closed session, burying the
            // one log line that says why the camera stopped.
            if (!cameraAlive) return@post
            val builder = requestBuilder ?: return@post
            val active = session ?: return@post
            val chars = characteristics ?: return@post
            try {
                applyExposure(builder, chars)
                active.setRepeatingRequest(builder.build(), captureCallback, handler)
            } catch (e: IllegalStateException) {
                markCameraLost("capture session closed while changing exposure")
                scheduleReopen()
            } catch (e: Exception) {
                Log.w(TAG, "failed to apply exposure change", e)
            }
        }
    }

    private val captureCallback = object : CameraCaptureSession.CaptureCallback() {
        override fun onCaptureCompleted(
            session: CameraCaptureSession,
            request: CaptureRequest,
            result: TotalCaptureResult,
        ) {
            onResult(result)
        }

        override fun onCaptureFailed(
            session: CameraCaptureSession,
            request: CaptureRequest,
            failure: CaptureFailure,
        ) {
            captureFailures++
            if (captureFailures % FAILURE_LOG_INTERVAL == 1L) {
                Log.w(TAG, "capture failed (reason ${failure.reason}, total $captureFailures)")
            }
        }
    }

    // --- frame assembly -----------------------------------------------------

    private fun onImageAvailable(reader: ImageReader) {
        val image = try {
            reader.acquireNextImage()
        } catch (e: IllegalStateException) {
            Log.w(TAG, "image acquire failed", e)
            null
        } ?: return

        try {
            if (!running) return
            val timestampNs = image.timestamp
            val bytes = if (config.useJpeg) jpegBytes(image) else i420Bytes(image)
            val result = pendingResults.remove(timestampNs)
            if (result != null) {
                emit(timestampNs, bytes, result)
            } else {
                pendingImages[timestampNs] = bytes
                trimImages()
            }
        } catch (e: Exception) {
            Log.w(TAG, "failed to read image", e)
        } finally {
            image.close()
        }
    }

    private fun onResult(result: TotalCaptureResult) {
        if (!running) return
        val timestampNs = result.get(CaptureResult.SENSOR_TIMESTAMP) ?: return

        val frameNumber = result.frameNumber
        if (lastFrameNumber >= 0 && frameNumber > lastFrameNumber + 1) {
            framesDroppedByHal += frameNumber - lastFrameNumber - 1
        }
        lastFrameNumber = frameNumber

        val bytes = pendingImages.remove(timestampNs)
        if (bytes != null) {
            emit(timestampNs, bytes, result)
        } else {
            pendingResults[timestampNs] = result
            trimResults()
        }
    }

    /**
     * Metadata immediately before its frame, both stamped with the same
     * SENSOR_TIMESTAMP so the receiver can verify the pairing rather than
     * trusting arrival order — a shed frame must never leave its metadata to be
     * misattributed to the next one.
     */
    private fun emit(timestampNs: Long, payload: ByteArray, result: TotalCaptureResult) {
        val metadata = buildMetadata(timestampNs, result, payload.size)
        sink(Packet(PacketType.FRAME_METADATA, timestampNs, metadata.toString().toByteArray(Charsets.UTF_8)))
        sink(Packet(PacketType.CAMERA_FRAME, timestampNs, payload))
        framesEmitted++
        bytesEmitted += payload.size
    }

    private fun buildMetadata(timestampNs: Long, result: TotalCaptureResult, payloadBytes: Int): JSONObject =
        JSONObject().apply {
            put("frame_number", result.frameNumber)
            put("timestamp_ns", timestampNs)
            put("format", if (config.useJpeg) "JPEG" else "I420")
            put("width", configuredSize.width)
            put("height", configuredSize.height)
            put("payload_bytes", payloadBytes)
            putOrNull("exposure_ns", result.get(CaptureResult.SENSOR_EXPOSURE_TIME))
            putOrNull("iso", result.get(CaptureResult.SENSOR_SENSITIVITY))
            putOrNull("frame_duration_ns", result.get(CaptureResult.SENSOR_FRAME_DURATION))
            putOrNull("rolling_shutter_skew_ns", result.get(CaptureResult.SENSOR_ROLLING_SHUTTER_SKEW))
            putOrNull("focal_length_mm", result.get(CaptureResult.LENS_FOCAL_LENGTH))
            putOrNull("aperture", result.get(CaptureResult.LENS_APERTURE))
            putOrNull("focus_distance", result.get(CaptureResult.LENS_FOCUS_DISTANCE))
            put("ae_state", aeStateName(result.get(CaptureResult.CONTROL_AE_STATE)))
            put("af_state", afStateName(result.get(CaptureResult.CONTROL_AF_STATE)))
            putOrNull("ae_locked", result.get(CaptureResult.CONTROL_AE_LOCK))
        }

    private fun JSONObject.putOrNull(key: String, value: Any?) {
        if (value == null) put(key, JSONObject.NULL) else put(key, value)
    }

    private fun trimImages() {
        while (pendingImages.size > MAX_PENDING) {
            val eldest = pendingImages.keys.first()
            pendingImages.remove(eldest)
            orphanedImages++
            if (orphanedImages % ORPHAN_LOG_INTERVAL == 1L) {
                Log.w(TAG, "dropped image with no CaptureResult (total $orphanedImages)")
            }
        }
    }

    private fun trimResults() {
        while (pendingResults.size > MAX_PENDING) {
            val eldest = pendingResults.keys.first()
            pendingResults.remove(eldest)
            orphanedResults++
            if (orphanedResults % ORPHAN_LOG_INTERVAL == 1L) {
                Log.w(TAG, "dropped CaptureResult with no image (total $orphanedResults)")
            }
        }
    }

    // --- pixel extraction ---------------------------------------------------

    private fun jpegBytes(image: Image): ByteArray {
        val buffer = image.planes[0].buffer
        val bytes = ByteArray(buffer.remaining())
        buffer.get(bytes)
        return if (config.stripJpegMetadata) stripAppSegments(bytes) else bytes
    }

    /**
     * Removes APP1-APP15 and comment segments from a JPEG, keeping the tables,
     * frame header and entropy-coded scan.
     *
     * This device attaches an enormous amount of ancillary data to every preview
     * JPEG: a maxed-out 64 KB EXIF block containing a full embedded thumbnail,
     * plus a ~36 KB proprietary APP4 payload. On a 640x480 frame the actual
     * image is around 5 KB, so better than 95% of each packet was padding —
     * paid for on the wire, in the log, and in latency, thirty times a second.
     *
     * None of it is needed: orientation and every capture parameter already
     * travel in the session header and the type-7 metadata packet. Dropping it
     * also stops EXIF location tags riding along with the imagery.
     *
     * APP0/JFIF is kept because it is tiny and some decoders expect it. If the
     * data does not parse as expected the original bytes are returned unchanged
     * — a slightly fat frame is always better than a corrupt one.
     */
    private fun stripAppSegments(data: ByteArray): ByteArray {
        if (data.size < 4 || (data[0].toInt() and 0xFF) != 0xFF || (data[1].toInt() and 0xFF) != 0xD8) {
            return data
        }

        val out = java.io.ByteArrayOutputStream(data.size / 8)
        out.write(0xFF)
        out.write(0xD8)

        var i = 2
        while (i + 1 < data.size) {
            if ((data[i].toInt() and 0xFF) != 0xFF) return data // not a marker boundary
            val marker = data[i + 1].toInt() and 0xFF

            when {
                marker == 0xD9 -> { // EOI
                    out.write(0xFF)
                    out.write(0xD9)
                    return out.toByteArray()
                }
                marker == 0xDA -> { // SOS: the scan runs to the end of the file
                    out.write(data, i, data.size - i)
                    return out.toByteArray()
                }
                marker == 0x01 || marker in 0xD0..0xD7 -> {
                    out.write(0xFF)
                    out.write(marker)
                    i += 2
                }
                else -> {
                    if (i + 3 >= data.size) return data
                    val segmentLength =
                        ((data[i + 2].toInt() and 0xFF) shl 8) or (data[i + 3].toInt() and 0xFF)
                    if (segmentLength < 2 || i + 2 + segmentLength > data.size) return data

                    val discard = marker in 0xE1..0xEF || marker == 0xFE
                    if (!discard) out.write(data, i, 2 + segmentLength)
                    i += 2 + segmentLength
                }
            }
        }
        return data
    }

    /**
     * Repacks YUV_420_888 into tightly packed I420 (full Y plane, then U, then
     * V). Android hands these back with arbitrary row and pixel strides — very
     * often a semi-planar layout with pixelStride 2 on the chroma planes — so
     * the buffers cannot simply be concatenated.
     */
    private fun i420Bytes(image: Image): ByteArray {
        val width = image.width
        val height = image.height
        val chromaWidth = width / 2
        val chromaHeight = height / 2
        val out = ByteArray(width * height + 2 * chromaWidth * chromaHeight)

        copyPlane(image.planes[0], width, height, out, 0)
        copyPlane(image.planes[1], chromaWidth, chromaHeight, out, width * height)
        copyPlane(
            image.planes[2],
            chromaWidth,
            chromaHeight,
            out,
            width * height + chromaWidth * chromaHeight,
        )
        return out
    }

    private fun copyPlane(
        plane: Image.Plane,
        width: Int,
        height: Int,
        out: ByteArray,
        offset: Int,
    ) {
        val buffer = plane.buffer
        val rowStride = plane.rowStride
        val pixelStride = plane.pixelStride
        var outPos = offset

        if (pixelStride == 1 && rowStride == width) {
            val length = minOf(width * height, buffer.remaining())
            buffer.get(out, outPos, length)
            return
        }

        val row = ByteArray(rowStride)
        for (r in 0 until height) {
            val rowStart = r * rowStride
            if (rowStart >= buffer.limit()) break
            buffer.position(rowStart)
            val available = minOf(rowStride, buffer.remaining())
            buffer.get(row, 0, available)
            if (pixelStride == 1) {
                System.arraycopy(row, 0, out, outPos, minOf(width, available))
            } else {
                var c = 0
                while (c < width && c * pixelStride < available) {
                    out[outPos + c] = row[c * pixelStride]
                    c++
                }
            }
            outPos += width
        }
    }

    // --- configuration helpers ----------------------------------------------

    private fun chooseSize(characteristics: CameraCharacteristics, format: Int): Size {
        val map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
        val supported = map?.getOutputSizes(format)
        val requested = Size(config.width, config.height)
        if (supported == null || supported.isEmpty()) {
            Log.w(TAG, "no output sizes advertised for format $format; using $requested as-is")
            return requested
        }
        supported.firstOrNull { it.width == requested.width && it.height == requested.height }
            ?.let { return it }

        // Nearest by pixel count, preferring the same aspect ratio so the header's
        // rescaled intrinsics stay valid.
        val requestedAspect = requested.width.toDouble() / requested.height
        val best = supported.minByOrNull { size ->
            val aspectPenalty = kotlin.math.abs(size.width.toDouble() / size.height - requestedAspect) * 1e7
            kotlin.math.abs(size.width * size.height - requested.width * requested.height) + aspectPenalty
        } ?: requested
        Log.w(TAG, "$requested unsupported for format $format; using $best instead")
        return best
    }

    private fun chooseFpsRange(characteristics: CameraCharacteristics): Range<Int> {
        val ranges = characteristics.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
        val target = config.targetFps
        val exact = ranges?.firstOrNull { it.lower == target && it.upper == target }
        if (exact != null) return exact
        // A fixed range beats a variable one: a HAL allowed to drop to 15 fps in
        // dim light will do exactly that, and the frame cadence matters here.
        val containing = ranges?.filter { it.contains(target) }
            ?.minByOrNull { it.upper - it.lower }
        if (containing != null) {
            Log.w(TAG, "no fixed ${target} fps range; using $containing")
            return containing
        }
        Log.w(TAG, "no AE fps range contains $target; requesting it anyway")
        return Range(target, target)
    }

    private fun clampExposure(characteristics: CameraCharacteristics, requested: Long): Long {
        val range = characteristics.get(CameraCharacteristics.SENSOR_INFO_EXPOSURE_TIME_RANGE)
            ?: return requested
        val clamped = requested.coerceIn(range.lower, range.upper)
        if (clamped != requested) {
            Log.w(TAG, "exposure ${requested}ns outside $range; clamped to ${clamped}ns")
        }
        return clamped
    }

    private fun clampSensitivity(characteristics: CameraCharacteristics, requested: Int): Int {
        val range = characteristics.get(CameraCharacteristics.SENSOR_INFO_SENSITIVITY_RANGE)
            ?: return requested
        val clamped = requested.coerceIn(range.lower, range.upper)
        if (clamped != requested) {
            Log.w(TAG, "ISO $requested outside $range; clamped to $clamped")
        }
        return clamped
    }

    private fun fail(message: String, cause: Throwable?) {
        lastError = message
        Log.e(TAG, message, cause)
    }

    fun stats(): Map<String, Any?> = mapOf(
        "frames" to framesEmitted,
        "bytes" to bytesEmitted,
        "fps" to fps,
        "width" to configuredSize.width,
        "height" to configuredSize.height,
        "format" to if (config.useJpeg) "JPEG" else "I420",
        "aeLock" to aeLock,
        "exposureTimeNs" to exposureTimeNs,
        "sensitivityIso" to sensitivityIso,
        "halDropped" to framesDroppedByHal,
        "orphanImages" to orphanedImages,
        "orphanResults" to orphanedResults,
        "captureFailures" to captureFailures,
        "error" to lastError,
        "alive" to cameraAlive,
        "reopenAttempts" to reopenAttempts,
        "stopReason" to lastStopReason,
        // Reported so the UI sliders can bound themselves to what this sensor
        // actually supports rather than to invented limits.
        "exposureMinNs" to characteristics
            ?.get(CameraCharacteristics.SENSOR_INFO_EXPOSURE_TIME_RANGE)?.lower,
        "exposureMaxNs" to characteristics
            ?.get(CameraCharacteristics.SENSOR_INFO_EXPOSURE_TIME_RANGE)?.upper,
        "isoMin" to characteristics?.get(CameraCharacteristics.SENSOR_INFO_SENSITIVITY_RANGE)?.lower,
        "isoMax" to characteristics?.get(CameraCharacteristics.SENSOR_INFO_SENSITIVITY_RANGE)?.upper,
    )

    private fun aeStateName(state: Int?): String = when (state) {
        CaptureResult.CONTROL_AE_STATE_INACTIVE -> "INACTIVE"
        CaptureResult.CONTROL_AE_STATE_SEARCHING -> "SEARCHING"
        CaptureResult.CONTROL_AE_STATE_CONVERGED -> "CONVERGED"
        CaptureResult.CONTROL_AE_STATE_LOCKED -> "LOCKED"
        CaptureResult.CONTROL_AE_STATE_FLASH_REQUIRED -> "FLASH_REQUIRED"
        CaptureResult.CONTROL_AE_STATE_PRECAPTURE -> "PRECAPTURE"
        else -> "UNKNOWN"
    }

    private fun afStateName(state: Int?): String = when (state) {
        CaptureResult.CONTROL_AF_STATE_INACTIVE -> "INACTIVE"
        CaptureResult.CONTROL_AF_STATE_PASSIVE_SCAN -> "PASSIVE_SCAN"
        CaptureResult.CONTROL_AF_STATE_PASSIVE_FOCUSED -> "PASSIVE_FOCUSED"
        CaptureResult.CONTROL_AF_STATE_ACTIVE_SCAN -> "ACTIVE_SCAN"
        CaptureResult.CONTROL_AF_STATE_FOCUSED_LOCKED -> "FOCUSED_LOCKED"
        CaptureResult.CONTROL_AF_STATE_NOT_FOCUSED_LOCKED -> "NOT_FOCUSED_LOCKED"
        CaptureResult.CONTROL_AF_STATE_PASSIVE_UNFOCUSED -> "PASSIVE_UNFOCUSED"
        else -> "UNKNOWN"
    }

    companion object {
        private const val TAG = "CameraCapture"
        private const val MAX_IMAGES = 4
        private const val MAX_PENDING = 8
        private const val RATE_WINDOW_MS = 1000L
        private const val STOP_JOIN_MS = 1500L
        private const val ORPHAN_LOG_INTERVAL = 30L
        private const val FAILURE_LOG_INTERVAL = 30L
        private const val REOPEN_DELAY_MS = 1500L
    }
}
