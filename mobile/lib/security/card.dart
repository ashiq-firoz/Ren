/// Card helpers for the secure entry sheet (P-6..P-13). Values only ever live in the sheet's controllers and are
/// handed straight to the payment page; nothing here logs, stores or sends them.
library;

bool luhnValid(String input) {
  final digits = input.replaceAll(RegExp(r'\D'), '');
  if (digits.length < 12 || digits.length > 19) return false;
  var sum = 0;
  for (var i = 0; i < digits.length; i++) {
    var d = int.parse(digits[digits.length - 1 - i]);
    if (i.isOdd) {
      d *= 2;
      if (d > 9) d -= 9;
    }
    sum += d;
  }
  return sum % 10 == 0;
}

/// MM/YY, not in the past.
bool expiryValid(String input, {DateTime? now}) {
  final m = RegExp(r'^\s*(0[1-9]|1[0-2])\s*/\s*(\d{2})\s*$').firstMatch(input);
  if (m == null) return false;
  final month = int.parse(m.group(1)!);
  final year = 2000 + int.parse(m.group(2)!);
  final today = now ?? DateTime.now();
  return year > today.year || (year == today.year && month >= today.month);
}

String formatCardNumber(String input) {
  final digits = input.replaceAll(RegExp(r'\D'), '');
  final out = StringBuffer();
  for (var i = 0; i < digits.length && i < 19; i++) {
    if (i > 0 && i % 4 == 0) out.write(' ');
    out.write(digits[i]);
  }
  return out.toString();
}

/// Text a user typed into chat that looks like a card number — the composer refuses to send it (P-11).
bool containsCardNumber(String text) {
  for (final m in RegExp(r'(?:\d[ -]?){12,18}\d').allMatches(text)) {
    if (luhnValid(m.group(0)!)) return true;
  }
  return false;
}
