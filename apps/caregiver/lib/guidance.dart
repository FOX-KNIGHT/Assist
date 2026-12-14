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

import 'package:http/http.dart' as http;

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
  });

  final GuidanceOutcome outcome;
  final String commandId;
  final String? reason;
  final Map<String, dynamic>? blockedBy;
  final DateTime? at;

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
    Future<http.Response> Function(Uri, Map<String, String>, String)? send,
  }) : _send = send ?? _defaultSend;

  final String host;
  final String key;
  final Future<http.Response> Function(Uri, Map<String, String>, String) _send;

  int _seq = 0;

  static Future<http.Response> _defaultSend(
          Uri url, Map<String, String> headers, String body) =>
      http.post(url, headers: headers, body: body).timeout(const Duration(seconds: 4));

  Uri get _uri {
    final h = host.trim().replaceAll(RegExp(r'^https?://'), '');
    final secure = host.startsWith('https://');
    return Uri.parse('${secure ? 'https' : 'http'}://$h/api/guidance');
  }

  /// A stable id per command, so a retry on a flaky link cannot make the user hear the same
  /// instruction twice — the engine deduplicates on it.
  String nextCommandId() => 'op-${DateTime.now().millisecondsSinceEpoch}-${_seq++}';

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
      final r = await _send(_uri, {
        'Content-Type': 'application/json',
        'Authorization': 'Bearer $key',
      }, body);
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
