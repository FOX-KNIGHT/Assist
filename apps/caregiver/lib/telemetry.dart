/// telemetry.dart — the link to the orchestrator, with no Flutter in it.
///
/// Kept free of widgets deliberately: this is the part with the reasoning worth testing (fix
/// ageing, reconnect backoff, honest absence of unreported fields) and it should be testable
/// without pumping a widget tree.
///
/// Where the data actually comes from, because it is not obvious from here:
///
///   blind user's phone (GNSS chip)
///     -> the sensor-bridge Android app, as a PROTOCOL.md type-2 packet
///     -> USB, via `adb forward tcp:9100 -> phone:9000`
///     -> laptop: bridges/phone_bridge_process.py, republished on ZMQ :5560
///     -> laptop: main.py poll_phone_streams() -> manager.last_gps_fix
///     -> laptop: rust_heartbeat_loop -> /ws/telemetry
///     -> THIS APP, over Wi-Fi
///
/// So the position originates on the assisted person's phone, but this app fetches it from the
/// LAPTOP. The laptop is a mandatory relay: if it is off, or the phone is unplugged from it, or
/// this device is not on the same network, there is no location — however healthy the phone is.
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:web_socket_channel/io.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'guidance.dart' show normalizeEngineUri;

/// One GNSS fix, with every optional component genuinely optional.
///
/// `gps_telemetry()` on the engine side drops NaN and null components rather than zeroing them,
/// because a bearing of 0.0 is a claim of due north the phone never made. That contract only
/// survives the trip if this end keeps them nullable too — hence no defaults here.
class Fix {
  Fix({
    required this.lat,
    required this.lon,
    this.accuracyM,
    this.bearingDeg,
    this.speedMps,
    this.altitudeM,
    this.fixType,
    this.isRtkFixed = false,
  });

  final double lat;
  final double lon;
  final double? accuracyM;
  final double? bearingDeg;
  final double? speedMps;
  final double? altitudeM;
  final String? fixType;
  final bool isRtkFixed;

  static double? _num(dynamic v) => v is num ? v.toDouble() : null;

  /// Reads the nested `gps` object (ADMIN-01) and falls back to the flat `latitude`/`longitude`
  /// keys the governance tier reads, so this app still works against an engine that predates it.
  static Fix? fromTelemetry(Map<String, dynamic> data) {
    final gps = data['gps'];
    final g = gps is Map<String, dynamic> ? gps : null;

    final lat = _num(g?['latitude'] ?? data['latitude']);
    final lon = _num(g?['longitude'] ?? data['longitude']);
    if (lat == null || lon == null) return null;

    return Fix(
      lat: lat,
      lon: lon,
      accuracyM: _num(g?['accuracy_m']),
      bearingDeg: _num(g?['bearing_deg']),
      speedMps: _num(g?['speed_mps']),
      altitudeM: _num(g?['altitude_m']),
      fixType: g?['fix_type'] as String?,
      isRtkFixed: g?['is_rtk_fixed'] == true,
    );
  }

  bool samePlaceAs(Fix? other) =>
      other != null && other.lat == lat && other.lon == lon;
}

enum LinkState { idle, connecting, live, quiet, down, rejected }

/// An emergency raised by the governance tier.
class Alert {
  Alert(this.title, this.detail, this.at);
  final String title;
  final String detail;
  final DateTime at;
}

class TelemetryClient {
  TelemetryClient({required this.host, required this.key});

  final String host; // "192.168.1.20:8000"
  final String key;

  /// Past this, the marker is history rather than a location. Chosen against walking pace:
  /// 1.4 m/s means 30 s is ~40 m of drift on top of the fix's own accuracy.
  static const staleAfter = Duration(seconds: 10);
  static const deadAfter = Duration(seconds: 30);

  static const _maxTrail = 240;

  WebSocketChannel? _channel;
  StreamSubscription<dynamic>? _sub;
  Timer? _retryTimer;
  int _retries = 0;
  bool _closed = false;
  bool _connected = false;
  bool _disconnected = false;

  final _state = StreamController<LinkState>.broadcast();
  final _fixes = StreamController<Fix>.broadcast();
  final _alerts = StreamController<Alert>.broadcast();
  final _vitals = StreamController<Map<String, dynamic>>.broadcast();
  final _spatial = StreamController<Map<String, dynamic>>.broadcast();
  final _guidanceStatus = StreamController<Map<String, dynamic>>.broadcast();

  Stream<LinkState> get state => _state.stream;
  Stream<Fix> get fixes => _fixes.stream;
  Stream<Alert> get alerts => _alerts.stream;
  Stream<Map<String, dynamic>> get vitals => _vitals.stream;
  /// Emits `{'spatial': ...}` ONLY when the incoming telemetry frame actually carried a
  /// `spatial` block, so 0.5 Hz heartbeats never re-stamp a frozen obstacle scene as LIVE.
  Stream<Map<String, dynamic>> get spatialFrames => _spatial.stream;
  Stream<Map<String, dynamic>> get guidanceStatuses => _guidanceStatus.stream;

  Fix? latest;
  final List<Fix> _trail = [];
  List<Fix> get trail => List<Fix>.unmodifiable(_trail);

  /// ADMIN-07. The merged view of every telemetry field, with a timestamp per FIELD.
  ///
  /// The engine publishes telemetry from two places on two clocks, and they carry different keys:
  ///
  ///   ~13-30 fps  the frame path   fps, latency, gps, motion_state, battery, ...
  ///   0.5 Hz      the heartbeat    gyro, thermal, ai_confidence, ambient_light, variance,
  ///                                privacy_mode, phone_bridge_stalled, latitude, longitude
  ///
  /// Nine fields are heartbeat-ONLY. This app used to replace its whole vitals map on every
  /// message, so each of those appeared for a fraction of a second every two seconds and was
  /// blank the rest of the time — the gyro panel flickering between populated and absent, the
  /// thermal reading vanishing, `ai_confidence` never settling. Measured: `gyro: null` in
  /// essentially every sampled message.
  ///
  /// This is the same defect ADMIN-02 already recorded for `battery` ("the heartbeat's phone
  /// override at 0.5 Hz was being overwritten by this one on the very next frame"), recurring on
  /// a different set of fields. Fixed generally rather than nine times.
  ///
  /// **Merging is only honest with a per-field age.** Keeping the last known value and rendering
  /// it exactly like a fresh one would be the frozen-dot lie this app exists to avoid, so every
  /// field carries when it last actually ARRIVED and [fieldAge] exposes it.
  final Map<String, dynamic> _merged = {};
  final Map<String, DateTime> _fieldAt = {};

  /// Heartbeat cadence is ~2 s, so three missed beats is a real gap rather than jitter.
  static const heartbeatFieldStale = Duration(seconds: 6);

  /// When this field last actually arrived, or null if it never has.
  Duration? fieldAge(String key) {
    final at = _fieldAt[key];
    return at == null ? null : DateTime.now().difference(at);
  }

  /// Whether a field is old enough that it should not be rendered as current.
  bool fieldIsStale(String key, {Duration? threshold}) {
    final age = fieldAge(key);
    if (age == null) return true;
    return age > (threshold ?? heartbeatFieldStale);
  }

  /// When the COORDINATES last changed — not when a packet last arrived.
  ///
  /// The engine's heartbeat republishes the last known fix every ~2 s whether or not the phone
  /// produced a new one. Stamping on arrival would therefore show a frozen GNSS as permanently
  /// fresh, which is the single most misleading thing this app could do.
  DateTime? movedAt;
  /// Any traffic at all — proves the socket is alive, nothing more.
  DateTime? lastMessageAt;

  /// ADMIN-04. When a `telemetry` message last arrived. This, not [lastMessageAt], is what
  /// freshness must be judged on.
  ///
  /// The backend multiplexes several message types onto this one socket, and the mix is lopsided:
  /// measured live, 12 seconds carried 588 `system_log`, 48 `audio_spectrogram` and **6**
  /// `telemetry`. Freshness keyed off "did anything arrive" therefore reported a healthy link for
  /// as long as the engine was logging — which it does constantly — even if position updates had
  /// stopped completely. The caregiver would be watching a frozen dot labelled "Connected".
  DateTime? lastTelemetryAt;
  /// Timestamp of the last real `spatial` object frame (independent of heartbeats).
  DateTime? lastSpatialAt;

  Duration? get fixAge =>
      movedAt == null ? null : DateTime.now().difference(movedAt!);

  Duration? get spatialAge =>
      lastSpatialAt == null ? null : DateTime.now().difference(lastSpatialAt!);

  Uri get telemetryUri => normalizeEngineUri(
        host,
        path: '/ws/telemetry',
        ws: true,
        // Native clients also send Authorization header; web browsers cannot set WS headers so
        // `?token=` stays required on web and as a compatible fallback.
        queryParameters: {'token': key},
      );

  void connect() {
    if (_closed) return;
    _retryTimer?.cancel();
    _retryTimer = null;
    _sub?.cancel();
    _sub = null;
    _channel?.sink.close();
    _channel = null;
    _connected = false;
    _disconnected = false;
    _state.add(LinkState.connecting);
    try {
      final uri = telemetryUri;
      final ch = kIsWeb
          ? WebSocketChannel.connect(uri)
          : IOWebSocketChannel.connect(
              uri,
              headers: {'Authorization': 'Bearer $key'},
            );
      _channel = ch;
      ch.ready.then((_) {
        if (!_closed && identical(ch, _channel)) _connected = true;
      }).catchError((_) {
        _onDisconnect(ch);
      });
      _sub = ch.stream.listen(
        _onMessage,
        onError: (_) => _onDisconnect(ch),
        onDone: () => _onDisconnect(ch),
        cancelOnError: false,
      );
      // Wait for the first valid telemetry message in _onMessage before resetting _retries.
    } catch (_) {
      _scheduleRetry();
    }
  }

  /// Test seam. Feeds one raw socket frame through the real handler.
  ///
  /// Deliberately a named method rather than making `_onMessage` public: the merge and per-field
  /// ageing in here is the part with reasoning worth testing, and it should be exercisable
  /// without standing up a WebSocket server. Same intent as the "real socket in the app, a fake
  /// in tests" seam the dashboard uses.
  void debugHandleMessage(dynamic raw) => _onMessage(raw);

  void _onMessage(dynamic raw) {
    if (_closed) return;
    _disconnected = false;
    lastMessageAt = DateTime.now();
    // The socket also carries binary video frames (VIDEO-06). Only text is JSON.
    if (raw is! String) return;

    // Skip JSON decode for high-rate system_log/audio_spectrogram frames this app ignores.
    if (!raw.contains('"telemetry"') &&
        !raw.contains('governance_alert') &&
        !raw.contains('adl_alert') &&
        !raw.contains('spatial_snapshot') &&
        !raw.contains('guidance_status')) {
      return;
    }

    Map<String, dynamic> msg;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! Map<String, dynamic>) return;
      msg = decoded;
    } catch (_) {
      return;
    }

    switch (msg['type']) {
      case 'telemetry':
        final data = msg['data'];
        if (data is! Map<String, dynamic>) return;
        _connected = true;
        _retries = 0;
        final now = DateTime.now();
        lastTelemetryAt = now;
        for (final entry in data.entries) {
          _merged[entry.key] = entry.value;
          _fieldAt[entry.key] = now;
        }
        _vitals.add(Map<String, dynamic>.of(_merged));
        _state.add(LinkState.live);
        final spatialRaw = data['spatial'];
        if (spatialRaw is Map<String, dynamic>) {
          lastSpatialAt = now;
          _spatial.add({'spatial': Map<String, dynamic>.of(spatialRaw)});
        }
        final fix = Fix.fromTelemetry(data);
        if (fix == null) return;
        if (!fix.samePlaceAs(latest) || movedAt == null) {
          movedAt = DateTime.now();
          _trail.add(fix);
          if (_trail.length > _maxTrail) _trail.removeAt(0);
        }
        latest = fix;
        _fixes.add(fix);
      case 'spatial_snapshot':
        final snap = msg['data'];
        if (snap is Map<String, dynamic>) {
          _connected = true;
          lastSpatialAt = DateTime.now();
          _spatial.add({'spatial': Map<String, dynamic>.of(snap)});
        }
      case 'guidance_status':
        final status = msg['data'] ?? msg;
        if (status is Map<String, dynamic>) {
          _guidanceStatus.add(Map<String, dynamic>.of(status));
        }
      case 'governance_alert':
        _alerts.add(Alert(
          'Emergency',
          '${msg['action'] ?? ''}'.replaceAll('_', ' ').toLowerCase(),
          DateTime.now(),
        ));
      case 'adl_alert':
        final m = msg['message'];
        if (m is String && m.isNotEmpty) {
          _alerts.add(Alert('Alert', m, DateTime.now()));
        }
    }
  }

  void _onDisconnect([WebSocketChannel? source]) {
    if (_closed) return;
    if (source != null && !identical(source, _channel)) return;
    _connected = false;
    _disconnected = true;
    // 1008 is the engine rejecting the key. Retrying with the same bad key loops forever, so
    // surface it as a distinct state the UI can send back to the settings screen.
    final code = (source ?? _channel)?.closeCode;
    if (code == 1008) {
      _retryTimer?.cancel();
      _retryTimer = null;
      _state.add(LinkState.rejected);
      return;
    }
    _state.add(LinkState.down);
    _scheduleRetry();
  }

  void _scheduleRetry() {
    if (_closed || _retryTimer != null) return;
    // Capped exponential backoff: fast at first because a guardian is watching a live location,
    // capped so a long outage does not hammer the engine.
    final wait = Duration(
      milliseconds: (1000 * (1 << _retries)).clamp(1000, 15000),
    );
    _retries = (_retries + 1).clamp(0, 4);
    _retryTimer = Timer(wait, () {
      _retryTimer = null;
      connect();
    });
  }

  /// Whether the socket is up but the engine has gone quiet — a different fault from a dead
  /// socket, and one the operator should be able to tell apart.
  bool get isQuiet =>
      lastTelemetryAt != null &&
      DateTime.now().difference(lastTelemetryAt!) > const Duration(seconds: 8);

  /// Seconds since the last real telemetry message, or null if none has ever arrived.
  /// Surfaced so the UI can show the age rather than merely a colour.
  Duration? get telemetryAge => lastTelemetryAt == null
      ? null
      : DateTime.now().difference(lastTelemetryAt!);

  /// ADMIN-03. Connected, receiving traffic, and no position has EVER arrived.
  ///
  /// This is a genuinely different fault from every other state, and until it had its own words
  /// it was indistinguishable from a working app pointed at a stationary person: the header said
  /// "Connected", the map sat empty, and there was nothing to tell a caregiver whether the link
  /// was broken, the phone had no GNSS fix, or the engine was not publishing positions at all.
  /// It cost real debugging time here, on a build where the engine only attached `gps` to
  /// telemetry inside its governance heartbeat — so with that one unrelated process down, the app
  /// connected happily and never received a single fix.
  bool get _hasLiveSocket =>
      _connected || (lastMessageAt != null && !_disconnected);

  bool get connectedWithoutPosition => latest == null && _hasLiveSocket;

  String get freshness {
    if (!_hasLiveSocket) return 'down';
    if (lastTelemetryAt == null) return 'noData';
    return isQuiet ? 'stale' : 'live';
  }

  Future<void> dispose() async {
    _closed = true;
    _connected = false;
    _disconnected = true;
    _retryTimer?.cancel();
    await _sub?.cancel();
    await _channel?.sink.close();
    await _state.close();
    await _fixes.close();
    await _alerts.close();
    await _vitals.close();
    await _spatial.close();
    await _guidanceStatus.close();
  }
}
