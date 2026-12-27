/// Widget tests for the pieces that failed on a real device while every other check passed.
///
/// Both bugs in the fix-age tile were RENDER failures — a non-uniform border under a
/// borderRadius that silently does not paint, then a Row(stretch) inside a Column that lays out
/// to nothing and blanks the whole panel. `flutter analyze` was clean and 7 unit tests passed
/// through both. Only pumping the widget catches them, which is what these do.
library;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:guardian_admin/guidance.dart';
import 'package:guardian_admin/main.dart';
import 'package:guardian_admin/telemetry.dart';

Future<void> _pump(WidgetTester tester, Widget child) async {
  await tester.pumpWidget(MaterialApp(
    home: Scaffold(
      // A Column gives the tile an UNBOUNDED height, which is the constraint the panel imposes
      // and the one the Row(stretch) bug died under. Testing it inside a fixed-size box would
      // have passed while the real panel stayed blank.
      body: Column(children: [child]),
    ),
  ));
  await tester.pump();
}

void main() {
  group('MetricTile renders', () {
    testWidgets('without a stripe', (tester) async {
      await _pump(tester, const MetricTile(label: 'Accuracy', value: 'n/r'));
      expect(find.text('ACCURACY'), findsOneWidget);
      expect(find.text('n/r'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets('with a severity stripe', (tester) async {
      // The exact configuration that rendered as an empty box on the emulator.
      await _pump(tester, const MetricTile(
        label: 'Fix age', value: '12s', stripe: Color(0xFFE8A33D)));
      expect(find.text('FIX AGE'), findsOneWidget,
          reason: 'the stripe variant must still paint its label');
      expect(find.text('12s'), findsOneWidget,
          reason: 'the stripe variant must still paint its value');
      expect(tester.takeException(), isNull);
    });

    testWidgets('a stripe does not collapse the tile to zero height', (tester) async {
      await _pump(tester, const MetricTile(
        label: 'Fix age', value: '12s', stripe: Color(0xFFE8A33D)));
      final size = tester.getSize(find.byType(MetricTile));
      // A zero-height tile is precisely what blanked the panel: laid out, present in the tree,
      // and invisible. Asserting on find.text alone would NOT have caught it.
      expect(size.height, greaterThan(20));
      expect(size.width, greaterThan(0));
    });

    testWidgets('both variants are the same height so a row of them lines up', (tester) async {
      await tester.pumpWidget(const MaterialApp(
        home: Scaffold(
          body: Row(children: [
            Expanded(child: MetricTile(
              label: 'Fix age', value: '12s', stripe: Color(0xFFE8A33D))),
            Expanded(child: MetricTile(label: 'Accuracy', value: 'n/r')),
          ]),
        ),
      ));
      await tester.pump();
      final tiles = tester.widgetList(find.byType(MetricTile)).toList();
      expect(tiles.length, 2);
      final a = tester.getSize(find.byType(MetricTile).first);
      final b = tester.getSize(find.byType(MetricTile).last);
      expect(a.height, b.height);
      expect(tester.takeException(), isNull);
    });
  });

  group('SetupScreen', () {
    testWidgets('tells the operator where the engine actually is', (tester) async {
      await tester.pumpWidget(MaterialApp(
        home: SetupScreen(initialHost: '', onSubmit: (_, __) async {}),
      ));
      await tester.pump();
      expect(find.text(kAppName), findsOneWidget);
      // The emulator gotcha cost real debugging time; it belongs in the UI, not in tribal
      // knowledge.
      expect(find.textContaining('10.0.2.2'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets('refuses to submit an empty form', (tester) async {
      var submitted = false;
      await tester.pumpWidget(MaterialApp(
        home: SetupScreen(initialHost: '', onSubmit: (_, __) async { submitted = true; }),
      ));
      // The setup screen scrolls, and the default 800x600 test surface is shorter than its
      // content, so the button sits below the fold. `tester.tap` on an off-screen widget does NOT
      // throw — it dispatches a pointer at a coordinate outside the viewport, hits nothing, and
      // the test then fails on the missing error text as though the form had accepted an empty
      // submission. Scroll it into view first, so this asserts on the validation and not on the
      // window size.
      await tester.ensureVisible(find.text('Connect'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Connect'));
      await tester.pumpAndSettle();
      expect(submitted, isFalse);
      expect(find.textContaining('required'), findsOneWidget);
    });
  });

  group('GuidanceBar read-only safety', () {
    testWidgets('defaults to read-only while STOP stays active even during steering inflight',
        (tester) async {
      final sent = <GuidanceType>[];
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: Center(
            child: GuidanceBar(
              sendingSteering: true,
              sendingStop: false,
              unlocked: false,
              last: null,
              onToggleLock: () {},
              onSend: sent.add,
            ),
          ),
        ),
      ));
      expect(find.text('READ-ONLY · UNLOCK'), findsOneWidget);
      expect(find.text('TURN LEFT'), findsNothing);
      await tester.tap(find.text('STOP'));
      expect(sent, [GuidanceType.stop]);
    });

    testWidgets('OfflineMapPainter renders without network or exception', (tester) async {
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 300,
            height: 300,
            child: CustomPaint(
              painter: OfflineMapPainter(
                fix: Fix(lat: 28.6139, lon: 77.2090, accuracyM: 6.0),
                trail: [
                  Fix(lat: 28.6138, lon: 77.2089),
                  Fix(lat: 28.6139, lon: 77.2090),
                ],
                stale: false,
              ),
            ),
          ),
        ),
      ));
      expect(tester.takeException(), isNull);
    });
  });
}
