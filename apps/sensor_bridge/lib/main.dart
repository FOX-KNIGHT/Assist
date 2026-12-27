import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'config.dart';
import 'config_panel.dart';
import 'ui.dart';

void main() => runApp(const BlindSensorBridgeApp());

/// Control shell only. Every byte of sensor data is captured, framed and
/// transmitted in Kotlin; this side sends configuration down and renders the
/// status map that comes back up.
///
/// That boundary is load-bearing and is not a style preference: camera frames at 30 fps and IMU
/// at 200 Hz would have to be serialised across the platform channel to reach Dart, which would
/// spend CPU and add latency to the one path that must not have either. Flutter here is a
/// control surface and a status readout, nothing more.
const MethodChannel _control = MethodChannel('blind_sensor_bridge/control');
const EventChannel _status = EventChannel('blind_sensor_bridge/status');

class BlindSensorBridgeApp extends StatelessWidget {
  const BlindSensorBridgeApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'BLIND Sensor Bridge',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        useMaterial3: true,
        brightness: Brightness.dark,
        colorScheme: ColorScheme.fromSeed(
          seedColor: kAccent,
          brightness: Brightness.dark,
        ).copyWith(surface: kSurface),
        scaffoldBackgroundColor: kBg,
        // No ink splashes: they are the most Android-looking thing in a Flutter app, and this one
        // should read as an instrument. Controls respond by dimming instead.
        splashFactory: NoSplash.splashFactory,
        highlightColor: Colors.transparent,
      ),
      home: const BridgeScreen(),
    );
  }
}

class BridgeScreen extends StatefulWidget {
  const BridgeScreen({super.key});

  @override
  State<BridgeScreen> createState() => _BridgeScreenState();
}

class _BridgeScreenState extends State<BridgeScreen> with WidgetsBindingObserver {
  Map<String, dynamic> _state = const {};
  StreamSubscription<dynamic>? _subscription;
  String? _error;
  List<String> _missingPermissions = const [];
  CaptureSettings _settings = const CaptureSettings();
  ExposureLimits _limits = ExposureLimits.unknown;
  bool _wirelessEnabled = false;
  String? _wirelessHint;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _subscription = _status.receiveBroadcastStream().listen(
      (event) {
        if (!mounted) return;
        final next = Map<String, dynamic>.from(event as Map);
        setState(() {
          _state = next;
          _limits = ExposureLimits.fromStatus(next);
        });
      },
      onError: (Object e) {
        if (!mounted) return;
        setState(() => _error = '$e');
      },
    );
    _refreshPermissions();
    _refreshWirelessStatus();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _refreshPermissions();
      _refreshWirelessStatus();
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _subscription?.cancel();
    super.dispose();
  }

  Future<void> _refreshPermissions() async {
    try {
      final result = await _control.invokeMapMethod<String, dynamic>('permissionStatus');
      if (!mounted || result == null) return;
      setState(() {
        _missingPermissions = List<String>.from(result['missing'] as List? ?? const []);
      });
    } on PlatformException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<void> _requestPermissions() async {
    try {
      await _control.invokeMethod<bool>('requestPermissions');
    } on PlatformException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
    await _refreshPermissions();
  }

  Future<void> _start() async {
    setState(() => _error = null);
    try {
      await _control.invokeMethod<bool>('start', _settings.toMap());
    } on PlatformException catch (e) {
      if (!mounted) return;
      setState(() => _error = e.message);
      await _refreshPermissions();
    }
  }

  /// Session-shape settings: stored locally and sent at Start.
  Future<void> _applySettings(CaptureSettings next) async {
    setState(() => _settings = next);
    try {
      await _control.invokeMethod<bool>('setConfig', next.toMap());
    } on PlatformException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  /// Exposure: pushed straight through to the running capture session.
  Future<void> _applyExposure(CaptureSettings next) async {
    setState(() => _settings = next);
    try {
      await _control.invokeMethod<bool>('updateExposure', next.toExposureMap());
    } on PlatformException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<void> _refreshWirelessStatus() async {
    try {
      final result = await _control.invokeMapMethod<String, dynamic>('getWirelessStatus');
      if (!mounted || result == null) return;
      setState(() {
        _wirelessEnabled = result['enabled'] == true;
        _wirelessHint = result['host'] as String?;
      });
    } on PlatformException {
      // Older native shell without wireless MethodChannel — leave disabled silently.
    } on MissingPluginException {
      // Ignore in widget tests without a platform handler.
    }
  }

  Future<void> _openWirelessDialog() async {
    final secretCtrl = TextEditingController();
    final saved = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: kSurface,
        title: const Text('Wireless pairing', style: tTitle),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              'LAN mode uses plaintext TCP authenticated with a shared secret '
              '(no TLS encryption). Prefer USB (adb forward / iproxy) or a '
              'WireGuard VPN when outside a trusted network.',
              style: tDim.copyWith(fontSize: 12.5, color: kWarn),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: secretCtrl,
              obscureText: true,
              autocorrect: false,
              enableSuggestions: false,
              decoration: const InputDecoration(
                labelText: 'Shared secret (min 16 chars)',
                hintText: 'Matches WIRELESS_SHARED_SECRET on host',
              ),
            ),
          ],
        ),
        actions: [
          if (_wirelessEnabled)
            TextButton(
              onPressed: () async {
                try {
                  await _control.invokeMethod<bool>('clearWireless');
                } on PlatformException catch (e) {
                  if (mounted) setState(() => _error = e.message);
                }
                if (ctx.mounted) Navigator.of(ctx).pop(false);
              },
              child: const Text('Disable wireless'),
            ),
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: const Text('Cancel'),
          ),
          TextButton(
            onPressed: () async {
              final s = secretCtrl.text.trim();
              if (s.length < 16) {
                if (mounted) {
                  setState(() => _error = 'Wireless secret must be at least 16 characters.');
                }
                return;
              }
              try {
                await _control.invokeMethod<bool>('configureWireless', {
                  'enabled': true,
                  'secret': s,
                });
                if (ctx.mounted) Navigator.of(ctx).pop(true);
              } on PlatformException catch (e) {
                if (mounted) setState(() => _error = e.message);
                if (ctx.mounted) Navigator.of(ctx).pop(false);
              }
            },
            child: const Text('Save & enable'),
          ),
        ],
      ),
    );
    secretCtrl.dispose();
    if (saved != null) {
      await _refreshWirelessStatus();
    }
  }

  Future<void> _exportLog() async {
    try {
      await _control.invokeMethod<String>('shareLog');
    } on PlatformException catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(e.message ?? 'Export failed')),
      );
    }
  }

  Future<void> _stop() async {
    setState(() => _error = null);
    try {
      await _control.invokeMethod<bool>('stop');
    } on PlatformException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  @override
  Widget build(BuildContext context) {
    final st = BridgeStatus(_state, error: _error, missingPermissions: _missingPermissions);
    final running = st.running;

    return Scaffold(
      body: SafeArea(
        child: CustomScrollView(
          slivers: [
            SliverToBoxAdapter(child: _Header(st: st)),
            SliverToBoxAdapter(child: _Checklist(checks: st.checks)),
            SliverToBoxAdapter(
              child: _Actions(
                running: running,
                canStart: st.missingPermissions.isEmpty,
                onStart: _start,
                onStop: _stop,
                onGrant: _requestPermissions,
              ),
            ),
            if (st.warnings.isNotEmpty)
              SliverToBoxAdapter(child: _Warnings(warnings: st.warnings)),
            SliverToBoxAdapter(
              child: _Disclosure(
                title: 'Capture settings',
                child: ConfigPanel(
                  settings: _settings,
                  limits: _limits,
                  running: running,
                  onChanged: _applySettings,
                  onExposureChanged: _applyExposure,
                ),
              ),
            ),
            SliverToBoxAdapter(
              child: _Disclosure(
                title: 'Wireless pairing',
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      _wirelessEnabled
                          ? 'LAN listener enabled${_wirelessHint != null ? ' ($_wirelessHint)' : ''} — plaintext TCP with SHA-256 auth.'
                          : 'USB loopback only (recommended: adb forward / iproxy).',
                      style: tDim.copyWith(fontSize: 12.5),
                    ),
                    const SizedBox(height: 10),
                    SizedBox(
                      width: double.infinity,
                      child: _Button(
                        label: _wirelessEnabled ? 'Update or disable wireless' : 'Configure wireless secret',
                        filled: false,
                        onTap: running ? null : _openWirelessDialog,
                      ),
                    ),
                  ],
                ),
              ),
            ),
            SliverToBoxAdapter(
              child: _Disclosure(
                title: 'Diagnostics',
                child: _Diagnostics(st: st, onExport: _exportLog),
              ),
            ),
            const SliverToBoxAdapter(child: SizedBox(height: 28)),
          ],
        ),
      ),
    );
  }
}

// ------------------------------------------------------------------------------- primary state

/// The verdict. One large line answering "is my system ready?", with the reason under it.
class _Header extends StatelessWidget {
  const _Header({required this.st});
  final BridgeStatus st;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(22, 26, 22, 20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(children: [
            // Colour IS the state here; it is never decorative. Animated only on change, so an
            // idle screen composites nothing.
            AnimatedContainer(
              duration: kMotion,
              curve: kCurve,
              width: 9,
              height: 9,
              decoration: BoxDecoration(color: st.colour, shape: BoxShape.circle),
            ),
            const SizedBox(width: 9),
            const Text('BLIND SENSOR BRIDGE', style: tLabel),
          ]),
          const SizedBox(height: 16),
          AnimatedSwitcher(
            duration: kMotion,
            switchInCurve: kCurve,
            child: Text(st.headline, key: ValueKey(st.headline), style: tHero),
          ),
          const SizedBox(height: 8),
          AnimatedSwitcher(
            duration: kMotion,
            child: Text(st.subhead, key: ValueKey(st.subhead), style: tDim),
          ),
        ],
      ),
    );
  }
}

/// The startup checklist. Every row reflects a real native status field — see BridgeStatus.checks.
/// There is no timer and no minimum display time anywhere in this widget: if the native side
/// reports ready in 400 ms, this completes in 400 ms.
class _Checklist extends StatelessWidget {
  const _Checklist({required this.checks});
  final List<Check> checks;

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.symmetric(horizontal: 18),
      decoration: BoxDecoration(
        color: kSurface,
        borderRadius: BorderRadius.circular(kRadius),
        border: Border.all(color: kHairline),
      ),
      child: Column(
        children: [
          for (var i = 0; i < checks.length; i++) ...[
            if (i > 0)
              const Padding(
                padding: EdgeInsets.only(left: 18),
                child: Divider(height: 0.5, thickness: 0.5, color: kHairline),
              ),
            _CheckRow(check: checks[i]),
          ],
        ],
      ),
    );
  }
}

class _CheckRow extends StatelessWidget {
  const _CheckRow({required this.check});
  final Check check;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 13),
      child: Row(children: [
        AnimatedContainer(
          duration: kMotion,
          curve: kCurve,
          width: 7,
          height: 7,
          decoration: BoxDecoration(color: check.colour, shape: BoxShape.circle),
        ),
        const SizedBox(width: 13),
        Expanded(child: Text(check.label, style: tBody)),
        if (check.detail != null) ...[
          Flexible(
            child: Text(check.detail!,
                textAlign: TextAlign.right,
                overflow: TextOverflow.ellipsis,
                style: tDim.copyWith(fontSize: 12)),
          ),
          const SizedBox(width: 10),
        ],
        AnimatedSwitcher(
          duration: kMotion,
          child: Text(check.word,
              key: ValueKey(check.word),
              style: tLabel.copyWith(color: check.colour, letterSpacing: 0.7)),
        ),
      ]),
    );
  }
}

class _Actions extends StatelessWidget {
  const _Actions({
    required this.running,
    required this.canStart,
    required this.onStart,
    required this.onStop,
    required this.onGrant,
  });

  final bool running;
  final bool canStart;
  final VoidCallback onStart;
  final VoidCallback onStop;
  final VoidCallback onGrant;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(18, 18, 18, 6),
      child: Row(children: [
        Expanded(
          child: _Button(
            label: !canStart ? 'Grant permissions' : (running ? 'Capturing' : 'Start capture'),
            filled: true,
            // Every control here is real: disabled when the action genuinely cannot be taken,
            // never shown as a decorative affordance.
            onTap: !canStart ? onGrant : (running ? null : onStart),
          ),
        ),
        const SizedBox(width: 10),
        Expanded(
          child: _Button(label: 'Stop', filled: false, onTap: running ? onStop : null),
        ),
      ]),
    );
  }
}

class _Button extends StatefulWidget {
  const _Button({required this.label, required this.filled, this.onTap});
  final String label;
  final bool filled;
  final VoidCallback? onTap;

  @override
  State<_Button> createState() => _ButtonState();
}

class _ButtonState extends State<_Button> {
  bool _down = false;

  @override
  Widget build(BuildContext context) {
    final enabled = widget.onTap != null;
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTapDown: enabled ? (_) => setState(() => _down = true) : null,
      onTapCancel: enabled ? () => setState(() => _down = false) : null,
      onTapUp: enabled ? (_) => setState(() => _down = false) : null,
      onTap: widget.onTap,
      child: AnimatedOpacity(
        duration: const Duration(milliseconds: 110),
        opacity: enabled ? (_down ? 0.65 : 1) : 0.32,
        child: Container(
          height: 50,
          alignment: Alignment.center,
          decoration: BoxDecoration(
            color: widget.filled ? kAccent : kSurfaceRaised,
            borderRadius: BorderRadius.circular(kRadius),
            border: widget.filled ? null : Border.all(color: kHairline),
          ),
          child: Text(widget.label,
              style: tTitle.copyWith(
                  color: widget.filled ? Colors.white : kText, fontSize: 15)),
        ),
      ),
    );
  }
}

class _Warnings extends StatelessWidget {
  const _Warnings({required this.warnings});
  final List<String> warnings;

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.fromLTRB(18, 14, 18, 0),
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
      decoration: BoxDecoration(
        color: const Color(0x14F5A524),
        borderRadius: BorderRadius.circular(kRadius),
        border: Border.all(color: const Color(0x59F5A524)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('SESSION WARNINGS', style: tLabel.copyWith(color: kWarn)),
          const SizedBox(height: 7),
          for (final w in warnings)
            Padding(
              padding: const EdgeInsets.only(bottom: 3),
              child: Text(w, style: tDim.copyWith(fontSize: 12.5)),
            ),
        ],
      ),
    );
  }
}

/// Collapsed by default. Detail belongs behind a tap, not in front of the verdict.
class _Disclosure extends StatefulWidget {
  const _Disclosure({required this.title, required this.child});
  final String title;
  final Widget child;

  @override
  State<_Disclosure> createState() => _DisclosureState();
}

class _DisclosureState extends State<_Disclosure> {
  bool _open = false;

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.fromLTRB(18, 14, 18, 0),
      decoration: BoxDecoration(
        color: kSurface,
        borderRadius: BorderRadius.circular(kRadius),
        border: Border.all(color: kHairline),
      ),
      clipBehavior: Clip.antiAlias,
      child: Column(
        children: [
          GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: () => setState(() => _open = !_open),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 15),
              child: Row(children: [
                Expanded(child: Text(widget.title, style: tTitle.copyWith(fontSize: 15))),
                AnimatedRotation(
                  turns: _open ? 0.25 : 0,
                  duration: kMotion,
                  curve: kCurve,
                  child: const Icon(Icons.chevron_right, size: 20, color: kTextFaint),
                ),
              ]),
            ),
          ),
          // The child is built only while open, so a collapsed section costs nothing to lay out
          // and nothing animates while it sits closed.
          AnimatedSize(
            duration: kMotion,
            curve: kCurve,
            alignment: Alignment.topCenter,
            child: _open
                ? Padding(
                    padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
                    child: widget.child,
                  )
                : const SizedBox(width: double.infinity),
          ),
        ],
      ),
    );
  }
}

/// Real counters from the native status map. No derived or decorative statistics.
class _Diagnostics extends StatelessWidget {
  const _Diagnostics({required this.st, required this.onExport});
  final BridgeStatus st;
  final VoidCallback onExport;

  @override
  Widget build(BuildContext context) {
    final r = st.raw;
    String v(Object? x) => x == null ? 'n/r' : '$x';
    final battery = st.batteryPct;
    final session = v(r['sessionId']);

    return Column(
      children: [
        _kv('Session', session == 'n/r' ? session : session.split('-').first),
        _kv('Sensor port', v(r['port'])),
        _kv('Audio port', v(r['guidanceAudioPort'])),
        _kv('Client connected', st.clientConnected ? 'yes' : 'no'),
        _kv('Packets sent', v(r['packetsSent'])),
        _kv('Bytes sent', v(r['bytesSent'])),
        _kv('Socket queue depth', v(r['socketQueueDepth'])),
        _kv('Dropped frames', v(r['droppedFrames'])),
        _kv('Dropped audio', v(r['droppedAudio'])),
        _kv('Dropped critical', v(r['droppedCritical'])),
        _kv('Camera id', v(r['cameraId'])),
        _kv(
          'Intrinsics',
          st.intrinsicsReal
              ? 'factory calibration'
              : (r['intrinsicsAvailable'] == true ? 'derived' : 'unavailable'),
        ),
        _kv('Timestamp source', v(r['timestampSource'])),
        // Battery renders n/r rather than 0 when no device-state packet has arrived: an
        // unreported value and a flat battery must never look the same.
        _kv('Battery', battery == null ? 'n/r' : '${battery.toStringAsFixed(0)}%'),
        _kv('Log packets', v(r['logPackets'])),
        const SizedBox(height: 12),
        SizedBox(
          width: double.infinity,
          child: _Button(label: 'Export session log', filled: false, onTap: onExport),
        ),
      ],
    );
  }

  Widget _kv(String k, String val) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            Text(k, style: tDim),
            const SizedBox(width: 12),
            Flexible(
              child: Text(val,
                  textAlign: TextAlign.right, overflow: TextOverflow.ellipsis, style: tMono),
            ),
          ],
        ),
      );
}
