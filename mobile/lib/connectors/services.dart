import 'dart:convert';
import 'dart:math';

import 'package:crypto/crypto.dart';
import 'package:http/http.dart' as http;

import '../agent/service_connect.dart';
import '../core/config.dart';
import '../core/storage.dart';
import '../data/catalog_loader.dart';
import '../data/local_db.dart';
import '../security/redact.dart';
import 'mcp_client.dart';

class ServiceError implements Exception {
  ServiceError(this.message, {this.reauth = false});

  final String message;
  final bool reauth;

  @override
  String toString() => message;
}

typedef ConfirmFn = Future<bool> Function(String summary, String appId);

final _defaultIrreversible = RegExp(r'^(place_|checkout|book_|cancel_|delete_|create_order|make_payment|pay_)');
final _uiKeys = RegExp(r'^(widget|widgets|ui|html|render|card_ui|template)$', caseSensitive: false);
const _resultChars = 9000;

/// Official agent APIs (Swiggy MCP), run entirely from the phone. You sign in on the provider's page in the system
/// browser; the phone keeps the PKCE verifier and the tokens (keystore). Guards on every call: irreversible steps
/// need your tap, payment only by UPI-in-your-app or cash, no credentials in arguments, results scrubbed.
class ServiceManager {
  ServiceManager({required this.store, required this.audit, required this.loader, http.Client Function()? httpFactory})
      : _httpFactory = httpFactory ?? http.Client.new;

  final Store store;
  final AuditRepo audit;
  final CatalogLoader loader;
  final http.Client Function() _httpFactory;
  final Map<String, Map<String, dynamic>> _metadata = {};
  final Map<String, (DateTime, List<Map<String, dynamic>>)> _tools = {};

  String get redirectUri => 'http://localhost:$kOAuthLoopbackPort/callback';

  Future<List<Map<String, dynamic>>> definitions() async =>
      ((await loader.common())['services'] as List? ?? const []).cast<Map<String, dynamic>>();

  Future<Map<String, dynamic>> service(String id) async {
    final svc = (await definitions()).where((s) => s['id'] == id).firstOrNull;
    if (svc == null) throw ServiceError('Unknown service "$id".');
    return svc;
  }

  bool enabled(String id) => kEnabledServices.split(',').map((s) => s.trim().toLowerCase()).contains(id);

  Future<(Map<String, dynamic>, Map<String, dynamic>)> server(String serverId) async {
    for (final svc in await definitions()) {
      for (final srv in (svc['servers'] as List).cast<Map<String, dynamic>>()) {
        if (srv['id'] == serverId) return (svc, srv);
      }
    }
    throw ServiceError('Unknown service "$serverId" — use one listed under Connected services.');
  }

  String status(String id) => store.getString('svc.$id.status') ?? 'not_connected';

  Future<List<Map<String, dynamic>>> overview(String? region) async => [
        for (final svc in await definitions())
          if (region == null || (svc['regions'] as List).contains(region))
            {
              'id': svc['id'],
              'name': svc['name'],
              'app_ids': svc['app_ids'],
              'availability': svc['availability'],
              'enabled': enabled('${svc['id']}'),
              'notes': svc['notes'],
              'servers': [for (final s in (svc['servers'] as List)) {'id': s['id'], 'name': s['name'], 'app_id': s['app_id']}],
              'status': status('${svc['id']}'),
            },
      ];

  // ----------------------------------------------------------------------------------------- oauth
  Future<Map<String, dynamic>> _meta(String id) async {
    if (_metadata[id] != null) return _metadata[id]!;
    final svc = await service(id);
    final auth = (svc['auth'] as Map).cast<String, dynamic>();
    final client = _httpFactory();
    try {
      final res = await client
          .get(Uri.parse('${auth['issuer']}${auth['metadata_path'] ?? '/.well-known/oauth-authorization-server'}'))
          .timeout(const Duration(seconds: 20));
      if (res.statusCode >= 400) throw ServiceError("${svc['name']}'s sign-in service answered ${res.statusCode}.");
      final meta = jsonDecode(res.body) as Map<String, dynamic>;
      if (meta['authorization_endpoint'] == null || meta['token_endpoint'] == null) {
        throw ServiceError("${svc['name']}'s sign-in metadata is incomplete.");
      }
      if (!((meta['code_challenge_methods_supported'] as List?) ?? ['S256']).contains('S256')) {
        throw ServiceError("${svc['name']} doesn't support PKCE S256.");
      }
      return _metadata[id] = meta;
    } on ServiceError {
      rethrow;
    } catch (e) {
      throw ServiceError("Couldn't reach ${svc['name']}'s sign-in service.");
    } finally {
      client.close();
    }
  }

  Future<String> _clientId(String id, Map<String, dynamic> meta) async {
    final cached = store.readJson('svc.$id.client');
    if (cached != null && cached['redirect_uri'] == redirectUri) return '${cached['client_id']}';
    final svc = await service(id);
    final auth = (svc['auth'] as Map).cast<String, dynamic>();
    if (meta['registration_endpoint'] == null || auth['dynamic_registration'] == false) {
      throw ServiceError('${svc['name']} needs a pre-registered client for this app — not configured.');
    }
    final client = _httpFactory();
    try {
      final res = await client.post(Uri.parse('${meta['registration_endpoint']}'),
          headers: {'Content-Type': 'application/json'},
          body: jsonEncode({
            'client_name': 'Rin by F69 Labs',
            'redirect_uris': [redirectUri],
            'response_types': ['code'],
            'grant_types': ['authorization_code', 'refresh_token'],
            'token_endpoint_auth_method': 'none',
            'scope': ?auth['scope'],
          }));
      if (res.statusCode >= 400) throw ServiceError('${svc['name']} refused to register this app (${res.statusCode}).');
      final clientId = '${(jsonDecode(res.body) as Map)['client_id']}';
      await store.writeJson('svc.$id.client', {'redirect_uri': redirectUri, 'client_id': clientId});
      return clientId;
    } finally {
      client.close();
    }
  }

  static (String, String) pkce() {
    final rand = Random.secure();
    final verifier = base64Url.encode(List<int>.generate(32, (_) => rand.nextInt(256))).replaceAll('=', '');
    final challenge = base64Url.encode(sha256.convert(utf8.encode(verifier)).bytes).replaceAll('=', '');
    return (verifier, challenge);
  }

  Future<Map<String, dynamic>> _tokenRequest(String id, Map<String, dynamic> meta, Map<String, String> body) async {
    final svc = await service(id);
    final json = (svc['auth'] as Map)['token_body'] == 'json';
    final client = _httpFactory();
    try {
      final res = await client.post(Uri.parse('${meta['token_endpoint']}'),
          headers: {'Content-Type': json ? 'application/json' : 'application/x-www-form-urlencoded'},
          body: json ? jsonEncode(body) : body);
      final data = res.body.isEmpty ? <String, dynamic>{} : jsonDecode(res.body) as Map<String, dynamic>;
      if (res.statusCode >= 500) throw ServiceError('${svc['name']} sign-in service had an error — try again.');
      if (res.statusCode >= 400) {
        throw ServiceError('${svc['name']}: ${data['error'] ?? res.statusCode} ${data['error_description'] ?? ''}'.trim(),
            reauth: true);
      }
      return data;
    } on ServiceError {
      rethrow;
    } catch (e) {
      throw ServiceError("Couldn't reach ${svc['name']}.");
    } finally {
      client.close();
    }
  }

  Future<void> _storeTokens(String id, Map<String, dynamic> data, {String? clientId}) async {
    final old = jsonDecode(await store.readSecret('svc.$id.tokens') ?? '{}') as Map<String, dynamic>;
    final expiresIn = (data['expires_in'] as num?)?.toInt();
    await store.writeSecret('svc.$id.tokens', jsonEncode({
      'access': data['access_token'],
      'refresh': data['refresh_token'] ?? old['refresh'], // rotation: keep only the newest
      'expires_at': expiresIn == null ? null : DateTime.now().add(Duration(seconds: expiresIn)).toIso8601String(),
      'client_id': clientId ?? old['client_id'],
    }));
    await store.setString('svc.$id.status', 'connected');
  }

  /// Sign in: opens the provider's page through [openBrowser] (system browser) and catches the loopback redirect.
  Future<void> connect(String id, {required Future<bool> Function(Uri url) openBrowser, Future<void> Function()? closeBrowser}) async {
    final svc = await service(id);
    if (!enabled(id)) throw ServiceError('${svc['notes']}');
    final meta = await _meta(id);
    final clientId = await _clientId(id, meta);
    final (verifier, challenge) = pkce();
    final state = base64Url.encode(List<int>.generate(24, (_) => Random.secure().nextInt(256))).replaceAll('=', '');
    final scope = (svc['auth'] as Map)['scope'];
    final url = Uri.parse('${meta['authorization_endpoint']}').replace(queryParameters: {
      'response_type': 'code',
      'client_id': clientId,
      'redirect_uri': redirectUri,
      'state': state,
      'code_challenge': challenge,
      'code_challenge_method': 'S256',
      'scope': ?scope,
    });
    final receiver = await LoopbackReceiver.start(kOAuthLoopbackPort, state, serviceName: '${svc['name']}');
    try {
      if (!await openBrowser(url)) throw ServiceError("Couldn't open the browser for ${svc['name']} sign-in.");
      final cb = await receiver.wait(const Duration(minutes: 5));
      if (cb.error != null || cb.code == null) throw ServiceError('${svc['name']} sign-in was not completed.');
      final data = await _tokenRequest(id, meta, {
        'grant_type': 'authorization_code',
        'code': cb.code!,
        'code_verifier': verifier,
        'redirect_uri': redirectUri,
        'client_id': clientId,
      });
      if (data['access_token'] == null) throw ServiceError('${svc['name']} returned no access token.');
      await _storeTokens(id, data, clientId: clientId);
      await audit.resolveAppLocks(id);
      _tools.removeWhere((k, _) => k.startsWith('$id:'));
    } on ServiceConnectError catch (e) {
      throw ServiceError(e.message);
    } finally {
      await receiver.close();
      await closeBrowser?.call();
    }
  }

  Future<void> disconnect(String id) async {
    await store.writeSecret('svc.$id.tokens', null);
    await store.setString('svc.$id.status', null);
    _tools.clear();
  }

  Future<void> _markReauth(String id, String reason) async {
    if (status(id) == 'reauth_required') return;
    await store.setString('svc.$id.status', 'reauth_required');
    final issuer = Uri.tryParse('${((await service(id))['auth'] as Map)['issuer']}');
    await audit.lock(id, 'reauth', issuer?.host, reason: 'official API: $reason');
    _tools.clear();
  }

  Future<String> accessToken(String id, {bool force = false}) async {
    final svc = await service(id);
    final st = status(id);
    if (st == 'not_connected') throw ServiceError('${svc['name']} isn\'t connected — Apps → ${svc['name']} → Connect.');
    if (st == 'reauth_required') {
      throw ServiceError('${svc['name']} needs you to sign in again (Apps → ${svc['name']}).', reauth: true);
    }
    final tokens = jsonDecode(await store.readSecret('svc.$id.tokens') ?? '{}') as Map<String, dynamic>;
    final expires = DateTime.tryParse('${tokens['expires_at']}');
    final fresh = tokens['access'] != null &&
        !force &&
        (expires == null || expires.difference(DateTime.now()) > const Duration(seconds: 60));
    if (fresh) return '${tokens['access']}';
    if (tokens['refresh'] == null) {
      await _markReauth(id, 'no refresh token');
      throw ServiceError('${svc['name']} needs you to sign in again.', reauth: true);
    }
    try {
      final json = (svc['auth'] as Map)['token_body'] == 'json';
      final data = await _tokenRequest(id, await _meta(id), {
        'grant_type': 'refresh_token',
        'refresh_token': '${tokens['refresh']}',
        if (!json && tokens['client_id'] != null) 'client_id': '${tokens['client_id']}',
      });
      await _storeTokens(id, data);
      return '${data['access_token']}';
    } on ServiceError catch (e) {
      if (e.reauth) {
        await _markReauth(id, 'refresh rejected');
        throw ServiceError('${svc['name']} needs you to sign in again.', reauth: true);
      }
      rethrow;
    }
  }

  Future<T> _withToken<T>(String id, Uri url, Future<T> Function(McpHttpClient c) op) async {
    var token = await accessToken(id);
    for (var attempt = 1; attempt <= 2; attempt++) {
      final client = McpHttpClient(url, token, httpClient: _httpFactory());
      try {
        return await op(client);
      } on McpAuthError catch (e) {
        if (e.status == 419 || attempt == 2) {
          await _markReauth(id, e.status == 419 ? 'session revoked' : 'token rejected');
          throw ServiceError('${(await service(id))['name']} signed you out — reconnect it in Apps.', reauth: true);
        }
        token = await accessToken(id, force: true);
      } on McpError catch (e) {
        throw ServiceError('${(await service(id))['name']}: ${e.message}');
      } catch (e) {
        if (e is ServiceError) rethrow;
        throw ServiceError("${(await service(id))['name']} didn't answer.");
      } finally {
        await client.close();
      }
    }
    throw ServiceError('unreachable');
  }

  // ------------------------------------------------------------------------------------------ tools
  Future<List<Map<String, dynamic>>> listTools(String serverId, {bool refresh = false}) async {
    final (svc, srv) = await server(serverId);
    if (!enabled('${svc['id']}')) throw ServiceError('${svc['notes']}');
    final key = '${svc['id']}:$serverId';
    final hit = _tools[key];
    if (!refresh && hit != null && hit.$1.isAfter(DateTime.now())) return hit.$2;
    final tools = await _withToken('${svc['id']}', Uri.parse('${srv['url']}'), (c) => c.listTools());
    final out = [
      for (final t in tools)
        {
          'name': t['name'],
          'description': '${t['description'] ?? ''}'.length > 600 ? '${t['description']}'.substring(0, 600) : '${t['description'] ?? ''}',
          'input_schema': t['inputSchema'] ?? {'type': 'object', 'properties': {}},
          'destructive': (t['annotations'] as Map?)?['destructiveHint'] == true,
          'read_only': (t['annotations'] as Map?)?['readOnlyHint'] == true,
        },
    ];
    _tools[key] = (DateTime.now().add(const Duration(minutes: 10)), out);
    return out;
  }

  static bool isIrreversible(Map<String, dynamic> srv, Map<String, dynamic>? tool, String name) {
    if ((srv['irreversible'] as List? ?? const []).contains(name)) return true;
    if (tool?['destructive'] == true) return true;
    return _defaultIrreversible.hasMatch(name) && tool?['read_only'] != true;
  }

  Future<Map<String, dynamic>> describeTools(String serverId) async {
    final (svc, srv) = await server(serverId);
    final tools = await listTools(serverId);
    Map<String, dynamic> compact(Map schema) => {
          'properties': {
            for (final e in ((schema['properties'] as Map?) ?? const {}).entries)
              e.key: {
                'type': (e.value as Map)['type'] ?? 'any',
                if (e.value['description'] != null) 'description': '${e.value['description']}'.length > 160 ? '${e.value['description']}'.substring(0, 160) : e.value['description'],
                if (e.value['enum'] != null) 'enum': (e.value['enum'] as List).take(12).toList(),
              },
          },
          'required': schema['required'] ?? const [],
        };
    return {
      'service': serverId,
      'name': srv['name'],
      'journey': srv['journey'],
      'payment': {'methods_allowed': (svc['payment'] as Map?)?['allowed']},
      'tools': [
        for (final t in tools)
          {
            'name': t['name'],
            'description': '${t['description']}'.length > 300 ? '${t['description']}'.substring(0, 300) : t['description'],
            'args': compact(t['input_schema'] as Map),
            'needs_user_confirmation': isIrreversible(srv, t, '${t['name']}'),
          },
      ],
    };
  }

  static Object? _stripUi(Object? v, [int depth = 0]) {
    if (depth > 10) return null;
    if (v is Map) {
      return {for (final e in v.entries) if (!_uiKeys.hasMatch('${e.key}')) '${e.key}': _stripUi(e.value, depth + 1)};
    }
    if (v is List) return [for (final x in v.take(60)) _stripUi(x, depth + 1)];
    return v;
  }

  static Object? _find(Object? v, String key, [int depth = 0]) {
    if (depth > 8) return null;
    if (v is Map) {
      if (v[key] != null && '${v[key]}'.isNotEmpty) return v[key];
      for (final x in v.values) {
        final f = _find(x, key, depth + 1);
        if (f != null) return f;
      }
    } else if (v is List) {
      for (final x in v.take(50)) {
        final f = _find(x, key, depth + 1);
        if (f != null) return f;
      }
    }
    return null;
  }

  static String summarise(Map<String, dynamic> srv, String tool, Map<String, dynamic> args) {
    final shown = args.entries
        .where((e) => (e.value is String || e.value is num || e.value is bool) && '${e.value}'.length < 60)
        .take(6)
        .map((e) => '${e.key}=${e.value}')
        .join(', ');
    return '${srv['name']}: ${tool.replaceAll('_', ' ')}${shown.isEmpty ? '' : ' ($shown)'}';
  }

  /// One provider tool call with the guards. [confirm] asks the user on screen.
  Future<Map<String, dynamic>> callTool(String serverId, String tool, Map<String, dynamic> arguments,
      {ConfirmFn? confirm, bool recentlyConfirmed = false}) async {
    final (svc, srv) = await server(serverId);
    if (!enabled('${svc['id']}')) throw ServiceError('${svc['notes']}');
    if (sensitiveKeys(arguments).isNotEmpty ||
        arguments.values.any((v) => v is String && redact(v).$2.isNotEmpty)) {
      throw ServiceError("Tool arguments can't carry passwords, codes, card or UPI details.");
    }
    final tools = {for (final t in await listTools(serverId)) '${t['name']}': t};
    if (!tools.containsKey(tool)) throw ServiceError('${srv['name']} has no tool "$tool". Call list_service_tools first.');
    final pay = (svc['payment'] as Map?)?.cast<String, dynamic>() ?? const {};
    final method = arguments[pay['arg'] ?? 'paymentMethod'];
    final allowed = (pay['allowed'] as List? ?? const []).map((e) => '$e').toList();
    if (method != null && !allowed.contains('$method')) {
      throw ServiceError('Payment method "$method" isn\'t allowed: the user pays outside the agent — use '
          '${allowed.isEmpty ? 'a method the user completes themselves' : allowed.join(' or ')}.');
    }
    final irreversible = isIrreversible(srv, tools[tool], tool);
    if (irreversible && !recentlyConfirmed) {
      if (confirm == null) throw ServiceError('This step needs your confirmation on screen.');
      if (!await confirm(summarise(srv, tool, arguments), '${srv['app_id'] ?? svc['id']}')) {
        return {'declined': true, 'message': 'The user declined this step. Nothing was placed or changed.'};
      }
    }
    final res = await _withToken('${svc['id']}', Uri.parse('${srv['url']}'), (c) => c.callTool(tool, arguments));
    final parts = <Object?>[];
    for (final c in (res['content'] as List? ?? const [])) {
      if ((c as Map)['type'] == 'text') {
        try {
          parts.add(jsonDecode('${c['text']}'));
        } catch (_) {
          parts.add(c['text']);
        }
      }
    }
    if (parts.isEmpty && res['structuredContent'] != null) parts.add(res['structuredContent']);
    final body = scrub(_stripUi(parts.length == 1 ? parts.first : parts));
    final out = <String, dynamic>{
      'service': serverId,
      'tool': tool,
      'ok': res['isError'] != true,
      'result': body,
      'irreversible': irreversible,
    };
    final linkField = pay['link_field'] as String?;
    final link = linkField == null ? null : _find(body, linkField);
    if (link is String && link.startsWith('https://')) {
      out['payment_link'] = link;
      out['next_step'] = 'The order is waiting for payment. Call open_payment_link with this payment_link so the user '
          "pays in their own UPI app, then poll check_payment_status until it is terminal and call confirm_order if it "
          "isn't confirmed yet.";
    }
    final text = jsonEncode(out);
    if (text.length > _resultChars) out['result'] = '${text.substring(0, _resultChars)}…[truncated]';
    return out;
  }

  /// "Connected services" section of the system prompt.
  Future<String> promptBlock(String? region) async {
    final lines = <String>[];
    for (final svc in await definitions()) {
      if (region != null && !(svc['regions'] as List).contains(region)) continue;
      final st = status('${svc['id']}');
      if (st == 'not_connected' || !enabled('${svc['id']}')) continue;
      if (st == 'reauth_required') {
        lines.add('- ${svc['name']}: NEEDS SIGN-IN (Apps → ${svc['name']}); use the website meanwhile.');
        continue;
      }
      for (final srv in (svc['servers'] as List)) {
        lines.add('- ${srv['id']} (${srv['name']}): ${srv['journey'] ?? ''}');
      }
    }
    if (lines.isEmpty) return '';
    return '\n## Connected services (official agent APIs — prefer these over the agent browser for these apps)\n'
        'Call list_service_tools(service) once for tool names and arguments, then call_service. Orders, checkout, '
        "bookings, cancellations and address changes need the user's tap (call confirm_action with the total "
        'first). The user pays by UPI in their own app (open_payment_link) or cash on delivery — never wallets.\n'
        '${lines.join('\n')}';
  }
}
