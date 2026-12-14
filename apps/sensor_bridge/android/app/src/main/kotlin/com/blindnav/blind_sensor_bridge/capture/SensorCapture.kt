package com.blindnav.blind_sensor_bridge.capture

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketType
import com.blindnav.blind_sensor_bridge.wire.PayloadBuffer
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.max
import kotlin.math.sqrt

/**
 * Captures gyro, accelerometer and rotation vector, and frames them as type-1
 * IMU batches.
 *
 * Sensors are registered at SENSOR_DELAY_FASTEST and decimated in software.
 * Requesting a nominal rate is meaningless — the vendor HAL returns whatever it
 * chooses — so we take everything it will give and thin it down ourselves,
 * which also lets us report the true delivered rate alongside the emitted one.
 *
 * All callbacks land on a single dedicated thread, so the batching state needs
 * no locking. Nothing here touches the main thread or Flutter.
 */
class SensorCapture(
    context: Context,
    private val config: CaptureConfig,
    private val sink: (Packet) -> Unit,
) {

    private val sensorManager =
        context.getSystemService(Context.SENSOR_SERVICE) as SensorManager

    private var thread: HandlerThread? = null
    private var handler: Handler? = null

    private val decimators = HashMap<Int, Decimator>()

    // Batch state — only ever touched on the sensor thread.
    private val batch: ByteBuffer =
        ByteBuffer.allocate(BATCH_CAPACITY_BYTES).order(ByteOrder.LITTLE_ENDIAN)
    private var batchCount = 0

    @Volatile private var running = false
    @Volatile var batchesSent = 0L; private set
    @Volatile var barometerSamples = 0L; private set

    private val flushRunnable = Runnable { flushBatch() }
    private val rateRunnable = object : Runnable {
        override fun run() {
            decimators.values.forEach { it.tick() }
            handler?.postDelayed(this, RATE_WINDOW_MS)
        }
    }

    private val listener = object : SensorEventListener {
        override fun onSensorChanged(event: SensorEvent) = onSample(event)
        override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {
            Log.i(TAG, "${sensor?.name} accuracy -> $accuracy")
        }
    }

    fun start() {
        if (running) return

        val worker = HandlerThread("sensor-capture", android.os.Process.THREAD_PRIORITY_URGENT_AUDIO)
        worker.start()
        val workerHandler = Handler(worker.looper)
        thread = worker
        handler = workerHandler
        running = true

        register(Sensor.TYPE_GYROSCOPE, SENSOR_ID_GYRO, config.gyroHz, workerHandler)
        register(Sensor.TYPE_ACCELEROMETER, SENSOR_ID_ACCEL, config.accelHz, workerHandler)
        register(
            Sensor.TYPE_ROTATION_VECTOR,
            SENSOR_ID_ROTATION_VECTOR,
            config.rotationVectorHz,
            workerHandler,
        )
        register(Sensor.TYPE_PRESSURE, SENSOR_ID_PRESSURE, config.barometerHz, workerHandler)

        workerHandler.postDelayed(rateRunnable, RATE_WINDOW_MS)
    }

    fun stop() {
        if (!running) return
        running = false
        sensorManager.unregisterListener(listener)
        handler?.removeCallbacksAndMessages(null)
        // Do not strand the tail of the last batch. quitSafely() drains what is
        // already queued, and the join makes sure that flush reaches the muxer
        // before the caller tears the transport down.
        handler?.post { flushBatch() }
        thread?.quitSafely()
        try {
            thread?.join(STOP_JOIN_MS)
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
        }
        thread = null
        handler = null
        Log.i(TAG, "sensor capture stopped after $batchesSent batches")
    }

    private fun register(type: Int, sensorId: Int, targetHz: Int, handler: Handler) {
        val sensor = sensorManager.getDefaultSensor(type)
        if (sensor == null) {
            Log.w(TAG, "no sensor of type $type; stream $sensorId will be absent")
            return
        }

        val hardwareMax = if (sensor.minDelay > 0) 1_000_000.0 / sensor.minDelay else 0.0

        // Decimating a sensor that cannot outrun the target only destroys
        // samples. Thinning a 100 Hz source to a 100 Hz target discards roughly
        // one sample in five, because the arrival phase drifts against the
        // deadline — visible as an 8 ms / 16 ms split in the delivered spacing.
        // When the HAL cannot beat the target, take everything it gives.
        val decimate = targetHz > 0 && (hardwareMax <= 0.0 || hardwareMax > targetHz)
        val intervalNs = if (decimate) 1_000_000_000L / targetHz else 0L
        decimators[sensorId] = Decimator(sensor.name, intervalNs)

        // THERMAL-01: ask the HAL for the rate we actually want, instead of FASTEST.
        //
        // This registered every sensor at SENSOR_DELAY_FASTEST and thinned the result in
        // software. On this handset that means the HAL was delivering the gyroscope AND the
        // accelerometer at their 500 Hz ceiling — 1000 callbacks per second — of which the
        // decimator discarded 600 to reach the configured 200 Hz. Every discarded sample still
        // cost a HAL delivery, a binder hop, a callback on the worker thread and an allocation:
        // work done purely to be thrown away, on a device whose thermal budget is the problem
        // being investigated.
        //
        // Asking for the target period lets the sensor hub batch and the AP stay idle between
        // deliveries, which is where the power actually goes on modern SoCs.
        //
        // The decimator below is KEPT as a ceiling guard rather than removed: `samplingPeriodUs`
        // is a hint, not a contract — a HAL may legitimately deliver faster — and a 500 Hz stream
        // reaching fusion when 200 Hz was configured is a correctness problem, not just a warm
        // phone.
        val samplingPeriodUs =
            if (targetHz > 0) (1_000_000L / targetHz).toInt() else SensorManager.SENSOR_DELAY_FASTEST
        val ok = sensorManager.registerListener(
            listener,
            sensor,
            samplingPeriodUs,
            handler,
        )
        if (!ok) {
            Log.e(TAG, "failed to register ${sensor.name}")
            return
        }

        val policy = if (decimate) "software ceiling $targetHz Hz" else "passing through undecimated"
        val asked = if (targetHz > 0) "$targetHz Hz (${samplingPeriodUs} us)" else "FASTEST"
        // THERMAL-01: say what was actually REQUESTED. This line read "at FASTEST" unconditionally,
        // which was true when it was written and became a lie the moment the request changed — the
        // exact kind of log that makes a fix look un-applied on a real device.
        Log.i(
            TAG,
            "registered ${sensor.name}: asked for $asked, HAL ceiling " +
                "${"%.1f".format(hardwareMax)} Hz, $policy"
        )
        // One delayed one-shot per sensor: the DELIVERED raw rate is the only proof that asking
        // for a period changed anything, and it cannot be known at registration time. One log line
        // per sensor per session is not a thermal concern; a periodic one would be.
        handler?.postDelayed({
            decimators[sensorId]?.let { d ->
                Log.i(TAG, "observed ${sensor.name}: HAL delivering ${"%.0f".format(d.rawHz)} Hz, " +
                    "emitting ${"%.0f".format(d.emittedHz)} Hz")
            }
        }, 10_000L)
        if (hardwareMax > 0 && targetHz > hardwareMax) {
            Log.w(
                TAG,
                "requested $targetHz Hz from ${sensor.name} but the HAL reports a ceiling of " +
                    "${"%.1f".format(hardwareMax)} Hz — the stream may run slower than asked"
            )
        }
    }

    private fun onSample(event: SensorEvent) {
        if (!running) return
        val sensorId = when (event.sensor.type) {
            Sensor.TYPE_GYROSCOPE -> SENSOR_ID_GYRO
            Sensor.TYPE_ACCELEROMETER -> SENSOR_ID_ACCEL
            Sensor.TYPE_ROTATION_VECTOR -> SENSOR_ID_ROTATION_VECTOR
            Sensor.TYPE_PRESSURE -> SENSOR_ID_PRESSURE
            else -> return
        }

        val decimator = decimators[sensorId] ?: return
        if (!decimator.accept(event.timestamp)) return

        val values = event.values

        if (sensorId == SENSOR_ID_PRESSURE) {
            // Barometer is its own packet type, not part of the IMU batch: at
            // 5 Hz there is nothing to amortise and it is a different stream
            // downstream.
            sink(
                Packet(
                    PacketType.BAROMETER,
                    event.timestamp,
                    PayloadBuffer(4).f32(values[0]).build(),
                )
            )
            barometerSamples++
            return
        }
        if (sensorId == SENSOR_ID_ROTATION_VECTOR) {
            // Android gives (x, y, z[, w]); w is cos(theta/2) and some HALs omit
            // it, in which case it is recoverable from the unit-length constraint.
            val x = values[0]
            val y = values[1]
            val z = values[2]
            val w = if (values.size >= 4) values[3] else {
                sqrt(max(0f, 1f - x * x - y * y - z * z))
            }
            appendSample(sensorId, event.timestamp, x, y, z, w)
        } else {
            appendSample(sensorId, event.timestamp, values[0], values[1], values[2], null)
        }
    }

    private fun appendSample(sensorId: Int, timestampNs: Long, x: Float, y: Float, z: Float, w: Float?) {
        if (batchCount == 0) {
            batch.clear()
            batch.position(SAMPLE_COUNT_BYTES) // reserve the u16 sample_count
            handler?.postDelayed(flushRunnable, config.imuBatchIntervalMs)
        }

        batch.put(sensorId.toByte())
        batch.putLong(timestampNs)
        batch.putFloat(x)
        batch.putFloat(y)
        batch.putFloat(z)
        if (sensorId == SENSOR_ID_ROTATION_VECTOR) batch.putFloat(w ?: 0f)
        batchCount++

        if (batchCount >= config.imuBatchSamples || batch.remaining() < MAX_SAMPLE_BYTES) {
            flushBatch()
        }
    }

    private fun flushBatch() {
        if (batchCount == 0) return
        handler?.removeCallbacks(flushRunnable)

        val length = batch.position()
        batch.putShort(0, batchCount.toShort())

        val payload = ByteArray(length)
        batch.position(0)
        batch.get(payload)
        batchCount = 0

        // Per-sample timestamps are the authoritative ones; this is framing time.
        sink(Packet(PacketType.IMU_BATCH, ClockDomain.nowNs(), payload))
        batchesSent++
    }

    fun stats(): Map<String, Any?> = mapOf(
        "batches" to batchesSent,
        "barometerSamples" to barometerSamples,
        "barometer" to (decimators[SENSOR_ID_PRESSURE]?.snapshot() ?: absent()),
        "gyro" to (decimators[SENSOR_ID_GYRO]?.snapshot() ?: absent()),
        "accel" to (decimators[SENSOR_ID_ACCEL]?.snapshot() ?: absent()),
        "rotationVector" to (decimators[SENSOR_ID_ROTATION_VECTOR]?.snapshot() ?: absent()),
    )

    private fun absent(): Map<String, Any?> =
        mapOf("present" to false, "rawHz" to 0.0, "emittedHz" to 0.0, "emitted" to 0L)

    /**
     * Rate limiter that holds an average, rather than a strict minimum gap.
     *
     * Advancing the deadline by a fixed interval keeps the long-run rate exactly
     * on target even when the HAL's period does not divide it — a plain
     * "has `interval` elapsed since the last one?" test silently yields two
     * thirds of the requested rate when 500 Hz is thinned to 200 Hz.
     */
    private class Decimator(val sensorName: String, val intervalNs: Long) {
        private var nextDueNs = 0L
        private var rawTotal = 0L
        private var emittedTotal = 0L
        private var rawAtLastTick = 0L
        private var emittedAtLastTick = 0L

        @Volatile var rawHz = 0.0; private set
        @Volatile var emittedHz = 0.0; private set

        val emitted: Long get() = emittedTotal

        fun accept(timestampNs: Long): Boolean {
            rawTotal++
            if (intervalNs <= 0L) {
                emittedTotal++
                return true
            }
            if (nextDueNs == 0L) {
                nextDueNs = timestampNs + intervalNs
                emittedTotal++
                return true
            }
            // THERMAL-01: accept a sample that arrives marginally early.
            //
            // Now that the HAL is asked for the target rate rather than FASTEST, deliveries land
            // AT the deadline with a little jitter either side. A strict `< nextDueNs` test then
            // drops every sample that happens to arrive a few microseconds early and keeps the
            // late one after it, which silently thins a correctly-delivered 200 Hz stream to
            // roughly 160 Hz — the "one sample in five" loss this class's own comment describes,
            // reintroduced by the fix for it.
            //
            // A 10% early-arrival tolerance absorbs that jitter while still thinning a genuinely
            // faster source: a 500 Hz stream against a 200 Hz deadline is nowhere near 10% early.
            if (timestampNs < nextDueNs - intervalNs / 10) return false

            nextDueNs += intervalNs
            // Resynchronise rather than burst-catch-up after a delivery gap.
            if (nextDueNs <= timestampNs) nextDueNs = timestampNs + intervalNs
            emittedTotal++
            return true
        }

        fun tick() {
            val seconds = RATE_WINDOW_MS / 1000.0
            rawHz = (rawTotal - rawAtLastTick) / seconds
            emittedHz = (emittedTotal - emittedAtLastTick) / seconds
            rawAtLastTick = rawTotal
            emittedAtLastTick = emittedTotal
        }

        fun snapshot(): Map<String, Any?> = mapOf(
            "present" to true,
            "name" to sensorName,
            "rawHz" to rawHz,
            "emittedHz" to emittedHz,
            "emitted" to emittedTotal,
        )
    }

    companion object {
        private const val TAG = "SensorCapture"

        const val SENSOR_ID_GYRO = 0
        const val SENSOR_ID_ACCEL = 1
        const val SENSOR_ID_ROTATION_VECTOR = 2
        /** Local key only — the barometer has its own packet type on the wire. */
        private const val SENSOR_ID_PRESSURE = 3

        private const val SAMPLE_COUNT_BYTES = 2
        /** Largest single sample: rotation vector, which carries w. */
        private const val MAX_SAMPLE_BYTES = 25
        private const val BATCH_CAPACITY_BYTES = 8192
        private const val RATE_WINDOW_MS = 1000L
        private const val STOP_JOIN_MS = 1000L
    }
}
