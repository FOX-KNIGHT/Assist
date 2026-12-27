/// spatial.dart — the operator's aerial view of what is around the user.
///
/// ADMIN-05.
///
/// This is the core of the admin product, and it is NOT a street map with a dot on it. The map
/// answers "where in the city is she"; this answers "what is around her right now, and which way
/// is it". The two are different questions and only the second is operational.
///
/// Where the data comes from, because it matters for how much to trust the picture:
///
///   phone camera -> YOLO11s -> tracker -> per-object `depth_m` (forward) and `lateral_m`
///   (sideways), in metres, in the USER'S OWN FRAME -> `spatial` block on /ws/telemetry
///
/// So these are real measurements from the existing pipeline, not a simulation and not a second
/// sensor model. No LiDAR is claimed, no SLAM is claimed, and no point cloud is invented.
///
/// The honesty rule this file exists to enforce
/// --------------------------------------------
/// A clean diagram is far more persuasive than a sentence. An operator looking at a tidy aerial
/// scene will assume metre-accurate tracking, so anything the engine could not measure must LOOK
/// unmeasured:
///
///   * `measured`  — real intrinsics, known object height. Drawn as a solid marker at a position.
///   * `assumed`   — real intrinsics, but the object's height was a table fallback. Drawn hollow;
///                   this is the class of number that once turned a toothbrush into an 11-metre
///                   closing hazard.
///   * `relative`  — depth model only. There IS no range, so it is drawn as a bearing wedge on
///                   the rim, never as a point in space.
///
/// And a scene that has stopped updating is greyed out rather than left looking live.
library;

import 'dart:math' as math;

import 'package:flutter/material.dart';

/// How the distance for one object was arrived at. Mirrors `spatial_state.py`.
enum DepthKind { measured, assumed, relative }

DepthKind _kindFrom(String? s) {
  switch (s) {
    case 'measured':
      return DepthKind.measured;
    case 'assumed':
      return DepthKind.assumed;
    default:
      return DepthKind.relative;
  }
}

/// One thing near the user.
class SpatialObject {
  SpatialObject({
    required this.id,
    required this.objectClass,
    required this.depthKind,
    required this.threatLevel,
    this.bearingDeg,
    this.relativeX,
    this.relativeZ,
    this.distanceM,
    this.closingSpeed,
    this.confidence = 0,
    this.personName,
  });

  final int? id;
  final String objectClass;
  final DepthKind depthKind;
  final int threatLevel;
  final double? bearingDeg;
  final double? relativeX;
  final double? relativeZ;
  final double? distanceM;
  final double? closingSpeed;
  final double confidence;
  final String? personName;

  /// Whether this object has a real position, as opposed to only a direction.
  bool get hasPosition => relativeX != null && relativeZ != null;

  /// Whether the distance shown should be treated as a measurement.
  bool get distanceIsTrustworthy => depthKind == DepthKind.measured;

  String get displayName => personName ?? objectClass;

  static double? _num(dynamic v) => v is num ? v.toDouble() : null;

  static SpatialObject fromJson(Map<String, dynamic> j) => SpatialObject(
        id: j['object_id'] is num ? (j['object_id'] as num).toInt() : null,
        objectClass: (j['object_class'] as String?) ?? 'unknown',
        depthKind: _kindFrom(j['depth_confidence'] as String?),
        threatLevel: j['threat_level'] is num ? (j['threat_level'] as num).toInt() : 0,
        bearingDeg: _num(j['bearing_deg']),
        relativeX: _num(j['relative_x_m']),
        relativeZ: _num(j['relative_z_m']),
        distanceM: _num(j['distance_m']),
        closingSpeed: _num(j['closing_speed_mps']),
        confidence: _num(j['confidence']) ?? 0,
        personName: j['person_name'] as String?,
      );
}

/// The whole scene at one instant.
class SpatialScene {
  SpatialScene({
    required this.objects,
    this.schema = 0,
    this.sessionId,
    this.frameId,
    this.ageMs,
    this.objectTtlMs = 1500,
    this.headingDeg,
    this.headingSource,
    this.navigationActive = false,
    this.assistantState,
    this.receivedAt,
  });

  final List<SpatialObject> objects;
  final int schema;
  final String? sessionId;
  final int? frameId;
  final double? ageMs;
  final double objectTtlMs;

  /// Null when the device did not report orientation. **Never defaulted** — an invented heading
  /// rotates the entire scene and is the most misleading thing this view could do.
  final double? headingDeg;
  final String? headingSource;

  final bool navigationActive;
  final String? assistantState;
  final DateTime? receivedAt;

  static const int supportedSchema = 1;

  /// Whether this client understands the payload. A newer engine must not be half-drawn.
  bool get schemaSupported => schema <= supportedSchema && schema > 0;

  bool get hasHeading => headingDeg != null;

  /// Stale once the scene age (engine capture age + elapsed since receipt) exceeds TTL.
  bool staleAt(DateTime now) {
    if (receivedAt == null) return true;
    final elapsedMs = now.difference(receivedAt!).inMilliseconds + (ageMs ?? 0.0);
    return elapsedMs > objectTtlMs;
  }

  static SpatialScene? fromTelemetry(Map<String, dynamic> data, {DateTime? now}) {
    final raw = data['spatial'];
    if (raw is! Map<String, dynamic>) return null;
    final objs = (raw['objects'] as List?) ?? const [];
    final user = (raw['user'] as Map<String, dynamic>?) ?? const {};
    return SpatialScene(
      schema: raw['schema'] is num ? (raw['schema'] as num).toInt() : 0,
      sessionId: raw['session_id'] as String?,
      frameId: raw['source_frame_id'] is num ? (raw['source_frame_id'] as num).toInt() : null,
      ageMs: SpatialObject._num(raw['age_ms']),
      objectTtlMs: SpatialObject._num(raw['object_ttl_ms']) ?? 1500,
      headingDeg: SpatialObject._num(user['heading_deg']),
      headingSource: user['heading_source'] as String?,
      navigationActive: user['navigation_active'] == true,
      assistantState: user['assistant_state'] as String?,
      objects: [
        for (final o in objs)
          if (o is Map<String, dynamic>) SpatialObject.fromJson(o),
      ],
      receivedAt: now ?? DateTime.now(),
    );
  }
}

/// Threat colours, shared with nothing else on purpose — these are operational severities, not
/// the app's accent palette.
const Map<int, Color> kThreatColour = {
  0: Color(0xFF4FA3D1),
  1: Color(0xFF4FA3D1),
  2: Color(0xFFE0A32E),
  3: Color(0xFFD3452F),
};

/// Paints the aerial scene: the user at the bottom centre, looking up the screen.
///
/// Deliberately a `CustomPainter` over a 3D engine. The data is a set of bearings and ranges on a
/// ground plane — there is no third dimension being measured, and rendering it in a perspective
/// engine would imply one. The perspective compression below is a VIEW choice, not a claim about
/// elevation.
class AerialScenePainter extends CustomPainter {
  AerialScenePainter({
    required this.scene,
    required this.stale,
    this.maxRangeM = 10.0,
  });

  final SpatialScene? scene;
  final bool stale;
  final double maxRangeM;

  @override
  void paint(Canvas canvas, Size size) {
    final origin = Offset(size.width / 2, size.height * 0.88);
    final usable = size.height * 0.80;
    final opacity = stale ? 0.35 : 1.0;

    _paintGrid(canvas, size, origin, usable, opacity);
    _paintCorridor(canvas, origin, usable, opacity);

    final s = scene;
    if (s != null && s.schemaSupported) {
      for (final o in s.objects) {
        if (o.hasPosition) {
          _paintPositioned(canvas, size, origin, usable, o, opacity);
        } else if (o.bearingDeg != null) {
          _paintBearingOnly(canvas, size, origin, usable, o, opacity);
        }
      }
    }
    _paintUser(canvas, origin, opacity);
  }

  double _rangeToPx(double m, double usable) =>
      (m.clamp(0.0, maxRangeM) / maxRangeM) * usable;

  void _paintGrid(Canvas c, Size size, Offset o, double usable, double op) {
    final p = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1
      ..color = Colors.white.withValues(alpha: 0.10 * op);
    for (final m in [2.5, 5.0, 7.5, 10.0]) {
      c.drawCircle(o, _rangeToPx(m, usable), p);
      final tp = TextPainter(
        text: TextSpan(
          text: '${m.toStringAsFixed(0)}m',
          style: TextStyle(
              fontSize: 9, color: Colors.white.withValues(alpha: 0.30 * op)),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      tp.paint(c, Offset(o.dx + 4, o.dy - _rangeToPx(m, usable) - 12));
    }
  }

  /// The walking corridor — roughly a shoulder's width either side, the same band
  /// `speech_composer` treats as "in the path".
  void _paintCorridor(Canvas c, Offset o, double usable, double op) {
    final half = _rangeToPx(0.9, usable) * 0.5;
    final path = Path()
      ..moveTo(o.dx - half * 0.35, o.dy)
      ..lineTo(o.dx - half, o.dy - usable)
      ..lineTo(o.dx + half, o.dy - usable)
      ..lineTo(o.dx + half * 0.35, o.dy);
    c.drawPath(
      path,
      Paint()..color = Colors.white.withValues(alpha: 0.05 * op),
    );
  }

  void _paintPositioned(
      Canvas c, Size size, Offset o, double usable, SpatialObject obj, double op) {
    final dist = obj.distanceM ?? math.sqrt(obj.relativeX! * obj.relativeX! + obj.relativeZ! * obj.relativeZ!);
    final clamped = dist > maxRangeM;
    final r = _rangeToPx(dist, usable);
    final bearing = obj.bearingDeg ?? (math.atan2(obj.relativeX!, obj.relativeZ!) * 180.0 / math.pi);
    final theta = bearing * math.pi / 180.0;
    final pos = Offset(o.dx + r * math.sin(theta), o.dy - r * math.cos(theta));
    final colour =
        (kThreatColour[obj.threatLevel] ?? kThreatColour[0]!).withValues(alpha: op);

    if (obj.distanceIsTrustworthy) {
      c.drawCircle(pos, 7, Paint()..color = colour);
    } else {
      c.drawCircle(
        pos,
        7,
        Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = 2
          ..color = colour,
      );
    }
    if (clamped) {
      c.drawCircle(
        pos,
        10.5,
        Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = 1.2
          ..color = colour.withValues(alpha: 0.55 * op),
      );
    }

    if ((obj.closingSpeed ?? 0) > 0.3) {
      // Radial closing tail pointing toward the user origin.
      final back = Offset(pos.dx - 12 * math.sin(theta), pos.dy + 12 * math.cos(theta));
      c.drawLine(pos, back, Paint()..color = colour..strokeWidth = 2);
    }

    final distText = dist.isFinite ? '${dist.toStringAsFixed(1)}m' : '?m';
    final prefix = obj.distanceIsTrustworthy ? '' : '~';
    final suffix = clamped ? '+' : '';
    _text(c, '${obj.displayName} $prefix$distText$suffix', pos + const Offset(10, -6), size, op);
  }

  /// No range exists for this object, so it is drawn on the rim as a direction. Placing it at a
  /// made-up distance would be the fabrication this whole file guards against.
  void _paintBearingOnly(
      Canvas c, Size size, Offset o, double usable, SpatialObject obj, double op) {
    final theta = (obj.bearingDeg ?? 0) * math.pi / 180.0;
    final r = usable * 0.97;
    final colour =
        (kThreatColour[obj.threatLevel] ?? kThreatColour[0]!).withValues(alpha: 0.7 * op);
    final centre = Offset(o.dx + r * math.sin(theta), o.dy - r * math.cos(theta));
    c.drawArc(
      Rect.fromCircle(center: o, radius: r),
      -math.pi / 2 + theta - 0.10,
      0.20,
      false,
      Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = 5
        ..color = colour,
    );
    _text(c, '${obj.displayName} · direction only', centre + const Offset(8, -4), size, op);
  }

  void _paintUser(Canvas c, Offset o, double op) {
    final p = Paint()..color = Colors.white.withValues(alpha: 0.92 * op);
    final path = Path()
      ..moveTo(o.dx, o.dy - 11)
      ..lineTo(o.dx - 8, o.dy + 7)
      ..lineTo(o.dx + 8, o.dy + 7)
      ..close();
    c.drawPath(path, p);
  }

  void _text(Canvas c, String s, Offset at, Size size, double op) {
    final tp = TextPainter(
      text: TextSpan(
        text: s,
        style: TextStyle(
            fontSize: 10, color: Colors.white.withValues(alpha: 0.80 * op)),
      ),
      textDirection: TextDirection.ltr,
    )..layout();
    final dx = at.dx.clamp(4.0, math.max(4.0, size.width - tp.width - 4.0)).toDouble();
    final dy = at.dy.clamp(4.0, math.max(4.0, size.height - tp.height - 4.0)).toDouble();
    tp.paint(c, Offset(dx, dy));
  }

  @override
  bool shouldRepaint(covariant AerialScenePainter old) =>
      old.scene != scene || old.stale != stale || old.maxRangeM != maxRangeM;
}
