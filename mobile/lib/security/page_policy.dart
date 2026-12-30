/// Credential Lock + payment detection (spec §4.6, §14). Pure Dart so it is unit-tested; the host/pattern lists come
/// from the catalog's `policy` section, so they can be updated remotely without an app release.
library;

enum PageKind { normal, login, payment, humanCheck }

/// What the page script found on the page. Credential and card fields are counted, never read.
class PageSignals {
  const PageSignals({
    this.passwordFields = 0,
    this.otpFields = 0,
    this.cardFields = 0,
    this.loginForm = false,
    this.humanCheck = false,
  });

  factory PageSignals.fromJson(Map<String, dynamic>? j) => PageSignals(
        passwordFields: (j?['password'] as num?)?.toInt() ?? 0,
        otpFields: (j?['otp'] as num?)?.toInt() ?? 0,
        cardFields: (j?['card'] as num?)?.toInt() ?? 0,
        loginForm: j?['loginForm'] == true,
        humanCheck: j?['humanCheck'] == true,
      );

  final int passwordFields;
  final int otpFields;
  final int cardFields;
  final bool loginForm;
  final bool humanCheck;
}

class UpiApp {
  const UpiApp({required this.id, required this.name, required this.androidPackage, required this.scheme});

  final String id;
  final String name;
  final String androidPackage;
  final String scheme;
}

class PagePolicy {
  PagePolicy({
    required this.authHosts,
    required this.authPaths,
    required this.paymentHosts,
    required this.paymentSchemes,
    required this.upiApps,
    required this.irreversible,
    required this.paymentActions,
    required this.sensitiveFields,
    this.sensitiveSources = const [],
  });

  factory PagePolicy.fromJson(Map<String, dynamic> j) {
    List<String> list(String k) => (j[k] as List? ?? const []).map((e) => '$e'.toLowerCase()).toList();
    List<RegExp> rx(String k) =>
        (j[k] as List? ?? const []).map((e) => RegExp('$e', caseSensitive: false)).toList();
    return PagePolicy(
      authHosts: list('authHosts'),
      authPaths: rx('authPathPatterns'),
      paymentHosts: list('paymentHosts'),
      paymentSchemes: list('paymentSchemes'),
      upiApps: (j['upiApps'] as List? ?? const [])
          .map((e) => (e as Map).cast<String, dynamic>())
          .map((e) => UpiApp(
                id: e['id'] as String,
                name: e['name'] as String,
                androidPackage: e['androidPackage'] as String? ?? '',
                scheme: e['scheme'] as String? ?? '',
              ))
          .toList(),
      irreversible: rx('irreversibleActionPatterns'),
      paymentActions: rx('paymentActionPatterns'),
      sensitiveFields: rx('sensitiveFieldPatterns'),
      sensitiveSources: (j['sensitiveFieldPatterns'] as List? ?? const []).map((e) => '$e').toList(),
    );
  }

  /// Used before the first catalog download and in tests.
  factory PagePolicy.fallback() => PagePolicy.fromJson({
        'authHosts': ['accounts.google.com', 'login.microsoftonline.com', 'login.live.com', 'appleid.apple.com'],
        'authPathPatterns': [r'(^|/)(log-?in|sign-?in|auth|ap/signin|otp|oauth2?)(/|$|\?|\.)'],
        'paymentHosts': ['checkout.razorpay.com', 'api.razorpay.com', '*.juspay.in', '*.payu.in'],
        'paymentSchemes': ['upi', 'tez', 'phonepe', 'paytmmp'],
        'irreversibleActionPatterns': [r'place (your )?order', 'book now', r'confirm (order|booking|ride)'],
        'paymentActionPatterns': [r'^pay\b', 'pay now', 'proceed to pay'],
        'sensitiveFieldPatterns': ['password', 'otp', 'one-time-code', 'cc-', r'card.?number', 'cvv', r'\bpin\b'],
      });

  final List<String> authHosts;
  final List<RegExp> authPaths;
  final List<String> paymentHosts;
  final List<String> paymentSchemes;
  final List<UpiApp> upiApps;
  final List<RegExp> irreversible;
  final List<RegExp> paymentActions;
  final List<RegExp> sensitiveFields;

  /// The same patterns as strings, handed to the page script.
  final List<String> sensitiveSources;

  static bool hostMatches(String host, String pattern) {
    final h = host.toLowerCase();
    if (pattern.startsWith('*.')) {
      final base = pattern.substring(2);
      return h == base || h.endsWith('.$base');
    }
    return h == pattern;
  }

  bool isAuthHost(String host) => authHosts.any((p) => hostMatches(host, p));
  bool isPaymentHost(String host) => paymentHosts.any((p) => hostMatches(host, p));
  bool isAuthPath(String path) => authPaths.any((r) => r.hasMatch(path.toLowerCase()));

  /// Payment beats login (a bank's 3-D Secure OTP page is part of paying, and the user handles both).
  PageKind classify(Uri url, PageSignals signals, {Set<String> dismissedLoginUrls = const {}}) {
    final host = url.host;
    if (isPaymentHost(host) || signals.cardFields > 0) return PageKind.payment;
    if (signals.humanCheck) return PageKind.humanCheck;
    if (isAuthHost(host) || signals.passwordFields > 0 || signals.otpFields > 0) return PageKind.login;
    if ((isAuthPath(url.path) || signals.loginForm) && !dismissedLoginUrls.contains(pageKey(url))) {
      return PageKind.login;
    }
    return PageKind.normal;
  }

  /// Host + path: what a "this isn't a sign-in page" dismissal remembers (heuristic matches only, never a page
  /// with a password, OTP or card field).
  static String pageKey(Uri url) => '${url.host}${url.path}';

  bool isPaymentScheme(String scheme) => paymentSchemes.contains(scheme.toLowerCase());

  bool isIrreversibleLabel(String label) {
    final l = label.trim().toLowerCase();
    return l.isNotEmpty && irreversible.any((r) => r.hasMatch(l));
  }

  bool isPaymentLabel(String label) {
    final l = label.trim().toLowerCase();
    return l.isNotEmpty && paymentActions.any((r) => r.hasMatch(l));
  }

  /// True for password / OTP / PIN / card inputs — judged from the element's type, name, id, autocomplete, label.
  bool isSensitiveField(Map<String, dynamic> el) {
    final type = '${el['type'] ?? ''}'.toLowerCase();
    if (type == 'password') return true;
    final hay = [el['name'], el['autocomplete'], el['label'], el['placeholder'], el['idAttr']]
        .whereType<String>()
        .join(' ')
        .toLowerCase();
    return sensitiveFields.any((r) => r.hasMatch(hay));
  }
}

/// Drops values of query parameters that commonly carry secrets before a URL is shown to the agent.
String sanitizeUrl(String url) {
  final uri = Uri.tryParse(url);
  if (uri == null) return url;
  final secret = RegExp(r'token|auth|session|sid|code|otp|key|sig|signature|password|pwd|secret|ticket|nonce',
      caseSensitive: false);
  if (uri.queryParameters.isEmpty) return uri.replace(fragment: '').toString().replaceAll(RegExp(r'#$'), '');
  final q = <String, String>{
    for (final e in uri.queryParameters.entries) e.key: secret.hasMatch(e.key) ? 'REDACTED' : e.value,
  };
  return uri.replace(queryParameters: q, fragment: '').toString().replaceAll(RegExp(r'#$'), '');
}
