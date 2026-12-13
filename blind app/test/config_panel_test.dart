import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:blind_sensor_bridge/config.dart';
import 'package:blind_sensor_bridge/config_panel.dart';

/// Hosts the panel the way the real screen does: the parent owns the settings
/// and feeds them back down, so a value that fails to persist shows up here.
class _Host extends StatefulWidget {
  const _Host({required this.limits, this.initial = const CaptureSettings()});

  final ExposureLimits limits;
  final CaptureSettings initial;

  @override
  State<_Host> createState() => _HostState();
}

class _HostState extends State<_Host> {
  late CaptureSettings settings = widget.initial;
  int exposureCalls = 0;

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: ConfigPanel(
            settings: settings,
            limits: widget.limits,
            running: false,
            onChanged: (next) => setState(() => settings = next),
            onExposureChanged: (next) => setState(() {
              settings = next;
              exposureCalls++;
            }),
          ),
        ),
      ),
    );
  }
}

void main() {
  const limits = ExposureLimits(
    minExposureNs: 15000,
    maxExposureNs: 100000000,
    minIso: 50,
    maxIso: 3200,
  );

  testWidgets('ISO changes persist after the drag ends', (tester) async {
    await tester.pumpWidget(const _Host(limits: limits));

    final host = tester.state<_HostState>(find.byType(_Host));
    expect(host.settings.sensitivityIso, 400);

    // Enable the lock so the sliders are live.
    await tester.tap(find.byType(Switch));
    await tester.pumpAndSettle();
    expect(host.settings.aeLock, isTrue);

    final isoSlider = find.byType(Slider).last;
    await tester.drag(isoSlider, const Offset(120, 0));
    await tester.pumpAndSettle();

    expect(host.settings.sensitivityIso, greaterThan(400),
        reason: 'the dragged value must survive the rebuild');
    expect(host.settings.sensitivityIso, lessThanOrEqualTo(3200));
  });

  testWidgets('exposure changes persist and stay inside device limits',
      (tester) async {
    await tester.pumpWidget(const _Host(limits: limits));
    final host = tester.state<_HostState>(find.byType(_Host));

    await tester.tap(find.byType(Switch));
    await tester.pumpAndSettle();

    final exposureSlider = find.byType(Slider).at(1);
    await tester.drag(exposureSlider, const Offset(-100, 0));
    await tester.pumpAndSettle();

    expect(host.settings.exposureTimeNs, lessThan(5000000));
    expect(host.settings.exposureTimeNs, greaterThanOrEqualTo(limits.minExposureNs));
  });

  testWidgets('a narrower device range does not silently reset the value',
      (tester) async {
    // If the reported ISO ceiling is below the current setting, the displayed
    // value must clamp rather than the stored one being rewritten.
    const narrow = ExposureLimits(
      minExposureNs: 15000,
      maxExposureNs: 100000000,
      minIso: 50,
      maxIso: 800,
    );
    await tester.pumpWidget(const _Host(
      limits: narrow,
      initial: CaptureSettings(aeLock: true, sensitivityIso: 2400),
    ));
    await tester.pumpAndSettle();

    final host = tester.state<_HostState>(find.byType(_Host));
    expect(host.settings.sensitivityIso, 2400,
        reason: 'rendering must not mutate the stored setting');
  });

  testWidgets('session-shape controls are disabled while capturing',
      (tester) async {
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: ConfigPanel(
            settings: const CaptureSettings(),
            limits: limits,
            running: true,
            onChanged: (_) => fail('resolution must not change while capturing'),
            onExposureChanged: (_) {},
          ),
        ),
      ),
    ));

    expect(find.text('locked while capturing'), findsOneWidget);
    final dropdown = tester.widget<DropdownButton<String>>(
        find.byType(DropdownButton<String>));
    expect(dropdown.onChanged, isNull);
  });
}
