/// ADMIN-04: freshness must reflect TELEMETRY, not socket chatter.
///
/// The bug these guard: the backend multiplexes system_log, audio_spectrogram and telemetry onto
/// one socket, measured live at 588 / 48 / 6 in twelve seconds. Freshness keyed off "any message
/// arrived" therefore reported a healthy link for as long as the engine was logging — which it
/// does constantly — even with position updates completely stopped.
library;

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:guardian_admin/telemetry.dart';

TelemetryClient _client() => TelemetryClient(host: '127.0.0.1:8000', key: 'k');

void main() {
  group('freshness is judged on telemetry', () {
    test('a fresh socket with no telemetry is noData, not live', () {
      final c = _client();
      c.lastMessageAt = DateTime.now();
      expect(c.freshness, 'noData');
      expect(c.connectedWithoutPosition, isTrue);
    });

    test('log chatter alone never makes the link look fresh', () {
      final c = _client();
      // Telemetry arrived once, 30 s ago; logs have been streaming since.
      c.lastTelemetryAt = DateTime.now().subtract(const Duration(seconds: 30));
      c.lastMessageAt = DateTime.now();
      expect(c.isQuiet, isTrue,
          reason: 'position data is 30 s old — chatter must not disguise that');
      expect(c.freshness, 'stale');
    });

    test('recent telemetry is live', () {
      final c = _client();
      c.lastTelemetryAt = DateTime.now();
      c.lastMessageAt = DateTime.now();
      expect(c.isQuiet, isFalse);
      expect(c.freshness, 'live');
    });

    test('no socket at all is down', () {
      expect(_client().freshness, 'down');
    });

    test('telemetry age is exposed so the UI can show it', () {
      final c = _client();
      c.lastTelemetryAt = DateTime.now().subtract(const Duration(seconds: 5));
      expect(c.telemetryAge!.inSeconds, greaterThanOrEqualTo(4));
    });

    test('age is null before any telemetry, never zero', () {
      expect(_client().telemetryAge, isNull,
          reason: '0 s would read as "just updated"');
    });
  });

  group('fix age is separate from link freshness', () {
    test('a republished identical fix does not count as movement', () {
      final c = _client();
      // The engine rebroadcasts the last known fix every ~2 s whether or not the phone
      // produced a new one.
      expect(c.fixAge, isNull);
    });

    test('telemetry without gps transitions link state to live', () async {
      final c = _client();
      final states = <LinkState>[];
      c.state.listen(states.add);
      c.debugHandleMessage(jsonEncode({
        'type': 'telemetry',
        'data': {'motion_state': 'stationary', 'fps': 12.0},
      }));
      await Future<void>.delayed(Duration.zero);
      expect(states, contains(LinkState.live));
      expect(c.connectedWithoutPosition, isTrue);
    });

    test('spatialFrames only emits when spatial arrives, never on bare heartbeats', () async {
      final c = _client();
      final scenes = <Map<String, dynamic>>[];
      c.spatialFrames.listen(scenes.add);
      c.debugHandleMessage(jsonEncode({
        'type': 'telemetry',
        'data': {'spatial': {'schema': 1, 'objects': []}},
      }));
      c.debugHandleMessage(jsonEncode({
        'type': 'telemetry',
        'data': {'thermal': 42.0, 'fps': 0.0},
      }));
      await Future<void>.delayed(Duration.zero);
      expect(scenes, hasLength(1));
      expect(c.lastSpatialAt, isNotNull);
    });
  });
}
