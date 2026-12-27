package com.blindnav.blind_sensor_bridge

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import androidx.core.content.FileProvider
import com.blindnav.blind_sensor_bridge.capture.CaptureConfig
import com.blindnav.blind_sensor_bridge.capture.CaptureController
import com.blindnav.blind_sensor_bridge.capture.CaptureService
import com.blindnav.blind_sensor_bridge.net.WirelessConfig
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel

/**
 * The control surface, and nothing more.
 *
 * Flutter sends start/stop/config down and reads a status map back up. No frame,
 * no sensor sample and no audio buffer ever crosses this channel — capture and
 * networking live entirely in Kotlin, which is the whole point of the design.
 */
class MainActivity : FlutterActivity() {

    private var statusSink: EventChannel.EventSink? = null
    private val handler = Handler(Looper.getMainLooper())
    private var pendingPermissionResult: MethodChannel.Result? = null

    private val statusTicker = object : Runnable {
        override fun run() {
            statusSink?.let {
                it.success(CaptureController.status())
                handler.postDelayed(this, STATUS_INTERVAL_MS)
            }
        }
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)

        // AUDIO-12: bind the guidance-audio port as soon as the app exists, not when a capture
        // session starts. Spoken warnings are the user's only channel, and tying them to capture
        // meant that stopping capture — or capture failing — silently took the voice away from
        // someone who cannot see why. See CaptureController.startGuidanceAudio.
        CaptureController.startGuidanceAudio(applicationContext)

        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, CONTROL_CHANNEL)
            .setMethodCallHandler { call, result -> onControlCall(call, result) }

        EventChannel(flutterEngine.dartExecutor.binaryMessenger, STATUS_CHANNEL)
            .setStreamHandler(object : EventChannel.StreamHandler {
                override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
                    statusSink = events
                    handler.post(statusTicker)
                }

                override fun onCancel(arguments: Any?) {
                    statusSink = null
                    handler.removeCallbacks(statusTicker)
                }
            })
    }

    private fun onControlCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "start" -> {
                val missing = missingPermissions()
                if (missing.isNotEmpty()) {
                    result.error(
                        "permissions",
                        "Missing runtime permissions: ${missing.joinToString()}",
                        missing,
                    )
                    return
                }
                val config = CaptureConfig.fromMap(call.arguments as? Map<*, *>)
                try {
                    CaptureService.start(applicationContext, config)
                    result.success(true)
                } catch (e: Exception) {
                    Log.e(TAG, "start failed", e)
                    result.error("start_failed", e.message, null)
                }
            }

            "stop" -> {
                CaptureService.stop(applicationContext)
                result.success(true)
            }

            "status" -> result.success(CaptureController.status())

            "setConfig" -> {
                val config = CaptureConfig.fromMap(call.arguments as? Map<*, *>)
                if (CaptureController.updatePendingConfig(config)) {
                    result.success(true)
                } else {
                    result.error(
                        "running",
                        "Resolution, frame rate and format cannot change mid-session. " +
                            "Stop capture first.",
                        null,
                    )
                }
            }

            "updateExposure" -> {
                val args = call.arguments as? Map<*, *>
                CaptureController.updateExposure(
                    lock = args?.get("aeLock") as? Boolean ?: false,
                    exposureNs = (args?.get("exposureTimeNs") as? Number)?.toLong() ?: 5_000_000L,
                    iso = (args?.get("sensitivityIso") as? Number)?.toInt() ?: 400,
                )
                result.success(true)
            }

            "configureWireless" -> {
                val args = call.arguments as? Map<*, *>
                val enabled = args?.get("enabled") as? Boolean ?: false
                val secret = (args?.get("sharedSecret") as? String)?.trim().orEmpty()
                if (enabled && secret.isEmpty()) {
                    result.error(
                        "invalid_secret",
                        "Wireless mode requires a non-empty shared secret (fail closed).",
                        null,
                    )
                    return
                }
                if (enabled) {
                    WirelessConfig.configure(true, secret)
                } else {
                    WirelessConfig.configure(false, null)
                }
                CaptureController.stopGuidanceAudio()
                CaptureController.startGuidanceAudio(applicationContext)
                result.success(true)
            }

            "getWirelessStatus" -> {
                result.success(
                    mapOf(
                        "enabled" to WirelessConfig.enabled,
                        "hasSecret" to !WirelessConfig.sharedSecret.isNullOrBlank(),
                        "bindHost" to WirelessConfig.bindAddress().hostAddress,
                    )
                )
            }

            "clearWireless" -> {
                WirelessConfig.configure(false, null)
                CaptureController.stopGuidanceAudio()
                CaptureController.startGuidanceAudio(applicationContext)
                result.success(true)
            }

            "shareLog" -> shareLog(result)

            "sessionHeader" -> result.success(CaptureController.sessionHeaderJson())

            "permissionStatus" -> result.success(
                mapOf(
                    "granted" to requiredPermissions().filter { isGranted(it) },
                    "missing" to missingPermissions(),
                )
            )

            "requestPermissions" -> {
                val missing = missingPermissions()
                if (missing.isEmpty()) {
                    result.success(true)
                    return
                }
                pendingPermissionResult?.error("cancelled", "superseded by a new request", null)
                pendingPermissionResult = result
                requestPermissions(missing.toTypedArray(), PERMISSION_REQUEST_CODE)
            }

            else -> result.notImplemented()
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != PERMISSION_REQUEST_CODE) return
        val pending = pendingPermissionResult ?: return
        pendingPermissionResult = null
        pending.success(missingPermissions().isEmpty())
    }

    /**
     * Hands the current session log to whatever the user picks, through a
     * FileProvider URI. Sharing a live session is allowed — the log is flushed
     * per batch, so what the receiver gets is complete up to that moment.
     */
    private fun shareLog(result: MethodChannel.Result) {
        val file = CaptureController.currentLogFile()
        if (file == null || !file.exists()) {
            result.error("no_log", "No session log to export yet.", null)
            return
        }

        try {
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", file)
            val send = Intent(Intent.ACTION_SEND).apply {
                type = "application/octet-stream"
                putExtra(Intent.EXTRA_STREAM, uri)
                putExtra(Intent.EXTRA_SUBJECT, file.name)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(Intent.createChooser(send, "Export session log"))
            result.success(file.absolutePath)
        } catch (e: Exception) {
            Log.e(TAG, "failed to share log", e)
            result.error("share_failed", e.message, null)
        }
    }

    private fun requiredPermissions(): List<String> = buildList {
        add(Manifest.permission.CAMERA)
        add(Manifest.permission.RECORD_AUDIO)
        add(Manifest.permission.ACCESS_FINE_LOCATION)
        add(Manifest.permission.ACCESS_COARSE_LOCATION)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            add(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    private fun missingPermissions(): List<String> = requiredPermissions().filterNot { isGranted(it) }

    private fun isGranted(permission: String): Boolean =
        checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    override fun onDestroy() {
        handler.removeCallbacks(statusTicker)
        statusSink = null
        // AUDIO-12: released only when the app is genuinely finishing. On a configuration change
        // or a rotation the activity is destroyed and recreated, and tearing the audio port down
        // there would drop the laptop's connection for no reason.
        if (isFinishing) {
            CaptureController.stopGuidanceAudio()
        }
        super.onDestroy()
    }

    companion object {
        private const val TAG = "MainActivity"
        private const val CONTROL_CHANNEL = "blind_sensor_bridge/control"
        private const val STATUS_CHANNEL = "blind_sensor_bridge/status"
        private const val PERMISSION_REQUEST_CODE = 4201
        private const val STATUS_INTERVAL_MS = 500L
    }
}
