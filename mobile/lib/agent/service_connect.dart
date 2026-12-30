import 'dart:async';
import 'dart:io';

class ServiceConnectError implements Exception {
  ServiceConnectError(this.message);

  final String message;

  @override
  String toString() => message;
}

class OAuthCallback {
  OAuthCallback({this.code, this.state, this.error});

  final String? code;
  final String? state;
  final String? error;
}

/// One-shot loopback receiver (RFC 8252 §7.3): the provider's sign-in page redirects the system browser to
/// `http://localhost:<port>/callback`; this catches it, answers with a "go back to the app" page and hands the code
/// to the caller. Only a callback carrying the expected `state` is accepted.
class LoopbackReceiver {
  LoopbackReceiver._(this._servers, this.expectedState);

  final List<HttpServer> _servers;
  final String expectedState;
  final Completer<OAuthCallback> _done = Completer<OAuthCallback>();

  static Future<LoopbackReceiver> start(int port, String expectedState, {String serviceName = 'the service'}) async {
    final servers = <HttpServer>[];
    for (final address in [InternetAddress.loopbackIPv4, InternetAddress.loopbackIPv6]) {
      try {
        servers.add(await HttpServer.bind(address, port, shared: true));
      } on SocketException {
        // IPv6 loopback can be missing; IPv4 is enough for "localhost" on phones
      }
    }
    if (servers.isEmpty) throw ServiceConnectError('Port $port is busy on this phone — close other apps and retry.');
    final receiver = LoopbackReceiver._(servers, expectedState);
    for (final s in servers) {
      s.listen((req) => receiver._handle(req, serviceName));
    }
    return receiver;
  }

  Future<void> _handle(HttpRequest req, String serviceName) async {
    final q = req.uri.queryParameters;
    final ok = req.uri.path == '/callback' && q['state'] == expectedState;
    final error = q['error'];
    req.response
      ..statusCode = ok ? 200 : 404
      ..headers.contentType = ContentType.html
      ..write('<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">'
          '<body style="font-family:system-ui;padding:32px;background:#F3E6D6;color:#3A1A16">'
          '<h2>${ok ? (error == null ? '$serviceName connected' : 'Not connected') : 'Nothing here'}</h2>'
          '<p>${ok ? 'You can close this page and go back to Rin.' : ''}</p></body>');
    await req.response.close();
    if (ok && !_done.isCompleted) {
      _done.complete(OAuthCallback(code: q['code'], state: q['state'], error: error));
    }
  }

  Future<OAuthCallback> wait(Duration timeout) => _done.future.timeout(timeout,
      onTimeout: () => throw ServiceConnectError('Sign-in timed out — try connecting again.'));

  Future<void> close() async {
    for (final s in _servers) {
      await s.close(force: true);
    }
  }
}
