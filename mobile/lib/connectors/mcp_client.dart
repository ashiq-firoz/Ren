import 'dart:convert';

import 'package:http/http.dart' as http;

import '../core/sse.dart';

class McpAuthError implements Exception {
  McpAuthError(this.status);

  final int status;

  @override
  String toString() => 'MCP auth failed (HTTP $status)';
}

class McpError implements Exception {
  McpError(this.message);

  final String message;

  @override
  String toString() => message;
}

/// Minimal MCP client over Streamable HTTP (JSON-RPC 2.0): initialize → tools/list → tools/call. Handles both
/// `application/json` and `text/event-stream` responses and the `Mcp-Session-Id` header. One instance per session.
class McpHttpClient {
  McpHttpClient(this.url, this.token, {http.Client? httpClient}) : _http = httpClient ?? http.Client();

  static const protocolVersion = '2025-06-18';

  final Uri url;
  final String token;
  final http.Client _http;
  String? _session;
  bool _initialised = false;
  int _id = 0;

  Map<String, String> get _headers => {
        'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream',
        'Authorization': 'Bearer $token',
        'Mcp-Session-Id': ?_session,
        if (_initialised) 'MCP-Protocol-Version': protocolVersion,
      };

  Future<Map<String, dynamic>?> _post(Map<String, dynamic> message) async {
    final req = http.Request('POST', url)
      ..headers.addAll(_headers)
      ..body = jsonEncode(message);
    final res = await _http.send(req).timeout(const Duration(seconds: 60));
    if (res.statusCode == 401 || res.statusCode == 403 || res.statusCode == 419) {
      await res.stream.drain<void>();
      throw McpAuthError(res.statusCode);
    }
    final sid = res.headers['mcp-session-id'];
    if (sid != null && sid.isNotEmpty) _session = sid;
    if (res.statusCode == 202 || !message.containsKey('id')) {
      await res.stream.drain<void>();
      return null;
    }
    final type = (res.headers['content-type'] ?? '').toLowerCase();
    if (type.startsWith('text/event-stream')) {
      await for (final ev in parseSse(res.stream)) {
        if (ev.data['id'] == message['id'] && (ev.data.containsKey('result') || ev.data.containsKey('error'))) {
          return _unwrap(ev.data);
        }
      }
      throw McpError('The service closed the stream without answering.');
    }
    final body = await res.stream.bytesToString();
    Map<String, dynamic> data;
    try {
      data = jsonDecode(body) as Map<String, dynamic>;
    } catch (_) {
      throw McpError('Unexpected reply (HTTP ${res.statusCode}).');
    }
    if (res.statusCode >= 400 && !data.containsKey('error')) throw McpError('HTTP ${res.statusCode}');
    return _unwrap(data);
  }

  Map<String, dynamic> _unwrap(Map<String, dynamic> data) {
    final err = data['error'];
    if (err is Map) {
      if (err['code'] == -32001) throw McpAuthError(401);
      throw McpError('${err['message'] ?? 'MCP error'} (${err['code']})');
    }
    return (data['result'] as Map?)?.cast<String, dynamic>() ?? {};
  }

  Future<Map<String, dynamic>> _request(String method, [Map<String, dynamic>? params]) async =>
      (await _post({'jsonrpc': '2.0', 'id': ++_id, 'method': method, 'params': ?params}))!;

  Future<void> initialize() async {
    if (_initialised) return;
    await _request('initialize', {
      'protocolVersion': protocolVersion,
      'capabilities': {},
      'clientInfo': {'name': 'personal-agent', 'version': '1.0.0'},
    });
    _initialised = true;
    await _post({'jsonrpc': '2.0', 'method': 'notifications/initialized'});
  }

  Future<List<Map<String, dynamic>>> listTools() async {
    await initialize();
    final tools = <Map<String, dynamic>>[];
    String? cursor;
    do {
      final r = await _request('tools/list', {'cursor': ?cursor});
      tools.addAll((r['tools'] as List? ?? const []).cast<Map<String, dynamic>>());
      cursor = r['nextCursor'] as String?;
    } while (cursor != null && tools.length < 500);
    return tools;
  }

  Future<Map<String, dynamic>> callTool(String name, Map<String, dynamic> arguments) async {
    await initialize();
    return _request('tools/call', {'name': name, 'arguments': arguments});
  }

  Future<void> close() async {
    if (_session != null) {
      try {
        await _http.delete(url, headers: _headers).timeout(const Duration(seconds: 5));
      } catch (_) {}
    }
    _http.close();
  }
}
