import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:rin/agent/service_connect.dart';
import 'package:rin/models/models.dart';

Future<(int, String)> _get(String url) async {
  final client = HttpClient();
  try {
    final res = await (await client.getUrl(Uri.parse(url))).close();
    return (res.statusCode, await res.transform(utf8.decoder).join());
  } finally {
    client.close(force: true);
  }
}

void main() {
  test('loopback receiver only accepts the callback with the expected state', () async {
    final receiver = await LoopbackReceiver.start(47999, 'state-123', serviceName: 'Swiggy');
    try {
      final waiting = receiver.wait(const Duration(seconds: 5));
      expect((await _get('http://127.0.0.1:47999/callback?code=evil&state=other')).$1, 404);
      expect((await _get('http://127.0.0.1:47999/elsewhere?code=x&state=state-123')).$1, 404);
      final (status, body) = await _get('http://127.0.0.1:47999/callback?code=abc&state=state-123');
      expect(status, 200);
      expect(body, contains('Swiggy connected'));
      final cb = await waiting;
      expect(cb.code, 'abc');
      expect(cb.state, 'state-123');
    } finally {
      await receiver.close();
    }
  });

  test('a provider error is relayed, a silent sign-in times out', () async {
    final receiver = await LoopbackReceiver.start(47998, 's');
    try {
      final waiting = receiver.wait(const Duration(seconds: 5));
      await _get('http://127.0.0.1:47998/callback?error=access_denied&state=s');
      expect((await waiting).error, 'access_denied');
    } finally {
      await receiver.close();
    }
    final idle = await LoopbackReceiver.start(47997, 's');
    try {
      await expectLater(idle.wait(const Duration(milliseconds: 200)), throwsA(isA<ServiceConnectError>()));
    } finally {
      await idle.close();
    }
  });

  test('service info parses the /services payload', () {
    final s = ServiceInfo.fromJson({
      'id': 'swiggy',
      'name': 'Swiggy',
      'app_ids': ['swiggy', 'swiggy_instamart'],
      'availability': 'available',
      'enabled': true,
      'notes': 'n',
      'status': 'connected',
      'servers': [
        {'id': 'swiggy_food', 'name': 'Swiggy Food'},
        {'id': 'swiggy_instamart', 'name': 'Swiggy Instamart'},
      ],
    });
    expect(s.connected, isTrue);
    expect(s.servers, ['Swiggy Food', 'Swiggy Instamart']);
    expect(s.appIds, contains('swiggy_instamart'));
    final off = ServiceInfo.fromJson({'id': 'zomato', 'name': 'Zomato', 'enabled': false,
        'availability': 'partner_approval_required'});
    expect(off.enabled, isFalse);
    expect(off.status, 'not_connected');
  });

  test('server socket cleanup frees the port', () async {
    final r = await LoopbackReceiver.start(47996, 's');
    await r.close();
    final again = await ServerSocket.bind(InternetAddress.loopbackIPv4, 47996);
    await again.close();
  });
}
