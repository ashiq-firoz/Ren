/// Second line of the Credential Lock and payment rules (FR-6.2, P-7..P-16): whatever text reaches the model, the
/// memory palace or the audit log is scrubbed of card numbers, CVV/expiry, OTPs/PINs and spoken passwords.
library;

import 'card.dart';

final _digitRun = RegExp(r'(?<![\d.])(?:\d[ -]?){12,18}\d(?![\d.])');
final _cvv = RegExp(r'\b(cvv2?|cvc2?|cid|security code)\b\s*[:=#-]?\s*\d{3,4}\b', caseSensitive: false);
final _expiry = RegExp(r'\b(exp(?:iry|iration)?(?: date)?)\b\s*[:=#-]?\s*(0[1-9]|1[0-2])\s*/\s*(\d{2}|\d{4})\b',
    caseSensitive: false);
final _otp = RegExp(
    r'\b(otp|one[- ]time (?:password|code)|verification code|upi pin|m?pin)\b(\s*(?:is|:|=|-)?\s*)\d{4,8}\b',
    caseSensitive: false);
final _secret = RegExp(r'\b(password|passcode|passwd)\b(\s*(?:is|:|=|-)\s*)(\S+)', caseSensitive: false);

/// Argument / field names that must never appear in a tool call or an audit entry (P-16).
final sensitiveKey = RegExp(
    r'(^|_)(password|passwd|passcode|pin|mpin|otp|cvv|cvc|card_?number|card_?no|pan|expiry|exp_?month|exp_?year|'
    r'cardholder|upi_?pin|vpa_?pin|secret|token)($|_)',
    caseSensitive: false);

/// Returns the cleaned text and the kinds of data removed.
(String, List<String>) redact(String text) {
  if (text.isEmpty) return (text, const []);
  final kinds = <String>{};
  var out = text.replaceAllMapped(_digitRun, (m) {
    if (luhnValid(m.group(0)!.replaceAll(RegExp(r'\D'), ''))) {
      kinds.add('card_number');
      return '[card number removed]';
    }
    return m.group(0)!;
  });
  String apply(RegExp rx, String kind, String Function(Match) repl) {
    var hit = false;
    final r = out.replaceAllMapped(rx, (m) {
      hit = true;
      return repl(m);
    });
    if (hit) kinds.add(kind);
    return r;
  }

  out = apply(_cvv, 'cvv', (m) => '${m.group(1)} [removed]');
  out = apply(_expiry, 'card_expiry', (m) => '${m.group(1)} [removed]');
  out = apply(_otp, 'otp', (m) => '${m.group(1)}${m.group(2)}[removed]');
  out = apply(_secret, 'password', (m) => '${m.group(1)}${m.group(2)}[removed]');
  return (out, (kinds.toList()..sort()));
}

/// Recursively redacts strings and blanks sensitive keys in JSON-like values.
Object? scrub(Object? value, [int depth = 0]) {
  if (depth > 8) return null;
  if (value is String) return redact(value).$1;
  if (value is List) return [for (final v in value.take(500)) scrub(v, depth + 1)];
  if (value is Map) {
    return {
      for (final e in value.entries)
        '${e.key}': sensitiveKey.hasMatch('${e.key}') ? '[removed]' : scrub(e.value, depth + 1),
    };
  }
  return value;
}

List<String> sensitiveKeys(Object? value, [int depth = 0]) {
  if (depth > 8) return const [];
  final found = <String>[];
  if (value is Map) {
    for (final e in value.entries) {
      if (sensitiveKey.hasMatch('${e.key}')) found.add('${e.key}');
      found.addAll(sensitiveKeys(e.value, depth + 1));
    }
  } else if (value is List) {
    for (final v in value.take(200)) {
      found.addAll(sensitiveKeys(v, depth + 1));
    }
  }
  return found;
}
