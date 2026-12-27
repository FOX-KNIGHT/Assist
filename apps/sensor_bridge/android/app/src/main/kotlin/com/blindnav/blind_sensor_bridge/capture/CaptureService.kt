package com.blindnav.blind_sensor_bridge.capture

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import com.blindnav.blind_sensor_bridge.MainActivity
import com.blindnav.blind_sensor_bridge.R

/**
 * Hosts the capture session in the foreground so it survives screen-off.
 *
 * Declares the camera, microphone and location service types — all three are
 * needed once the full pipeline is streaming, and Android 14+ requires the
 * matching runtime permissions to be held at startForeground() time. A partial
 * wake lock backs this up so the CPU keeps servicing the sensor and socket
 * threads with the display off.
 */
class CaptureService : Service() {

    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent == null || intent.action == ACTION_STOP) {
            shutdown()
            return START_NOT_STICKY
        }

        try {
            startForeground(NOTIFICATION_ID, buildNotification(), serviceTypeMask())
        } catch (e: Exception) {
            Log.e(TAG, "startForeground failed — check that camera, microphone and location " +
                "permissions are granted before starting capture", e)
            stopSelf()
            return START_NOT_STICKY
        }

        acquireWakeLock()

        val config = CaptureConfig.fromMap(
            @Suppress("UNCHECKED_CAST", "DEPRECATION")
            (intent.getSerializableExtra(EXTRA_CONFIG) as? HashMap<String, Any?>)
        )

        return try {
            CaptureController.start(applicationContext, config)
            // START_NOT_STICKY avoids Android 14+ foreground-service restart crash on null intent.
            START_NOT_STICKY
        } catch (e: Exception) {
            Log.e(TAG, "capture failed to start", e)
            shutdown()
            START_NOT_STICKY
        }
    }

    override fun onDestroy() {
        shutdown()
        super.onDestroy()
    }

    private fun shutdown() {
        CaptureController.stop()
        releaseWakeLock()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            stopForeground(STOP_FOREGROUND_REMOVE)
        } else {
            @Suppress("DEPRECATION")
            stopForeground(true)
        }
        stopSelf()
    }

    private fun serviceTypeMask(): Int {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return 0
        return ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA or
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE or
            ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
    }

    private fun acquireWakeLock() {
        if (wakeLock != null) return
        val power = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, WAKE_LOCK_TAG).apply {
            setReferenceCounted(false)
            acquire()
        }
        Log.i(TAG, "partial wake lock acquired")
    }

    private fun releaseWakeLock() {
        wakeLock?.let {
            if (it.isHeld) it.release()
            Log.i(TAG, "partial wake lock released")
        }
        wakeLock = null
    }

    private fun buildNotification(): Notification {
        ensureChannel()

        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            },
            PendingIntent.FLAG_IMMUTABLE,
        )

        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }

        return builder
            .setContentTitle("BLIND Sensor Bridge")
            .setContentText("Streaming sensors on :${CaptureController.PORT}")
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
    }

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = getSystemService(NotificationManager::class.java)
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        manager.createNotificationChannel(
            NotificationChannel(
                CHANNEL_ID,
                "Sensor capture",
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = "Active while the phone is streaming sensor data to the laptop."
                setShowBadge(false)
            }
        )
    }

    companion object {
        private const val TAG = "CaptureService"
        private const val CHANNEL_ID = "capture"
        private const val NOTIFICATION_ID = 1001
        private const val WAKE_LOCK_TAG = "BlindSensorBridge::capture"

        const val ACTION_START = "com.blindnav.blind_sensor_bridge.START"
        const val ACTION_STOP = "com.blindnav.blind_sensor_bridge.STOP"
        const val EXTRA_CONFIG = "config"

        fun start(context: Context, config: CaptureConfig) {
            val intent = Intent(context, CaptureService::class.java).apply {
                action = ACTION_START
                putExtra(EXTRA_CONFIG, HashMap(config.toMap()))
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            try {
                context.startService(
                    Intent(context, CaptureService::class.java).apply { action = ACTION_STOP }
                )
            } catch (e: IllegalStateException) {
                Log.w(TAG, "startService(ACTION_STOP) blocked while backgrounded; calling stop directly", e)
                CaptureController.stop()
            }
        }
    }
}
