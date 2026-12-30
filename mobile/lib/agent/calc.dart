import 'dart:math' as math;

/// Exact arithmetic for the agent (prices, splits, conversions) — models are unreliable at it.
/// Supports + - * / % ^, parentheses, unary minus, pi, e and sqrt abs round floor ceil ln log sin cos tan min max pow.
double calculate(String expression) => _Parser(expression).parse();

class _Parser {
  // "1,24,999" / "12,000" thousands separators go; argument commas ("round(x, 2)") stay
  _Parser(String s)
      : src = s
            .replaceAllMapped(RegExp(r'(\d),(?=\d{2,3}(?!\d))'), (m) => m.group(1)!)
            .replaceAll('×', '*')
            .replaceAll('÷', '/');

  final String src;
  int pos = 0;

  double parse() {
    final v = _expr();
    _ws();
    if (pos < src.length) throw FormatException('Unexpected "${src[pos]}"');
    return v;
  }

  void _ws() {
    while (pos < src.length && src[pos].trim().isEmpty) {
      pos++;
    }
  }

  bool _eat(String c) {
    _ws();
    if (pos < src.length && src[pos] == c) {
      pos++;
      return true;
    }
    return false;
  }

  double _expr() {
    var v = _term();
    while (true) {
      if (_eat('+')) {
        v += _term();
      } else if (_eat('-')) {
        v -= _term();
      } else {
        return v;
      }
    }
  }

  double _term() {
    var v = _power();
    while (true) {
      if (_eat('*')) {
        v *= _power();
      } else if (_eat('/')) {
        final d = _power();
        if (d == 0) throw const FormatException('Division by zero');
        v /= d;
      } else if (_eat('%')) {
        v %= _power();
      } else {
        return v;
      }
    }
  }

  double _power() {
    final base = _unary();
    if (_eat('^')) return math.pow(base, _power()).toDouble();
    return base;
  }

  double _unary() {
    if (_eat('-')) return -_unary();
    if (_eat('+')) return _unary();
    return _atom();
  }

  double _atom() {
    _ws();
    if (_eat('(')) {
      final v = _expr();
      if (!_eat(')')) throw const FormatException('Missing )');
      return v;
    }
    final num = RegExp(r'\d+(\.\d+)?([eE][-+]?\d+)?|\.\d+').matchAsPrefix(src, pos);
    if (num != null) {
      pos = num.end;
      return double.parse(num.group(0)!);
    }
    final id = RegExp(r'[a-zA-Z]+').matchAsPrefix(src, pos);
    if (id == null) throw FormatException(pos < src.length ? 'Unexpected "${src[pos]}"' : 'Unexpected end');
    pos = id.end;
    final name = id.group(0)!.toLowerCase();
    if (name == 'pi') return math.pi;
    if (name == 'e') return math.e;
    if (!_eat('(')) throw FormatException('Unknown name "$name"');
    final args = <double>[_expr()];
    while (_eat(',')) {
      args.add(_expr());
    }
    if (!_eat(')')) throw const FormatException('Missing )');
    double one() => args.first;
    return switch (name) {
      'sqrt' => math.sqrt(one()),
      'abs' => one().abs(),
      'round' => args.length > 1 ? (one() * math.pow(10, args[1])).round() / math.pow(10, args[1]) : one().roundToDouble(),
      'floor' => one().floorToDouble(),
      'ceil' => one().ceilToDouble(),
      'ln' => math.log(one()),
      'log' => math.log(one()) / math.ln10,
      'sin' => math.sin(one()),
      'cos' => math.cos(one()),
      'tan' => math.tan(one()),
      'min' => args.reduce(math.min),
      'max' => args.reduce(math.max),
      'pow' => math.pow(args[0], args[1]).toDouble(),
      _ => throw FormatException('Unknown function "$name"'),
    };
  }
}
