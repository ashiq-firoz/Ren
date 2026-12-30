import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:rin/core/sse.dart';
import 'package:rin/models/models.dart';
import 'package:rin/security/card.dart';
import 'package:rin/security/links.dart';
import 'package:rin/security/page_policy.dart';

/// The catalog the server serves for India: IN.json consumer apps + common.json productive apps and policy.
Catalog indiaCatalog() {
  final dir = 'assets/catalog'; // bundled copy (tool/sync_assets.py)
  final common = jsonDecode(File('$dir/common.json').readAsStringSync()) as Map<String, dynamic>;
  final india = jsonDecode(File('$dir/IN.json').readAsStringSync()) as Map<String, dynamic>;
  return Catalog.fromJson({
    'region': 'IN',
    'name': 'India',
    'version': india['version'],
    'currency': india['currency'],
    'apps': [...india['apps'] as List, ...common['productive_apps'] as List],
    'policy': common['policy'],
    'etag': 'test',
  });
}

void main() {
  final catalog = indiaCatalog();
  final policy = catalog.policy;

  group('catalog', () {
    test('parses the backend catalog, including the India commerce apps', () {
      for (final id in ['zomato', 'swiggy', 'makemytrip', 'uber', 'amazon_in', 'flipkart', 'blinkit']) {
        expect(catalog.app(id), isNotNull, reason: id);
      }
      expect(catalog.app('swiggy_instamart')!.mode, 'handoff');
      expect(catalog.app('gmail')!.agentCanBrowse, isFalse);
      expect(catalog.appForHost('www.swiggy.com')!.id, anyOf('swiggy', 'swiggy_instamart'));
      expect(catalog.app('office365')!.desktopUserAgent, isTrue);
    });
  });

  group('credential lock', () {
    test('sign-in hosts, paths and fields lock the agent out', () {
      expect(policy.classify(Uri.parse('https://accounts.google.com/v3/signin'), const PageSignals()), PageKind.login);
      expect(policy.classify(Uri.parse('https://www.amazon.in/ap/signin?x=1'), const PageSignals()), PageKind.login);
      expect(policy.classify(Uri.parse('https://www.flipkart.com/login'), const PageSignals()), PageKind.login);
      expect(policy.classify(Uri.parse('https://auth.uber.com/v2/'), const PageSignals()), PageKind.login);
      expect(policy.classify(Uri.parse('https://www.swiggy.com/'), const PageSignals(otpFields: 1)), PageKind.login);
      expect(policy.classify(Uri.parse('https://www.swiggy.com/'), const PageSignals(passwordFields: 1)),
          PageKind.login);
      expect(policy.classify(Uri.parse('https://www.zomato.com/bangalore/delivery'), const PageSignals()),
          PageKind.normal);
      expect(policy.classify(Uri.parse('https://www.zomato.com/author/x'), const PageSignals()), PageKind.normal);
    });

    test('a dismissed heuristic match stays dismissed, a password field never does', () {
      final url = Uri.parse('https://blinkit.com/');
      final dismissed = {PagePolicy.pageKey(url)};
      expect(policy.classify(url, const PageSignals(loginForm: true)), PageKind.login);
      expect(policy.classify(url, const PageSignals(loginForm: true), dismissedLoginUrls: dismissed), PageKind.normal);
      expect(policy.classify(url, const PageSignals(passwordFields: 1), dismissedLoginUrls: dismissed),
          PageKind.login);
    });

    test('captchas go to the user', () {
      expect(policy.classify(Uri.parse('https://www.makemytrip.com/'), const PageSignals(humanCheck: true)),
          PageKind.humanCheck);
    });

    test('sensitive fields are recognised from type, name and autocomplete', () {
      expect(policy.isSensitiveField({'type': 'password'}), isTrue);
      expect(policy.isSensitiveField({'type': 'text', 'autocomplete': 'one-time-code'}), isTrue);
      expect(policy.isSensitiveField({'type': 'tel', 'name': 'cardNumber'}), isTrue);
      expect(policy.isSensitiveField({'type': 'text', 'label': 'Enter UPI PIN'}), isTrue);
      expect(policy.isSensitiveField({'type': 'search', 'label': 'Search for restaurants'}), isFalse);
      expect(policy.isSensitiveField({'type': 'text', 'name': 'pincode', 'label': 'Delivery pincode'}), isFalse);
    });
  });

  group('payments', () {
    test('payment gateways and card fields are the user\'s step', () {
      expect(policy.classify(Uri.parse('https://api.razorpay.com/v1/checkout'), const PageSignals()),
          PageKind.payment);
      expect(policy.classify(Uri.parse('https://hyper.juspay.in/x'), const PageSignals()), PageKind.payment);
      expect(policy.classify(Uri.parse('https://secure.payu.in/_payment'), const PageSignals()), PageKind.payment);
      expect(policy.classify(Uri.parse('https://www.swiggy.com/checkout'), const PageSignals(cardFields: 2)),
          PageKind.payment);
      expect(policy.isPaymentScheme('upi'), isTrue);
      expect(policy.isPaymentScheme('https'), isFalse);
    });

    test('pay buttons are refused, irreversible ones need a confirmation', () {
      expect(policy.isPaymentLabel('Pay ₹349'), isTrue);
      expect(policy.isPaymentLabel('Proceed to Pay'), isTrue);
      expect(policy.isPaymentLabel('Payment options'), isFalse);
      expect(policy.isIrreversibleLabel('Place Order'), isTrue);
      expect(policy.isIrreversibleLabel('Request Uber'), isTrue);
      expect(policy.isIrreversibleLabel('Add to cart'), isFalse);
    });

    test('card helpers', () {
      expect(luhnValid('4111 1111 1111 1111'), isTrue);
      expect(luhnValid('4111 1111 1111 1112'), isFalse);
      expect(expiryValid('12/99', now: DateTime(2026, 11)), isTrue);
      expect(expiryValid('10/26', now: DateTime(2026, 11)), isFalse);
      expect(formatCardNumber('4111111111111111'), '4111 1111 1111 1111');
      expect(containsCardNumber('my card is 4111-1111-1111-1111'), isTrue);
      expect(containsCardNumber('order 1234 5678 9012 3456'), isFalse);
    });

    test('intent:// links resolve to the payment app', () {
      final i = IntentUrl.parse(
          'intent://pay?pa=merchant@icici&am=349#Intent;scheme=upi;package=com.phonepe.app;'
          'S.browser_fallback_url=https%3A%2F%2Fexample.com%2Fpay;end')!;
      expect(i.target.scheme, 'upi');
      expect(i.target.toString(), startsWith('upi://pay?pa=merchant@icici'));
      expect(i.package, 'com.phonepe.app');
      expect(i.fallback.toString(), 'https://example.com/pay');
      expect(IntentUrl.parse('https://x.com'), isNull);
    });
  });

  group('handoff links', () {
    test('templates fill and encode parameters', () {
      final swiggy = catalog.app('swiggy')!;
      expect(buildAppLink(swiggy, 'search', {'query': 'chicken biryani'}).toString(),
          'https://www.swiggy.com/search?query=chicken%20biryani');
      final mmt = catalog.app('makemytrip')!;
      final flight = buildAppLink(mmt, 'flights', {'from': 'BLR', 'to': 'BOM', 'date': '14/11/2026', 'adults': 1});
      expect(flight.queryParameters['itinerary'], 'BLR-BOM-14/11/2026');
      expect(buildAppLink(catalog.app('uber')!, 'ride', {'dropoff': 'Kempegowda Airport'})
          .queryParameters['dropoff[formatted_address]'], 'Kempegowda Airport');
    });

    test('missing parameters and unknown actions are explained', () {
      expect(() => buildAppLink(catalog.app('makemytrip')!, 'flights', {'from': 'BLR'}),
          throwsA(isA<LinkError>().having((e) => e.message, 'message', contains('to'))));
      expect(() => buildAppLink(catalog.app('flipkart')!, 'ride', {}), throwsA(isA<LinkError>()));
      expect(buildAppLink(catalog.app('flipkart')!, null, {}).host, 'www.flipkart.com');
    });
  });

  test('urls shown to the agent lose secret-looking query values', () {
    expect(sanitizeUrl('https://x.com/cb?code=abc&state=1&q=milk#frag'), 'https://x.com/cb?code=REDACTED&state=1&q=milk');
    expect(sanitizeUrl('https://www.swiggy.com/restaurants'), 'https://www.swiggy.com/restaurants');
  });

  test('sse parser handles sse-starlette framing', () async {
    const body = 'event: run.started\r\ndata: {"run_id": "r1"}\r\n\r\n: ping\r\n\r\n'
        'event: token\r\ndata: {"text": "Hel"}\r\n\r\nevent: token\r\ndata: {"text": "lo"}\r\n\r\n';
    final events = await parseSse(Stream.value(utf8.encode(body))).toList();
    expect(events.map((e) => e.event), ['run.started', 'token', 'token']);
    expect(events.skip(1).map((e) => e.data['text']).join(), 'Hello');
  });

  test('agent bubbles keep text and tool steps in order', () {
    final item = ChatItem.agent(id: 'a')
      ..appendToken('Opening ')
      ..appendToken('Swiggy');
    item.settleSegment('Opening Swiggy…');
    item.parts.add(ToolStep(id: 't1', name: 'browser_open'));
    item.appendToken('Found 3 places.');
    expect(item.parts.length, 3);
    expect(item.text, 'Opening Swiggy…\n\nFound 3 places.');
  });
}
