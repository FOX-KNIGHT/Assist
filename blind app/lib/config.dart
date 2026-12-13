import 'package:flutter/material.dart';

/// Capture settings the control shell can change.
///
/// Resolution, frame rate and pixel format need a new Camera2 capture session,
/// so they are only editable while idle. Exposure is different: it applies to
/// the running session, because tuning it blind and restarting to see the
/// result is not a workable way to set an exposure.
@immutable
class CaptureSettings {
  const CaptureSettings({
    this.width = 640,
    this.height = 480,
    this.targetFps = 30,
    this.useJpeg = true,
    this.jpegQuality = 85,
    this.aeLock = false,
    this.exposureTimeNs = 5000000,
    this.sensitivityIso = 400,
  });

  final int width;
  final int height;
  final int targetFps;
  final bool useJpeg;
  final int jpegQuality;
  final bool aeLock;
  final int exposureTimeNs;
  final int sensitivityIso;

  String get resolutionLabel => '${width}x$height';

  CaptureSettings copyWith({
    int? width,
    int? height,
    int? targetFps,
    bool? useJpeg,
    int? jpegQuality,
    bool? aeLock,
    int? exposureTimeNs,
    int? sensitivityIso,
  }) {
    return CaptureSettings(
      width: width ?? this.width,
      height: height ?? this.height,
      targetFps: targetFps ?? this.targetFps,
      useJpeg: useJpeg ?? this.useJpeg,
      jpegQuality: jpegQuality ?? this.jpegQuality,
      aeLock: aeLock ?? this.aeLock,
      exposureTimeNs: exposureTimeNs ?? this.exposureTimeNs,
      sensitivityIso: sensitivityIso ?? this.sensitivityIso,
    );
  }

  Map<String, dynamic> toMap() => {
        'width': width,
        'height': height,
        'targetFps': targetFps,
        'useJpeg': useJpeg,
        'jpegQuality': jpegQuality,
        'aeLock': aeLock,
        'exposureTimeNs': exposureTimeNs,
        'sensitivityIso': sensitivityIso,
      };

  Map<String, dynamic> toExposureMap() => {
        'aeLock': aeLock,
        'exposureTimeNs': exposureTimeNs,
        'sensitivityIso': sensitivityIso,
      };

  static const resolutions = <String, List<int>>{
    '320x240': [320, 240],
    '640x480': [640, 480],
    '1280x720': [1280, 720],
    '1920x1080': [1920, 1080],
  };

  static const frameRates = <int>[15, 30, 60];
}

/// Exposure and ISO limits reported by the device, so the sliders cannot ask
/// for something the sensor will refuse.
class ExposureLimits {
  const ExposureLimits({
    required this.minExposureNs,
    required this.maxExposureNs,
    required this.minIso,
    required this.maxIso,
  });

  final int minExposureNs;
  final int maxExposureNs;
  final int minIso;
  final int maxIso;

  /// Conservative stand-ins used until a session has reported the real ones.
  static const unknown = ExposureLimits(
    minExposureNs: 100000,
    maxExposureNs: 100000000,
    minIso: 50,
    maxIso: 3200,
  );

  factory ExposureLimits.fromStatus(Map<String, dynamic> state) {
    final camera = state['camera'] as Map?;
    int pick(String key, int fallback) => (camera?[key] as num?)?.toInt() ?? fallback;
    // The camera may report a floor of 0 for exposure, which makes a log slider
    // meaningless; clamp it to something a real capture could use.
    final minExposure = pick('exposureMinNs', unknown.minExposureNs);
    return ExposureLimits(
      minExposureNs: minExposure < 1000 ? 1000 : minExposure,
      maxExposureNs: pick('exposureMaxNs', unknown.maxExposureNs),
      minIso: pick('isoMin', unknown.minIso),
      maxIso: pick('isoMax', unknown.maxIso),
    );
  }
}
