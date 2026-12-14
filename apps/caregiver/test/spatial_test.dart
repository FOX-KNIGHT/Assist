// ADMIN-05/06: the operator's scene must not claim more than the engine measured, and a
// refused instruction must be visible as a refusal.
import 'dart:convert';

import 'package:guardian_admin/guidance.dart';
import 'package:guardian_admin/spatial.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

Map<String, dynamic> telemetry({
  List<Map<String, dynamic>>? objects,
  Map<String, dynamic>? user,
  int schema = 1,
}) =>
    {
      'spatial': {
        'schema': schema,
        'session_id': 'sess-1',
        'source_frame_id': 4812,
        'age_ms': 120.0,
        'object_ttl_ms': 1500.0,
        'user': user ?? {'heading_deg': null, 'heading_source': null},
        'objects': objects ?? const [],
      }
    };

Map<String, dynamic> obj({
  int id = 1,
  String cls = 'car',
  String depth = 'measured',
  int threat = 2,
  double? bearing = 20.0,
  double? x = 1.0,
  double? z = 3.0,
  double? dist = 3.16,
}) =>
    {
      'object_id': id,
      'object_class': cls,
      'depth_confidence': depth,
      'threat_level': threat,
      'bearing_deg': bearing,
      'relative_x_m': x,
      'relative_z_m': z,
      'distance_m': dist,
      'confidence': 0.9,
    };

void main() {
  group('scene parsing', () {
    test('objects and provenance survive the trip', () {
      final s = SpatialScene.fromTelemetry(telemetry(objects: [obj()]))!;
      expect(s.objects, hasLength(1));
      expect(s.objects.first.objectClass, 'car');
      expect(s.objects.first.depthKind, DepthKind.measured);
      expect(s.sessionId, 'sess-1');
      expect(s.frameId, 4812);
    });

    test('telemetry with no spatial block yields no scene, not an empty one', () {
      expect(SpatialScene.fromTelemetry({'fps': 30}), isNull);
    });

    test('an empty scene is empty rather than absent', () {
      final s = SpatialScene.fromTelemetry(telemetry(objects: []))!;
      expect(s.objects, isEmpty);
    });

    test('a newer schema is refused rather than half-drawn', () {
      final s = SpatialScene.fromTelemetry(telemetry(schema: 99))!;
      expect(s.schemaSupported, isFalse);
    });
  });

  group('it does not invent geometry', () {
    test('a relative-depth object has a direction and no position', () {
      final s = SpatialScene.fromTelemetry(telemetry(objects: [
        obj(depth: 'relative', x: null, z: null, dist: null, bearing: -30.0)
      ]))!;
      final o = s.objects.first;
      expect(o.hasPosition, isFalse);
      expect(o.distanceM, isNull);
      expect(o.bearingDeg, -30.0, reason: 'the direction IS real');
      expect(o.distanceIsTrustworthy, isFalse);
    });

    test('an assumed-height distance is shown but not trusted', () {
      final s = SpatialScene.fromTelemetry(telemetry(objects: [obj(depth: 'assumed')]))!;
      expect(s.objects.first.distanceM, isNotNull);
      expect(s.objects.first.distanceIsTrustworthy, isFalse,
          reason: 'the class of number that turned a toothbrush into an 11 m hazard');
    });

    test('no heading means no heading, not north', () {
      final s = SpatialScene.fromTelemetry(telemetry())!;
      expect(s.headingDeg, isNull);
      expect(s.hasHeading, isFalse);
    });

    test('a real heading is carried with its source', () {
      final s = SpatialScene.fromTelemetry(
          telemetry(user: {'heading_deg': 91.5, 'heading_source': 'device'}))!;
      expect(s.headingDeg, 91.5);
      expect(s.headingSource, 'device');
    });
  });

  group('freshness', () {
    test('a scene older than its ttl is stale', () {
      final s = SpatialScene.fromTelemetry(telemetry(),
          now: DateTime.now().subtract(const Duration(seconds: 5)))!;
      expect(s.staleAt(DateTime.now()), isTrue);
    });

    test('a just-received scene is live', () {
      final s = SpatialScene.fromTelemetry(telemetry(), now: DateTime.now())!;
      expect(s.staleAt(DateTime.now()), isFalse);
    });
  });

  group('aerial view renders', () {
    testWidgets('a full scene paints without overflowing', (tester) async {
      final scene = SpatialScene.fromTelemetry(telemetry(objects: [
        obj(id: 1, cls: 'car', threat: 3),
        obj(id: 2, cls: 'person', threat: 1, x: -1.5, z: 5.0, dist: 5.2, bearing: -16.0),
        obj(id: 3, cls: 'obstacle', depth: 'relative', x: null, z: null, dist: null),
      ]));
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 320,
            height: 420,
            child: CustomPaint(painter: AerialScenePainter(scene: scene, stale: false)),
          ),
        ),
      ));
      expect(tester.takeException(), isNull);
    });

    testWidgets('an empty scene still paints the grid and the user', (tester) async {
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: CustomPaint(
                painter: AerialScenePainter(
                    scene: SpatialScene.fromTelemetry(telemetry()), stale: false)),
          ),
        ),
      ));
      expect(tester.takeException(), isNull);
    });

    testWidgets('a null scene does not crash the panel', (tester) async {
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 200,
            height: 200,
            child: CustomPaint(painter: AerialScenePainter(scene: null, stale: true)),
          ),
        ),
      ));
      expect(tester.takeException(), isNull);
    });
  });

  group('guidance client', () {
    GuidanceClient clientReturning(int status, Object body) => GuidanceClient(
          host: '10.0.0.1:8000',
          key: 'k',
          send: (u, h, b) async => http.Response(
              body is String ? body : jsonEncode(body), status),
        );

    test('an accepted command reports delivered', () async {
      final c = clientReturning(200, {'outcome': 'accepted', 'command_id': 'x'});
      final r = await c.send(GuidanceType.stop);
      expect(r.outcome, GuidanceOutcome.accepted);
      expect(outcomeLabel(r.outcome), 'Delivered');
    });

    test('a safety override is surfaced as an override, not an error', () async {
      final c = clientReturning(200, {
        'outcome': 'safety_override',
        'command_id': 'x',
        'reason': 'car 1.2 m to the right',
        'blocked_by': {'label': 'car', 'depth_m': 1.2}
      });
      final r = await c.send(GuidanceType.turnRight);
      expect(r.wasOverridden, isTrue);
      expect(outcomeLabel(r.outcome), 'Overridden by on-device safety');
      expect(r.blockedBy!['label'], 'car');
    });

    test('a transport failure never throws into the UI', () async {
      final c = GuidanceClient(
          host: 'h', key: 'k', send: (u, h, b) async => throw Exception('no route'));
      final r = await c.send(GuidanceType.stop);
      expect(r.outcome, GuidanceOutcome.error,
          reason: 'the operator must see it did NOT land, not a crashed panel');
    });

    test('a non-200 is an error, not a silent success', () async {
      final r = await clientReturning(503, '{}').send(GuidanceType.stop);
      expect(r.outcome, GuidanceOutcome.error);
    });

    test('a malformed reply is an error', () async {
      final r = await clientReturning(200, '[1,2,3]').send(GuidanceType.stop);
      expect(r.outcome, GuidanceOutcome.error);
    });

    test('command ids are unique so a retry cannot double-speak', () {
      final c = clientReturning(200, {});
      expect(c.nextCommandId(), isNot(c.nextCommandId()));
    });

    test('the wire vocabulary matches the engine', () {
      expect(GuidanceType.turnLeft.wire, 'TURN_LEFT');
      expect(GuidanceType.moveForward.wire, 'MOVE_FORWARD');
      expect(GuidanceType.cancel.wire, 'CANCEL');
    });

    test('there is no free-text command', () {
      // The enum IS the vocabulary; adding a text field would reopen the hole this closes.
      expect(GuidanceType.values, hasLength(6));
    });
  });
}
