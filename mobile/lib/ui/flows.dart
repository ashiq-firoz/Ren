import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../agent/guards.dart';
import '../browser/agent_browser.dart';
import '../core/app_context.dart';
import '../core/theme.dart';
import '../security/card.dart';
import '../services/notifications.dart';
import '../state/providers.dart';
import 'rin_ui.dart';

enum BrowserMode { signIn, humanCheck, payment, watch, manual }

/// Shows an app's live agent-browser page to the user. Returns how they left it:
/// signIn/humanCheck → completed | not_login | dismissed; payment → completed | cancelled | failed; watch → done.
Future<String> showUserBrowser(BrowserSession session,
    {required BrowserMode mode, String? note, String? amount}) async {
  final nav = navigatorKey.currentState;
  if (nav == null) return 'dismissed';
  final result = await nav.push<String>(MaterialPageRoute(
    fullscreenDialog: true,
    builder: (_) => BrowserScreen(session: session, mode: mode, note: note, amount: amount),
  ));
  return result ?? (mode == BrowserMode.payment ? 'cancelled' : mode == BrowserMode.watch ? 'done' : 'dismissed');
}

Future<bool> confirmAction(String title, String summary) async {
  final ctx = navigatorKey.currentContext;
  if (ctx == null) return false;
  if (!AppLifecycle.instance.isForeground) {
    await Notifications.show('security', 'Rin needs a yes or no', summary);
  }
  if (!ctx.mounted) return false;
  final ok = await showDialog<bool>(
    context: ctx,
    barrierDismissible: false,
    builder: (c) => AlertDialog(
      icon: const Icon(Icons.verified_user_outlined),
      title: Text(title),
      content: Text(summary),
      actions: [
        TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('No')),
        FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('Yes, go ahead')),
      ],
    ),
  );
  return ok ?? false;
}

/// Pay through a service's payment link (UPI) in the user's own app. Returns completed | cancelled | failed.
Future<String> paymentLinkSheet(String appName, Uri url, String? amount, {required Future<void> Function() onOpen}) async {
  final ctx = navigatorKey.currentContext;
  if (ctx == null) return 'cancelled';
  if (!AppLifecycle.instance.isForeground) {
    await Notifications.show('security', 'Payment waiting', 'Your $appName order${amount != null ? ' ($amount)' : ''} '
        'is waiting for you to pay in your UPI app.');
  }
  if (!ctx.mounted) return 'cancelled';
  final result = await showModalBottomSheet<String>(
    context: ctx,
    isDismissible: false,
    enableDrag: false,
    builder: (c) {
      var opened = false;
      return StatefulBuilder(
        builder: (c, setState) => SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Row(children: [
                const Icon(Icons.payments_outlined),
                const SizedBox(width: 8),
                Expanded(child: Text('Pay $appName${amount != null ? ' · $amount' : ''}',
                    style: Theme.of(c).textTheme.titleMedium)),
              ]),
              const SizedBox(height: 8),
              Text(
                "Your order is waiting for payment. Open the payment page and choose your UPI app — you approve it "
                "there with your UPI PIN. Rin never sees it and only learns whether it went through.\n\n"
                'Payment page: ${url.host}',
                style: Theme.of(c).textTheme.bodySmall,
              ),
              const SizedBox(height: 16),
              FilledButton.icon(
                icon: const Icon(Icons.open_in_new),
                label: Text(opened ? 'Open payment page again' : 'Open payment page'),
                onPressed: () async {
                  if (!opened) await onOpen();
                  await launchUrl(url, mode: LaunchMode.externalApplication);
                  setState(() => opened = true);
                },
              ),
              if (opened) ...[
                const SizedBox(height: 12),
                Text('Back from your UPI app? Tell Rin how it went:', style: Theme.of(c).textTheme.bodySmall),
                const SizedBox(height: 8),
                Row(children: [
                  Expanded(child: TextButton(onPressed: () => Navigator.pop(c, 'failed'), child: const Text('Failed'))),
                  Expanded(child: TextButton(onPressed: () => Navigator.pop(c, 'cancelled'), child: const Text('Cancelled'))),
                  Expanded(child: FilledButton(onPressed: () => Navigator.pop(c, 'completed'), child: const Text('Paid'))),
                ]),
              ] else
                TextButton(onPressed: () => Navigator.pop(c, 'cancelled'), child: const Text('Not now')),
            ]),
          ),
        ),
      );
    },
  );
  return result ?? 'cancelled';
}

class CardDetails {
  CardDetails(this._number, this._expiry, this._cvv, this._name);

  String _number;
  String _expiry;
  String _cvv;
  String _name;

  Map<String, dynamic> toArgs() =>
      {'number': _number.replaceAll(' ', ''), 'expiry': _expiry, 'cvv': _cvv, 'name': _name};

  void wipe() {
    _number = '';
    _expiry = '';
    _cvv = '';
    _name = '';
  }
}

/// Secure card entry (P-6..P-13): a native sheet outside the agent; values go straight into the payment page.
Future<CardDetails?> secureCardEntry(String appName, String? reason) async {
  final ctx = navigatorKey.currentContext;
  if (ctx == null) return null;
  if (!AppLifecycle.instance.isForeground) {
    await Notifications.show('security', 'Card entry', 'Rin is ready for you to enter a card for $appName.');
  }
  if (!ctx.mounted) return null;
  return showModalBottomSheet<CardDetails>(
    context: ctx,
    isScrollControlled: true,
    isDismissible: false,
    builder: (_) => CardEntrySheet(appName: appName, reason: reason),
  );
}

class CardEntrySheet extends StatefulWidget {
  const CardEntrySheet({super.key, required this.appName, this.reason});

  final String appName;
  final String? reason;

  @override
  State<CardEntrySheet> createState() => _CardEntrySheetState();
}

class _CardEntrySheetState extends State<CardEntrySheet> {
  final _number = TextEditingController();
  final _expiry = TextEditingController();
  final _cvv = TextEditingController();
  final _name = TextEditingController();
  String? _error;

  @override
  void initState() {
    super.initState();
    SecureWindow.set(true);
  }

  @override
  void dispose() {
    for (final c in [_number, _expiry, _cvv, _name]) {
      c.clear();
      c.dispose();
    }
    SecureWindow.set(false);
    super.dispose();
  }

  void _submit() {
    if (!luhnValid(_number.text)) return setState(() => _error = 'Check the card number.');
    if (!expiryValid(_expiry.text)) return setState(() => _error = 'Expiry should be MM/YY and not in the past.');
    if (!RegExp(r'^\d{3,4}$').hasMatch(_cvv.text)) return setState(() => _error = 'CVV is 3 or 4 digits.');
    Navigator.pop(context, CardDetails(_number.text, _expiry.text.replaceAll(' ', ''), _cvv.text, _name.text.trim()));
  }

  InputDecoration _dec(String label) => InputDecoration(labelText: label, counterText: '');

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: EdgeInsets.fromLTRB(20, 20, 20, MediaQuery.of(context).viewInsets.bottom + 20),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(children: [
            const Icon(Icons.lock_outline),
            const SizedBox(width: 8),
            Expanded(child: Text('Card for ${widget.appName}', style: Theme.of(context).textTheme.titleMedium)),
          ]),
          const SizedBox(height: 6),
          Text(
            "This goes straight into ${widget.appName}'s payment page. Rin never sees it, and it isn't saved "
            'anywhere.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 16),
          TextField(
            controller: _number,
            decoration: _dec('Card number'),
            keyboardType: TextInputType.number,
            autocorrect: false,
            enableSuggestions: false,
            maxLength: 23,
            inputFormatters: [
              FilteringTextInputFormatter.allow(RegExp(r'[0-9 ]')),
              TextInputFormatter.withFunction(
                  (o, n) => TextEditingValue(text: formatCardNumber(n.text), selection: TextSelection.collapsed(offset: formatCardNumber(n.text).length))),
            ],
          ),
          const SizedBox(height: 12),
          Row(children: [
            Expanded(
              child: TextField(
                controller: _expiry,
                decoration: _dec('Expiry (MM/YY)'),
                keyboardType: TextInputType.datetime,
                autocorrect: false,
                enableSuggestions: false,
                maxLength: 5,
              ),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: TextField(
                controller: _cvv,
                decoration: _dec('CVV'),
                keyboardType: TextInputType.number,
                obscureText: true,
                autocorrect: false,
                enableSuggestions: false,
                maxLength: 4,
              ),
            ),
          ]),
          const SizedBox(height: 12),
          TextField(
            controller: _name,
            decoration: _dec('Name on card (optional)'),
            autocorrect: false,
            enableSuggestions: false,
            textCapitalization: TextCapitalization.characters,
          ),
          if (_error != null)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Text(_error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
            ),
          const SizedBox(height: 16),
          Row(children: [
            Expanded(child: OutlinedButton(onPressed: () => Navigator.pop(context), child: const Text('Cancel'))),
            const SizedBox(width: 12),
            Expanded(child: FilledButton(onPressed: _submit, child: const Text('Enter card'))),
          ]),
        ],
      ),
    );
  }
}

class BrowserScreen extends ConsumerStatefulWidget {
  const BrowserScreen({super.key, required this.session, required this.mode, this.note, this.amount});

  final BrowserSession session;
  final BrowserMode mode;
  final String? note;
  final String? amount;

  @override
  ConsumerState<BrowserScreen> createState() => _BrowserScreenState();
}

class _BrowserScreenState extends ConsumerState<BrowserScreen> {
  late final AgentBrowser _browser;
  late final Widget _view;
  Uri? _blocked;
  String? _host;
  StreamSubscription<String>? _loads;

  @override
  void initState() {
    super.initState();
    _browser = ref.read(browserProvider);
    _browser.markUserControlled(widget.session, true);
    _view = widget.session.view();
    widget.session.appRedirect.addListener(_onRedirect);
    _loads = widget.session.loads.listen((u) {
      if (mounted) setState(() => _host = Uri.tryParse(u)?.host);
    });
    if (widget.mode == BrowserMode.payment) SecureWindow.set(true);
  }

  void _onRedirect() {
    if (mounted) setState(() => _blocked = widget.session.appRedirect.value);
  }

  @override
  void dispose() {
    _loads?.cancel();
    widget.session.appRedirect.removeListener(_onRedirect);
    _browser.markUserControlled(widget.session, false);
    if (widget.mode == BrowserMode.payment) SecureWindow.set(false);
    super.dispose();
  }

  (IconData, Color, String) get _banner => switch (widget.mode) {
        BrowserMode.signIn => (
            Icons.lock_outline,
            Brand.warning,
            'Rin is paused. Sign in yourself — Rin cannot see or use this screen, and it never learns how '
                'you signed in.'
          ),
        BrowserMode.humanCheck => (
            Icons.shield_outlined,
            Brand.warning,
            'Complete this check yourself — Rin doesn\'t solve them. It continues afterwards.'
          ),
        BrowserMode.payment => (
            Icons.payments_outlined,
            Brand.success,
            'Your turn to pay${widget.amount != null ? ' ${widget.amount}' : ''}. UPI and wallets open your payment '
                'app; card details go into the page. Rin only learns whether it went through.'
          ),
        BrowserMode.watch => (Icons.visibility_outlined, Brand.gold, widget.note ?? 'Here is what Rin sees.'),
        BrowserMode.manual => (
            Icons.login,
            Brand.gold,
            'Sign in to ${widget.session.app.name} here. Rin can\'t see this screen while it\'s open; '
                'afterwards it uses your session, never your password.'
          ),
      };

  List<Widget> get _actions => switch (widget.mode) {
        BrowserMode.signIn => [
            TextButton(
                onPressed: () => Navigator.pop(context, 'not_login'), child: const Text("Not a sign-in page")),
            FilledButton(onPressed: () => Navigator.pop(context, 'completed'), child: const Text("I'm signed in")),
          ],
        BrowserMode.humanCheck => [
            FilledButton(onPressed: () => Navigator.pop(context, 'completed'), child: const Text('Done')),
          ],
        BrowserMode.payment => [
            TextButton(onPressed: () => Navigator.pop(context, 'failed'), child: const Text('Failed')),
            TextButton(onPressed: () => Navigator.pop(context, 'cancelled'), child: const Text('Cancelled')),
            FilledButton(onPressed: () => Navigator.pop(context, 'completed'), child: const Text('Paid')),
          ],
        BrowserMode.manual => [
            FilledButton(onPressed: () => Navigator.pop(context, 'done'), child: const Text('Done')),
          ],
        BrowserMode.watch => [
            FilledButton(onPressed: () => Navigator.pop(context, 'done'), child: const Text('Back to chat')),
          ],
      };

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final (icon, color, text) = _banner;
    final app = widget.session.app;
    return Scaffold(
      appBar: AppBar(
        titleSpacing: 0,
        title: Row(children: [
          AppTile(app, size: 30),
          const SizedBox(width: 10),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(app.name, maxLines: 1, overflow: TextOverflow.ellipsis, style: display(15, color: p.ink)),
              if (_host != null)
                Row(children: [
                  Icon(Icons.lock, size: 11, color: p.success),
                  const SizedBox(width: 3),
                  Flexible(child: Text(_host!, maxLines: 1, overflow: TextOverflow.ellipsis, style: mono(p.variant, size: 11))),
                ]),
            ]),
          ),
        ]),
        actions: [
          IconButton(
            tooltip: 'Back',
            icon: const Icon(Icons.arrow_back_ios_new, size: 18),
            onPressed: () async {
              final c = widget.session.controller;
              if (c != null && await c.canGoBack()) await c.goBack();
            },
          ),
          IconButton(
            tooltip: 'Reload',
            icon: const Icon(Icons.refresh),
            onPressed: () => widget.session.controller?.reload(),
          ),
        ],
      ),
      body: Column(children: [
        Container(
          width: double.infinity,
          color: color.withValues(alpha: 0.10),
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 9),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(icon, color: color, size: 17),
            const SizedBox(width: 8),
            Expanded(child: Text(text, style: TextStyle(fontSize: 12, height: 1.4, color: p.ink))),
          ]),
        ),
        if (_blocked != null)
          Container(
            width: double.infinity,
            color: p.subtle,
            padding: const EdgeInsets.fromLTRB(16, 4, 4, 4),
            child: Row(children: [
              Icon(Icons.shop_outlined, size: 16, color: p.variant),
              const SizedBox(width: 8),
              Expanded(
                child: Text('${app.name} tried to send you to its app or the Play Store — Rin kept you on the website.',
                    style: TextStyle(fontSize: 12, color: p.variant)),
              ),
              IconButton(
                tooltip: 'Dismiss',
                icon: Icon(Icons.close, size: 16, color: p.muted),
                onPressed: () => setState(() => _blocked = null),
              ),
            ]),
          ),
        Expanded(child: _view),
        Container(
          decoration: BoxDecoration(color: p.background, border: Border(top: BorderSide(color: p.border))),
          child: SafeArea(
            top: false,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
              child: Row(mainAxisAlignment: MainAxisAlignment.end, children: [
                for (final a in _actions) Padding(padding: const EdgeInsets.only(left: 8), child: a),
              ]),
            ),
          ),
        ),
      ]),
    );
  }
}
