/// Native-app handoff links (the plan for apps without full web support) and `intent://` parsing for payment apps.
library;

import '../models/models.dart';

class LinkError implements Exception {
  LinkError(this.message);

  final String message;

  @override
  String toString() => message;
}

/// Expands a catalog link template: `{name}` placeholders are filled from [params] (URL-encoded).
Uri buildAppLink(CatalogApp app, String? action, Map<String, dynamic> params) {
  final key = action ?? (app.links.containsKey('open') ? 'open' : null);
  if (key == null || !app.links.containsKey(key)) {
    if (action == null || action == 'open') return Uri.parse(app.url);
    throw LinkError('${app.name} has no "$action" link. Available: ${app.links.keys.join(', ')}');
  }
  final tpl = app.links[key]!;
  final missing = <String>[];
  final url = tpl.template.replaceAllMapped(RegExp(r'\{([a-z_]+)\}'), (m) {
    final value = params[m.group(1)];
    if (value == null || '$value'.trim().isEmpty) {
      missing.add(m.group(1)!);
      return '';
    }
    return Uri.encodeComponent('$value'.trim());
  });
  if (missing.isNotEmpty) {
    throw LinkError('Missing ${missing.join(', ')} for ${app.name} "$key" '
        '(${missing.map((p) => '$p: ${tpl.params[p] ?? ''}').join('; ')})');
  }
  final uri = Uri.parse(url);
  if (uri.scheme != 'https') throw LinkError('Only https links are allowed');
  return uri;
}

/// An Android `intent://…#Intent;scheme=upi;package=com.phonepe.app;S.browser_fallback_url=…;end` URL, decoded.
class IntentUrl {
  IntentUrl({required this.target, this.package, this.fallback});

  final Uri target;
  final String? package;
  final Uri? fallback;

  static IntentUrl? parse(String url) {
    if (!url.startsWith('intent:')) return null;
    final hash = url.indexOf('#Intent;');
    if (hash < 0) return null;
    final body = url.substring('intent:'.length, hash).replaceFirst(RegExp(r'^//'), '');
    final params = <String, String>{};
    for (final part in url.substring(hash + '#Intent;'.length).split(';')) {
      final eq = part.indexOf('=');
      if (eq > 0) params[part.substring(0, eq)] = Uri.decodeComponent(part.substring(eq + 1));
    }
    final scheme = params['scheme'];
    if (scheme == null) return null;
    final fb = params['S.browser_fallback_url'];
    return IntentUrl(
      target: Uri.parse('$scheme://$body'),
      package: params['package'],
      fallback: fb == null ? null : Uri.tryParse(fb),
    );
  }
}

/// Hosts that only exist to push you to an app store or into a native app ("Get the app", deferred deep links).
const _appRedirectHosts = [
  'play.google.com', 'market.android.com', 'apps.apple.com', 'itunes.apple.com', 'onelink.me', 'app.link',
  'page.link', 'sng.link', 'app.adjust.com', 'adj.st', 'go.link', 'smart.link', 'appsflyer.com', 'bnc.lt',
];

/// True for links that would leave the website for an app store or app-install redirect. The agent browser stays on
/// the website instead, so sign-in and ordering keep working on the web.
bool isAppStoreRedirect(Uri u) {
  final scheme = u.scheme.toLowerCase();
  if (scheme == 'market' || scheme == 'itms-apps' || scheme == 'itms-appss' || scheme == 'itms') return true;
  if (scheme != 'http' && scheme != 'https') return false;
  final host = u.host.toLowerCase();
  for (final h in _appRedirectHosts) {
    if (host == h || host.endsWith('.$h')) {
      return h != 'play.google.com' || u.path.startsWith('/store');
    }
  }
  return false;
}

/// A normal mobile Chrome user agent built from the WebView's own (same engine version) without the WebView
/// markers ("; wv", "Version/4.0", "Build/…") that make sites push their app or the Play Store instead of the website.
String chromeLikeUserAgent(String webViewUserAgent) {
  final chrome = RegExp(r'Chrome/([\d.]+)').firstMatch(webViewUserAgent)?.group(1);
  final major = chrome?.split('.').first ?? '142';
  // Chrome's reduced user agent: fixed platform string, major version only
  return 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/$major.0.0.0 Mobile Safari/537.36';
}
