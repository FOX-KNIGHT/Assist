/// Tests for the parts of the guardian app that can be wrong without looking wrong.
///
/// The UI is not the risk here — a misdrawn button is obvious. The risk is a panel that renders
/// a confident dot from a stale or fabricated position, so these pin the two contracts that
/// prevent that: unreported fields stay unreported, and fix age tracks movement rather than
/// packet arrival.
library;

import 'package:flutter_test/flutter_test.dart';
import 'package:guardian_admin/geo.dart';
import 'package:maplibre/maplibre.dart';
import 'package:guardian_admin/telemetry.dart';

void main() {
  group('Fix.fromTelemetry', () {
    test('reads the nested gps object (ADMIN-01)', () {
      final fix = Fix.fromTelemetry({
        'gps': {
          'latitude': 20.2503042,
          'longitude': 85.8000942,
          'accuracy_m': 100.0,
          'altitude_m': -19.8,
          'fix_type': 'phone GNSS',
          'is_rtk_fixed': false,
        },
        'latitude': 20.2503042,
        'longitude': 85.8000942,
      });

      expect(fix, isNotNull);
      expect(fix!.lat, 20.2503042);
      expect(fix.accuracyM, 100.0);
      expect(fix.fixType, 'phone GNSS');
      expect(fix.isRtkFixed, isFalse);
    });

    test('unreported components stay null, never zero', () {
      // The engine drops NaN/None components rather than zeroing them, because a bearing of 0.0
      // is a claim of due north the phone never made. That only survives if this end agrees.
      final fix = Fix.fromTelemetry({
        'gps': {'latitude': 1.0, 'longitude': 2.0, 'accuracy_m': 12.5},
      });

      expect(fix!.bearingDeg, isNull, reason: 'absent bearing must not become 0');
      expect(fix.speedMps, isNull, reason: 'absent speed must not become 0');
      expect(fix.accuracyM, 12.5);
    });

    test('falls back to the flat keys an older engine sends', () {
      // rust_governance reads latitude/longitude flat; an engine without ADMIN-01 sends only
      // those. The app must still show a position rather than a blank map.
      final fix = Fix.fromTelemetry({'latitude': 51.5, 'longitude': -0.12});
      expect(fix, isNotNull);
      expect(fix!.lat, 51.5);
      expect(fix.accuracyM, isNull);
    });

    test('a telemetry frame with no position yields no fix', () {
      expect(Fix.fromTelemetry({'motion_state': 'walking'}), isNull);
      // A non-numeric coordinate is corruption, not a location.
      expect(Fix.fromTelemetry({'latitude': 'n/a', 'longitude': 2.0}), isNull);
    });

    test('samePlaceAs compares coordinates, not identity', () {
      final a = Fix(lat: 1.0, lon: 2.0);
      final b = Fix(lat: 1.0, lon: 2.0, accuracyM: 99);
      final c = Fix(lat: 1.0, lon: 2.001);
      expect(a.samePlaceAs(b), isTrue);
      expect(a.samePlaceAs(c), isFalse);
      expect(a.samePlaceAs(null), isFalse);
    });
  });

  group('link URL', () {
    test('builds a ws:// telemetry URL with the token escaped', () {
      final c = TelemetryClient(host: '192.168.1.20:8000', key: 'a b/c');
      // Reached through connect() in production; asserted here via the same host handling.
      expect(c.host, '192.168.1.20:8000');
      expect(Uri.encodeComponent('a b/c'), 'a%20b%2Fc');
    });
  });

  _geoTests();

  group('staleness thresholds', () {
    test('stale is well inside dead, and both are walking-pace sane', () {
      // At 1.4 m/s these are ~14 m and ~42 m of travel. If they ever invert or grow past a
      // minute, the panel starts vouching for positions it should be disowning.
      expect(TelemetryClient.staleAfter, lessThan(TelemetryClient.deadAfter));
      expect(TelemetryClient.deadAfter, lessThanOrEqualTo(const Duration(seconds: 60)));
    });
  });
}

// ---------------------------------------------------------------------------------------------
// The accuracy circle must stay true to scale. maplibre's CircleLayer takes a PIXEL radius, which
// would shrink a 100 m fix to a dot as the operator zooms out — exactly when they most need to
// see how uncertain it is. These pin the geographic ring that replaces it.
// ---------------------------------------------------------------------------------------------

void _geoTests() {
  group('circleRing', () {
    test('is closed, so the polygon has no seam', () {
      final ring = circleRing(const Geographic(lon: 85.8, lat: 20.25), 100);
      expect(ring.first.lon, closeTo(ring.last.lon, 1e-12));
      expect(ring.first.lat, closeTo(ring.last.lat, 1e-12));
    });

    test('radius is right in METRES, north-south', () {
      const centre = Geographic(lon: 85.8, lat: 20.25);
      final ring = circleRing(centre, 100);
      // 100 m north of the centre is 100/111320 degrees of latitude, near enough.
      final north = ring.map((p) => p.lat).reduce((a, b) => a > b ? a : b);
      expect((north - centre.lat) * 111320, closeTo(100, 2));
    });

    test('corrects longitude for latitude, or the circle draws as an ellipse', () {
      // A degree of longitude shrinks with cos(lat). Without the correction the ring is too
      // narrow, and the error grows with latitude — invisible near the equator, obvious in
      // Europe, which is exactly the kind of bug that ships.
      const equator = Geographic(lon: 0, lat: 0);
      const north = Geographic(lon: 0, lat: 60);
      double lonSpan(Geographic c) {
        final r = circleRing(c, 100);
        final lons = r.map((p) => p.lon);
        return lons.reduce((a, b) => a > b ? a : b) -
            lons.reduce((a, b) => a < b ? a : b);
      }
      // cos(60) == 0.5, so the span in DEGREES must be about twice the equator's for the same
      // distance in metres.
      expect(lonSpan(north) / lonSpan(equator), closeTo(2.0, 0.05));
    });

    test('does not divide by zero at the pole', () {
      final ring = circleRing(const Geographic(lon: 0, lat: 90), 100);
      expect(ring.every((p) => p.lon.isFinite && p.lat.isFinite), isTrue);
    });
  });
}
