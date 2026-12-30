import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../browser/agent_browser.dart';
import '../browser/page_scripts.dart';
import '../core/config.dart';
import '../models/models.dart';
import '../security/card.dart';
import '../security/links.dart';
import '../security/page_policy.dart';
import '../services/notifications.dart';
import '../state/providers.dart';
import '../ui/flows.dart';

/// Executes the agent's device tools (see backend app/personal/agent.py TOOLS). Every result is a small JSON map.
/// Guards applied here, before anything reaches the page or the server:
///  • Credential Lock — sign-in/2FA/human-check pages lock the agent out and go to the user;
///  • payment — the agent never presses a pay button or sees card/UPI data; the user pays;
///  • irreversible taps (place order, book, send…) need the user's confirmation.
class DeviceTools {
  DeviceTools(this.ref);

  final Ref ref;
  final Map<String, DateTime> _confirmedAt = {};

  AgentBrowser get _browser => ref.read(browserProvider);
  PagePolicy get _policy => ref.read(catalogProvider.notifier).policy;

  Future<Map<String, dynamic>> execute(String name, Map<String, dynamic> args) async {
    try {
      return switch (name) {
        'browser_open' => await _open(args),
        'browser_read' => await _read(_session(args), focus: args['focus'] as String?),
        'browser_click' => await _click(args),
        'browser_type' => await _type(args),
        'browser_scroll' => await _scroll(args),
        'browser_back' => await _back(args),
        'browser_show' => await _show(args),
        'browser_close' => await _close(args),
        'open_native_app' => await _openNative(args),
        'confirm_action' => await _confirm(args),
        'request_secure_card_entry' => await _cardEntry(args),
        'handoff_payment' => await _handoffPayment(args),
        'open_payment_link' => await _paymentLink(args),
        'schedule_reminder' => await _reminder(args),
        _ => {'error': 'This app version has no tool "$name".'},
      };
    } on BrowserError catch (e) {
      return {'error': e.message};
    } on LinkError catch (e) {
      return {'error': e.message};
    } on PlatformException catch (e) {
      return {'error': 'Phone error: ${e.message ?? e.code}'};
    } catch (e) {
      return {'error': 'Device error: $e'};
    }
  }

  // ------------------------------------------------------------------------------------------------ helpers
  CatalogApp _app(Object? id) {
    final catalog = ref.read(catalogProvider).catalog;
    if (catalog == null) throw BrowserError('The app catalog has not loaded yet.');
    final appId = (id as String?) ?? _browser.lastAppId;
    if (appId == null) throw BrowserError('Which app? Pass app_id.');
    final app = catalog.app(appId);
    if (app == null) throw BrowserError('No app "$appId" in the ${catalog.name} catalog.');
    return app;
  }

  BrowserSession _session(Map<String, dynamic> args) {
    final app = _app(args['app_id']);
    final s = _browser.session(app.id);
    if (s == null) throw BrowserError('${app.name} is not open — call browser_open first.');
    if (s.userControlled) throw BrowserError('The user is using ${app.name} right now (signing in or paying). Wait for them.');
    s.lastUsed = DateTime.now();
    return s;
  }

  String _elementId(Object? raw) => '${raw ?? ''}'.replaceAll(RegExp(r'[\[\]\s]'), '');

  bool _recentlyConfirmed(String appId) {
    final at = _confirmedAt[appId];
    return at != null && DateTime.now().difference(at) < const Duration(minutes: 3);
  }

  // --------------------------------------------------------------------------------------------- browsing
  Future<Map<String, dynamic>> _open(Map<String, dynamic> args) async {
    final app = _app(args['app_id']);
    final conn = ref.read(catalogProvider).connection(app.id);
    if (conn == null) return {'error': '${app.name} is not connected. Ask the user to connect it in the Apps tab.'};
    if (!app.agentCanBrowse) {
      return {'error': "${app.name} can't be used in the agent browser: ${app.notes} Use open_native_app instead."};
    }
    final url = args['url'] as String?;
    if (url != null) {
      final u = Uri.tryParse(url);
      if (u == null || u.scheme != 'https' || !app.ownsHost(u.host)) {
        return {'error': 'browser_open only opens https pages on ${app.name}\'s own site (${app.domains.join(', ')}).'};
      }
    }
    final existing = _browser.session(app.id);
    if (existing != null && existing.userControlled) {
      return {'error': 'The user is using ${app.name} right now. Wait for them.'};
    }
    final s = await _browser.open(app, url: url);
    return _read(s);
  }

  Future<Map<String, dynamic>> _read(BrowserSession s, {String? focus}) async {
    final raw = ((await s.js(snapshotScript, {
      'sens': _policy.sensitiveSources,
      'focus': focus,
      'max': kPageTextChars,
    })) as Map)
        .cast<String, dynamic>();
    final url = Uri.tryParse('${raw['url']}') ?? Uri();
    final signals = PageSignals.fromJson((raw['signals'] as Map?)?.cast<String, dynamic>());
    switch (_policy.classify(url, signals, dismissedLoginUrls: s.dismissedLogin)) {
      case PageKind.login:
        return _lock(s, url, 'login');
      case PageKind.humanCheck:
        return _lock(s, url, 'human_check');
      case PageKind.payment:
        s.elements = {};
        return {
          'app_id': s.app.id,
          'payment_page': true,
          'host': url.host,
          'title': raw['title'],
          'message': 'This is the payment step. You never handle payment details or press pay: call handoff_payment '
              '(or request_secure_card_entry if the user wants to enter a card here).',
        };
      case PageKind.normal:
        final elements = (raw['elements'] as List? ?? const [])
            .map((e) => (e as Map).cast<String, dynamic>())
            .where((e) => !_policy.isSensitiveField(e))
            .toList();
        s.elements = {for (final e in elements) '${e['id']}': e};
        final textLength = (raw['textLength'] as num?)?.toInt() ?? 0;
        return {
          'app_id': s.app.id,
          'title': raw['title'],
          'url': sanitizeUrl('${raw['url']}'),
          'host': url.host,
          'text': raw['text'],
          if (textLength > kPageTextChars) 'text_note': 'page text truncated; scroll or pass focus to read more',
          'scroll': '${raw['scrollY']}/${raw['scrollMax']}',
          'elements': elements.map(elementLine).toList(),
        };
    }
  }

  Future<Map<String, dynamic>> _lock(BrowserSession s, Uri url, String reason) async {
    s.elements = {};
    final eventId = await ref.read(lockProvider).raise(s, url, reason);
    return {
      'locked': true,
      'app_id': s.app.id,
      'host': url.host,
      'lock_event_id': ?eventId,
      'reason': reason,
    };
  }

  Future<Map<String, dynamic>> _click(Map<String, dynamic> args) async {
    final s = _session(args);
    final id = _elementId(args['element_id']);
    final el = s.elements[id];
    if (el == null) return {'error': 'No element $id on the last page read — read the page again.'};
    final label = '${el['label'] ?? ''}';
    if (_policy.isPaymentLabel(label)) {
      return {
        'refused': true,
        'payment_step': true,
        'message': '"$label" would make a payment. You never press pay — call handoff_payment so the user pays.',
      };
    }
    if (_policy.isIrreversibleLabel(label) && !_recentlyConfirmed(s.app.id)) {
      final ok = await confirmAction('Let Rin tap “$label” on ${s.app.name}?',
          'This step may place an order, book something or send a message.');
      if (!ok) return {'refused': true, 'message': 'The user declined “$label”.'};
      _confirmedAt[s.app.id] = DateTime.now();
    }
    final r = (await s.js(clickScript, {'id': id}) as Map?)?.cast<String, dynamic>();
    if (r?['error'] == 'stale') return {'error': 'That element is gone — read the page again.'};
    await s.settle();
    return {'clicked': label, ...await _read(s)};
  }

  Future<Map<String, dynamic>> _type(Map<String, dynamic> args) async {
    final s = _session(args);
    final id = _elementId(args['element_id']);
    final el = s.elements[id];
    if (el == null) return {'error': 'No element $id on the last page read — read the page again.'};
    final text = '${args['text'] ?? ''}';
    if (_policy.isSensitiveField(el) || containsCardNumber(text)) {
      return {'refused': true, 'message': 'You never type passwords, codes or card details. The user does that.'};
    }
    final submit = args['submit'] == true;
    final r = (await s.js(typeScript, {
      'sens': _policy.sensitiveSources,
      'id': id,
      'text': text,
      'submit': submit,
    }) as Map?)
        ?.cast<String, dynamic>();
    if (r?['error'] == 'refused') {
      return {'refused': true, 'message': 'That field takes a password, code or card detail — the user fills it.'};
    }
    if (r?['error'] != null) return {'error': '${r!['error']}'};
    if (submit) {
      await s.settle();
    } else {
      await Future<void>.delayed(const Duration(milliseconds: 700));
    }
    return {'typed': true, ...await _read(s)};
  }

  Future<Map<String, dynamic>> _scroll(Map<String, dynamic> args) async {
    final s = _session(args);
    await s.js(scrollScript, {'dy': args['direction'] == 'up' ? -650 : 650});
    await Future<void>.delayed(const Duration(milliseconds: 500));
    return _read(s);
  }

  Future<Map<String, dynamic>> _back(Map<String, dynamic> args) async {
    final s = _session(args);
    final c = s.controller;
    if (c == null || !await c.canGoBack()) return {'error': 'Nothing to go back to.'};
    await c.goBack();
    await s.settle();
    return _read(s);
  }

  Future<Map<String, dynamic>> _show(Map<String, dynamic> args) async {
    final app = _app(args['app_id']);
    final s = _browser.session(app.id);
    if (s == null) return {'error': '${app.name} is not open.'};
    showUserBrowser(s, mode: BrowserMode.watch, note: args['note'] as String?);
    return {'shown': true, 'app_id': app.id};
  }

  Future<Map<String, dynamic>> _close(Map<String, dynamic> args) async {
    final app = _app(args['app_id']);
    await _browser.close(app.id);
    return {'closed': true, 'app_id': app.id};
  }

  // ------------------------------------------------------------------------------------------- handoff
  Future<Map<String, dynamic>> _openNative(Map<String, dynamic> args) async {
    final app = _app(args['app_id']);
    final uri = buildAppLink(app, args['action'] as String?, (args['params'] as Map?)?.cast<String, dynamic>() ?? {});
    if (app.mode == 'external') {
      final ok = await launchUrl(uri, mode: LaunchMode.inAppBrowserView);
      return {'opened': ok ? 'browser' : 'failed', 'app_id': app.id, 'url': sanitizeUrl('$uri')};
    }
    // App Links / Universal Links open the installed app; without it, fall back to the browser.
    var opened = await launchUrl(uri, mode: LaunchMode.externalNonBrowserApplication);
    var where = 'app';
    if (!opened) {
      opened = await launchUrl(uri, mode: LaunchMode.externalApplication);
      where = 'browser';
    }
    return {
      'opened': opened ? where : 'failed',
      'app_id': app.id,
      'url': sanitizeUrl('$uri'),
      if (opened) 'message': 'Opened ${app.name}${where == 'browser' ? ' in the browser (app not installed)' : ''}. '
          'Tell the user what to tap there.',
    };
  }

  Future<Map<String, dynamic>> _confirm(Map<String, dynamic> args) async {
    final summary = '${args['summary'] ?? ''}'.trim();
    if (summary.isEmpty) return {'error': 'summary is required'};
    final ok = await confirmAction('Confirm', summary);
    final appId = (args['app_id'] as String?) ?? _browser.lastAppId;
    if (ok && appId != null) _confirmedAt[appId] = DateTime.now();
    return {'confirmed': ok};
  }

  // ------------------------------------------------------------------------------------------- payments
  BrowserSession? _paymentSession(Map<String, dynamic> args) {
    final id = (args['app_id'] as String?) ?? _browser.lastAppId;
    return id == null ? null : _browser.session(id);
  }

  Future<Map<String, dynamic>> _cardEntry(Map<String, dynamic> args) async {
    final s = _paymentSession(args);
    if (s == null) return {'error': 'Open the checkout page first.'};
    final card = await secureCardEntry(s.app.name, args['reason'] as String?);
    if (card == null) return {'status': 'cancelled'};
    Map<String, dynamic>? r;
    try {
      r = (await s.js(fillCardScript, card.toArgs()) as Map?)?.cast<String, dynamic>();
    } finally {
      card.wipe();
    }
    if (r?['filled'] == true) {
      await ref.read(paymentsProvider).log(s.app.id, 'card', 'initiated');
      return {
        'status': 'filled',
        'message': 'The card is in the payment form. Call handoff_payment so the user reviews and pays.',
      };
    }
    return {
      'status': 'no_card_fields',
      'message': "The card form sits in the payment provider's secure frame. Call handoff_payment — the user enters "
          'the card there.',
    };
  }

  Future<Map<String, dynamic>> _handoffPayment(Map<String, dynamic> args) async {
    final s = _paymentSession(args);
    if (s == null) return {'error': 'Open the checkout page first.'};
    final payments = ref.read(paymentsProvider)
      ..activeFlowId = null
      ..lastMethod = null;
    final outcome = await showUserBrowser(s, mode: BrowserMode.payment, amount: args['amount'] as String?,
        note: args['note'] as String?);
    final status = switch (outcome) {
      'completed' => 'completed',
      'failed' => 'failed',
      _ => 'cancelled',
    };
    await payments.log(s.app.id, payments.lastMethod ?? 'other', status);
    payments.activeFlowId = null;
    return {'outcome': outcome == 'completed' || outcome == 'failed' ? outcome : 'cancelled', 'app_id': s.app.id};
  }

  /// Payment link from an official service (Swiggy UPI `bridgeUrl`): opens outside the app so the user pays in
  /// their own UPI app (P-1). Only the outcome comes back; the agent then checks the order's payment status.
  Future<Map<String, dynamic>> _paymentLink(Map<String, dynamic> args) async {
    final url = Uri.tryParse('${args['url'] ?? ''}');
    if (url == null || url.scheme != 'https' || url.host.isEmpty) {
      return {'error': 'Only https payment links from the service can be opened.'};
    }
    final appId = (args['app_id'] as String?) ?? 'swiggy';
    final appName = ref.read(catalogProvider).catalog?.app(appId)?.name ?? appId;
    final payments = ref.read(paymentsProvider)..activeFlowId = null;
    final outcome = await paymentLinkSheet(appName, url, args['amount'] as String?,
        onOpen: () => payments.log(appId, 'upi', 'initiated', target: 'upi_link'));
    await payments.log(appId, 'upi', outcome == 'completed' ? 'completed' : outcome == 'failed' ? 'failed' : 'cancelled',
        target: 'upi_link');
    payments.activeFlowId = null;
    return {'outcome': outcome, 'app_id': appId};
  }

  // ------------------------------------------------------------------------------------------- reminders
  Future<Map<String, dynamic>> _reminder(Map<String, dynamic> args) async {
    final title = '${args['title'] ?? ''}'.trim();
    if (title.isEmpty) return {'error': 'title is required'};
    DateTime? at;
    if (args['at'] != null) at = DateTime.tryParse('${args['at']}');
    if (at == null && args['in_minutes'] is num) {
      at = DateTime.now().add(Duration(seconds: ((args['in_minutes'] as num) * 60).round()));
    }
    if (at == null) return {'error': 'Give `at` (ISO local time) or `in_minutes`.'};
    if (at.isBefore(DateTime.now())) return {'error': 'That time has already passed.'};
    final when = await Notifications.schedule(title, '${args['body'] ?? ''}', at);
    return {'scheduled': true, 'at': when.toIso8601String()};
  }
}
