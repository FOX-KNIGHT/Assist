package com.blindnav.blind_sensor_bridge.capture

import android.content.Context
import android.util.Log
import com.blindnav.blind_sensor_bridge.audio.AudioPlaybackServer
import com.blindnav.blind_sensor_bridge.audio.GuidanceAudioPlayer
import com.blindnav.blind_sensor_bridge.io.LocalPacketLog
import com.blindnav.blind_sensor_bridge.io.MuxerStats
import com.blindnav.blind_sensor_bridge.io.PacketMuxer
import com.blindnav.blind_sensor_bridge.net.TcpPacketServer
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID

/**
 * Owns one capture session: the log file, the muxer, the TCP server, and the
 * session header.
 *
 * A process-wide singleton so the foreground service and the Flutter control
 * shell address the same session without passing capture data across the
 * platform channel — Flutter only ever reads the status map produced here.
 */
object CaptureController {

    private const val TAG = "CaptureController"
    const val PORT = 9000

    // Feature-request addition: STRICT PHONE AUDIO ROUTING. Separate port, separate server,
    // separate everything from the capture path above — see AudioPlaybackServer's docstring.
    //
    // AUDIO-12 corrected what this comment used to claim. Guidance audio no longer shares the
    // capture session's lifecycle: it binds when the app starts and releases when the app
    // finishes. A blind user who stopped capture, or whose capture failed, previously lost every
    // spoken warning with no way to see why.
    const val AUDIO_PORT = 9001

    @Volatile var isRunning = false
        private set

    private var muxer: PacketMuxer? = null
    private var server: TcpPacketServer? = null
    private var log: LocalPacketLog? = null
    private var header: SessionHeaderResult? = null
    private var sensorCapture: SensorCapture? = null
    private var cameraCapture: CameraCapture? = null
    private var locationCapture: LocationCapture? = null
    private var audioCapture: AudioCapture? = null
    private var deviceStateCapture: DeviceStateCapture? = null
    private var audioPlaybackServer: AudioPlaybackServer? = null

    /** Survive teardown so the UI can still report where the last session went. */
    private var finalStats: MuxerStats? = null
    private var finalLogFile: File? = null

    @Volatile var config: CaptureConfig = CaptureConfig()
        private set

    private var sessionId: String = ""
    private var startedElapsedNs: Long = 0
    private var startedWallClockMs: Long = 0

    class StartFailure(message: String, cause: Throwable? = null) : Exception(message, cause)

    @Synchronized
    fun start(context: Context, requested: CaptureConfig) {
        if (isRunning) {
            Log.i(TAG, "start ignored: already running")
            return
        }

        config = requested
        sessionId = UUID.randomUUID().toString()
        startedWallClockMs = System.currentTimeMillis()
        startedElapsedNs = ClockDomain.nowNs()

        val logFile = newLogFile(context, sessionId, startedWallClockMs)
        val localLog = try {
            LocalPacketLog(logFile)
        } catch (e: Exception) {
            throw StartFailure("cannot open local log at ${logFile.absolutePath}", e)
        }

        val mux = PacketMuxer(localLog)
        val srv = TcpPacketServer(PORT, mux)

        log = localLog
        muxer = mux
        server = srv

        mux.start()
        srv.start()
        isRunning = true

        // AUDIO-12: guidance audio is NO LONGER started here. It has its own lifecycle, tied to
        // the app rather than to a capture session — see startGuidanceAudio() below. Kept as a
        // belt-and-braces call so a session started by any path still has audio available.
        startGuidanceAudio(context)

        // The header is built and published before anything else can be offered,
        // so it is always the first packet in the log and the first packet any
        // client sees.
        try {
            val built = SessionHeaderBuilder(context).build(
                config = config,
                sessionId = sessionId,
                startWallClockMs = startedWallClockMs,
                startElapsedNs = startedElapsedNs,
            )
            header = built
            mux.publishSessionHeader(built.packet)

            // Only after the header is on the wire — a client that reconnects
            // mid-session must never see IMU data it cannot interpret.
            val sensors = SensorCapture(context, config) { packet -> mux.offer(packet) }
            sensors.start()
            sensorCapture = sensors

            val camera = CameraCapture(context, config, built.cameraId) { packet -> mux.offer(packet) }
            camera.start()
            cameraCapture = camera

            val location = LocationCapture(context, config) { packet -> mux.offer(packet) }
            location.start()
            locationCapture = location

            val audio = AudioCapture(config) { packet -> mux.offer(packet) }
            audio.start()
            audioCapture = audio

            val deviceState = DeviceStateCapture(context, config) { packet -> mux.offer(packet) }
            deviceState.start()
            deviceStateCapture = deviceState
            Log.i(
                TAG,
                "session $sessionId started on camera ${built.cameraId}; " +
                    "intrinsics available=${built.intrinsicsAvailable} derived=${built.intrinsicsDerived}; " +
                    "log=${logFile.absolutePath}"
            )
            built.warnings.forEach { Log.w(TAG, "header warning: $it") }
        } catch (e: Exception) {
            Log.e(TAG, "failed to build session header", e)
            stop()
            throw StartFailure("failed to build session header: ${e.message}", e)
        }
    }

    /**
     * AUDIO-12. Start the guidance-audio server, independently of any capture session.
     *
     * Idempotent: safe to call from app startup, from [start], and from a resume.
     *
     * Why this is no longer part of [start]/[stop]
     * --------------------------------------------
     * It used to be created in [start] and destroyed in [stop], so `:9001` was bound ONLY while a
     * capture session was running. That coupling is wrong in the one direction that matters for
     * this product: it means a blind user who has stopped capture, or whose capture failed, also
     * loses every spoken warning — and cannot see a screen to find out why. The laptop's own
     * status probe stays green in that state too, because the laptop can only observe that
     * `adb forward` accepted a socket.
     *
     * It is also what "no audio on the phone" turned out to be in practice, more than once: the
     * app was open, the port was closed, and nothing anywhere said so. Guidance audio is an
     * OUTPUT channel — it has no dependency on the camera, the muxer, the local log or the
     * session header, and there was never a technical reason for it to wait on them.
     *
     * The server therefore lives as long as the app does. [stop] no longer tears it down; only
     * [stopGuidanceAudio], called when the app is actually going away, does.
     */
    @Synchronized
    fun startGuidanceAudio(context: android.content.Context) {
        if (audioPlaybackServer != null) return
        try {
            val playbackServer = AudioPlaybackServer(AUDIO_PORT, GuidanceAudioPlayer(context))
            playbackServer.start()
            audioPlaybackServer = playbackServer
            Log.i(TAG, "guidance audio server started on :$AUDIO_PORT (independent of capture)")
        } catch (e: Exception) {
            // Never fatal: sensor streaming existed and worked long before this feature did, and
            // a bug in it must not take down the hardware-verified path.
            Log.e(TAG, "guidance audio server failed to start; continuing without it", e)
        }
    }

    /** Tear down guidance audio. Only for genuine app shutdown — NOT for [stop]. */
    fun stopGuidanceAudio() {
        audioPlaybackServer?.stop()
        audioPlaybackServer = null
    }

    /** Whether the guidance-audio port is currently bound, for the status map the UI shows. */
    fun guidanceAudioRunning(): Boolean = audioPlaybackServer != null

    @Synchronized
    fun stop() {
        if (!isRunning && muxer == null && server == null) return
        Log.i(TAG, "stopping session $sessionId")
        isRunning = false
        // Stop producing before stopping the transport, so the tail of the last
        // IMU batch still reaches the log.
        deviceStateCapture?.stop()
        deviceStateCapture = null
        // AUDIO-12: guidance audio deliberately SURVIVES stop(). See startGuidanceAudio().
        audioCapture?.stop()
        audioCapture = null
        locationCapture?.stop()
        locationCapture = null
        cameraCapture?.stop()
        cameraCapture = null
        sensorCapture?.stop()
        sensorCapture = null
        server?.stop()
        // Snapshot before tearing down: the UI still has to show where the
        // recording ended up so it can be exported.
        finalStats = muxer?.stats()
        finalLogFile = log?.file
        muxer?.stop()
        server = null
        muxer = null
        log = null
        // header is retained so the UI can still show the last session's result
    }

    fun sessionHeaderJson(): String? = header?.json?.toString()

    /** The log the UI should offer to export: the live one, or the last finished one. */
    fun currentLogFile(): File? = log?.file ?: finalLogFile

    /**
     * Config that only takes effect at the next Start. Resolution, frame rate
     * and pixel format all require a new capture session, so changing them mid
     * session is refused rather than silently ignored.
     */
    @Synchronized
    fun updatePendingConfig(next: CaptureConfig): Boolean {
        if (isRunning) return false
        config = next
        return true
    }

    /** Exposure changes apply live, without disturbing the running session. */
    @Synchronized
    fun updateExposure(lock: Boolean, exposureNs: Long, iso: Int) {
        config = config.copy(aeLock = lock, exposureTimeNs = exposureNs, sensitivityIso = iso)
        cameraCapture?.updateExposure(lock, exposureNs, iso)
    }

    fun status(): Map<String, Any?> {
        val stats = muxer?.stats() ?: finalStats
        val logFile = log?.file ?: finalLogFile
        val head = header
        return mapOf(
            "running" to isRunning,
            "port" to PORT,
            "sessionId" to sessionId,
            "elapsedMs" to if (startedElapsedNs > 0) (ClockDomain.nowNs() - startedElapsedNs) / 1_000_000 else 0L,
            "config" to config.toMap(),

            "cameraId" to head?.cameraId,
            "headerBuilt" to (head != null),
            "headerSent" to (stats?.sessionHeaderSent ?: false),
            "headerBytes" to (head?.packet?.payload?.size ?: 0),
            "intrinsicsAvailable" to (head?.intrinsicsAvailable ?: false),
            "intrinsicsDerived" to (head?.intrinsicsDerived ?: false),
            "timestampSourceRealtime" to (head?.clockCheck?.isRealtime ?: false),
            "timestampSource" to head?.clockCheck?.cameraTimestampSourceName,
            "warnings" to (head?.warnings ?: emptyList<String>()),

            // AUDIO-12: the guidance-audio port has its own lifecycle, independent of capture, so
            // the UI must be able to report it independently too. Without this the app could show
            // "not capturing" while audio was perfectly available, or vice versa.
            "guidanceAudioRunning" to guidanceAudioRunning(),
            "guidanceAudioPort" to AUDIO_PORT,

            "clientConnected" to (stats?.clientConnected ?: false),
            "connectCount" to (stats?.connectCount ?: 0L),
            "disconnectCount" to (stats?.disconnectCount ?: 0L),
            "packetsSent" to (stats?.packetsSent ?: 0L),
            "bytesSent" to (stats?.bytesSent ?: 0L),
            "droppedFrames" to (stats?.droppedFrames ?: 0L),
            "droppedAudio" to (stats?.droppedAudio ?: 0L),
            "droppedCritical" to (stats?.droppedCritical ?: 0L),
            "socketQueueDepth" to (stats?.socketQueueDepth ?: 0),

            "imu" to (sensorCapture?.stats() ?: emptyMap<String, Any?>()),
            "camera" to (cameraCapture?.stats() ?: emptyMap<String, Any?>()),
            "gps" to (locationCapture?.stats() ?: emptyMap<String, Any?>()),
            "audio" to (audioCapture?.stats() ?: emptyMap<String, Any?>()),
            "deviceState" to (deviceStateCapture?.stats() ?: emptyMap<String, Any?>()),

            "logPath" to logFile?.absolutePath,
            "logBytes" to (stats?.logBytes ?: 0L),
            "logPackets" to (stats?.logPackets ?: 0L),
            "logDropped" to (stats?.logDropped ?: 0L),
        )
    }

    private fun newLogFile(context: Context, sessionId: String, wallClockMs: Long): File {
        val root = context.getExternalFilesDir(null) ?: context.filesDir
        val dir = File(root, "sessions")
        if (!dir.exists() && !dir.mkdirs()) {
            throw StartFailure("cannot create log directory ${dir.absolutePath}")
        }
        val stamp = FILE_STAMP.format(Date(wallClockMs))
        val short = sessionId.substring(0, 8)
        return File(dir, "session-$stamp-$short.bin")
    }

    private val FILE_STAMP = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US)
}
