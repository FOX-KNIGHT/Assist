/// ui.dart — the Blind Sensor Bridge design system and readiness model.
///
/// Split out of main.dart so the control logic there stays readable, and so the readiness
/// derivation below can be unit-tested without pumping a widget.
///
/// On the visual language
/// ----------------------
/// This app is worn, not watched. It is opened to answer one question — *is my system ready?* —
/// and then put in a pocket. So the primary screen is a single verdict in large type with a short
/// readiness list under it, and every number an engineer might want is one tap away in
/// Diagnostics rather than competing with that verdict.
///
/// The "premium" here is deliberately not effects. There is no blur, no gradient mesh, no glow, no
/// particle field, and nothing animates while the screen is idle. It comes from a restrained
/// near-black ground, one accent, semantic colour used ONLY for state, generous spacing, tight
/// typographic tracking, and short state-change transitions. That is also the cheap option, which
/// matters on a device whose CPU and GPU are simultaneously encoding JPEG, batching IMU at 200 Hz
/// and running a TCP server — UI effects here would be taken directly out of the capture budget.
library;

import 'package:flutter/material.dart';

// ----------------------------------------------------------------------------- design tokens

const kBg = Color(0xFF08090B);
const kSurface = Color(0xFF121417);
const kSurfaceRaised = Color(0xFF191C21);
const kHairline = Color(0x1AFFFFFF);

const kText = Color(0xFFF2F4F7);
const kTextDim = Color(0x99F2F4F7);
const kTextFaint = Color(0x52F2F4F7);

/// One accent, used for chrome only — never to signal state.
const kAccent = Color(0xFF4C9AFF);

/// Semantic. These three are the only colours that ever mean something.
const kOk = Color(0xFF3DD68C);
const kWarn = Color(0xFFF5A524);
const kBad = Color(0xFFF4525F);

const kRadius = 14.0;

/// One duration and one curve for the whole app.
const kMotion = Duration(milliseconds: 240);
const kCurve = Curves.easeOutCubic;

const tHero = TextStyle(
    fontSize: 30, fontWeight: FontWeight.w600, letterSpacing: -0.8, color: kText, height: 1.15);
const tTitle = TextStyle(
    fontSize: 17, fontWeight: FontWeight.w600, letterSpacing: -0.3, color: kText);
const tBody = TextStyle(fontSize: 14.5, letterSpacing: -0.1, color: kText);
const tDim = TextStyle(fontSize: 13.5, letterSpacing: -0.1, color: kTextDim);
const tLabel = TextStyle(
    fontSize: 11, fontWeight: FontWeight.w600, letterSpacing: 1.0, color: kTextFaint);
const tMono = TextStyle(
    fontSize: 13, color: kText, fontFeatures: [FontFeature.tabularFigures()]);

// ----------------------------------------------------------------------------- readiness model

enum Readiness { pending, connecting, ready, failed }

/// One line of the startup checklist.
class Check {
  const Check(this.label, this.state, {this.detail});
  final String label;
  final Readiness state;
  final String? detail;

  Color get colour => switch (state) {
        Readiness.ready => kOk,
        Readiness.connecting => kWarn,
        Readiness.failed => kBad,
        Readiness.pending => kTextFaint,
      };

  String get word => switch (state) {
        Readiness.ready => 'READY',
        Readiness.connecting => 'CONNECTING',
        Readiness.failed => 'FAILED',
        Readiness.pending => 'WAITING',
      };
}

/// The single verdict the primary screen exists to show.
enum SystemState { idle, permissions, starting, active, degraded, error }

/// Derives the whole UI state from the native status map — and from nothing else.
///
/// This is the piece that keeps the startup experience honest. Every field below is read from the
/// map `CaptureController.status()` actually produces; there is no timer, no simulated progress
/// and no minimum display duration anywhere in this file. If the native side reports everything
/// ready 400 ms after launch, the checklist completes in 400 ms.
class BridgeStatus {
  BridgeStatus(this.raw, {this.error, this.missingPermissions = const []});

  final Map<String, dynamic> raw;
  final String? error;
  final List<String> missingPermissions;

  bool _b(String k) => raw[k] == true;
  Map _m(String k) => raw[k] is Map ? raw[k] as Map : const {};
  int _i(String k) => raw[k] is num ? (raw[k] as num).toInt() : 0;

  bool get running => _b('running');
  bool get clientConnected => _b('clientConnected');
  bool get headerSent => _b('headerSent');
  bool get intrinsicsReal => _b('intrinsicsAvailable') && !_b('intrinsicsDerived');
  bool get audioServing => _b('guidanceAudioRunning');
  int get droppedCritical => _i('droppedCritical');
  int get packetsSent => _i('packetsSent');
  int get socketQueueDepth => _i('socketQueueDepth');

  List<String> get warnings =>
      (raw['warnings'] is List) ? List<String>.from(raw['warnings'] as List) : const [];

  /// Battery, from the device-state capture. Absent rather than zero when not reported — a 0%
  /// battery and an unreported one must never look the same.
  double? get batteryPct {
    final v = _m('deviceState')['batteryPct'] ?? _m('deviceState')['battery_pct'];
    return v is num ? v.toDouble() : null;
  }

  bool _subsystemLive(String key) {
    final m = _m(key);
    if (m.isEmpty || m['error'] != null) return false;
    return switch (key) {
      'camera' => (m['alive'] == true) || ((m['frames'] is num) && (m['frames'] as num) > 0),
      'imu' => ((m['samples'] is num) && (m['samples'] as num) > 0) ||
          ((m['batches'] is num) && (m['batches'] as num) > 0),
      'gps' => (m['fixes'] is num) && (m['fixes'] as num) > 0,
      'audio' => (m['packets'] is num) && (m['packets'] as num) > 0,
      _ => true,
    };
  }

  static String _prettyPerm(String raw) {
    const map = {
      'android.permission.CAMERA': 'camera',
      'android.permission.RECORD_AUDIO': 'microphone',
      'android.permission.ACCESS_FINE_LOCATION': 'location',
      'android.permission.ACCESS_COARSE_LOCATION': 'location (coarse)',
      'android.permission.POST_NOTIFICATIONS': 'notifications',
    };
    return map[raw] ?? raw;
  }

  SystemState get state {
    if (error != null) return SystemState.error;
    if (missingPermissions.isNotEmpty) return SystemState.permissions;
    if (!running) return SystemState.idle;
    if (!headerSent) return SystemState.starting;
    if (droppedCritical > 0) return SystemState.degraded;
    if (!clientConnected) return SystemState.degraded;
    return SystemState.active;
  }

  String get headline => switch (state) {
        SystemState.error => 'Error',
        SystemState.permissions => 'Permissions needed',
        SystemState.idle => 'Ready to start',
        SystemState.starting => 'Starting',
        SystemState.degraded => clientConnected ? 'Degraded' : 'Waiting for laptop',
        SystemState.active => 'Active',
      };

  String get subhead => switch (state) {
        SystemState.error => error ?? 'Unknown error',
        SystemState.permissions => 'Grant camera, microphone and location to capture.',
        SystemState.idle => 'Tap Start to begin streaming to the laptop.',
        SystemState.starting => 'Opening camera and building the session header…',
        SystemState.degraded when !clientConnected =>
          'Capturing. The laptop has not connected yet.',
        SystemState.degraded => 'Capturing, but packets are being dropped.',
        SystemState.active => audioServing
            ? 'Streaming to the laptop. Guidance audio is live.'
            : 'Streaming to the laptop. Guidance audio port is offline.',
      };

  Color get colour => switch (state) {
        SystemState.active => kOk,
        SystemState.starting => kWarn,
        SystemState.degraded => kWarn,
        SystemState.permissions => kWarn,
        SystemState.error => kBad,
        SystemState.idle => kTextFaint,
      };

  /// The startup checklist. Order matches the real dependency order on the native side: the
  /// session header cannot exist before the camera is open, and nothing streams before the header
  /// is on the wire.
  List<Check> get checks {
    if (!running) {
      final permsOk = missingPermissions.isEmpty;
      final prettyMissing = missingPermissions.map(_prettyPerm).toSet().join(', ');
      return [
        Check('Permissions', permsOk ? Readiness.ready : Readiness.failed,
            detail: permsOk ? null : prettyMissing),
        // Guidance audio does NOT depend on capture (AUDIO-12), so it is honestly reportable
        // even while idle — and it is the one subsystem that can be live here.
        Check('Guidance audio', audioServing ? Readiness.ready : Readiness.pending,
            detail: audioServing ? 'port ${raw['guidanceAudioPort'] ?? 9001}' : null),
        const Check('Camera', Readiness.pending),
        const Check('Sensors', Readiness.pending),
        const Check('Session', Readiness.pending),
        const Check('Laptop link', Readiness.pending),
      ];
    }
    return [
      Check('Camera', _subsystemLive('camera') ? Readiness.ready : Readiness.connecting),
      Check('Sensors', _subsystemLive('imu') ? Readiness.ready : Readiness.connecting),
      Check('Location', _subsystemLive('gps') ? Readiness.ready : Readiness.connecting),
      Check('Guidance audio', audioServing ? Readiness.ready : Readiness.failed,
          detail: audioServing ? null : 'port not bound'),
      Check('Session', headerSent ? Readiness.ready : Readiness.connecting,
          detail: !headerSent
              ? null
              : !_b('intrinsicsAvailable')
                  ? 'no intrinsics'
                  : !intrinsicsReal
                      ? 'derived intrinsics'
                      : null),
      Check('Laptop link', clientConnected ? Readiness.ready : Readiness.connecting,
          detail: clientConnected ? null : 'no client on :${raw['port'] ?? 9000}'),
    ];
  }
}
