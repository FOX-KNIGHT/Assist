import 'package:flutter_test/flutter_test.dart';

import 'package:blind_sensor_bridge/main.dart';

void main() {
  testWidgets('states the pre-session condition explicitly rather than showing an empty screen',
      (tester) async {
    await tester.pumpWidget(const BlindSensorBridgeApp());
    await tester.pump();

    // The guarantee this test has always defended: with no session header built, the operator is
    // TOLD so, and is given the control that fixes it.
    //
    // It used to assert on a 'NO SESSION HEADER' banner. That banner is gone — the redesign
    // replaced a technical card with a plain-language verdict plus a readiness checklist — so the
    // assertions are re-pointed at the same guarantee in its new form rather than deleted. The
    // requirement did not change; only where it is rendered did.
    expect(find.text('Ready to start'), findsOneWidget);
    expect(find.textContaining('Tap Start'), findsOneWidget);

    // The checklist must name the session as not yet established, not omit it.
    expect(find.text('Session'), findsOneWidget);

    // And the action that starts one must be present. (Permissions are unknown in a bare test
    // harness, so the primary button may legitimately read either way; both are real controls.)
    final start = find.text('Start capture');
    final grant = find.text('Grant permissions');
    expect(start.evaluate().length + grant.evaluate().length, 1,
        reason: 'exactly one primary action, and it must be a real one');
  });
}
