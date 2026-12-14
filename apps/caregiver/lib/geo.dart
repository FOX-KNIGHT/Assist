/// geo.dart — geographic helpers that must stay honest about scale.
///
/// The accuracy circle is the one element on this map that carries a claim about the real world,
/// so it cannot be drawn in pixels. `CircleLayer` in maplibre takes a PIXEL radius, which looks
/// right at one zoom level and lies at every other — a 100 m fix would shrink to a dot as the
/// operator zoomed out, exactly when they most need to see how uncertain it is. So the circle is
/// built as a real polygon in geographic coordinates and scales with the map, like the ground it
/// is describing.
library;

import 'dart:math' as math;

import 'package:maplibre/maplibre.dart';

/// Mean Earth radius, metres. Good to ~0.5% anywhere, far inside a GNSS fix's own error.
const _earthRadiusM = 6371008.8;

/// A closed ring approximating a circle of [radiusM] metres around [centre].
///
/// [segments] trades smoothness for vertices; 48 is visually round at city zoom and still
/// trivial to re-emit on every fix.
///
/// The longitude step is divided by cos(latitude) because a degree of longitude shrinks toward
/// the poles. Omitting that draws an ellipse that is too narrow, and the error grows with
/// latitude — invisible in testing near the equator, obvious in Europe.
List<Geographic> circleRing(Geographic centre, double radiusM, {int segments = 48}) {
  final latRad = centre.lat * math.pi / 180.0;
  final dLat = (radiusM / _earthRadiusM) * 180.0 / math.pi;
  final cosLat = math.cos(latRad);
  // At the poles cos(lat) approaches zero and the longitude step explodes. Clamp rather than
  // divide by ~0: a circle drawn at the pole is a degenerate case, not a crash.
  final dLon = dLat / (cosLat.abs() < 1e-6 ? 1e-6 : cosLat);

  return [
    for (var i = 0; i <= segments; i++)
      () {
        final theta = 2 * math.pi * i / segments;
        return Geographic(
          lon: centre.lon + dLon * math.cos(theta),
          lat: centre.lat + dLat * math.sin(theta),
        );
      }(),
  ];
}
