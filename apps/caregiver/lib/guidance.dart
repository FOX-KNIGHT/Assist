/// guidance.dart — sending an operator instruction, and being honest about what happened to it.
///
/// ADMIN-06.
///
/// The single most important thing for this file's UI to communicate: **the operator does not
/// command the user.** They make a request, and local perception on the phone decides whether the
/// user hears it. An operator is looking at a feed that is at best ~100 ms old over a link that
/// may be much worse, and cannot see what the depth model sees on the current frame — so "is it
/// safe to step right" is not their question to answer.
///
/// That means this UI must never show a sent command as "done". It shows what the engine actually
/// decided, including `safetyOverride`, which is a normal and correct outcome rather than an
/// error.
library;

import 'dart:convert';
import 'dart:math' as math;

import 'package:http/http.dart' as http;

/// Normalize a user-entered engine address into an `http(s)://` or `ws(s)://` [Uri].
/// Handles bare `host:port`, `http://`, `https://`, `ws://`, `wss://`, and trailing slashes.
Uri normalizeEngineUri(
  String rawHost, {
  required String path,
  bool ws = false,
  Map<String, String>? queryParameters,
}) {
  var h = rawHost.trim();
  final lower = h.toLowerCase();
  final secure = lower.startsWith('https://') || lower.startsWith('wss://');
  h = h.replaceFirst(RegExp(r'^(https?|wss?)://', caseSensitive: false), '');
  while (h.endsWith('/')) {
    h = h.substring(0, h.length - 1);
  }
  final scheme = ws ? (secure ? 'wss' : 'ws') : (secure ? 'https' : 'http');
  final base = Uri.parse('$scheme://$h');
  final normalizedPath = path.startsWith('/') ? path : '/$path';
  return base.replace(
    path: normalizedPath,
    queryParameters: queryParameters == null || queryParameters.isEmpty ? null : queryParameters,
  );
}

/// True when [rawHost] resolves to a loopback or RFC1918/link-local LAN address.
bool isLocalOrLanHost(String rawHost) {
  final uri = normalizeEngineUri(rawHost, path: '/');
  final host = uri.host.toLowerCase();
  if (host == 'localhost' || host == '127.0.0.1' || host == '::1' || host == '10.0.2.2' || host.endsWith('.local')) {
    return true;
  }
  final m = RegExp(r'^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$').firstMatch(host);
  if (m == null) return false;
  final a = int.parse(m.group(1)!);
  final b = int.parse(m.group(2)!);
  return a == 10 || (a == 192 && b == 168) || (a == 172 && b >= 16 && b <= 31) || (a == 169 && b == 254);
}

/// The command vocabulary. Mirrors `guidance.py`; there is deliberately no free-text option —
/// arbitrary operator text reaching a speech engine pointed at a blind pedestrian is a remote code
/// execution problem wearing a different hat.
enum GuidanceType { turnLeft, turnRight, moveForward, stop, waypoint, cancel }

extension GuidanceTypeWire on GuidanceType {
  String get wire => switch (this) {
        GuidanceType.turnLeft => 'TURN_LEFT',
        GuidanceType.turnRight => 'TURN_RIGHT',
        GuidanceType.moveForward => 'MOVE_FORWARD',
        GuidanceType.stop => 'STOP',
        GuidanceType.waypoint => 'WAYPOINT',
        GuidanceType.cancel => 'CANCEL',
      };

  String get label => switch (this) {
        GuidanceType.turnLeft => 'Turn left',
        GuidanceType.turnRight => 'Turn right',
        GuidanceType.moveForward => 'Forward',
        GuidanceType.stop => 'Stop',
        GuidanceType.waypoint => 'Waypoint',
        GuidanceType.cancel => 'Cancel',
      };
}

/// What the engine did with it. `safetyOverride` is not a failure — it is the system working.
enum GuidanceOutcome { pending, accepted, rejected, expired, safetyOverride, superseded, duplicate, error }

GuidanceOutcome outcomeFrom(String? s) => switch (s) {
      'accepted' => GuidanceOutcome.accepted,
      'rejected' => GuidanceOutcome.rejected,
      'expired' => GuidanceOutcome.expired,
      'safety_override' => GuidanceOutcome.safetyOverride,
      'superseded' => GuidanceOutcome.superseded,
      'duplicate' => GuidanceOutcome.duplicate,
      _ => GuidanceOutcome.error,
    };

/// Operator-facing wording. Deliberately explains WHY rather than just labelling the state — an
/// operator whose instruction was refused needs to understand that the system disagreed on the
/// basis of something it can see and they cannot.
String outcomeLabel(GuidanceOutcome o) => switch (o) {
      GuidanceOutcome.pending => 'Sending…',
      GuidanceOutcome.accepted => 'Delivered',
      GuidanceOutcome.rejected => 'Rejected',
      GuidanceOutcome.expired => 'Expired before delivery',
      GuidanceOutcome.safetyOverride => 'Overridden by on-device safety',
      GuidanceOutcome.superseded => 'Replaced by a newer instruction',
      GuidanceOutcome.duplicate => 'Already sent',
      GuidanceOutcome.error => 'Could not reach the engine',
    };

class GuidanceResult {
  GuidanceResult({
    required this.outcome,
    required this.commandId,
    this.reason,
    this.blockedBy,
    this.at,
    this.unauthorized = false,
  });

  final GuidanceOutcome outcome;
  final String commandId;
  final String? reason;
  final Map<String, dynamic>? blockedBy;
  final DateTime? at;
  final bool unauthorized;

  /// True when local perception refused the instruction. The UI colours this distinctly: it is
  /// the system doing its job, not a fault.
  bool get wasOverridden => outcome == GuidanceOutcome.safetyOverride;

  static GuidanceResult fromJson(Map<String, dynamic> j) => GuidanceResult(
        outcome: outcomeFrom(j['outcome'] as String?),
        commandId: (j['command_id'] as String?) ?? '',
        reason: j['reason'] as String?,
        blockedBy: j['blocked_by'] as Map<String, dynamic>?,
        at: DateTime.now(),
      );
}

/// Posts structured commands to the engine.
///
/// `send` is injectable so the whole outcome-handling path is testable without a socket — the
/// interesting logic here is what happens to a refusal, a timeout and a malformed reply, and none
/// of that should need a running orchestrator to exercise.
class GuidanceClient {
  GuidanceClient({
    required this.host,
    required this.key,
    http.Client? client,
    Future<http.Response> Function(Uri, Map<String, String>, String)? send,
  })  : _client = send == null ? (client ?? http.Client()) : null,
        _send = send;

  final String host;
  final String key;
  final http.Client? _client;
  final Future<http.Response> Function(Uri, Map<String, String>, String)? _send;
  final math.Random _rng = math.Random.secure();

  void close() => _client?.close();

  Future<http.Response> _post(Uri url, Map<String, String> headers, String body) {
    final injected = _send;
    if (injected != null) return injected(url, headers, body);
    return _client!.post(url, headers: headers, body: body).timeout(const Duration(seconds: 4));
  }

  Uri get _uri => normalizeEngineUri(host, path: '/api/guidance');

  /// UUID v4 command id so retries across app restarts or flaky links never collide.
  String nextCommandId() {
    final bytes = List<int>.generate(16, (_) => _rng.nextInt(256));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    String hex(int b) => b.toRadixString(16).padLeft(2, '0');
    final h = bytes.map(hex).join();
    return '${h.substring(0, 8)}-${h.substring(8, 12)}-${h.substring(12, 16)}-${h.substring(16, 20)}-${h.substring(20, 32)}';
  }

  Future<GuidanceResult> send(
    GuidanceType type, {
    String? sessionId,
    double? directionDeg,
    double? distanceM,
    String? commandId,
    String? operator,
  }) async {
    final id = commandId ?? nextCommandId();
    final body = jsonEncode({
      'type': type.wire,
      'command_id': id,
      if (sessionId != null) 'session_id': sessionId,
      if (directionDeg != null) 'direction_deg': directionDeg,
      if (distanceM != null) 'distance_m': distanceM,
      if (operator != null) 'operator': operator,
    });
    try {
      final r = await _post(_uri, {
        'Content-Type': 'application/json',
        'Authorization': 'Bearer $key',
      }, body);
      if (r.statusCode == 401 || r.statusCode == 403) {
        return GuidanceResult(
          outcome: GuidanceOutcome.error,
          commandId: id,
          reason: 'Dashboard key rejected (HTTP ${r.statusCode})',
          unauthorized: true,
        );
      }
      if (r.statusCode != 200) {
        return GuidanceResult(
            outcome: GuidanceOutcome.error,
            commandId: id,
            reason: 'engine returned HTTP ${r.statusCode}');
      }
      final decoded = jsonDecode(r.body);
      if (decoded is! Map<String, dynamic>) {
        return GuidanceResult(
            outcome: GuidanceOutcome.error, commandId: id, reason: 'malformed reply');
      }
      return GuidanceResult.fromJson(decoded);
    } catch (e) {
      // Never throw into the UI: an operator needs to see that the instruction did NOT land, not
      // a crashed panel that leaves them assuming it did.
      return GuidanceResult(
          outcome: GuidanceOutcome.error, commandId: id, reason: '$e');
    }
  }
}
