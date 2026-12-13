/// Tests for the readiness model behind the startup experience.
///
/// The point of these is one requirement: the checklist must be derived from real native status
/// and nothing else. A startup screen that advances on a timer looks identical to one that
/// advances on truth, right up until the moment it lies about a subsystem that failed.
library;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:blind_sensor_bridge/ui.dart';

BridgeStatus _st(Map<String, dynamic> raw,
        {String? error, List<String> missing = const []}) =>
    BridgeStatus(raw, error: error, missingPermissions: missing);

void main() {
  group('SystemState', () {
    test('idle before capture starts', () {
      expect(_st({'running': false}).state, SystemState.idle);
    });

    test('permissions outrank everything except an error', () {
      final s = _st({'running': true, 'headerSent': true, 'clientConnected': true},
          missing: ['android.permission.CAMERA']);
      expect(s.state, SystemState.permissions);
    });

    test('an error outranks permissions', () {
      final s = _st({'running': true}, error: 'boom', missing: ['x']);
      expect(s.state, SystemState.error);
      expect(s.subhead, 'boom', reason: 'the real failure must be shown, not a generic message');
    });

    test('starting while the session header is not yet on the wire', () {
      expect(_st({'running': true, 'headerSent': false}).state, SystemState.starting);
    });

    test('capturing with no laptop attached is degraded, not active', () {
      final s = _st({'running': true, 'headerSent': true, 'clientConnected': false});
      expect(s.state, SystemState.degraded);
      expect(s.headline, 'Waiting for laptop');
    });

    test('dropped critical packets degrade even a fully connected session', () {
      final s = _st({
        'running': true,
        'headerSent': true,
        'clientConnected': true,
        'droppedCritical': 3,
      });
      expect(s.state, SystemState.degraded,
          reason: 'a dropped un-droppable packet means the pipeline is broken');
    });

    test('active only when running, header sent, client connected and nothing dropped', () {
      final s = _st({
        'running': true,
        'headerSent': true,
        'clientConnected': true,
        'droppedCritical': 0,
      });
      expect(s.state, SystemState.active);
      expect(s.colour, kOk);
    });
  });

  group('startup checklist', () {
    test('idle shows guidance audio as genuinely available', () {
      // AUDIO-12 decoupled the audio port from the capture session, so this is the one subsystem
      // that can honestly be READY before Start is pressed.
      final checks = _st({'running': false, 'guidanceAudioRunning': true}).checks;
      final audio = checks.firstWhere((c) => c.label == 'Guidance audio');
      expect(audio.state, Readiness.ready);
    });

    test('idle does not claim the camera is ready', () {
      final checks = _st({'running': false, 'guidanceAudioRunning': true}).checks;
      expect(checks.firstWhere((c) => c.label == 'Camera').state, Readiness.pending);
    });

    test('subsystems report connecting until their native stats appear', () {
      final checks = _st({'running': true, 'camera': {}, 'imu': {}}).checks;
      expect(checks.firstWhere((c) => c.label == 'Camera').state, Readiness.connecting);
      expect(checks.firstWhere((c) => c.label == 'Sensors').state, Readiness.connecting);
    });

    test('a subsystem becomes ready when the native side reports it', () {
      final checks = _st({
        'running': true,
        'camera': {'frames': 12},
        'imu': {'batches': 4},
      }).checks;
      expect(checks.firstWhere((c) => c.label == 'Camera').state, Readiness.ready);
      expect(checks.firstWhere((c) => c.label == 'Sensors').state, Readiness.ready);
    });

    test('an unbound audio port is a FAILURE during capture, not merely pending', () {
      final checks = _st({'running': true, 'guidanceAudioRunning': false}).checks;
      final audio = checks.firstWhere((c) => c.label == 'Guidance audio');
      expect(audio.state, Readiness.failed,
          reason: 'the user would lose every spoken warning and cannot see why');
    });

    test('derived intrinsics are surfaced rather than silently accepted', () {
      final checks = _st({
        'running': true,
        'headerSent': true,
        'intrinsicsAvailable': true,
        'intrinsicsDerived': true,
      }).checks;
      expect(checks.firstWhere((c) => c.label == 'Session').detail, 'derived intrinsics');
    });
  });

  group('honesty', () {
    test('battery is absent rather than zero when unreported', () {
      expect(_st({'running': true}).batteryPct, isNull,
          reason: '0% and "not reported" must never look the same');
    });

    test('battery is read when the device-state packet has arrived', () {
      final s = _st({
        'running': true,
        'deviceState': {'batteryPct': 61.0},
      });
      expect(s.batteryPct, 61.0);
    });

    test('warnings from the session header are surfaced verbatim', () {
      final s = _st({
        'running': true,
        'warnings': ['camera timestamps are not in the sensor clock domain'],
      });
      expect(s.warnings.single, contains('clock domain'));
    });
  });
}
