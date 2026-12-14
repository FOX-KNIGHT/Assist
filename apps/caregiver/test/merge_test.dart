// ADMIN-07: heartbeat-only telemetry fields must survive the next frame message.
//
// The engine publishes telemetry from two places on two clocks, carrying different keys:
//
//   ~13-30 fps  frame path   fps, latency, gps, motion_state, battery, ...
//   0.5 Hz      heartbeat    gyro, thermal, ai_confidence, ambient_light, variance,
//                            privacy_mode, phone_bridge_stalled, latitude, longitude
//
// NINE fields are heartbeat-only. Replacing the whole vitals map on every message meant each of
// them appeared for a fraction of a second every two seconds and was blank the rest of the time —
// measured live as `gyro: null` in essentially every sampled message, with the gyro panel
// flickering between populated and absent.
//
// Same defect ADMIN-02 recorded for `battery`, on a different set of fields. Fixed once, not nine
// times — but merging is only honest with a per-field age, which is what the second group pins.
import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:guardian_admin/telemetry.dart';

/// Drives `_onMessage` the way the socket does, without a socket.
void feed(TelemetryClient c, Map<String, dynamic> data) {
  c.debugHandleMessage(jsonEncode({'type': 'telemetry', 'data': data}));
}

/// One heartbeat message: carries the slow fields.
Map<String, dynamic> heartbeat() => {
      'gyro': {'freshness': 'GOOD', 'x': 0.01, 'y': -0.02, 'z': 0.5, 'age_ms': 12},
      'thermal': 41.0,
      'ai_confidence': 0.93,
      'ambient_light': 120.0,
      'variance': 0.004,
      'privacy_mode': false,
      'phone_bridge_stalled': false,
      'fps': 12,
    };

/// One frame message: fast fields only, and NO gyro/thermal/etc.
Map<String, dynamic> frame({int fps = 27}) => {
      'fps': fps,
      'latency': 31,
      'motion_state': {'state': 'walking'},
      'gps': {'latitude': 20.25, 'longitude': 85.80, 'accuracy_m': 100.0},
    };

void main() {
  late TelemetryClient c;

  setUp(() => c = TelemetryClient(host: '10.0.0.1:8000', key: 'k'));
  tearDown(() => c.dispose());

  group('heartbeat fields survive frame messages', () {
    test('gyro is not wiped by the very next frame message', () async {
      final seen = <Map<String, dynamic>>[];
      c.vitals.listen(seen.add);

      feed(c, heartbeat());
      feed(c, frame());
      await Future<void>.delayed(Duration.zero);

      expect(seen.last['gyro'], isNotNull,
          reason: 'this is the reported bug: gyro null in almost every message');
      expect((seen.last['gyro'] as Map)['freshness'], 'GOOD');
    });

    test('every heartbeat-only field survives', () async {
      final seen = <Map<String, dynamic>>[];
      c.vitals.listen(seen.add);

      feed(c, heartbeat());
      for (var i = 0; i < 25; i++) {
        feed(c, frame(fps: 20 + i));
      }
      await Future<void>.delayed(Duration.zero);

      for (final k in const [
        'gyro', 'thermal', 'ai_confidence', 'ambient_light',
        'variance', 'privacy_mode', 'phone_bridge_stalled',
      ]) {
        expect(seen.last.containsKey(k), isTrue, reason: '$k was wiped');
      }
    });

    test('fast fields still update on every frame', () async {
      final seen = <Map<String, dynamic>>[];
      c.vitals.listen(seen.add);

      feed(c, heartbeat());
      feed(c, frame(fps: 29));
      await Future<void>.delayed(Duration.zero);

      expect(seen.last['fps'], 29, reason: 'merging must not freeze the live fields');
      expect(seen.last['latency'], 31);
    });

    test('a newer heartbeat replaces the older value', () async {
      final seen = <Map<String, dynamic>>[];
      c.vitals.listen(seen.add);

      feed(c, heartbeat());
      feed(c, {...heartbeat(), 'thermal': 55.0});
      await Future<void>.delayed(Duration.zero);

      expect(seen.last['thermal'], 55.0);
    });

    test('the emitted map is a copy, so a listener cannot mutate the merge', () async {
      final seen = <Map<String, dynamic>>[];
      c.vitals.listen(seen.add);

      feed(c, heartbeat());
      await Future<void>.delayed(Duration.zero);
      seen.last['thermal'] = 999.0;

      feed(c, frame());
      await Future<void>.delayed(Duration.zero);
      expect(seen.last['thermal'], 41.0);
    });
  });

  group('merging stays honest about age', () {
    test('a retained field reports how long since it actually arrived', () async {
      feed(c, heartbeat());
      feed(c, frame());
      // gyro was NOT in the frame message, so its age is measured from the heartbeat.
      expect(c.fieldAge('gyro'), isNotNull);
      expect(c.fieldAge('gyro')!.inSeconds, lessThan(2));
    });

    test('a field that never arrived has no age and counts as stale', () {
      expect(c.fieldAge('gyro'), isNull);
      expect(c.fieldIsStale('gyro'), isTrue,
          reason: 'never-arrived must not read as fresh');
    });

    test('a fast field keeps a fresh age while a slow one ages', () async {
      feed(c, heartbeat());
      feed(c, frame());
      final fpsAge = c.fieldAge('fps')!;
      final gyroAge = c.fieldAge('gyro')!;
      expect(fpsAge <= gyroAge, isTrue);
    });

    test('the stale threshold is longer than the heartbeat interval', () {
      expect(TelemetryClient.heartbeatFieldStale.inSeconds, greaterThan(2),
          reason: 'a single missed beat is jitter, not a fault');
    });

    test('an explicit threshold is honoured', () async {
      feed(c, heartbeat());
      // A real delay, not a zero-duration boundary: `age > Duration.zero` is false when the
      // arrival and the check land in the same microsecond, which says nothing about the logic.
      await Future<void>.delayed(const Duration(milliseconds: 8));
      expect(c.fieldIsStale('gyro', threshold: const Duration(milliseconds: 1)), isTrue);
      expect(c.fieldIsStale('gyro', threshold: const Duration(minutes: 1)), isFalse);
    });
  });

  group('position freshness is unaffected', () {
    test('a fix still comes from the message that carried it', () async {
      final fixes = <Fix>[];
      c.fixes.listen(fixes.add);
      feed(c, frame());
      await Future<void>.delayed(Duration.zero);
      expect(fixes, hasLength(1));
      expect(fixes.first.lat, 20.25);
    });

    test('a frame with no gps does not re-emit a retained one', () async {
      final fixes = <Fix>[];
      c.fixes.listen(fixes.add);
      feed(c, frame());
      feed(c, heartbeat()); // no gps key
      await Future<void>.delayed(Duration.zero);
      expect(fixes, hasLength(1),
          reason: 'merging must not manufacture position updates that never happened');
    });
  });
}
