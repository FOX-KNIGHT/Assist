/// Blind Assistant Admin — live location for an assisted user.
///
/// One Flutter codebase, two targets:
///   flutter run -d chrome            (web)
///   flutter build apk --release      (Android)
///
/// It defaults to READ-ONLY directional control. It shows where the assisted person is, tracks
/// their immediate aerial surroundings, and raises emergencies; directional nudges remain locked
/// behind an explicit unlock toggle so a phone in a pocket cannot accidentally steer anyone, while
/// EMERGENCY STOP stays one tap away and unobstructed in both MAP and SCENE views.
///
/// See telemetry.dart for where the position actually comes from — briefly: it originates on the
/// assisted person's phone, but this app fetches it from the LAPTOP that phone is tethered to.
///
/// On the visual language
/// ----------------------
/// The layout is modelled on Apple's Find My: a full-bleed map that runs edge to edge under the
/// status bar, with every control floating above it on translucent, blurred material. That is not
/// decoration for its own sake — the map IS the content here, and chrome that steals a third of
/// the screen to a solid panel makes a small phone worse at the one job this app has. The
/// draggable sheet lets the same screen be "mostly map" or "mostly numbers" without a mode
/// switch.
///
/// Concretely, the Apple-ness is: true-black ground with layered system greys, the iOS system
/// accent palette, blurred material rather than opaque cards, San-Francisco-like tracking (real SF
/// is not licensable here, so the type is tuned in weight and letter-spacing instead of
/// impersonated), continuous-feeling corner radii, a grabber-topped bottom sheet with snap points,
/// selection haptics, and easeOutCubic motion on every state change rather than instant swaps.
library;

import 'dart:async';
import 'dart:math' as math;
import 'dart:ui' show ImageFilter, FontFeature;

import 'package:flutter/cupertino.dart' show CupertinoIcons;
import 'package:flutter/foundation.dart'
    show TargetPlatform, defaultTargetPlatform, kIsWeb;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show HapticFeedback, SystemUiOverlayStyle;
import 'package:maplibre/maplibre.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'geo.dart';
import 'guidance.dart';
import 'spatial.dart';
import 'telemetry.dart';

void main() => runApp(const BlindAssistantAdminApp());

/// The product name, in one place: it is the window title, the setup screen's large title and the
/// sheet's header, and those drifting apart is how an app ends up called three things at once.
const kAppName = 'Blind Assistant Admin';

// ------------------------------------------------------------------------ design tokens

/// iOS dark-mode system greys. True black as the ground is deliberate: it is what the system uses
/// in dark mode, and against it the blurred material above the map actually reads as a separate
/// layer instead of as another shade of the same charcoal.
const _bg = Color(0xFF000000);
const _elevated = Color(0xFF1C1C1E); // systemGray6, dark
const _elevated2 = Color(0xFF2C2C2E); // systemGray5, dark
const _hairline = Color(0x33FFFFFF); // separator, dark

/// Label hierarchy, matching the system's three tiers. Using alpha over white rather than three
/// opaque greys keeps them correct on both the solid sheet and the blurred material.
const _label1 = Color(0xFFFFFFFF);
const _label2 = Color(0x99EBEBF5);
const _label3 = Color(0x61EBEBF5);

/// Semantic colours, kept separate from the brand accent so "the link is fine" and "this is
/// urgent" never share a hue. These are the iOS system colours in their dark-mode variants.
const _accent = Color(0xFF0A84FF); // systemBlue — live link, active controls
const _ok = Color(0xFF30D158); // systemGreen — fresh fix
const _warn = Color(0xFFFF9F0A); // systemOrange — stale fix, quiet link
const _crit = Color(0xFFFF453A); // systemRed — emergency, dead link

/// Corner radii. Apple's are continuous curvature ("squircles"), which Flutter's
/// BorderRadius cannot draw; a slightly larger circular radius is the closest honest
/// approximation and reads correctly at these sizes.
const _rCard = 14.0;
const _rSheet = 22.0;

/// Width of the side panel in the wide layout. Named because two widgets have to agree on it —
/// the panel that occupies it and the alert banner that must clear it.
const _panelWidth = 350.0;

/// One duration and one curve for every state change in the app. Motion that varies per widget
/// reads as jitter, however carefully each piece was tuned on its own.
const _motion = Duration(milliseconds: 280);
const _curve = Curves.easeOutCubic;

/// Type scale, tracking-tuned. Apple's SF tightens as it grows; Roboto does not, so the negative
/// letter-spacing on the large sizes is what stops the headings reading as Android.
const _tLarge = TextStyle(fontSize: 32, fontWeight: FontWeight.w700, letterSpacing: -0.8, color: _label1, height: 1.1);
const _tTitle = TextStyle(fontSize: 20, fontWeight: FontWeight.w700, letterSpacing: -0.45, color: _label1);
const _tHead = TextStyle(fontSize: 16, fontWeight: FontWeight.w600, letterSpacing: -0.2, color: _label1);
const _tBody = TextStyle(fontSize: 15, letterSpacing: -0.1, color: _label1);
const _tSub = TextStyle(fontSize: 14, letterSpacing: -0.1, color: _label2);
const _tFoot = TextStyle(fontSize: 12.5, letterSpacing: -0.05, color: _label3, height: 1.45);

/// Vector tiles with building heights, from OpenFreeMap.
///
/// Raster tiles (what this used before) are flat pictures — the building outlines are painted
/// into the image and carry no height, so no amount of camera tilt makes them stand up. 3D needs
/// VECTOR tiles plus a GL renderer that can extrude them. OpenFreeMap's Liberty style ships the
/// fill-extrusion layer already configured against OSM `building:levels`/`height`, and needs no
/// API key, no account and no billing — which matters for something installed and run on a
/// caregiver's own phone.
const _style3d = 'https://tiles.openfreemap.org/styles/liberty';

/// Camera tilt. Enough to read building massing and see round the near side of a block; past
/// ~60 the horizon creeps in and the ground plane compresses into uselessness for locating a
/// person.
const _pitch3d = 55.0;

/// Buildings only render as solids above roughly this zoom in the Liberty style, so following a
/// fix at a lower zoom would look 2D for no obvious reason.
const _zoom3d = 17.5;

class BlindAssistantAdminApp extends StatelessWidget {
  const BlindAssistantAdminApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: kAppName,
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        useMaterial3: true,
        brightness: Brightness.dark,
        colorScheme: ColorScheme.fromSeed(
          seedColor: _accent,
          brightness: Brightness.dark,
        ).copyWith(surface: _elevated, primary: _accent),
        scaffoldBackgroundColor: _bg,
        splashFactory: NoSplash.splashFactory,
        // Ink splashes are the single most Android-looking thing in a Flutter app. Everything
        // interactive here responds by scaling and dimming instead (see _Press).
        highlightColor: Colors.transparent,
      ),
      home: const _Root(),
    );
  }
}

class _Root extends StatefulWidget {
  const _Root();
  @override
  State<_Root> createState() => _RootState();
}

class _RootState extends State<_Root> {
  String? _host;
  String? _key;
  bool _loaded = false;

  @override
  void initState() {
    super.initState();
    _restore();
  }

  Future<void> _restore() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      if (!mounted) return;
      setState(() {
        _host = prefs.getString('host');
        _key = prefs.getString('key');
        _loaded = true;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() => _loaded = true);
    }
  }

  Future<void> _save(String host, String key) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString('host', host);
      await prefs.setString('key', key);
    } catch (_) {
      // Storage unavailable (e.g. private browsing); still continue in-memory.
    }
    if (!mounted) return;
    setState(() {
      _host = host;
      _key = key;
    });
  }

  Future<void> _forget() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove('key');
    } catch (_) {
      // Ignore storage error during sign-out.
    }
    if (!mounted) return;
    setState(() => _key = null);
  }

  @override
  Widget build(BuildContext context) {
    // Cross-fade rather than cut: restore -> setup -> map is three screens in the first second of
    // a cold start, and snapping between them looks like a crash recovering.
    return AnimatedSwitcher(
      duration: _motion,
      switchInCurve: _curve,
      child: !_loaded
          ? const Scaffold(
              key: ValueKey('loading'),
              body: Center(
                child: CupertinoActivityIndicatorish(),
              ),
            )
          : (_host == null || _key == null)
              ? SetupScreen(
                  key: const ValueKey('setup'),
                  initialHost: _host ?? '',
                  onSubmit: _save,
                )
              : MapScreen(
                  host: _host!,
                  apiKey: _key!,
                  onSignOut: _forget,
                  // Keying on host+key rebuilds the whole screen (and its client) when either
                  // changes, rather than trying to mutate a live socket's address underneath it.
                  key: ValueKey('$_host|$_key'),
                ),
    );
  }
}

/// A spinner that does not look like Material's.
///
/// Not `CupertinoActivityIndicator` itself: pulling in the Cupertino widget set for one spinner
/// drags a second theme into the tree, and this app is Material-themed everywhere else. A plain
/// thin ring in the secondary label colour reads as system-neutral on both platforms.
class CupertinoActivityIndicatorish extends StatelessWidget {
  const CupertinoActivityIndicatorish({super.key});

  @override
  Widget build(BuildContext context) {
    return const SizedBox(
      width: 22,
      height: 22,
      child: CircularProgressIndicator(strokeWidth: 2, color: _label3),
    );
  }
}

/// Press feedback in place of an ink splash: a small scale-down plus a dim, on the same curve as
/// everything else, with a selection haptic. This is the single change that most stops the app
/// feeling like stock Android.
class _Press extends StatefulWidget {
  const _Press({required this.child, this.onTap, this.scale = 0.96});
  final Widget child;
  final VoidCallback? onTap;
  final double scale;

  @override
  State<_Press> createState() => _PressState();
}

class _PressState extends State<_Press> {
  bool _down = false;

  void _set(bool v) {
    if (widget.onTap == null || _down == v) return;
    setState(() => _down = v);
  }

  @override
  Widget build(BuildContext context) {
    final enabled = widget.onTap != null;
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTapDown: (_) => _set(true),
      onTapCancel: () => _set(false),
      onTapUp: (_) => _set(false),
      onTap: enabled
          ? () {
              HapticFeedback.selectionClick();
              widget.onTap!();
            }
          : null,
      child: AnimatedScale(
        scale: _down ? widget.scale : 1,
        duration: const Duration(milliseconds: 120),
        curve: _curve,
        child: AnimatedOpacity(
          opacity: enabled ? (_down ? 0.7 : 1) : 0.35,
          duration: const Duration(milliseconds: 120),
          child: widget.child,
        ),
      ),
    );
  }
}

/// Translucent blurred material — the surface every floating control in this app sits on.
///
/// The blur is what makes it read as glass rather than as a grey box: without it the fill is just
/// a flat panel, and the map behind stops informing the layer above it. Alpha is kept high enough
/// (0.72) that white text stays legible over a bright map tile, which is the failure mode of
/// under-tinted glass.
class _Glass extends StatelessWidget {
  const _Glass({
    required this.child,
    this.radius = _rCard,
    this.padding = EdgeInsets.zero,
    this.borderRadius,
  });

  final Widget child;
  final double radius;
  final EdgeInsets padding;
  final BorderRadius? borderRadius;

  @override
  Widget build(BuildContext context) {
    final br = borderRadius ?? BorderRadius.circular(radius);
    return ClipRRect(
      borderRadius: br,
      child: BackdropFilter(
        filter: ImageFilter.blur(sigmaX: 24, sigmaY: 24),
        child: DecoratedBox(
          decoration: BoxDecoration(
            color: _elevated.withValues(alpha: 0.72),
            borderRadius: br,
            border: Border.all(color: _hairline, width: 0.5),
          ),
          child: Padding(padding: padding, child: child),
        ),
      ),
    );
  }
}

// ---------------------------------------------------------------------------- setup

class SetupScreen extends StatefulWidget {
  const SetupScreen({super.key, required this.initialHost, required this.onSubmit});
  final String initialHost;
  final Future<void> Function(String host, String key) onSubmit;

  @override
  State<SetupScreen> createState() => _SetupScreenState();
}

class _SetupScreenState extends State<SetupScreen> {
  late final _host = TextEditingController(text: widget.initialHost);
  final _key = TextEditingController();
  String? _error;

  @override
  void dispose() {
    _host.dispose();
    _key.dispose();
    super.dispose();
  }

  void _submit() {
    final h = _host.text.trim();
    final k = _key.text.trim();
    if (h.isEmpty || k.isEmpty) {
      HapticFeedback.heavyImpact();
      setState(() => _error = 'Both the engine address and the key are required.');
      return;
    }
    final isCleartext = !h.toLowerCase().startsWith('https://') &&
        !h.toLowerCase().startsWith('wss://');
    if (isCleartext) {
      try {
        if (!isLocalOrLanHost(h)) {
          setState(() => _error =
              'Warning: non-LAN address uses unencrypted http/ws. Prefer https:// or a VPN.');
        }
      } catch (_) {
        HapticFeedback.heavyImpact();
        setState(() => _error = 'Engine address is not a valid host:port or URL.');
        return;
      }
    }
    widget.onSubmit(h, k);
  }

  @override
  Widget build(BuildContext context) {
    return AnnotatedRegion<SystemUiOverlayStyle>(
      value: SystemUiOverlayStyle.light,
      child: Scaffold(
        body: SafeArea(
          child: Center(
            child: SingleChildScrollView(
              padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 28),
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 430),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    // App icon stand-in: a filled rounded square, the way a first-run screen on
                    // iOS leads with the app mark before any text.
                    Center(
                      child: Container(
                        width: 62,
                        height: 62,
                        decoration: BoxDecoration(
                          gradient: const LinearGradient(
                            begin: Alignment.topLeft,
                            end: Alignment.bottomRight,
                            colors: [Color(0xFF0A84FF), Color(0xFF5E5CE6)],
                          ),
                          borderRadius: BorderRadius.circular(16),
                        ),
                        child: const Icon(CupertinoIcons.location_north_fill,
                            color: Colors.white, size: 30),
                      ),
                    ),
                    const SizedBox(height: 20),
                    const Text(kAppName, style: _tLarge, textAlign: TextAlign.center),
                    const SizedBox(height: 8),
                    const Text(
                      'Live location for the assisted user.',
                      style: _tSub,
                      textAlign: TextAlign.center,
                    ),
                    const SizedBox(height: 30),
                    // Inset grouped form: one rounded container, hairline-separated rows, no
                    // per-field boxes. This is the iOS Settings form, and it is quieter than two
                    // outlined text fields stacked.
                    _Group(children: [
                      _Field(
                        controller: _host,
                        label: 'Engine address',
                        hint: '192.168.1.20:8000',
                        icon: CupertinoIcons.desktopcomputer,
                      ),
                      _Field(
                        controller: _key,
                        label: 'Dashboard key',
                        hint: 'DASHBOARD_API_KEY',
                        icon: CupertinoIcons.lock_fill,
                        obscure: true,
                        onSubmitted: (_) => _submit(),
                      ),
                    ]),
                    const SizedBox(height: 10),
                    const Padding(
                      padding: EdgeInsets.symmetric(horizontal: 6),
                      child: Text(
                        "The laptop running the engine, not the assisted person's phone. On an "
                        "Android emulator use 10.0.2.2 — inside the emulator, 127.0.0.1 is the "
                        "emulator itself. The key comes from the engine's .env and is stored on "
                        "this device only.",
                        style: _tFoot,
                      ),
                    ),
                    // Reserve nothing when there is no error, but animate it in when there is:
                    // a form that jumps when it rejects you feels broken rather than strict.
                    AnimatedSize(
                      duration: _motion,
                      curve: _curve,
                      child: _error == null
                          ? const SizedBox(width: double.infinity)
                          : Padding(
                              padding: const EdgeInsets.only(top: 14, left: 6, right: 6),
                              child: Row(children: [
                                const Icon(CupertinoIcons.exclamationmark_circle_fill,
                                    color: _crit, size: 16),
                                const SizedBox(width: 8),
                                Expanded(
                                  child: Text(_error!,
                                      style: _tSub.copyWith(color: _crit)),
                                ),
                              ]),
                            ),
                    ),
                    const SizedBox(height: 22),
                    _PrimaryButton(label: 'Connect', onTap: _submit),
                    const SizedBox(height: 26),
                    const Text(
                      'This device must be on the same network as the laptop, and the assisted '
                      "person's phone must be connected to it with capture running.",
                      style: _tFoot,
                      textAlign: TextAlign.center,
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// An inset-grouped container: rounded, filled, with hairline separators between rows and none
/// after the last one.
/// ADMIN-05. MAP / SCENE.
class _ViewToggle extends StatelessWidget {
  const _ViewToggle({required this.aerial, required this.onChanged});

  final bool aerial;
  final ValueChanged<bool> onChanged;

  @override
  Widget build(BuildContext context) {
    return _Glass(
      radius: 20,
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          for (final (label, isAerial) in const [('MAP', false), ('SCENE', true)])
            GestureDetector(
              onTap: () => onChanged(isAerial),
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
                decoration: BoxDecoration(
                  color: aerial == isAerial
                      ? Colors.white.withValues(alpha: 0.18)
                      : Colors.transparent,
                  borderRadius: BorderRadius.circular(16),
                ),
                child: Text(
                  label,
                  style: TextStyle(
                    fontSize: 11,
                    letterSpacing: 0.8,
                    fontWeight: FontWeight.w600,
                    color: Colors.white
                        .withValues(alpha: aerial == isAerial ? 0.95 : 0.55),
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

/// ADMIN-05. States what the picture is and how old it is, so a frozen diagram can never read as
/// a live one.
class _SceneCaption extends StatelessWidget {
  const _SceneCaption({required this.scene, required this.stale});

  final SpatialScene? scene;
  final bool stale;

  @override
  Widget build(BuildContext context) {
    final s = scene;
    final String text;
    Color colour = const Color(0xFF4FD07A);
    if (s == null) {
      text = 'NO SCENE — the engine has not sent surroundings yet';
      colour = const Color(0xFF8A929B);
    } else if (!s.schemaSupported) {
      text = 'SCENE SCHEMA v${s.schema} NOT SUPPORTED — update this app';
      colour = const Color(0xFFE0A32E);
    } else if (stale) {
      text = 'STALE — last update ${s.ageMs?.toStringAsFixed(0) ?? '?'} ms old';
      colour = const Color(0xFFE0A32E);
    } else {
      final n = s.objects.length;
      final heading = s.hasHeading
          ? 'heading ${s.headingDeg!.toStringAsFixed(0)}°'
          : 'no heading reported';
      text = 'LIVE · $n object${n == 1 ? '' : 's'} · $heading · frame ${s.frameId ?? '—'}';
    }
    return _Glass(
      radius: 10,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 7,
              height: 7,
              decoration: BoxDecoration(color: colour, shape: BoxShape.circle),
            ),
            const SizedBox(width: 7),
            Text(text,
                style: const TextStyle(fontSize: 10.5, color: Colors.white70)),
          ],
        ),
      ),
    );
  }
}

/// ADMIN-06. Guidance controls with Read-Only default lock and always-active Emergency STOP.
class GuidanceBar extends StatelessWidget {
  const GuidanceBar({
    super.key,
    required this.sendingSteering,
    required this.sendingStop,
    required this.unlocked,
    required this.last,
    required this.onToggleLock,
    required this.onSend,
  });

  final bool sendingSteering;
  final bool sendingStop;
  final bool unlocked;
  final GuidanceResult? last;
  final VoidCallback onToggleLock;
  final void Function(GuidanceType) onSend;

  @override
  Widget build(BuildContext context) {
    final l = last;
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        if (l != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: _Glass(
              radius: 10,
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                child: Text(
                  l.wasOverridden
                      ? 'SAFETY OVERRIDE — ${l.reason ?? 'refused by on-device perception'}'
                      : (l.reason != null && l.reason!.isNotEmpty && l.outcome != GuidanceOutcome.accepted
                          ? '${outcomeLabel(l.outcome).toUpperCase()} — ${l.reason}'
                          : outcomeLabel(l.outcome).toUpperCase()),
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w600,
                    color: l.wasOverridden
                        ? const Color(0xFFD3452F)
                        : l.outcome == GuidanceOutcome.accepted
                            ? const Color(0xFF4FD07A)
                            : const Color(0xFFE0A32E),
                  ),
                ),
              ),
            ),
          ),
        _Glass(
          radius: 22,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 6),
            child: FittedBox(
              fit: BoxFit.scaleDown,
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 3),
                    child: GestureDetector(
                      onTap: onToggleLock,
                      child: Container(
                        padding: const EdgeInsets.symmetric(
                            horizontal: 11, vertical: 9),
                        decoration: BoxDecoration(
                          color: unlocked
                              ? _accent.withValues(alpha: 0.25)
                              : Colors.white.withValues(alpha: 0.10),
                          borderRadius: BorderRadius.circular(16),
                          border: Border.all(
                            color: unlocked
                                ? _accent.withValues(alpha: 0.6)
                                : _hairline,
                            width: 0.6,
                          ),
                        ),
                        child: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Icon(
                              unlocked
                                  ? CupertinoIcons.lock_open_fill
                                  : CupertinoIcons.lock_fill,
                              size: 13,
                              color: Colors.white.withValues(alpha: 0.9),
                            ),
                            if (!unlocked) ...[
                              const SizedBox(width: 5),
                              Text(
                                'READ-ONLY · UNLOCK',
                                style: TextStyle(
                                  fontSize: 10.5,
                                  letterSpacing: 0.5,
                                  fontWeight: FontWeight.w600,
                                  color: Colors.white.withValues(alpha: 0.85),
                                ),
                              ),
                            ],
                          ],
                        ),
                      ),
                    ),
                  ),
                  if (unlocked)
                    for (final t in const [
                      GuidanceType.turnLeft,
                      GuidanceType.moveForward,
                      GuidanceType.turnRight,
                    ])
                      Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 3),
                        child: GestureDetector(
                          onTap: sendingSteering ? null : () => onSend(t),
                          child: Container(
                            padding: const EdgeInsets.symmetric(
                                horizontal: 12, vertical: 9),
                            decoration: BoxDecoration(
                              color: Colors.white.withValues(alpha: 0.14),
                              borderRadius: BorderRadius.circular(16),
                            ),
                            child: Text(
                              t.label.toUpperCase(),
                              style: TextStyle(
                                fontSize: 10.5,
                                letterSpacing: 0.5,
                                fontWeight: FontWeight.w700,
                                color: Colors.white.withValues(
                                    alpha: sendingSteering ? 0.4 : 0.95),
                              ),
                            ),
                          ),
                        ),
                      ),
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 3),
                    child: Semantics(
                      button: true,
                      label: 'Emergency stop',
                      child: GestureDetector(
                        behavior: HitTestBehavior.opaque,
                        onTap: () => onSend(GuidanceType.stop),
                        child: Container(
                          constraints: const BoxConstraints(minHeight: 48, minWidth: 68),
                          alignment: Alignment.center,
                          padding: const EdgeInsets.symmetric(
                              horizontal: 14, vertical: 9),
                          decoration: BoxDecoration(
                            color: const Color(0xFFD3452F).withValues(alpha: 0.92),
                            borderRadius: BorderRadius.circular(16),
                          ),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              if (sendingStop) ...[
                                const SizedBox(
                                  width: 11,
                                  height: 11,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 1.8,
                                    color: Colors.white,
                                  ),
                                ),
                                const SizedBox(width: 6),
                              ],
                              Text(
                                GuidanceType.stop.label.toUpperCase(),
                                style: const TextStyle(
                                  fontSize: 10.5,
                                  letterSpacing: 0.5,
                                  fontWeight: FontWeight.w700,
                                  color: Colors.white,
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ],
    );
  }
}

class _Group extends StatelessWidget {
  const _Group({required this.children});
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final rows = <Widget>[];
    for (var i = 0; i < children.length; i++) {
      rows.add(children[i]);
      if (i != children.length - 1) {
        rows.add(const Padding(
          padding: EdgeInsets.only(left: 46),
          child: Divider(height: 0.5, thickness: 0.5, color: _hairline),
        ));
      }
    }
    return Container(
      decoration: BoxDecoration(
        color: _elevated,
        borderRadius: BorderRadius.circular(_rCard),
      ),
      clipBehavior: Clip.antiAlias,
      child: Column(mainAxisSize: MainAxisSize.min, children: rows),
    );
  }
}

class _Field extends StatelessWidget {
  const _Field({
    required this.controller,
    required this.label,
    required this.hint,
    required this.icon,
    this.obscure = false,
    this.onSubmitted,
  });

  final TextEditingController controller;
  final String label;
  final String hint;
  final IconData icon;
  final bool obscure;
  final ValueChanged<String>? onSubmitted;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(14, 6, 14, 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.center,
        children: [
          Icon(icon, size: 18, color: _label3),
          const SizedBox(width: 14),
          Expanded(
            child: TextField(
              controller: controller,
              obscureText: obscure,
              autocorrect: false,
              enableSuggestions: false,
              style: _tBody,
              cursorColor: _accent,
              onSubmitted: onSubmitted,
              decoration: InputDecoration(
                labelText: label,
                hintText: hint,
                labelStyle: _tSub,
                floatingLabelStyle: _tSub.copyWith(color: _accent, fontSize: 12),
                hintStyle: _tSub.copyWith(color: _label3),
                border: InputBorder.none,
                enabledBorder: InputBorder.none,
                focusedBorder: InputBorder.none,
                isDense: true,
                contentPadding: const EdgeInsets.symmetric(vertical: 8),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _PrimaryButton extends StatelessWidget {
  const _PrimaryButton({required this.label, required this.onTap});
  final String label;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    return _Press(
      onTap: onTap,
      child: Container(
        height: 50,
        alignment: Alignment.center,
        decoration: BoxDecoration(
          color: _accent,
          borderRadius: BorderRadius.circular(_rCard),
        ),
        child: Text(label,
            style: _tHead.copyWith(color: Colors.white, fontWeight: FontWeight.w600)),
      ),
    );
  }
}

// ------------------------------------------------------------------------------ map

class MapScreen extends StatefulWidget {
  const MapScreen({
    super.key,
    required this.host,
    required this.apiKey,
    required this.onSignOut,
  });

  final String host;
  final String apiKey;
  final Future<void> Function() onSignOut;

  @override
  State<MapScreen> createState() => _MapScreenState();
}

class _MapScreenState extends State<MapScreen> {
  late final TelemetryClient _client;
  // MapLibre hands the controller back through onMapCreated rather than being constructed
  // alongside the widget, so every camera call has to tolerate it being null during the first
  // frames — including a fix that arrives before the GL surface is ready.
  MapController? _map;
  final _subs = <StreamSubscription>[];

  LinkState _link = LinkState.connecting;
  Map<String, dynamic> _vitals = const {};

  /// ADMIN-05. The aerial scene, parsed from the same telemetry message the vitals come from.
  /// Null until the engine sends a `spatial` block, which it only does once frames are flowing —
  /// so "no scene yet" is a real and visible state rather than an empty diagram.
  SpatialScene? _scene;

  /// Which full-bleed view is showing. The street map answers "where in the city is she"; the
  /// aerial scene answers "what is around her right now". Both are useful and they are different
  /// questions, so this is a toggle rather than a replacement.
  bool _aerial = false;

  /// ADMIN-06. The last guidance outcome, kept so the operator sees what the ENGINE decided
  /// rather than assuming their instruction landed.
  GuidanceResult? _lastGuidance;
  bool _steeringUnlocked = false;
  bool _sendingSteering = false;
  bool _sendingStop = false;
  late final GuidanceClient _guide;
  final List<Alert> _alerts = [];
  static bool get _supportsVectorMap =>
      kIsWeb ||
      defaultTargetPlatform == TargetPlatform.android ||
      defaultTargetPlatform == TargetPlatform.iOS;

  bool _follow = true;
  late bool _offlineMap = !_supportsVectorMap;
  bool _placed = false;
  bool _signedOutForReject = false;
  Timer? _tick;
  final _clock = ValueNotifier<int>(0);

  /// How much of the screen the sheet currently covers. A ValueNotifier rather than setState:
  /// the sheet reports continuously while dragging, and rebuilding the whole screen — the GL map
  /// included — on every one of those frames is how a smooth drag turns into a stuttering one.
  /// Only the floating buttons listen.
  final _sheetExtent = ValueNotifier<double>(_sheetMid);

  static const _sheetMin = 0.14;
  static const _sheetMid = 0.44;
  static const _sheetMax = 0.88;

  @override
  void initState() {
    super.initState();
    _client = TelemetryClient(host: widget.host, key: widget.apiKey);
    _guide = GuidanceClient(host: widget.host, key: widget.apiKey);

    _subs.add(_client.state.listen((s) {
      if (!mounted) return;
      if (s == LinkState.rejected && !_signedOutForReject) {
        _signedOutForReject = true;
        widget.onSignOut();
        return;
      }
      setState(() => _link = s);
    }));
    _subs.add(_client.vitals.listen((v) {
      if (!mounted) return;
      setState(() {
        _vitals = v;
      });
    }));
    _subs.add(_client.spatialFrames.listen((frame) {
      if (!mounted) return;
      // Listen to real spatial frames only — never re-stamp stale objects from 2 s heartbeats.
      final scene = SpatialScene.fromTelemetry(frame);
      if (scene != null) setState(() => _scene = scene);
    }));
    _subs.add(_client.alerts.listen((a) {
      if (!mounted) return;
      // An emergency is the one event in this app that should reach someone not looking at it.
      HapticFeedback.heavyImpact();
      setState(() {
        _alerts.add(a);
        if (_alerts.length > 50) {
          _alerts.removeRange(0, _alerts.length - 50);
        }
      });
    }));
    _subs.add(_client.fixes.listen((fix) {
      if (!mounted) return;
      final target = Geographic(lon: fix.lon, lat: fix.lat);
      final map = _map;
      if (map != null && !_aerial && !_offlineMap) {
        if (!_placed) {
          _placed = true;
          map.moveCamera(center: target, zoom: _zoom3d, pitch: _pitch3d);
        } else if (_follow) {
          map.moveCamera(center: target);
        }
      }
      setState(() {});
    }));

    _client.connect();

    // Tick via ValueNotifier so age/staleness labels refresh without rebuilding the GL map tree.
    _tick = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) _clock.value++;
    });
  }

  @override
  void dispose() {
    _tick?.cancel();
    _clock.dispose();
    for (final s in _subs) {
      s.cancel();
    }
    _sheetExtent.dispose();
    _guide.close();
    _client.dispose();
    super.dispose();
  }

  Color get _ageColour {
    final age = _client.fixAge;
    if (age == null) return _crit;
    if (age > TelemetryClient.deadAfter) return _crit;
    if (age > TelemetryClient.staleAfter) return _warn;
    return _ok;
  }

  String _fmtAge() {
    final age = _client.fixAge;
    if (age == null) return '—';
    if (age.inSeconds < 60) return '${age.inSeconds}s';
    if (age.inMinutes < 60) return '${age.inMinutes}m ${age.inSeconds % 60}s';
    return '${age.inHours}h ${age.inMinutes % 60}m';
  }

  void _recentre(Fix fix, {bool reset = false}) {
    _map?.moveCamera(
      center: Geographic(lon: fix.lon, lat: fix.lat),
      zoom: reset ? _zoom3d : null,
      pitch: reset ? _pitch3d : null,
    );
  }

  /// ADMIN-05. The operator's aerial view of the user's immediate surroundings.
  Widget _buildAerial() {
    final scene = _scene;
    final stale = scene == null || scene.staleAt(DateTime.now());
    final h = MediaQuery.sizeOf(context).height;

    // ADMIN-05: the scene must be drawn in the area the sheet is NOT covering.
    //
    // Painted full-bleed at first, which put the user marker (at 88% of the height) and the
    // freshness caption underneath the metrics sheet — so the one fixed point the whole diagram
    // is drawn relative to was invisible, and the operator saw range rings around nothing. Found
    // on the handset; no test could see it.
    //
    // Listening to `_sheetExtent` rather than using setState for the same reason the sheet uses
    // it elsewhere: it reports continuously while dragging, and only this painter needs to
    // rebuild. The GL map is not even mounted in this mode.
    return Container(
      color: const Color(0xFF07090C),
      child: ValueListenableBuilder<double>(
        valueListenable: _sheetExtent,
        builder: (context, extent, _) {
          final reserved = (h * extent).clamp(0.0, h * 0.75);
          return Padding(
            padding: EdgeInsets.only(bottom: reserved),
            child: Stack(
              children: [
                Positioned.fill(
                  child: CustomPaint(
                    painter: AerialScenePainter(scene: scene, stale: stale),
                  ),
                ),
                // Never leave the operator to infer freshness from a still picture.
                Positioned(
                  left: 14,
                  bottom: 10,
                  child: _SceneCaption(scene: scene, stale: stale),
                ),
              ],
            ),
          );
        },
      ),
    );
  }

  Future<void> _sendGuidance(GuidanceType type) async {
    final isStop = type == GuidanceType.stop;
    if (isStop) {
      // Never block an emergency STOP retry behind a slow previous HTTP request.
      setState(() => _sendingStop = true);
    } else {
      if (!_steeringUnlocked || _sendingSteering) return;
      setState(() => _sendingSteering = true);
    }
    HapticFeedback.selectionClick();
    final res = await _guide.send(type, sessionId: _scene?.sessionId);
    if (!mounted) return;
    if (res.unauthorized && !_signedOutForReject) {
      _signedOutForReject = true;
      await widget.onSignOut();
      return;
    }
    if (res.wasOverridden) HapticFeedback.heavyImpact();
    setState(() {
      if (isStop) {
        _sendingStop = false;
      } else {
        _sendingSteering = false;
      }
      _lastGuidance = res;
    });
  }

  Future<void> _confirmSignOut() async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: _elevated,
        title: const Text('Disconnect from engine?'),
        content: const Text('You will need to re-enter the dashboard key to reconnect.'),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: const Text('Cancel'),
          ),
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(true),
            child: const Text('Sign out'),
          ),
        ],
      ),
    );
    if (ok == true) {
      await widget.onSignOut();
    }
  }

  @override
  Widget build(BuildContext context) {
    final size = MediaQuery.sizeOf(context);
    final wide = size.width >= 800;
    final fix = _client.latest;
    final top = MediaQuery.paddingOf(context).top;

    return AnnotatedRegion<SystemUiOverlayStyle>(
      // The map runs under the status bar, so the clock and icons have to be forced light —
      // Android will otherwise pick them from the (black) theme and put dark glyphs on a bright
      // map tile.
      value: SystemUiOverlayStyle.light,
      child: Scaffold(
        // Deliberately NOT wrapped in SafeArea: the map is full-bleed, edge to edge and under the
        // status bar, and only the controls inset themselves. That is the whole visual premise.
        body: Stack(
          children: [
            Positioned.fill(
              child: _aerial
                  ? _buildAerial()
                  : (_offlineMap ? _buildOfflineMap(fix) : _buildMap(fix)),
            ),

            // ADMIN-06: EMERGENCY STOP stays accessible and unobstructed in BOTH MAP and SCENE
            // views, kept clear of the left metrics panel (wide) and right map buttons (!aerial).
            ValueListenableBuilder<double>(
              valueListenable: _sheetExtent,
              builder: (context, extent, child) {
                final bottom = wide ? 24.0 : (size.height * extent + 14).clamp(0.0, size.height * 0.78);
                return Positioned(
                  left: wide ? _panelWidth + 28 : 14,
                  right: _aerial ? 14 : 74,
                  bottom: bottom,
                  child: Align(
                    alignment: Alignment.bottomCenter,
                    child: child,
                  ),
                );
              },
              child: GuidanceBar(
                sendingSteering: _sendingSteering,
                sendingStop: _sendingStop,
                unlocked: _steeringUnlocked,
                last: _lastGuidance,
                onToggleLock: () =>
                    setState(() => _steeringUnlocked = !_steeringUnlocked),
                onSend: _sendGuidance,
              ),
            ),

            // Status pill and the MAP/SCENE toggle, in ONE row.
            //
            // ADMIN-05: these were two overlapping `Positioned` children at first. The status
            // pill is full-width on a phone (`right: 14`), so it painted straight over the toggle
            // and the aerial view was unreachable on a real device. `flutter analyze` and 45
            // widget tests were green the whole time — only a screenshot pulled off the handset
            // showed the control was invisible. Sharing one Row makes the collision impossible
            // rather than merely fixed.
            Positioned(
              top: top + 10,
              left: 14,
              right: 14,
              child: Row(
                children: [
                  Expanded(
                    child: ValueListenableBuilder<int>(
                      valueListenable: _clock,
                      builder: (_, __, ___) => _StatusBar(
                        link: _link,
                        quiet: _client.isQuiet,
                        noPosition: _client.connectedWithoutPosition,
                        onSignOut: _confirmSignOut,
                      ),
                    ),
                  ),
                  const SizedBox(width: 10),
                  _ViewToggle(
                    aerial: _aerial,
                    onChanged: (v) => setState(() {
                      if (_aerial != v) {
                        _aerial = v;
                        if (v) {
                          _map = null;
                          _placed = false;
                        }
                      }
                    }),
                  ),
                ],
              ),
            ),

            if (_alerts.isNotEmpty)
              Positioned(
                top: top + 66,
                // In the wide layout the panel occupies the left 350 px from exactly this top
                // offset, so a full-width alert lands underneath it and the emergency text is
                // hidden behind the metrics — found on a phone in landscape, where an SOS banner
                // rendered as a red stripe with nothing readable on it. Start the alert beside
                // the panel there; keep it full-width when there is no panel to clear.
                left: wide ? _panelWidth + 28 : 14,
                right: 14,
                child: _AlertCard(
                  alert: _alerts.first,
                  queuedCount: _alerts.length - 1,
                  onDismiss: () => setState(() {
                    if (_alerts.isNotEmpty) _alerts.removeAt(0);
                  }),
                ),
              ),

            // Floating map controls, riding just above the sheet as it moves.
            // ADMIN-05: follow and recentre are MAP controls — they move a camera the scene
            // view does not have. Left visible at first, and on the handset the recentre button
            // sat directly on top of the STOP button, which is the one control in this app that
            // must never be hard to hit.
            if (!_aerial)
              ValueListenableBuilder<double>(
                valueListenable: _sheetExtent,
                builder: (context, extent, child) {
                  final lift = wide ? 24.0 : size.height * extent + 14;
                  return Positioned(right: 14, bottom: lift, child: child!);
                },
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (_supportsVectorMap) ...[
                    _RoundButton(
                      icon: _offlineMap
                          ? CupertinoIcons.map_fill
                          : CupertinoIcons.globe,
                      active: _offlineMap,
                      tooltip: _offlineMap
                          ? 'Switch to online vector map'
                          : 'Offline tactical grid',
                      onTap: () {
                        setState(() {
                          _offlineMap = !_offlineMap;
                          _map = null;
                          _placed = false;
                        });
                      },
                    ),
                    const SizedBox(height: 10),
                  ],
                  if (!_offlineMap) ...[
                    _RoundButton(
                      icon: _follow
                          ? CupertinoIcons.location_fill
                          : CupertinoIcons.location,
                      active: _follow,
                      tooltip: 'Follow',
                      onTap: () {
                        setState(() => _follow = !_follow);
                        final f = _client.latest;
                        if (_follow && f != null) _recentre(f);
                      },
                    ),
                    const SizedBox(height: 10),
                    _RoundButton(
                      icon: CupertinoIcons.scope,
                      tooltip: 'Centre',
                      onTap: fix == null ? null : () => _recentre(fix, reset: true),
                    ),
                  ],
                ],
              ),
            ),

            if (wide)
              Positioned(
                left: 14,
                top: top + 66,
                bottom: 14,
                width: _panelWidth,
                child: _Glass(
                  radius: _rSheet,
                  child: ValueListenableBuilder<int>(
                    valueListenable: _clock,
                    builder: (_, __, ___) => _Panel(
                      fix: fix,
                      age: _fmtAge(),
                      ageColour: _ageColour,
                      vitals: _vitals,
                      batteryFresh: !_client.fieldIsStale('battery'),
                      gyroDelivered: _client.fieldAge('gyro'),
                      scrollController: null,
                    ),
                  ),
                ),
              )
            else
              // Find My's sheet: draggable, snapping between a peek, a half and nearly full.
              NotificationListener<DraggableScrollableNotification>(
                onNotification: (n) {
                  _sheetExtent.value = n.extent;
                  return false;
                },
                child: DraggableScrollableSheet(
                  initialChildSize: _sheetMid,
                  minChildSize: _sheetMin,
                  maxChildSize: _sheetMax,
                  snap: true,
                  snapSizes: const [_sheetMin, _sheetMid, _sheetMax],
                  builder: (context, controller) => _Glass(
                    borderRadius: const BorderRadius.vertical(top: Radius.circular(_rSheet)),
                    child: ValueListenableBuilder<int>(
                      valueListenable: _clock,
                      builder: (_, __, ___) => _Panel(
                        fix: fix,
                        age: _fmtAge(),
                        ageColour: _ageColour,
                        vitals: _vitals,
                        batteryFresh: !_client.fieldIsStale('battery'),
                        gyroDelivered: _client.fieldAge('gyro'),
                        scrollController: controller,
                        grabber: true,
                      ),
                    ),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _buildOfflineMap(Fix? fix) {
    final stale = (_client.fixAge ?? Duration.zero) > TelemetryClient.deadAfter;
    final h = MediaQuery.sizeOf(context).height;
    return Container(
      color: const Color(0xFF07090C),
      child: ValueListenableBuilder<double>(
        valueListenable: _sheetExtent,
        builder: (context, extent, _) {
          final reserved = (h * extent).clamp(0.0, h * 0.72);
          return Padding(
            padding: EdgeInsets.only(bottom: reserved),
            child: Stack(
              children: [
                Positioned.fill(
                  child: CustomPaint(
                    painter: OfflineMapPainter(
                      fix: fix,
                      trail: List<Fix>.of(_client.trail),
                      stale: stale,
                    ),
                  ),
                ),
                Positioned(
                  left: 14,
                  top: MediaQuery.paddingOf(context).top + 64,
                  child: _Glass(
                    radius: 10,
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                      child: Text(
                        fix == null
                            ? 'OFFLINE GRID · waiting for GNSS fix'
                            : 'OFFLINE GRID · ${fix.lat.toStringAsFixed(5)}, ${fix.lon.toStringAsFixed(5)}',
                        style: const TextStyle(fontSize: 10.5, color: Colors.white70),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          );
        },
      ),
    );
  }

  Widget _buildMap(Fix? fix) {
    final here = fix == null ? null : Geographic(lon: fix.lon, lat: fix.lat);
    final stale = (_client.fixAge ?? Duration.zero) > TelemetryClient.deadAfter;

    return MapLibreMap(
      options: MapOptions(
        // Vector tiles, so the style's fill-extrusion layer has real building heights to
        // extrude. See _style3d.
        initStyle: _style3d,
        // A neutral world view until a real fix arrives. An arbitrary default city would read
        // as a location, and a caregiver would believe it.
        initCenter: here ?? const Geographic(lon: 0, lat: 20),
        initZoom: here == null ? 2 : _zoom3d,
        initPitch: here == null ? 0 : _pitch3d,
        // Let the operator tilt further than the default cap to inspect massing, but not to the
        // point where the ground plane disappears.
        maxPitch: 70,
      ),
      onMapCreated: (controller) {
        _map = controller;
        // A fix can arrive before the GL surface is ready, in which case the listener above had
        // no controller to move. Catch up here rather than leaving the map on the world view
        // with a perfectly good position already in hand.
        final f = _client.latest;
        if (f != null && !_placed) {
          _placed = true;
          controller.moveCamera(
            center: Geographic(lon: f.lon, lat: f.lat),
            zoom: _zoom3d,
            pitch: _pitch3d,
          );
        }
      },
      onEvent: (event) {
        // Dragging or rotating is an intent to look elsewhere, so it releases follow rather than
        // fighting the caregiver for the viewport on every heartbeat. Only USER gestures count —
        // reacting to camera events generally would make follow switch itself off the moment it
        // moved the camera.
        if (event is MapEventStartMoveCamera &&
            event.reason == CameraChangeReason.apiGesture &&
            _follow) {
          setState(() => _follow = false);
        }
      },
      layers: [
        // The accuracy circle is the honest part of this map, and it is a real polygon in
        // geographic coordinates rather than a pixel-radius circle, so it stays true to scale
        // at every zoom. Drawn only when the phone reported a radius; a missing accuracy is
        // stated in the readout as "n/r", never drawn as zero.
        if (here != null && fix!.accuracyM != null)
          PolygonLayer(
            polygons: [
              Feature(
                geometry: Polygon([
                  PositionSeries.from(circleRing(here, fix.accuracyM!)),
                ]),
              ),
            ],
            color: _accent.withValues(alpha: 0.14),
            outlineColor: _accent.withValues(alpha: 0.5),
          ),
        if (_client.trail.length > 1)
          PolylineLayer(
            polylines: [
              Feature(
                geometry: LineString.from([
                  for (final f in _client.trail) Geographic(lon: f.lon, lat: f.lat),
                ]),
              ),
            ],
            color: _accent.withValues(alpha: 0.55),
            width: 4,
          ),
      ],
      children: [
        if (here != null)
          WidgetLayer(markers: [
            Marker(
              point: here,
              size: const Size(26, 26),
              // flat: the dot lies on the ground plane and tilts with the buildings, instead of
              // standing up like a billboard and reading as floating above the scene.
              flat: true,
              child: _LocationDot(stale: stale),
            ),
          ]),
      ],
    );
  }
}

/// The blue dot, with the white ring and drop shadow the system marker has. Dimmed rather than
/// removed once the fix is old: the last known position is the thing a caregiver most needs when
/// a link drops.
class _LocationDot extends StatelessWidget {
  const _LocationDot({required this.stale});
  final bool stale;

  @override
  Widget build(BuildContext context) {
    return AnimatedOpacity(
      opacity: stale ? 0.4 : 1,
      duration: _motion,
      curve: _curve,
      child: Container(
        decoration: BoxDecoration(
          shape: BoxShape.circle,
          color: _accent,
          border: Border.all(color: Colors.white, width: 3),
          boxShadow: const [
            BoxShadow(color: Color(0x66000000), blurRadius: 6, offset: Offset(0, 2)),
          ],
        ),
      ),
    );
  }
}

// --------------------------------------------------------------------------- pieces

/// The floating link-state bar: a live dot, the state in words, and the way out.
class _StatusBar extends StatelessWidget {
  const _StatusBar({
    required this.link,
    required this.quiet,
    required this.noPosition,
    required this.onSignOut,
  });

  final LinkState link;
  final bool quiet;
  /// ADMIN-03: connected and receiving, but no position has ever arrived.
  final bool noPosition;
  final Future<void> Function() onSignOut;

  (Color, String) get _chip => switch (link) {
        LinkState.live when quiet => (_warn, 'Connected — no data for 8 s'),
        // Ordered after `quiet` on purpose: a dead stream is the more urgent of the two, and
        // saying "waiting for a position" about a link that stopped 20 s ago would be wrong.
        LinkState.live when noPosition => (_warn, 'Connected — waiting for a position'),
        LinkState.live => (_ok, 'Connected'),
        LinkState.connecting => (_warn, 'Connecting…'),
        LinkState.down => (_crit, 'Disconnected — retrying'),
        LinkState.rejected => (_crit, 'Key rejected'),
        _ => (_warn, 'Idle'),
      };

  @override
  Widget build(BuildContext context) {
    final (dot, text) = _chip;
    return _Glass(
      radius: 999,
      padding: const EdgeInsets.fromLTRB(14, 9, 6, 9),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          AnimatedContainer(
            duration: _motion,
            curve: _curve,
            width: 9,
            height: 9,
            decoration: BoxDecoration(
              color: dot,
              shape: BoxShape.circle,
              boxShadow: [BoxShadow(color: dot.withValues(alpha: 0.6), blurRadius: 7)],
            ),
          ),
          const SizedBox(width: 9),
          Flexible(
            child: AnimatedSwitcher(
              duration: _motion,
              switchInCurve: _curve,
              child: Text(
                text,
                key: ValueKey(text),
                overflow: TextOverflow.ellipsis,
                style: _tSub.copyWith(color: _label1, fontWeight: FontWeight.w500),
              ),
            ),
          ),
          const SizedBox(width: 6),
          _Press(
            onTap: () => onSignOut(),
            child: const Padding(
              padding: EdgeInsets.symmetric(horizontal: 10, vertical: 2),
              child: Icon(CupertinoIcons.square_arrow_right, size: 18, color: _label2),
            ),
          ),
        ],
      ),
    );
  }
}

/// A circular glass map control, the shape Apple Maps uses for its locate button.
class _RoundButton extends StatelessWidget {
  const _RoundButton({
    required this.icon,
    required this.tooltip,
    this.onTap,
    this.active = false,
  });

  final IconData icon;
  final String tooltip;
  final VoidCallback? onTap;
  final bool active;

  @override
  Widget build(BuildContext context) {
    return Tooltip(
      message: tooltip,
      child: _Press(
        onTap: onTap,
        scale: 0.9,
        child: _Glass(
          radius: 999,
          child: SizedBox(
            width: 46,
            height: 46,
            child: AnimatedContainer(
              duration: _motion,
              curve: _curve,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: active ? _accent.withValues(alpha: 0.9) : Colors.transparent,
              ),
              child: Icon(icon, size: 21, color: active ? Colors.white : _label1),
            ),
          ),
        ),
      ),
    );
  }
}

class _AlertCard extends StatelessWidget {
  const _AlertCard({
    required this.alert,
    required this.onDismiss,
    this.queuedCount = 0,
  });
  final Alert alert;
  final VoidCallback onDismiss;
  final int queuedCount;

  @override
  Widget build(BuildContext context) {
    // Solid red rather than glass: an emergency is the one thing here that must not depend on
    // whatever happens to be on the map behind it for its legibility.
    return Container(
      decoration: BoxDecoration(
        color: _crit,
        borderRadius: BorderRadius.circular(_rCard),
        boxShadow: const [
          BoxShadow(color: Color(0x59000000), blurRadius: 18, offset: Offset(0, 6)),
        ],
      ),
      padding: const EdgeInsets.fromLTRB(14, 12, 6, 12),
      child: Row(children: [
        const Icon(CupertinoIcons.exclamationmark_triangle_fill,
            color: Colors.white, size: 20),
        const SizedBox(width: 12),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                  queuedCount > 0
                      ? '${alert.title} (+$queuedCount queued)'
                      : alert.title,
                  style: _tHead.copyWith(color: Colors.white, fontWeight: FontWeight.w700)),
              if (alert.detail.isNotEmpty)
                Text(alert.detail,
                    style: _tSub.copyWith(color: Colors.white.withValues(alpha: 0.93))),
            ],
          ),
        ),
        _Press(
          onTap: onDismiss,
          child: const Padding(
            padding: EdgeInsets.symmetric(horizontal: 12, vertical: 6),
            child: Icon(CupertinoIcons.xmark, color: Colors.white, size: 17),
          ),
        ),
      ]),
    );
  }
}

/// Offline zero-network GNSS coordinate & breadcrumb grid painter for air-gapped LAN setups.
class OfflineMapPainter extends CustomPainter {
  const OfflineMapPainter({
    required this.fix,
    required this.trail,
    required this.stale,
  });

  final Fix? fix;
  final List<Fix> trail;
  final bool stale;

  static const _earthMPerDegLat = 111320.0;

  @override
  void paint(Canvas canvas, Size size) {
    final center = Offset(size.width / 2, size.height / 2);
    final gridPaint = Paint()
      ..color = Colors.white.withValues(alpha: 0.08)
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.0;

    // Responsive scale so 100 m ring always fits inside the visible viewport.
    final pxPerM = (math.min(size.width, size.height) * 0.42 / 100.0).clamp(0.8, 3.0);
    for (final rM in const [25.0, 50.0, 100.0]) {
      final radius = rM * pxPerM;
      canvas.drawCircle(center, radius, gridPaint);
      final tp = TextPainter(
        text: TextSpan(
          text: '${rM.toStringAsFixed(0)}m',
          style: TextStyle(fontSize: 9, color: Colors.white.withValues(alpha: 0.35)),
        ),
        textDirection: TextDirection.ltr,
      )..layout();
      tp.paint(canvas, Offset(center.dx + 4, center.dy - radius - 12));
    }
    canvas.drawLine(Offset(center.dx, 0), Offset(center.dx, size.height), gridPaint);
    canvas.drawLine(Offset(0, center.dy), Offset(size.width, center.dy), gridPaint);

    final f = fix;
    if (f == null) return;

    final cosLat = math.cos(f.lat * math.pi / 180.0).abs().clamp(1e-4, 1.0);
    Offset toPx(Fix p) {
      final dyM = (p.lat - f.lat) * _earthMPerDegLat;
      final dxM = (p.lon - f.lon) * _earthMPerDegLat * cosLat;
      return Offset(center.dx + dxM * pxPerM, center.dy - dyM * pxPerM);
    }

    if (f.accuracyM != null && f.accuracyM! > 0) {
      final accPaint = Paint()
        ..color = _accent.withValues(alpha: 0.16)
        ..style = PaintingStyle.fill;
      canvas.drawCircle(center, (f.accuracyM! * pxPerM).clamp(8.0, size.width), accPaint);
    }

    if (trail.length > 1) {
      final path = Path();
      final first = toPx(trail.first);
      path.moveTo(first.dx, first.dy);
      for (final pt in trail.skip(1)) {
        final o = toPx(pt);
        path.lineTo(o.dx, o.dy);
      }
      canvas.drawPath(
        path,
        Paint()
          ..color = _accent.withValues(alpha: 0.65)
          ..style = PaintingStyle.stroke
          ..strokeWidth = 3.0
          ..strokeCap = StrokeCap.round
          ..strokeJoin = StrokeJoin.round,
      );
    }

    canvas.drawCircle(
      center,
      10,
      Paint()..color = (_accent).withValues(alpha: stale ? 0.45 : 1.0),
    );
    canvas.drawCircle(
      center,
      10,
      Paint()
        ..color = Colors.white.withValues(alpha: stale ? 0.6 : 1.0)
        ..style = PaintingStyle.stroke
        ..strokeWidth = 3.0,
    );
  }

  @override
  bool shouldRepaint(covariant OfflineMapPainter oldDelegate) {
    if (oldDelegate.fix != fix ||
        oldDelegate.stale != stale ||
        oldDelegate.trail.length != trail.length) {
      return true;
    }
    for (var i = 0; i < trail.length; i++) {
      if (!trail[i].samePlaceAs(oldDelegate.trail[i])) return true;
    }
    return false;
  }
}

class _Panel extends StatelessWidget {
  const _Panel({
    required this.fix,
    required this.age,
    required this.ageColour,
    required this.vitals,
    required this.scrollController,
    this.batteryFresh = false,
    this.gyroDelivered,
    this.grabber = false,
  });

  final bool batteryFresh;

  /// ADMIN-07. How long since a `gyro` block actually ARRIVED, as opposed to the sensor-lane
  /// freshness the engine reports inside it. Two different questions: the engine can truthfully
  /// say the gyro lane was GOOD at the moment it sent the block, and that block can still be
  /// thirty seconds old by the time it is being looked at.
  final Duration? gyroDelivered;

  final Fix? fix;
  final String age;
  final Color ageColour;
  final Map<String, dynamic> vitals;
  final ScrollController? scrollController;
  final bool grabber;

  static String _motionText(dynamic raw) {
    if (raw is Map) {
      final s = '${raw['state'] ?? ''}'.trim();
      return s.isEmpty ? '—' : s;
    }
    final s = '${raw ?? ''}'.trim();
    return s.isEmpty || s == 'null' ? '—' : s;
  }

  static String _n(double? v, String unit, {int digits = 0}) =>
      v == null ? 'n/r' : '${v.toStringAsFixed(digits)}$unit';

  static String _compass(double deg) {
    const names = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
    return names[(((deg % 360) + 360) % 360 / 45).round() % 8];
  }

  @override
  Widget build(BuildContext context) {
    return ListView(
      controller: scrollController,
      padding: EdgeInsets.fromLTRB(16, grabber ? 8 : 18, 16, 24),
      children: [
        if (grabber)
          Center(
            child: Container(
              width: 36,
              height: 5,
              margin: const EdgeInsets.only(bottom: 14),
              decoration: BoxDecoration(
                color: _label3,
                borderRadius: BorderRadius.circular(999),
              ),
            ),
          ),
        const Text(kAppName, style: _tTitle),
        const SizedBox(height: 2),
        const Text('Live location', style: _tSub),
        const SizedBox(height: 16),
        // Fix age leads, ahead of the coordinates: a position is only as good as its age, and
        // this is the number that says whether to trust the dot at all.
        Row(children: [
          Expanded(child: MetricTile(label: 'Fix age', value: age, stripe: ageColour)),
          const SizedBox(width: 10),
          Expanded(child: MetricTile(label: 'Accuracy', value: _n(fix?.accuracyM, ' m'))),
        ]),
        const SizedBox(height: 10),
        Row(children: [
          Expanded(
            child: MetricTile(label: 'Speed', value: _n(fix?.speedMps, ' m/s', digits: 1)),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: MetricTile(
              label: 'Heading',
              value: fix?.bearingDeg == null
                  ? 'n/r'
                  : '${fix!.bearingDeg!.toStringAsFixed(0)}° ${_compass(fix!.bearingDeg!)}',
            ),
          ),
        ]),
        const SizedBox(height: 18),
        _Group(children: [
          _Row('Coordinates',
              fix == null ? '—' : '${fix!.lat.toStringAsFixed(6)}, ${fix!.lon.toStringAsFixed(6)}'),
          _Row('Source', fix?.fixType ?? '—'),
          _Row('Motion', _motionText(vitals['motion_state'])),
          // ADMIN-02. Shown ONLY when the engine says the reading came from the phone.
          //
          // The engine falls back to the laptop's own battery when the phone bridge is not
          // streaming, which is correct for its governance tier and actively misleading here:
          // this row sits under "Source: phone GNSS", so a caregiver reads it as the charge left
          // in the assisted person's phone — the number that says whether the navigation aid is
          // about to switch off. A mains-powered laptop reporting 84% while that phone is nearly
          // flat is worse than no number at all, so an unattributed reading renders as "—".
          _Row(
            'Battery',
            (vitals['battery'] is num && vitals['battery_source'] == 'phone' && batteryFresh)
                ? '${(vitals['battery'] as num).toStringAsFixed(0)}%'
                : '—',
          ),
        ]),
        const SizedBox(height: 18),
        _GyroSection(gyro: vitals['gyro'], delivered: gyroDelivered),
        const SizedBox(height: 16),
        const Text(
          'A phone GNSS fix is roughly 3–5 m at best and much worse indoors. The shaded circle '
          'is the accuracy the phone reported, not a guarantee. "n/r" means the phone did not '
          'report that value — it is not zero.',
          style: _tFoot,
        ),
      ],
    );
  }
}

class MetricTile extends StatelessWidget {
  const MetricTile({super.key, required this.label, required this.value, this.stripe});
  final String label;
  final String value;
  final Color? stripe;

  @override
  Widget build(BuildContext context) {
    // The severity stripe is a real element, not a thick left BorderSide.
    //
    // BoxDecoration requires a UNIFORM border when borderRadius is set, and a 3px left against
    // 1px elsewhere is not uniform — the decoration then fails to paint and the tile renders
    // empty. Found by running it: the fix-age tile was the only one with a stripe, and the only
    // one that came up blank on the emulator while its neighbours drew correctly.
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        color: _elevated2.withValues(alpha: 0.65),
        borderRadius: BorderRadius.circular(_rCard),
        border: Border.all(color: _hairline, width: 0.5),
      ),
      // IntrinsicHeight is load-bearing: a Row with CrossAxisAlignment.stretch asks its children
      // to fill the cross axis, but inside a Column the Row's own height comes FROM its children —
      // a circular constraint that lays out to nothing and takes the whole panel with it. This
      // gives the Row a real height first, so the stripe has something to stretch to.
      child: IntrinsicHeight(
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (stripe != null)
              AnimatedContainer(
                duration: _motion,
                curve: _curve,
                width: 3.5,
                color: stripe,
              ),
            Expanded(
              child: Padding(
                padding: const EdgeInsets.fromLTRB(12, 11, 12, 12),
                child: _body(),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _body() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(label.toUpperCase(),
            style: const TextStyle(
              color: _label3,
              fontSize: 10.5,
              fontWeight: FontWeight.w600,
              letterSpacing: 0.8,
            )),
        const SizedBox(height: 4),
        // Tabular figures so a changing number does not shuffle the ones beside it, and an
        // animated swap so it reads as an update rather than a repaint.
        AnimatedSwitcher(
          duration: _motion,
          switchInCurve: _curve,
          child: Text(
            value,
            key: ValueKey(value),
            style: const TextStyle(
              fontSize: 21,
              fontWeight: FontWeight.w600,
              letterSpacing: -0.5,
              color: _label1,
              fontFeatures: [FontFeature.tabularFigures()],
            ),
          ),
        ),
      ],
    );
  }
}

class _Row extends StatelessWidget {
  const _Row(this.label, this.value);
  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 11, horizontal: 14),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(label, style: _tBody.copyWith(color: _label2)),
          const SizedBox(width: 12),
          Flexible(
            child: Text(
              value,
              textAlign: TextAlign.right,
              style: _tBody.copyWith(
                color: _label1,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
            ),
          ),
        ],
      ),
    );
  }
}


/// GYRO-01. Sensor diagnostics for the gyroscope lane.
///
/// Every value here comes from `telemetry.data.gyro`, which the engine fills from real counters in
/// `PhoneBridgeSource`. Nothing is defaulted, estimated or placeholder: when the engine has not
/// sent a gyro block at all — no phone attached, or capture not started — this renders as absent
/// rather than as a row of zeroes, because "0.000 rad/s at 0 Hz" and "no data" look identical to a
/// reader and mean opposite things.
///
/// Two fields the §13 wishlist asks for are deliberately NOT shown: a per-sensor sequence number
/// and a phone-side dropped count. The protocol carries neither, and adding them would grow every
/// IMU packet to serve a diagnostic. Showing them as zero would be a fabricated statistic, which
/// is worse than a smaller honest panel.
class _GyroSection extends StatelessWidget {
  const _GyroSection({required this.gyro, this.delivered});
  final dynamic gyro;

  /// ADMIN-07. Age of the DELIVERY, not of the sensor reading.
  final Duration? delivered;

  static String _n(dynamic v, {int digits = 3}) =>
      v is num ? v.toDouble().toStringAsFixed(digits) : 'n/r';

  @override
  Widget build(BuildContext context) {
    final g = gyro is Map ? gyro as Map : null;

    if (g == null) {
      return _Group(children: [
        _Row('Gyroscope', 'no data from engine'),
      ]);
    }

    // ADMIN-07: the block is RETAINED between heartbeats, so say how old the delivery is.
    // Without this the merge would be the frozen-dot lie in miniature — a panel of plausible
    // numbers with no indication they stopped updating.
    final d = delivered;
    final deliveryStale = d == null || d > const Duration(seconds: 6);

    final freshness = '${g['freshness'] ?? 'NO DATA'}';
    final colour = switch (freshness) {
      'GOOD' => _ok,
      'STALE' => _warn,
      'DISCONNECTED' => _crit,
      _ => _label3,
    };
    final age = g['age_ms'];
    final usedByNav = g['used_by_navigation'] == true;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Padding(
          padding: const EdgeInsets.only(left: 4, bottom: 8),
          child: Row(children: [
            Text('GYROSCOPE',
                style: _tFoot.copyWith(
                    color: _label3, fontWeight: FontWeight.w600, letterSpacing: 0.8)),
            const SizedBox(width: 8),
            // The freshness dot animates only when the state changes — no idle loop.
            AnimatedContainer(
              duration: _motion,
              curve: _curve,
              width: 7,
              height: 7,
              decoration: BoxDecoration(color: colour, shape: BoxShape.circle),
            ),
            const SizedBox(width: 6),
            Text(freshness, style: _tFoot.copyWith(color: colour)),
          ]),
        ),
        _Group(children: [
          _Row('Update rate', g['rate_hz'] is num ? '${_n(g['rate_hz'], digits: 1)} Hz' : 'n/r'),
          _Row('Last sample', age is num ? '${_n(age, digits: 0)} ms ago' : 'n/r'),
          _Row('Samples received', '${g['samples'] ?? 'n/r'}'),
          _Row('Batches', '${g['batches'] ?? 'n/r'}'),
          _Row('Parse failures', '${g['parse_failures'] ?? 'n/r'}'),
          _Row('X', '${_n(g['x'])} rad/s'),
          _Row('Y', '${_n(g['y'])} rad/s'),
          _Row('Z', '${_n(g['z'])} rad/s'),
          _Row('Clock offset', g['clock_estimated'] == true ? 'estimated' : 'not established'),
        ]),
        const SizedBox(height: 8),
        // ADMIN-07: delivery age, whenever the block is not obviously current.
        if (deliveryStale)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 4),
            child: Text(
              d == null
                  ? 'No gyro block has arrived in this session.'
                  : 'Last gyro update ${d.inSeconds}s ago — the engine sends this on its 2s '
                    'heartbeat, so anything beyond that means the lane has gone quiet.',
              style: _tFoot.copyWith(color: _warn),
            ),
          ),
        if (deliveryStale) const SizedBox(height: 6),

        // §14: the distinction that must never be blurred. Showing live gyro values invites a
        // reader to assume the navigation system is using them. It is not.
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 4),
          child: Text(
            usedByNav
                ? 'Consumed by navigation.'
                : 'Received and decoded for telemetry only — not currently used in navigation '
                  'or safety decisions.',
            style: _tFoot,
          ),
        ),
      ],
    );
  }
}
