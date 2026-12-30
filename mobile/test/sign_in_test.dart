import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:rin/models/models.dart';
import 'package:rin/security/links.dart';

void main() {
  group('app-store redirects are blocked, websites are not', () {
    for (final url in [
      'https://play.google.com/store/apps/details?id=com.application.zomato',
      'market://details?id=in.swiggy.android',
      'itms-apps://apps.apple.com/app/id123',
      'https://apps.apple.com/in/app/flipkart/id742044692',
      'https://swiggy.onelink.me/888564224/abc',
      'https://rides.sng.link/Aw5zn/o42y?_dl=uber%3A%2F%2F',
      'https://zomato.app.link/xyz',
      'https://example.page.link/abc',
    ]) {
      test('blocks $url', () => expect(isAppStoreRedirect(Uri.parse(url)), isTrue));
    }
    for (final url in [
      'https://www.flipkart.com/login?ret=/',
      'https://www.zomato.com/login',
      'https://play.google.com/books', // not the store's app pages
      'https://auth.uber.com/v2/?next_url=https%3A%2F%2Fm.uber.com%2F',
      'upi://pay?pa=x@y', // payment links are handled separately, never blocked here
    ]) {
      test('allows $url', () => expect(isAppStoreRedirect(Uri.parse(url)), isFalse));
    }
  });

  test('Chrome-like user agent drops the WebView markers but keeps the engine version', () {
    const webView = 'Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP2A.240805.005; wv) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Version/4.0 Chrome/131.0.6778.39 Mobile Safari/537.36';
    final ua = chromeLikeUserAgent(webView);
    expect(ua, contains('Chrome/131.0.0.0 Mobile Safari/537.36'));
    expect(ua, isNot(contains('; wv')));
    expect(ua, isNot(contains('Version/4.0')));
    expect(ua, isNot(contains('Build/')));
    expect(chromeLikeUserAgent(''), contains('Chrome/')); // falls back to a sane default
  });

  test('every India app has a sign-in entry on its own domain (or uses its app)', () {
    final json = jsonDecode(File('assets/catalog/IN.json').readAsStringSync()) as Map<String, dynamic>;
    final apps = [for (final a in json['apps'] as List) CatalogApp.fromJson((a as Map).cast<String, dynamic>())];
    expect(apps, hasLength(14));
    for (final app in apps) {
      final spec = app.signIn;
      expect(spec.note, isNotEmpty, reason: app.id);
      if (spec.inApp) continue;
      final url = Uri.parse(spec.url);
      expect(url.scheme, 'https', reason: app.id);
      expect(app.ownsHost(url.host), isTrue, reason: '${app.id}: ${url.host} is not one of ${app.domains}');
      expect(isAppStoreRedirect(url), isFalse, reason: app.id);
    }
    String urlOf(String id) => apps.firstWhere((a) => a.id == id).signIn.url;
    expect(urlOf('flipkart'), contains('/account/login'));
    expect(urlOf('zomato'), 'https://www.zomato.com/login');
    expect(urlOf('swiggy'), 'https://www.swiggy.com/auth');
    // pop-up logins carry the button labels Rin taps
    expect(apps.firstWhere((a) => a.id == 'blinkit').signIn.click, contains('Login'));
    // Google blocks sign-in in embedded browsers: YouTube uses its app
    expect(apps.firstWhere((a) => a.id == 'youtube').signIn.inApp, isTrue);
  });

  test('apps without a sign-in entry fall back to their home page', () {
    final app = CatalogApp.fromJson({
      'id': 'x',
      'name': 'X',
      'category': 'consumer',
      'url': 'https://x.example',
      'domains': ['x.example'],
    });
    expect(app.signIn.url, 'https://x.example');
    expect(app.signIn.inApp, isFalse);
  });
}
