package com.blindnav.blind_sensor_bridge.capture

import android.content.Context
import android.os.BatteryManager
import android.os.Handler
import android.os.HandlerThread
import android.os.PowerManager
import android.util.Log
import com.blindnav.blind_sensor_bridge.wire.Packet
import com.blindnav.blind_sensor_bridge.wire.PacketType
import com.blindnav.blind_sensor_bridge.wire.PayloadBuffer
import java.io.File

/**
 * Battery, thermal status and CPU temperature as type-5 packets every 5 s.
 *
 * Thermal status is a real input to the laptop's governance layer, not
 * diagnostics — a phone throttling itself is a reason to change behaviour
 * upstream. This also doubles as the stream heartbeat: emitting at least every
 * 5 s means a receiver treating silence as a fault has something to measure.
 */
class DeviceStateCapture(
    private val context: Context,
    private val config: CaptureConfig,
    private val sink: (Packet) -> Unit,
) {

    private val powerManager =
        context.getSystemService(Context.POWER_SERVICE) as PowerManager
    private val batteryManager =
        context.getSystemService(Context.BATTERY_SERVICE) as BatteryManager

    private var thread: HandlerThread? = null
    private var handler: Handler? = null

    @Volatile private var running = false
    @Volatile var emitted = 0L; private set
    @Volatile var batteryPct = -1; private set
    @Volatile var thermalStatus = -1; private set
    @Volatile var cpuTempC = Float.NaN; private set

    /** Resolved once: most devices deny access, and retrying every poll is waste. */
    private var thermalZone: File? = null
    private var thermalZoneResolved = false

    private val pollRunnable = object : Runnable {
        override fun run() {
            emit()
            handler?.postDelayed(this, config.deviceStateIntervalMs)
        }
    }

    fun start() {
        if (running) return
        running = true
        val worker = HandlerThread("device-state")
        worker.start()
        thread = worker
        handler = Handler(worker.looper)
        // Emit immediately so a receiver has state before the first interval.
        handler?.post(pollRunnable)
    }

    fun stop() {
        if (!running) return
        running = false
        handler?.removeCallbacksAndMessages(null)
        thread?.quitSafely()
        thread = null
        handler = null
        Log.i(TAG, "device state capture stopped after $emitted packets")
    }

    private fun emit() {
        if (!running) return

        val rawBattery = batteryManager.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        val batteryKnown = rawBattery in 0..100
        val battery = if (batteryKnown) rawBattery else 0
        val thermal = try {
            powerManager.currentThermalStatus
        } catch (e: Exception) {
            PowerManager.THERMAL_STATUS_NONE
        }
        val temperature = readCpuTemperature()

        if (thermal != thermalStatus && thermalStatus >= 0) {
            Log.w(TAG, "thermal status ${thermalName(thermalStatus)} -> ${thermalName(thermal)}")
        }
        batteryPct = if (batteryKnown) rawBattery else -1
        thermalStatus = thermal
        cpuTempC = temperature

        val payload = PayloadBuffer(6)
            .u8(battery)
            .u8(thermal)
            .f32(temperature)
            .build()

        sink(Packet(PacketType.DEVICE_STATE, ClockDomain.nowNs(), payload))
        emitted++
    }

    /**
     * There is no public API for CPU temperature. The sysfs thermal zones are
     * usually unreadable to apps under SELinux, so this resolves once and
     * reports NaN forever after if that is the case — which the protocol allows
     * for exactly this reason.
     */
    private fun readCpuTemperature(): Float {
        if (!thermalZoneResolved) {
            thermalZoneResolved = true
            thermalZone = findCpuThermalZone()
            if (thermalZone == null) {
                Log.i(TAG, "no readable CPU thermal zone; cpu_temp_c will be NaN")
            } else {
                Log.i(TAG, "reading CPU temperature from ${thermalZone?.path}")
            }
        }

        val zone = thermalZone ?: return Float.NaN
        return try {
            val raw = zone.readText().trim().toFloat()
            // Zones report either millidegrees or degrees depending on the SoC.
            if (raw > 1000f) raw / 1000f else raw
        } catch (e: Exception) {
            thermalZone = null
            Float.NaN
        }
    }

    private fun findCpuThermalZone(): File? {
        val root = File("/sys/class/thermal")
        val zones = try {
            root.listFiles { file -> file.name.startsWith("thermal_zone") }
        } catch (e: Exception) {
            null
        } ?: return null

        for (zone in zones) {
            val type = try {
                File(zone, "type").readText().trim().lowercase()
            } catch (e: Exception) {
                continue
            }
            if (CPU_ZONE_HINTS.none { type.contains(it) }) continue
            val temp = File(zone, "temp")
            if (temp.canRead()) return temp
        }
        return null
    }

    fun stats(): Map<String, Any?> = mapOf(
        "emitted" to emitted,
        "batteryPct" to if (batteryPct in 0..100) batteryPct else null,
        "thermalStatus" to thermalStatus,
        "thermalName" to thermalName(thermalStatus),
        "cpuTempC" to if (cpuTempC.isNaN()) null else cpuTempC,
    )

    private fun thermalName(status: Int): String = when (status) {
        PowerManager.THERMAL_STATUS_NONE -> "NONE"
        PowerManager.THERMAL_STATUS_LIGHT -> "LIGHT"
        PowerManager.THERMAL_STATUS_MODERATE -> "MODERATE"
        PowerManager.THERMAL_STATUS_SEVERE -> "SEVERE"
        PowerManager.THERMAL_STATUS_CRITICAL -> "CRITICAL"
        PowerManager.THERMAL_STATUS_EMERGENCY -> "EMERGENCY"
        PowerManager.THERMAL_STATUS_SHUTDOWN -> "SHUTDOWN"
        else -> "UNKNOWN"
    }

    companion object {
        private const val TAG = "DeviceState"
        private val CPU_ZONE_HINTS = listOf("cpu", "ap-", "apolo", "soc", "tsens")
    }
}
