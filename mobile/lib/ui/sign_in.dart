import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../browser/agent_browser.dart';
import '../browser/page_scripts.dart';
import '../core/theme.dart';
import '../models/models.dart';
import '../state/providers.dart';
import 'rin_ui.dart';

/// Connects an app: you sign in on the app's own website inside Rin (or, where web sign-in isn't possible, Rin just
/// uses the app). The connection is saved only after you say you're signed in. Returns true when connected.
Future<bool> connectApp(BuildContext context, WidgetRef ref, CatalogApp app) async {
  final catalog = ref.read(catalogProvider.notifier);
  final existing = ref.read(catalogProvider).connection(app.id);
  final bool ok;
  if (app.signIn.inApp || !app.agentCanBrowse) {
    ok = await showDialog<bool>(
          context: context,
          builder: (d) => AlertDialog(
            icon: AppTile(app, size: 44),
            title: Text('Connect ${app.name}'),
            content: Text(app.signIn.note.isNotEmpty
                ? app.signIn.note
                : 'Rin opens ${app.name} in its own app when you ask, where you are already signed in.'),
            actions: [
              TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
              FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Connect')),
            ],
          ),
        ) ==
        true;
  } else {
    ok = await Navigator.of(context).push<bool>(MaterialPageRoute(
          fullscreenDialog: true,
          builder: (_) => SignInScreen(app: app),
        )) ==
        true;
  }
  if (!ok) return false;
  if (existing == null) {
    await catalog.connect(app.id);
  } else {
    await catalog.markStatus(app.id, 'connected');
  }
  return true;
}

enum _State { opening, form, needsTap, signedIn, noForm }

/// Sign in to one app on its own website. Rin opens the login page directly (or taps the site's Login button when
/// sign-in is a pop-up), keeps the page on the website instead of the Play Store, and watches — without reading
/// anything you type — for the login form to go away. Pops true when you confirm you're signed in.
class SignInScreen extends ConsumerStatefulWidget {
  const SignInScreen({super.key, required this.app});

  final CatalogApp app;

  @override
  ConsumerState<SignInScreen> createState() => _SignInScreenState();
}

class _SignInScreenState extends ConsumerState<SignInScreen> {
  late final AgentBrowser _browser;
  BrowserSession? _session;
  Widget? _view;
  String? _error;
  String? _host;
  Uri? _blocked;
  _State _state = _State.opening;
  bool _sawLogin = false;
  bool _checking = false;
  int _autoTaps = 0;
  int _checks = 0;
  Timer? _poll;
  StreamSubscription<String>? _loads;

  CatalogApp get app => widget.app;

  @override
  void initState() {
    super.initState();
    _browser = ref.read(browserProvider);
    _start();
  }

  Future<void> _start() async {
    try {
      final s = await _browser.open(app, url: app.signIn.url, settle: false);
      if (!mounted) return;
      _browser.markUserControlled(s, true);
      s.appRedirect.addListener(_onRedirect);
      _loads = s.loads.listen((_) => _check());
      _poll = Timer.periodic(const Duration(milliseconds: 1500), (_) => _check());
      setState(() {
        _session = s;
        _view = s.view();
        _host = Uri.tryParse(app.signIn.url)?.host;
      });
    } catch (e) {
      if (mounted) setState(() => _error = '$e');
    }
  }

  void _onRedirect() {
    if (mounted) setState(() => _blocked = _session?.appRedirect.value);
  }

  @override
  void dispose() {
    _poll?.cancel();
    _loads?.cancel();
    final s = _session;
    if (s != null) {
      s.appRedirect.removeListener(_onRedirect);
      _browser.markUserControlled(s, false);
    }
    super.dispose();
  }

  /// Looks at the page's structure (is a login form or a Login button showing?) — never at what you type.
  Future<void> _check() async {
    final s = _session;
    if (s == null || _checking || !mounted) return;
    _checking = true;
    try {
      final r = await s.js(signInProbeScript, {'labels': app.signIn.click}) as Map?;
      if (r == null || !mounted) return;
      _checks++;
      final form = r['loginForm'] == true;
      final button = r['loginButton'] == true;
      if (form) _sawLogin = true;
      // sign-in is a pop-up on some sites: tap their Login button (a couple of times at most; "Show login" retries)
      if (!form && !_sawLogin && button && _autoTaps < 2 && _checks >= 2) {
        _autoTaps++;
        await s.js(openLoginScript, {'labels': app.signIn.click});
      }
      setState(() {
        _host = Uri.tryParse('${r['url']}')?.host ?? _host;
        _state = form
            ? _State.form
            : button
                ? _State.needsTap
                : _sawLogin
                    ? _State.signedIn
                    : _checks >= 3
                        ? _State.noForm
                        : _State.opening;
      });
    } catch (_) {
      // mid-navigation; the next load or tick checks again
    } finally {
      _checking = false;
    }
  }

  Future<void> _showLogin() async {
    final s = _session;
    if (s == null) return;
    try {
      final r = await s.js(openLoginScript, {'labels': app.signIn.click}) as Map?;
      if (r?['clicked'] == null && r?['form'] != true) await s.load(app.signIn.url);
    } catch (_) {
      await s.load(app.signIn.url);
    }
    _check();
  }

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final (icon, color, text) = switch (_state) {
      _State.opening => (Icons.hourglass_empty, p.variant, 'Opening ${app.signIn.host}…'),
      _State.form => (Icons.keyboard_outlined, p.variant, 'Sign in on the page above — your number, OTP or password.'),
      _State.needsTap => (Icons.touch_app_outlined, p.variant, 'Tap Login on the page, or use Show login.'),
      _State.signedIn => (Icons.check_circle, p.success, "Looks like you're signed in."),
      _State.noForm => (Icons.info_outline, p.variant, 'No login form here — you may already be signed in.'),
    };
    final done = _state == _State.signedIn || _state == _State.noForm;
    return Scaffold(
      appBar: AppBar(
        leading: IconButton(tooltip: 'Cancel', icon: const Icon(Icons.close), onPressed: () => Navigator.pop(context, false)),
        titleSpacing: 0,
        title: Row(children: [
          AppTile(app, size: 30),
          const SizedBox(width: 10),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('Sign in to ${app.name}', maxLines: 1, overflow: TextOverflow.ellipsis, style: display(15, color: p.ink)),
              Row(children: [
                Icon(Icons.lock, size: 11, color: p.success),
                const SizedBox(width: 3),
                Flexible(
                  child: Text(_host ?? app.signIn.host, maxLines: 1, overflow: TextOverflow.ellipsis, style: mono(p.variant, size: 11)),
                ),
              ]),
            ]),
          ),
        ]),
        actions: [
          IconButton(
            tooltip: 'Back',
            icon: const Icon(Icons.arrow_back_ios_new, size: 17),
            onPressed: () async {
              final c = _session?.controller;
              if (c != null && await c.canGoBack()) await c.goBack();
            },
          ),
          IconButton(tooltip: 'Reload', icon: const Icon(Icons.refresh), onPressed: () => _session?.controller?.reload()),
        ],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(2),
          child: SizedBox(height: 2, child: _state == _State.opening ? const LinearProgressIndicator(minHeight: 2) : null),
        ),
      ),
      body: Column(children: [
        Container(
          width: double.infinity,
          color: p.primarySoft,
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 9),
          child: Row(children: [
            Icon(Icons.visibility_off_outlined, size: 16, color: p.primary),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                "Rin can't see this screen. You type your details; Rin only keeps the signed-in session on this phone.",
                style: TextStyle(fontSize: 12, height: 1.4, color: p.ink),
              ),
            ),
          ]),
        ),
        if (_blocked != null)
          Container(
            width: double.infinity,
            color: p.subtle,
            padding: const EdgeInsets.fromLTRB(16, 6, 4, 6),
            child: Row(children: [
              Icon(Icons.shop_outlined, size: 16, color: p.variant),
              const SizedBox(width: 8),
              Expanded(
                child: Text('${app.name} tried to send you to its app or the Play Store — Rin kept you on the website.',
                    style: TextStyle(fontSize: 12, color: p.variant)),
              ),
              TextButton(
                onPressed: () => launchUrl(Uri.parse(app.url), mode: LaunchMode.externalApplication),
                child: const Text('Open app'),
              ),
              IconButton(
                tooltip: 'Dismiss',
                icon: Icon(Icons.close, size: 16, color: p.muted),
                onPressed: () => setState(() => _blocked = null),
              ),
            ]),
          ),
        Expanded(
          child: _error != null
              ? Center(
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: Text("Couldn't open ${app.name}: $_error", textAlign: TextAlign.center),
                  ),
                )
              : _view ?? const Center(child: CircularProgressIndicator()),
        ),
        Container(
          decoration: BoxDecoration(color: p.background, border: Border(top: BorderSide(color: p.border))),
          child: SafeArea(
            top: false,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 10, 16, 10),
              child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                Row(children: [
                  Icon(icon, size: 16, color: color),
                  const SizedBox(width: 8),
                  Expanded(child: Text(text, style: TextStyle(fontSize: 12, color: color))),
                ]),
                const SizedBox(height: 10),
                Row(children: [
                  if (!done)
                    Expanded(
                      child: OutlinedButton(onPressed: _session == null ? null : _showLogin, child: const Text('Show login')),
                    ),
                  if (!done) const SizedBox(width: 10),
                  Expanded(
                    child: FilledButton.icon(
                      onPressed: _session == null ? null : () => Navigator.pop(context, true),
                      icon: Icon(done ? Icons.check : Icons.login, size: 18),
                      label: const Text("I've signed in"),
                    ),
                  ),
                ]),
              ]),
            ),
          ),
        ),
      ]),
    );
  }
}
