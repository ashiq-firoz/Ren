import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../core/sse.dart';
import 'providers.dart';

class LlmError implements Exception {
  LlmError(this.message, {this.status});

  final String message;
  final int? status;

  bool get unauthorized => status == 401 || status == 403;

  @override
  String toString() => message;
}

class ToolCall {
  ToolCall({required this.id, required this.name, required this.rawArguments});

  final String id;
  final String name;
  final String rawArguments;

  Map<String, dynamic> get arguments {
    if (rawArguments.trim().isEmpty) return {};
    try {
      final v = jsonDecode(rawArguments);
      return v is Map<String, dynamic> ? v : {'value': v};
    } catch (_) {
      return {'_unparsed': rawArguments};
    }
  }

  Map<String, dynamic> toMessage() => {
        'id': id,
        'type': 'function',
        'function': {'name': name, 'arguments': rawArguments.isEmpty ? '{}' : rawArguments},
      };
}

class ChatResult {
  ChatResult({this.content = '', this.toolCalls = const [], this.finishReason, this.reasoning = ''});

  final String content;
  final List<ToolCall> toolCalls;
  final String? finishReason;
  final String reasoning;

  Map<String, dynamic> assistantMessage() => {
        'role': 'assistant',
        'content': toolCalls.isNotEmpty && content.isEmpty ? null : content,
        if (toolCalls.isNotEmpty) 'tool_calls': [for (final t in toolCalls) t.toMessage()],
      };
}

/// Chat-completions client for any OpenAI-compatible provider (NVIDIA, OpenAI, OpenRouter, Google AI Studio, vLLM,
/// Ollama, custom), called straight from the phone. Streams content and reasoning, assembles tool calls, retries
/// rate limits, and falls back to prompted tool calls for models without native tool support (like Ren).
class LlmClient {
  LlmClient({required this.provider, required this.apiKey, http.Client? httpClient})
      : _http = httpClient ?? http.Client();

  final ProviderConfig provider;
  final String? apiKey;
  final http.Client _http;

  String get model => provider.model;
  String get _base => provider.baseUrl.replaceAll(RegExp(r'/+$'), '');

  Map<String, String> get _headers => {
        'Content-Type': 'application/json',
        if (apiKey != null && apiKey!.isNotEmpty) 'Authorization': 'Bearer $apiKey',
        if (provider.kind == 'openrouter') ...{'HTTP-Referer': 'https://f69labs.com', 'X-Title': 'Rin by F69 Labs'},
      };

  /// Nemotron on NVIDIA reasons unless told otherwise; other models keep their own default.
  Map<String, dynamic>? _thinking(bool? thinking) {
    if (thinking == null || provider.kind != 'nvidia' || !model.toLowerCase().contains('nemotron')) return null;
    return {'enable_thinking': thinking && provider.thinking};
  }

  Map<String, dynamic> _payload(List<Map<String, dynamic>> messages,
      {List<Map<String, dynamic>>? tools, bool stream = false, bool? thinking, int? maxTokens, double? temperature}) {
    final kwargs = _thinking(thinking);
    return {
      'model': model,
      'messages': messages,
      if (tools != null && tools.isNotEmpty) 'tools': tools,
      if (stream) 'stream': true,
      'max_tokens': ?maxTokens,
      'temperature': ?temperature,
      'chat_template_kwargs': ?kwargs,
    };
  }

  String _errorText(int status, String body) {
    try {
      final d = jsonDecode(body);
      final detail = d is Map ? (d['detail'] ?? d['error'] ?? d['message']) : null;
      final msg = detail is Map ? detail['message'] : detail;
      if (msg != null) return '${provider.name} $status: $msg';
    } catch (_) {}
    return '${provider.name} $status${body.isEmpty ? '' : ': ${body.length > 200 ? body.substring(0, 200) : body}'}';
  }

  Future<http.StreamedResponse> _send(Map<String, dynamic> payload, {bool stream = false}) async {
    var delay = const Duration(seconds: 2);
    for (var attempt = 1;; attempt++) {
      final req = http.Request('POST', Uri.parse('$_base/chat/completions'))
        ..headers.addAll({..._headers, if (stream) 'Accept': 'text/event-stream'})
        ..body = jsonEncode(payload);
      http.StreamedResponse res;
      try {
        res = await _http.send(req).timeout(const Duration(seconds: 90));
      } on TimeoutException {
        if (attempt >= 3) throw LlmError('${provider.name} did not answer in time.');
        await Future<void>.delayed(delay);
        delay *= 2;
        continue;
      } catch (e) {
        throw LlmError("Can't reach ${provider.name} — check the connection.");
      }
      if ((res.statusCode == 429 || res.statusCode >= 500) && attempt < 4) {
        await res.stream.drain<void>();
        final retryAfter = int.tryParse(res.headers['retry-after'] ?? '');
        await Future<void>.delayed(retryAfter != null ? Duration(seconds: retryAfter.clamp(1, 20)) : delay);
        delay = Duration(milliseconds: (delay.inMilliseconds * 2.5).clamp(1000, 20000).toInt());
        continue;
      }
      if (res.statusCode >= 400) {
        throw LlmError(_errorText(res.statusCode, await res.stream.bytesToString()), status: res.statusCode);
      }
      return res;
    }
  }

  /// Streams one model turn. [onToken] gets visible text, [onReasoning] the model's thinking.
  Future<ChatResult> stream(
    List<Map<String, dynamic>> messages, {
    List<Map<String, dynamic>>? tools,
    void Function(String token)? onToken,
    void Function(String reasoning)? onReasoning,
    bool Function()? cancelled,
    bool? thinking = true,
    int? maxTokens,
  }) async {
    final prompted = tools != null && tools.isNotEmpty && !provider.supportsTools;
    final msgs = prompted ? _withPromptedTools(messages, tools) : messages;
    final res = await _send(
        _payload(msgs, tools: prompted ? null : tools, stream: true, thinking: thinking, maxTokens: maxTokens),
        stream: true);
    final content = StringBuffer();
    final reasoning = StringBuffer();
    final calls = <int, Map<String, String>>{};
    final think = ThinkFilter();
    final toolText = _PromptedToolFilter(enabled: prompted);
    String? finish;

    void emit(String visible) {
      final out = toolText.feed(visible);
      if (out.isNotEmpty) onToken?.call(out);
      content.write(visible);
    }

    await for (final ev in parseSse(res.stream)) {
      if (cancelled?.call() == true) {
        finish = 'cancelled';
        break;
      }
      if (ev.data['raw'] == '[DONE]') break;
      if (ev.data['error'] != null) throw LlmError('${provider.name}: ${ev.data['error']}');
      for (final c in (ev.data['choices'] as List? ?? const [])) {
        final choice = (c as Map).cast<String, dynamic>();
        finish = choice['finish_reason'] as String? ?? finish;
        final delta = (choice['delta'] as Map?)?.cast<String, dynamic>() ?? const {};
        final rc = delta['reasoning'] ?? delta['reasoning_content'];
        if (rc is String && rc.isNotEmpty) {
          reasoning.write(rc);
          onReasoning?.call(rc);
        }
        final piece = delta['content'];
        if (piece is String && piece.isNotEmpty) {
          final (visible, thought) = think.feed(piece);
          if (thought.isNotEmpty) {
            reasoning.write(thought);
            onReasoning?.call(thought);
          }
          if (visible.isNotEmpty) emit(visible);
        }
        for (final t in (delta['tool_calls'] as List? ?? const [])) {
          final tc = (t as Map).cast<String, dynamic>();
          final acc = calls.putIfAbsent((tc['index'] as num?)?.toInt() ?? 0, () => {'id': '', 'name': '', 'args': ''});
          if (tc['id'] is String) acc['id'] = tc['id'] as String;
          final fn = (tc['function'] as Map?)?.cast<String, dynamic>() ?? const {};
          if (fn['name'] is String) acc['name'] = acc['name']! + (fn['name'] as String);
          if (fn['arguments'] is String) acc['args'] = acc['args']! + (fn['arguments'] as String);
        }
      }
    }
    final tail = think.flush();
    if (tail.isNotEmpty) emit(tail);
    final rest = toolText.flush();
    if (rest.isNotEmpty) onToken?.call(rest);
    var n = 0;
    String newId() => 'call_${DateTime.now().microsecondsSinceEpoch}_${n++}';
    var text = content.toString().trim();
    final toolCalls = <ToolCall>[
      for (final i in (calls.keys.toList()..sort()))
        if (calls[i]!['name']!.isNotEmpty)
          ToolCall(id: calls[i]!['id']!.isNotEmpty ? calls[i]!['id']! : newId(), name: calls[i]!['name']!,
              rawArguments: calls[i]!['args']!),
    ];
    if (prompted) {
      final (clean, parsed) = extractPromptedToolCalls(text);
      text = clean;
      toolCalls.addAll(parsed.map((p) => ToolCall(id: newId(), name: p.$1, rawArguments: p.$2)));
    }
    return ChatResult(content: text, reasoning: reasoning.toString(), finishReason: finish, toolCalls: toolCalls);
  }

  Future<String> complete(List<Map<String, dynamic>> messages, {int maxTokens = 1200}) async {
    final res = await _send(_payload(messages, thinking: false, maxTokens: maxTokens, temperature: 0.2));
    final data = jsonDecode(await res.stream.bytesToString()) as Map<String, dynamic>;
    final choice = ((data['choices'] as List?)?.firstOrNull as Map?)?.cast<String, dynamic>();
    return ThinkFilter.strip('${(choice?['message'] as Map?)?['content'] ?? ''}').trim();
  }

  /// Structured output by instruction + tolerant parsing (works across providers and models).
  Future<Map<String, dynamic>> json(List<Map<String, dynamic>> messages, {int maxTokens = 1500}) async {
    final text = await complete([
      ...messages,
      {'role': 'user', 'content': 'Reply with one JSON object only — no prose, no code fences.'},
    ], maxTokens: maxTokens);
    return parseJsonLoose(text);
  }

  /// Models this key can call (Settings → Test).
  Future<List<String>> listModels() async {
    final res = await _http.get(Uri.parse('$_base/models'), headers: _headers).timeout(const Duration(seconds: 20));
    if (res.statusCode >= 400) throw LlmError(_errorText(res.statusCode, res.body), status: res.statusCode);
    final data = jsonDecode(res.body);
    final items = data is Map ? (data['data'] ?? data['models']) : data;
    return [for (final m in (items as List? ?? const [])) '${m is Map ? (m['id'] ?? m['name']) : m}']..sort();
  }

  void close() => _http.close();

  static List<Map<String, dynamic>> _withPromptedTools(
      List<Map<String, dynamic>> messages, List<Map<String, dynamic>> tools) {
    final spec = tools.map((t) {
      final f = (t['function'] as Map).cast<String, dynamic>();
      return '- ${f['name']}: ${f['description']}\n  args: ${jsonEncode((f['parameters'] as Map?)?['properties'] ?? {})}';
    }).join('\n');
    final note = '\n\n## Tool calls\nTo use a tool, reply with one or more blocks exactly like\n'
        '<tool_call>{"name": "tool_name", "arguments": {...}}</tool_call>\nand nothing after them. Tool results come '
        'back as messages starting with "TOOL RESULT". Tools:\n$spec';
    // Providers without native tool support also reject role=tool messages: fold them into user turns.
    return [
      for (final m in messages)
        if (m['role'] == 'system')
          {...m, 'content': '${m['content']}$note'}
        else if (m['role'] == 'tool')
          {'role': 'user', 'content': 'TOOL RESULT (${m['name']}): ${m['content']}'}
        else if (m['role'] == 'assistant' && m['tool_calls'] != null)
          {
            'role': 'assistant',
            'content': [
              if ((m['content'] ?? '').toString().isNotEmpty) m['content'],
              for (final tc in (m['tool_calls'] as List))
                '<tool_call>${jsonEncode({'name': tc['function']['name'], 'arguments': parseJsonLoose('${tc['function']['arguments']}')})}</tool_call>',
            ].join('\n'),
          }
        else
          m,
    ];
  }
}

/// Pulls `<tool_call>{...}</tool_call>` blocks out of a reply (prompted tool calling).
(String, List<(String, String)>) extractPromptedToolCalls(String text) {
  final calls = <(String, String)>[];
  final clean = text.replaceAllMapped(RegExp(r'<tool_call>\s*([\s\S]*?)\s*</tool_call>'), (m) {
    final obj = parseJsonLoose(m.group(1)!);
    final name = obj['name'];
    if (name is String && name.isNotEmpty) calls.add((name, jsonEncode(obj['arguments'] ?? {})));
    return '';
  });
  return (clean.trim(), calls);
}

Map<String, dynamic> parseJsonLoose(String text) {
  var t = text.trim();
  final fence = RegExp(r'```(?:json)?\s*([\s\S]*?)```').firstMatch(t);
  if (fence != null) t = fence.group(1)!.trim();
  try {
    final v = jsonDecode(t);
    if (v is Map<String, dynamic>) return v;
  } catch (_) {}
  final start = t.indexOf('{');
  final end = t.lastIndexOf('}');
  if (start >= 0 && end > start) {
    try {
      final v = jsonDecode(t.substring(start, end + 1));
      if (v is Map<String, dynamic>) return v;
    } catch (_) {}
  }
  return {};
}

/// Hides `<tool_call>` blocks from the streamed bubble when tools are prompted.
class _PromptedToolFilter {
  _PromptedToolFilter({required this.enabled});

  final bool enabled;
  String _buf = '';
  bool _hiding = false;

  String feed(String piece) {
    if (!enabled) return piece;
    _buf += piece;
    if (_hiding || _buf.contains('<tool_call>')) {
      _hiding = true;
      final before = _buf.split('<tool_call>').first;
      _buf = '';
      return before;
    }
    final lt = _buf.lastIndexOf('<');
    if (lt < 0) {
      final out = _buf;
      _buf = '';
      return out;
    }
    final out = _buf.substring(0, lt);
    _buf = _buf.substring(lt);
    return out;
  }

  String flush() {
    if (!enabled || _hiding) return '';
    final out = _buf;
    _buf = '';
    return out;
  }
}

/// Routes `<think>…</think>` that some models inline in content to reasoning instead of the chat bubble.
class ThinkFilter {
  bool _inside = false;
  String _buf = '';

  static String strip(String text) =>
      text.replaceAll(RegExp(r'<think>[\s\S]*?</think>'), '').replaceAll('<think>', '');

  (String, String) feed(String piece) {
    _buf += piece;
    final visible = StringBuffer();
    final thought = StringBuffer();
    while (true) {
      final tag = _inside ? '</think>' : '<think>';
      final i = _buf.indexOf(tag);
      if (i < 0) {
        final keep = _partialTagLength(_buf, tag);
        (_inside ? thought : visible).write(_buf.substring(0, _buf.length - keep));
        _buf = _buf.substring(_buf.length - keep);
        break;
      }
      (_inside ? thought : visible).write(_buf.substring(0, i));
      _buf = _buf.substring(i + tag.length);
      _inside = !_inside;
    }
    return (visible.toString(), thought.toString());
  }

  String flush() {
    final out = _inside ? '' : _buf;
    _buf = '';
    return out;
  }

  static int _partialTagLength(String s, String tag) {
    for (var n = tag.length - 1; n > 0; n--) {
      if (s.endsWith(tag.substring(0, n))) return n;
    }
    return 0;
  }
}
