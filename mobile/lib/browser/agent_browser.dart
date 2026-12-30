import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_inappwebview/flutter_inappwebview.dart';

import '../core/config.dart';
import '../models/models.dart';
import '../security/links.dart';
import 'page_scripts.dart';

const _desktopUserAgent =
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36';

class BrowserError implements Exception {
  BrowserError(this.message);

  final String message;

  @override
  String toString() => message;
}

/// One connected app's browser session. It starts headless (the "background Chrome" of the spec) and can be handed
/// to the screen — the same live page, cookies and checkout state — when the user has to sign in, pay or watch.
/// Login state lives in the shared WebView cookie store, so it survives app restarts (FR-4.2).
class BrowserSession {
  BrowserSession(this.app, this._owner);

  final CatalogApp app;
  final AgentBrowser _owner;
  HeadlessInAppWebView? _headless;
  final InAppWebViewKeepAlive keepAlive = InAppWebViewKeepAlive();
  InAppWebViewController? controller;
  bool _attached = false;

  /// The page is on screen for the user (sign-in, payment, take-over). Agent tools don't touch it meanwhile.
  bool userControlled = false;
  DateTime lastUsed = DateTime.now();

  /// Elements of the latest page read, by id — used to judge what a click would do before doing it.
  Map<String, Map<String, dynamic>> elements = {};

  /// Pages the user said are not sign-in pages (heuristic matches only).
  final Set<String> dismissedLogin = {};
  final StreamController<String> _loads = StreamController<String>.broadcast();

  /// The latest "open the app" / app-store link the page tried, which Rin blocked to stay on the website.
  final ValueNotifier<Uri?> appRedirect = ValueNotifier(null);

  /// Page loads (URL), e.g. for the sign-in screen to re-check the page.
  Stream<String> get loads => _loads.stream;

  InAppWebViewSettings get settings => InAppWebViewSettings(
        javaScriptEnabled: true,
        domStorageEnabled: true,
        thirdPartyCookiesEnabled: true,
        useShouldOverrideUrlLoading: true,
        mediaPlaybackRequiresUserGesture: true,
        supportMultipleWindows: false,
        safeBrowsingEnabled: true,
        saveFormData: false,
        // a plain Chrome user agent: with the WebView one, sites push their app or the Play Store
        userAgent: app.desktopUserAgent ? _desktopUserAgent : AgentBrowser.mobileUserAgent,
        preferredContentMode:
            app.desktopUserAgent ? UserPreferredContentMode.DESKTOP : UserPreferredContentMode.RECOMMENDED,
        // don't announce the app's package in X-Requested-With (another "you're in an app" signal)
        requestedWithHeaderOriginAllowList: <String>{},
      );

  Future<void> start(String url) async {
    final created = Completer<void>();
    _headless = HeadlessInAppWebView(
      initialSize: const Size(412, 892),
      keepAlive: keepAlive,
      initialUrlRequest: URLRequest(url: WebUri(url)),
      initialSettings: settings,
      onWebViewCreated: (c) {
        controller = c;
        if (!created.isCompleted) created.complete();
      },
      shouldOverrideUrlLoading: _route,
      onLoadStop: (c, u) => _loads.add('$u'),
    );
    await _headless!.run();
    await created.future.timeout(const Duration(seconds: 15), onTimeout: () {
      throw BrowserError('${app.name} did not start');
    });
  }

  /// The live WebView as a widget (first call transfers the headless view; later calls re-attach it).
  Widget view() {
    final headless = _attached ? null : _headless;
    _attached = true;
    return InAppWebView(
      headlessWebView: headless,
      keepAlive: keepAlive,
      initialSettings: settings,
      onWebViewCreated: (c) => controller = c,
      shouldOverrideUrlLoading: _route,
      onLoadStop: (c, u) => _loads.add('$u'),
    );
  }

  /// Web pages load here. Payment apps (UPI, wallets) and tel:/mailto: open outside (P-1). Everything that would
  /// only take you into the app's native app or an app store is blocked, so the website keeps working.
  Future<NavigationActionPolicy?> _route(InAppWebViewController c, NavigationAction action) async {
    final url = action.request.url;
    if (url == null) return NavigationActionPolicy.ALLOW;
    final uri = Uri.tryParse(url.toString());
    if (uri == null) return NavigationActionPolicy.CANCEL;
    const web = {'http', 'https', 'about', 'data', 'blob', 'javascript'};
    final scheme = uri.scheme.toLowerCase();
    if (web.contains(scheme)) {
      if (!isAppStoreRedirect(uri)) return NavigationActionPolicy.ALLOW;
      appRedirect.value = uri;
      return NavigationActionPolicy.CANCEL;
    }
    if (_owner.isPaymentLink(url.toString()) || const {'tel', 'mailto', 'sms'}.contains(scheme)) {
      unawaited(_owner.onExternalUrl(this, url.toString()));
      return NavigationActionPolicy.CANCEL;
    }
    // an app deep link: follow its web fallback when it has one, otherwise stay put
    final fallback = IntentUrl.parse(url.toString())?.fallback;
    if (fallback != null && (fallback.scheme == 'https' || fallback.scheme == 'http') && !isAppStoreRedirect(fallback)) {
      unawaited(load(fallback.toString()));
    } else {
      appRedirect.value = uri;
    }
    return NavigationActionPolicy.CANCEL;
  }

  Future<dynamic> js(String body, [Map<String, dynamic> args = const {}]) async {
    final c = controller;
    if (c == null) throw BrowserError('${app.name} is not open');
    final r = await c
        .callAsyncJavaScript(functionBody: body, arguments: args)
        .timeout(const Duration(seconds: 15), onTimeout: () => throw BrowserError('${app.name} page is not responding'));
    if (r?.error != null) throw BrowserError('Page script error: ${r!.error}');
    return r?.value;
  }

  /// Waits for the document to finish loading and the URL to stop changing (SPAs navigate without loads).
  Future<void> settle({Duration max = const Duration(seconds: 8)}) async {
    final end = DateTime.now().add(max);
    String? lastUrl;
    var stable = 0;
    await Future<void>.delayed(const Duration(milliseconds: 500));
    while (DateTime.now().isBefore(end)) {
      try {
        final r = await js(readyScript) as Map?;
        final url = '${r?['url']}';
        if (r?['ready'] == 'complete' && url == lastUrl) {
          if (++stable >= 2) break;
        } else {
          stable = 0;
        }
        lastUrl = url;
      } catch (_) {
        // page mid-navigation
      }
      await Future<void>.delayed(const Duration(milliseconds: 300));
    }
    await Future<void>.delayed(const Duration(milliseconds: 300));
  }

  Future<void> load(String url) async {
    await controller?.loadUrl(urlRequest: URLRequest(url: WebUri(url)));
  }

  Future<Uri?> currentUrl() async {
    final u = await controller?.getUrl();
    return u == null ? null : Uri.tryParse(u.toString());
  }

  Future<void> dispose() async {
    await _loads.close();
    appRedirect.dispose();
    if (!_attached) {
      await _headless?.dispose();
    } else {
      await InAppWebViewController.disposeKeepAlive(keepAlive);
    }
    controller = null;
  }
}

/// All open app sessions. Idle sessions close after [kBrowserIdleTimeout]; at most [kMaxBrowserSessions] stay open.
class AgentBrowser extends ChangeNotifier {
  AgentBrowser({required this.onExternalUrl, required this.isPaymentLink});

  /// Called for payment links (upi://, wallet intents) and tel:/mailto: — they open outside the app (P-1).
  final Future<void> Function(BrowserSession session, String url) onExternalUrl;

  /// Whether a non-web link is a payment app's (UPI / wallet), which must open outside.
  final bool Function(String url) isPaymentLink;

  /// Mobile Chrome user agent for every session (from the WebView's engine version; see [chromeLikeUserAgent]).
  static String? mobileUserAgent;

  static Future<void> _prepareUserAgent() async {
    if (mobileUserAgent != null) return;
    try {
      mobileUserAgent = chromeLikeUserAgent(await InAppWebViewController.getDefaultUserAgent());
    } catch (_) {
      mobileUserAgent = chromeLikeUserAgent('');
    }
  }
  final Map<String, BrowserSession> _sessions = {};
  String? lastAppId;
  Timer? _reaper;

  BrowserSession? session(String appId) => _sessions[appId];
  Iterable<BrowserSession> get sessions => _sessions.values;

  Future<BrowserSession> open(CatalogApp app, {String? url, bool settle = true}) async {
    await _prepareUserAgent();
    var s = _sessions[app.id];
    if (s == null) {
      while (_sessions.length >= kMaxBrowserSessions) {
        final idle = _sessions.values.where((x) => !x.userControlled).toList()
          ..sort((a, b) => a.lastUsed.compareTo(b.lastUsed));
        if (idle.isEmpty) break;
        await close(idle.first.app.id);
      }
      s = BrowserSession(app, this);
      _sessions[app.id] = s;
      try {
        await s.start(url ?? app.url);
      } catch (e) {
        _sessions.remove(app.id);
        rethrow;
      }
    } else if (url != null) {
      await s.load(url);
    }
    s.lastUsed = DateTime.now();
    lastAppId = app.id;
    _reaper ??= Timer.periodic(const Duration(minutes: 1), (_) => _reap());
    notifyListeners();
    if (settle) await s.settle();
    return s;
  }

  Future<void> _reap() async {
    final now = DateTime.now();
    for (final s in _sessions.values.toList()) {
      if (!s.userControlled && now.difference(s.lastUsed) > kBrowserIdleTimeout) await close(s.app.id);
    }
    if (_sessions.isEmpty) {
      _reaper?.cancel();
      _reaper = null;
    }
  }

  Future<void> close(String appId) async {
    final s = _sessions.remove(appId);
    if (s == null) return;
    if (lastAppId == appId) lastAppId = null;
    await s.dispose();
    notifyListeners();
  }

  Future<void> closeAll() async {
    for (final id in _sessions.keys.toList()) {
      await close(id);
    }
  }

  /// Forget an app's sign-in (disconnect) — or every app's (logout, FR-1.4).
  Future<void> clearCookies({List<String>? domains}) async {
    final cm = CookieManager.instance();
    if (domains == null) {
      await cm.deleteAllCookies();
      return;
    }
    for (final d in domains) {
      for (final host in [d, 'www.$d', 'm.$d']) {
        await cm.deleteCookies(url: WebUri('https://$host'));
      }
    }
  }

  void markUserControlled(BrowserSession s, bool value) {
    s.userControlled = value;
    s.lastUsed = DateTime.now();
    notifyListeners();
  }

  @override
  void dispose() {
    _reaper?.cancel();
    closeAll();
    super.dispose();
  }
}

/// Compact one-line description of an element for the agent: `[e12] button "Add to cart"`.
String elementLine(Map<String, dynamic> e) {
  final tag = e['tag'];
  final kind = e['role'] ?? (tag == 'a' ? 'link' : tag == 'input' ? 'input(${e['type'] ?? 'text'})' : tag);
  final b = StringBuffer('[${e['id']}] $kind');
  final label = '${e['label'] ?? ''}';
  if (label.isNotEmpty) b.write(' "$label"');
  if (e['value'] != null && '${e['value']}'.isNotEmpty) b.write(' value="${e['value']}"');
  if (e['checked'] == true) b.write(' [checked]');
  if (e['options'] is List) b.write(' options=${(e['options'] as List).join('|')}');
  if (e['href'] != null) b.write(' → ${e['href']}');
  if (e['disabled'] == true) b.write(' (disabled)');
  return b.toString();
}
