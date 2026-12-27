import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'config.dart';

/// Capture configuration controls.
///
/// Session-shape settings grey out while capture is running, because Camera2
/// cannot change them without a new session and pretending otherwise would just
/// silently ignore the operator. Exposure stays live throughout.
class ConfigPanel extends StatelessWidget {
  const ConfigPanel({
    super.key,
    required this.settings,
    required this.limits,
    required this.running,
    required this.onChanged,
    required this.onExposureChanged,
  });

  final CaptureSettings settings;
  final ExposureLimits limits;
  final bool running;
  final ValueChanged<CaptureSettings> onChanged;
  final ValueChanged<CaptureSettings> onExposureChanged;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);

    return Card(
      margin: const EdgeInsets.only(bottom: 16),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Text('CAPTURE',
                    style: TextStyle(
                      fontSize: 11,
                      letterSpacing: 1.2,
                      fontWeight: FontWeight.bold,
                      color: theme.colorScheme.primary,
                    )),
                if (running)
                  Text('locked while capturing',
                      style: TextStyle(
                        fontSize: 11,
                        fontStyle: FontStyle.italic,
                        color: theme.colorScheme.onSurfaceVariant,
                      )),
              ],
            ),
            const SizedBox(height: 12),

            _Labelled(
              label: 'Resolution',
              child: DropdownButton<String>(
                value: CaptureSettings.resolutions.containsKey(settings.resolutionLabel)
                    ? settings.resolutionLabel
                    : null,
                isExpanded: true,
                underline: const SizedBox.shrink(),
                onChanged: running
                    ? null
                    : (value) {
                        if (value == null) return;
                        final size = CaptureSettings.resolutions[value]!;
                        onChanged(settings.copyWith(width: size[0], height: size[1]));
                      },
                items: CaptureSettings.resolutions.keys
                    .map((label) => DropdownMenuItem(value: label, child: Text(label)))
                    .toList(),
              ),
            ),

            _Labelled(
              label: 'Target frame rate',
              child: SegmentedButton<int>(
                segments: CaptureSettings.frameRates
                    .map((fps) => ButtonSegment(value: fps, label: Text('$fps')))
                    .toList(),
                selected: {settings.targetFps},
                showSelectedIcon: false,
                onSelectionChanged: running
                    ? null
                    : (selection) => onChanged(settings.copyWith(targetFps: selection.first)),
              ),
            ),

            _Labelled(
              label: 'Pixel format',
              child: SegmentedButton<bool>(
                segments: const [
                  ButtonSegment(value: true, label: Text('JPEG')),
                  ButtonSegment(value: false, label: Text('Raw YUV')),
                ],
                selected: {settings.useJpeg},
                showSelectedIcon: false,
                onSelectionChanged: running
                    ? null
                    : (selection) => onChanged(settings.copyWith(useJpeg: selection.first)),
              ),
            ),

            if (settings.useJpeg)
              _SliderRow(
                label: 'JPEG quality',
                value: settings.jpegQuality.toDouble(),
                min: 40,
                max: 100,
                divisions: 60,
                display: '${settings.jpegQuality}',
                enabled: !running,
                onChanged: (value) => onChanged(settings.copyWith(jpegQuality: value.round())),
              )
            else
              Padding(
                padding: const EdgeInsets.only(top: 4, bottom: 8),
                child: Text(
                  'Raw YUV is ~450 KB per frame at 640x480 — about 13.5 MB/s at 30 fps. '
                  'Intended for latency comparison, not for long sessions.',
                  style: TextStyle(fontSize: 11, color: theme.colorScheme.onSurfaceVariant),
                ),
              ),

            const Divider(height: 28),

            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              dense: true,
              title: const Text('Lock exposure', style: TextStyle(fontSize: 14)),
              subtitle: Text(
                settings.aeLock
                    ? 'Fixed exposure and ISO — no AE hunting.'
                    : 'Auto exposure. Hunting on indoor/outdoor transitions is a known '
                        'problem for the detector.',
                style: const TextStyle(fontSize: 11),
              ),
              value: settings.aeLock,
              onChanged: (value) => onExposureChanged(settings.copyWith(aeLock: value)),
            ),

            _SliderRow(
              label: 'Exposure',
              // Exposure spans several orders of magnitude, so the slider is
              // logarithmic; a linear one would put every usable value in the
              // first few pixels of travel.
              value: _toLog(settings.exposureTimeNs, limits.minExposureNs, limits.maxExposureNs),
              min: 0,
              max: 1,
              display: _formatExposure(settings.exposureTimeNs),
              enabled: settings.aeLock,
              onChanged: (value) => onExposureChanged(settings.copyWith(
                exposureTimeNs: _fromLog(value, limits.minExposureNs, limits.maxExposureNs),
              )),
            ),

            _SliderRow(
              label: 'ISO',
              value: settings.sensitivityIso
                  .clamp(limits.minIso, math.max(limits.minIso, limits.maxIso))
                  .toDouble(),
              min: limits.minIso.toDouble(),
              max: math.max(limits.minIso, limits.maxIso).toDouble(),
              display: '${settings.sensitivityIso}',
              enabled: settings.aeLock && limits.maxIso > limits.minIso,
              onChanged: (value) =>
                  onExposureChanged(settings.copyWith(sensitivityIso: value.round())),
            ),

            if (settings.aeLock)
              Text(
                'Applies immediately to the running session.',
                style: TextStyle(
                  fontSize: 11,
                  fontStyle: FontStyle.italic,
                  color: theme.colorScheme.onSurfaceVariant,
                ),
              ),
          ],
        ),
      ),
    );
  }

  static double _toLog(int value, int min, int max) {
    if (max <= min) return 0;
    final clamped = value.clamp(min, max).toDouble();
    return (math.log(clamped) - math.log(min)) / (math.log(max) - math.log(min));
  }

  static int _fromLog(double fraction, int min, int max) {
    if (max <= min) return min;
    final logValue =
        math.log(min) + fraction.clamp(0, 1) * (math.log(max) - math.log(min));
    return math.exp(logValue).round();
  }

  static String _formatExposure(int ns) {
    if (ns >= 1000000) return '${(ns / 1000000).toStringAsFixed(ns >= 10000000 ? 0 : 1)} ms';
    if (ns >= 1000) return '${(ns / 1000).toStringAsFixed(0)} µs';
    return '$ns ns';
  }
}

class _Labelled extends StatelessWidget {
  const _Labelled({required this.label, required this.child});

  final String label;
  final Widget child;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(label, style: const TextStyle(fontSize: 12)),
          const SizedBox(height: 4),
          child,
        ],
      ),
    );
  }
}

class _SliderRow extends StatelessWidget {
  const _SliderRow({
    required this.label,
    required this.value,
    required this.min,
    required this.max,
    required this.display,
    required this.enabled,
    required this.onChanged,
    this.divisions,
  });

  final String label;
  final double value;
  final double min;
  final double max;
  final String display;
  final bool enabled;
  final int? divisions;
  final ValueChanged<double> onChanged;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            Text(label, style: const TextStyle(fontSize: 12)),
            Text(display,
                style: const TextStyle(
                    fontSize: 12, fontFamily: 'monospace', fontWeight: FontWeight.w600)),
          ],
        ),
        Slider(
          value: value.clamp(min, max),
          min: min,
          max: max,
          divisions: divisions,
          onChanged: enabled ? onChanged : null,
        ),
      ],
    );
  }
}
