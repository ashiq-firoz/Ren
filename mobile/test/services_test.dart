import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:rin/connectors/services.dart';
import 'package:rin/core/storage.dart';
import 'package:rin/data/catalog_loader.dart';
import 'package:rin/data/local_db.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// A fake Swiggy: OAuth metadata, dynamic registration, JSON token endpoint, and an MCP server at /food.
class FakeSwiggy {
  final Map<String, Map<String, String>> codes = {};
  final Set<String> access = {};
  final Set<String> refresh = {};
  final List<Map<String, dynamic>> tokenRequests = [];
  final List<String> placed = [];
  bool revoked = false;
  bool sseReplies = false;
  int n = 0;

  http.Response json(Object body, [int status = 200, Map<String, String> headers = const {}]) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json', ...headers});

  Future<http.Response> handle(http.Request req) async {
    final path = req.url.path;
    if (path == '/.well-known/oauth-authorization-server') {
      return json({
        'issuer': 'https://mcp.swiggy.com/auth',
        'authorization_endpoint': 'https://mcp.swiggy.com/auth/authorize',
        'token_endpoint': 'https://mcp.swiggy.com/auth/token',
        'registration_endpoint': 'https://mcp.swiggy.com/auth/register',
        'code_challenge_methods_supported': ['S256'],
      });
    }
    if (path == '/auth/register') return json({'client_id': 'client-${++n}'}, 201);
    if (path == '/auth/token') {
      if (!(req.headers['content-type'] ?? '').startsWith('application/json')) return json({'error': 'invalid_request'}, 400);
      final body = jsonDecode(req.body) as Map<String, dynamic>;
      tokenRequests.add(body);
      if (body['grant_type'] == 'authorization_code') {
        final q = codes.remove(body['code']);
        final challenge = base64Url.encode(sha256.convert(utf8.encode('${body['code_verifier']}')).bytes).replaceAll('=', '');
        if (q == null || q['code_challenge'] != challenge || q['redirect_uri'] != body['redirect_uri']) {
          return json({'error': 'invalid_grant'}, 400);
        }
      } else if (!refresh.remove(body['refresh_token'])) {
        return json({'error': 'invalid_grant'}, 400);
      }
      final at = 'at${++n}', rt = 'rt${++n}';
      access.add(at);
      refresh.add(rt);
      return json({'access_token': at, 'refresh_token': rt, 'expires_in': 432000, 'token_type': 'Bearer'});
    }
    if (path == '/food') {
      if (revoked) return http.Response('', 419);
      final token = (req.headers['Authorization'] ?? '').replaceFirst('Bearer ', '');
      if (!access.contains(token)) return http.Response('', 401);
      if (req.method == 'DELETE') return http.Response('', 204);
      final msg = jsonDecode(req.body) as Map<String, dynamic>;
      if (!msg.containsKey('id')) return http.Response('', 202);
      Object result;
      switch (msg['method']) {
        case 'initialize':
          return json({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'protocolVersion': '2025-06-18', 'capabilities': {}}},
              200, {'mcp-session-id': 'sess-1'});
        case 'tools/list':
          expect(req.headers['Mcp-Session-Id'], 'sess-1');
          result = {
            'tools': [
              {'name': 'search_restaurants', 'description': 'Find restaurants', 'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}}}, 'annotations': {'readOnlyHint': true}},
              {'name': 'place_food_order', 'description': 'Places an order', 'inputSchema': {'type': 'object', 'properties': {'paymentMethod': {'type': 'string'}}}},
            ],
          };
        default:
          final p = (msg['params'] as Map).cast<String, dynamic>();
          if (p['name'] == 'place_food_order') {
            placed.add('${(p['arguments'] as Map)['paymentMethod']}');
            result = {'content': [{'type': 'text', 'text': jsonEncode({'status': 'PENDING_PAYMENT', 'orderId': 'o1', 'bridgeUrl': 'https://pay.swiggy.test/b/1'})}]};
          } else {
            result = {'content': [{'type': 'text', 'text': jsonEncode({'restaurants': [{'name': 'Meghana Foods'}], 'widget': {'html': '<div/>'}})}]};
          }
      }
      final reply = {'jsonrpc': '2.0', 'id': msg['id'], 'result': result};
      if (sseReplies) {
        return http.Response('event: message\ndata: ${jsonEncode(reply)}\n\n', 200, headers: {'content-type': 'text/event-stream'});
      }
      return json(reply);
    }
    return http.Response('not found', 404);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUp(() => HttpOverrides.global = null); // the loopback redirect needs real sockets, not the test binding's mock

  test('connects Swiggy from the phone and calls its MCP tools with the guards', () async {
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
    final store = await Store.open();
    final dir = await Directory.systemTemp.createTemp('pa-svc');
    final audit = AuditRepo(await LocalDb.open(dir: dir));
    final fake = FakeSwiggy();
    final svc = ServiceManager(store: store, audit: audit, loader: CatalogLoader(), httpFactory: () => MockClient(fake.handle));
    try {
      expect((await svc.overview('IN')).firstWhere((s) => s['id'] == 'zomato')['enabled'], isFalse);
      await expectLater(svc.connect('zomato', openBrowser: (_) async => true), throwsA(isA<ServiceError>()));

      Uri? authorizeUrl;
      await svc.connect('swiggy', openBrowser: (url) async {
        authorizeUrl = url;
        final q = url.queryParameters;
        expect(q['code_challenge_method'], 'S256');
        expect(q['redirect_uri'], 'http://localhost:47821/callback');
        fake.codes['code-1'] = q;
        // the user signs in on Swiggy's page; Swiggy redirects the browser to the phone's loopback listener
        final client = HttpClient();
        final res = await (await client.getUrl(Uri.parse('${q['redirect_uri']}?code=code-1&state=${q['state']}'))).close();
        expect(await res.transform(utf8.decoder).join(), contains('Swiggy connected'));
        client.close();
        return true;
      });
      expect(authorizeUrl!.host, 'mcp.swiggy.com');
      expect(svc.status('swiggy'), 'connected');
      expect(fake.tokenRequests.single['grant_type'], 'authorization_code');
      expect(await store.readSecret('svc.swiggy.tokens'), contains('at'));

      final described = await svc.describeTools('swiggy_food');
      expect({for (final t in described['tools'] as List) t['name']: t['needs_user_confirmation']},
          {'search_restaurants': false, 'place_food_order': true});

      fake.sseReplies = true; // streamable HTTP may answer with an event stream
      final found = await svc.callTool('swiggy_food', 'search_restaurants', {'query': 'biryani'});
      expect(jsonEncode(found), isNot(contains('widget')));
      expect((found['result'] as Map)['restaurants'][0]['name'], 'Meghana Foods');

      await expectLater(svc.callTool('swiggy_food', 'place_food_order', {'paymentMethod': 'SwiggyMoney'}),
          throwsA(isA<ServiceError>().having((e) => e.message, 'message', contains("isn't allowed"))));
      final asked = <String>[];
      final declined = await svc.callTool('swiggy_food', 'place_food_order', {'paymentMethod': 'UPI'},
          confirm: (summary, app) async {
        asked.add(summary);
        return false;
      });
      expect(declined['declined'], isTrue);
      expect(fake.placed, isEmpty);
      final placed = await svc.callTool('swiggy_food', 'place_food_order', {'paymentMethod': 'UPI'},
          confirm: (summary, app) async => true);
      expect(asked.single, contains('place food order'));
      expect(placed['payment_link'], 'https://pay.swiggy.test/b/1');
      expect(fake.placed, ['UPI']);

      fake.access.clear(); // access token expired → refresh (JSON body, rotation) and retry
      await svc.listTools('swiggy_food', refresh: true);
      final refreshReq = fake.tokenRequests.last;
      expect(refreshReq['grant_type'], 'refresh_token');
      expect(fake.refresh, hasLength(1)); // the old refresh token is gone

      fake.revoked = true; // session revoked → needs sign-in, logged as a Credential Lock event
      await expectLater(svc.listTools('swiggy_food', refresh: true), throwsA(isA<ServiceError>().having((e) => e.reauth, 'reauth', true)));
      expect(svc.status('swiggy'), 'reauth_required');
      expect((await audit.locks()).first['app_id'], 'swiggy');
      expect(await svc.promptBlock('IN'), contains('NEEDS SIGN-IN'));
    } finally {
      await dir.delete(recursive: true);
    }
  });
}
