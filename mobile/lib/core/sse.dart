import 'dart:async';
import 'dart:convert';

class SseEvent {
  SseEvent(this.event, this.data);

  final String event;
  final Map<String, dynamic> data;

  @override
  String toString() => 'SseEvent($event, $data)';
}

/// Parses a text/event-stream body (sse-starlette framing: `event:`/`data:` lines, blank line ends an event,
/// `:` comment lines are keep-alive pings).
Stream<SseEvent> parseSse(Stream<List<int>> bytes) async* {
  String event = 'message';
  final data = StringBuffer();
  await for (final line in bytes.transform(utf8.decoder).transform(const LineSplitter())) {
    if (line.isEmpty) {
      if (data.isNotEmpty) {
        yield SseEvent(event, _decode(data.toString()));
      }
      event = 'message';
      data.clear();
      continue;
    }
    if (line.startsWith(':')) continue;
    final colon = line.indexOf(':');
    final field = colon < 0 ? line : line.substring(0, colon);
    var value = colon < 0 ? '' : line.substring(colon + 1);
    if (value.startsWith(' ')) value = value.substring(1);
    if (field == 'event') {
      event = value;
    } else if (field == 'data') {
      if (data.isNotEmpty) data.write('\n');
      data.write(value);
    }
  }
  if (data.isNotEmpty) yield SseEvent(event, _decode(data.toString()));
}

Map<String, dynamic> _decode(String raw) {
  try {
    final v = jsonDecode(raw);
    return v is Map<String, dynamic> ? v : {'value': v};
  } catch (_) {
    return {'raw': raw};
  }
}
