import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../browser/agent_browser.dart';
import '../core/app_context.dart';
import '../security/links.dart';
import '../security/page_policy.dart';
import '../services/notifications.dart';
import '../state/providers.dart';
import '../ui/flows.dart';

/// Credential Lock Protocol on the device (FR-6.x): when the agent reaches a sign-in, 2-factor or human-check
/// surface it is locked out, the event is audited, and the same live page is handed to the user on a screen the
/// agent cannot read. The agent only learns that re-auth is pending and, later, that it finished.
class LockService {
  LockService(this.ref);

  final Ref ref;
  final Set<String> _presenting = {};

  /// Returns the lock event id (null when the server couldn't be reached — the lock still applies).
  Future<String?> raise(BrowserSession session, Uri url, String reason) async {
    final id = await ref.read(auditRepoProvider)
        .lock(session.app.id, reason == 'human_check' ? 'blocked' : 'reauth', url.host, reason: reason);
    if (reason == 'login') unawaited(ref.read(catalogProvider.notifier).markStatus(session.app.id, 'reauth_required'));
    unawaited(_present(session, url, id, reason));
    return id;
  }

  Future<void> _present(BrowserSession session, Uri url, String? eventId, String reason) async {
    if (!_presenting.add(session.app.id)) return;
    try {
      if (!AppLifecycle.instance.isForeground) {
        await Notifications.show('security', reason == 'human_check' ? 'Quick check needed' : 'Sign-in needed',
            '${session.app.name} needs you${reason == 'human_check' ? ' to complete a check' : ' to sign in'} — Rin is paused.');
      }
      final result = await showUserBrowser(session, mode: reason == 'human_check' ? BrowserMode.humanCheck : BrowserMode.signIn);
      if (result == 'not_login') session.dismissedLogin.add(PagePolicy.pageKey(url));
      if (eventId != null) {
        await ref.read(auditRepoProvider)
            .resolveLock(eventId, result == 'completed' || result == 'not_login' ? 'completed' : 'dismissed');
      }
      if (result == 'completed' || result == 'not_login') {
        await ref.read(catalogProvider.notifier).markStatus(session.app.id, 'connected');
        await ref.read(chatProvider.notifier).continueAfterSignIn(session.app);
      }
    } finally {
      _presenting.remove(session.app.id);
    }
  }
}

/// Payment rules (§14): the agent never sees payment credentials. UPI / wallet links that a checkout page opens are
/// sent to the real payment app outside this app (P-1, P-4); only the outcome is recorded (P-15, P-18).
class PaymentService {
  PaymentService(this.ref);

  final Ref ref;

  /// Set while a payment handoff screen is open, so outcomes can be tied to the external app launch.
  String? activeFlowId;
  String? lastMethod;

  PagePolicy get _policy => ref.read(catalogProvider.notifier).policy;

  /// UPI (plain upi:// or a UPI app's own scheme / intent package) or another payment scheme from the policy.
  bool isPaymentLink(String url) {
    final intent = IntentUrl.parse(url);
    final target = intent?.target ?? Uri.tryParse(url);
    if (target == null) return false;
    return _policy.isPaymentScheme(target.scheme) ||
        _policy.upiApps.any(
            (a) => a.androidPackage == intent?.package || (target.scheme != 'upi' && a.scheme == target.scheme));
  }

  Future<void> onExternalUrl(BrowserSession session, String url) async {
    final intent = IntentUrl.parse(url);
    final target = intent?.target ?? Uri.tryParse(url);
    if (target == null) return;
    // plain upi:// lets the system pick the app; app-specific schemes or intent packages name it
    final upi = _policy.upiApps.where(
        (a) => a.androidPackage == intent?.package || (target.scheme != 'upi' && a.scheme == target.scheme));
    final isPayment = _policy.isPaymentScheme(target.scheme) || upi.isNotEmpty;
    if (isPayment) {
      lastMethod = target.scheme == 'upi' || upi.isNotEmpty ? 'upi' : 'wallet';
      await log(session.app.id, lastMethod!, 'initiated', target: upi.isNotEmpty ? upi.first.id : target.scheme);
      toast('Opening your payment app — Rin only sees whether the payment finished.');
    }
    var opened = false;
    try {
      opened = await launchUrl(target, mode: LaunchMode.externalApplication);
    } on PlatformException {
      opened = false;
    }
    if (!opened && intent?.fallback != null) {
      await session.load(intent!.fallback.toString());
    } else if (!opened && isPayment) {
      toast('No app on this phone can open that payment link.');
      await log(session.app.id, lastMethod ?? 'upi', 'failed', target: target.scheme);
    }
  }

  /// Outcome-only audit (P-18): method and status, never an account, card or UPI identifier.
  Future<String?> log(String? appId, String method, String status, {String? target}) async {
    final safeTarget = target == null || RegExp(r'@|\d{6,}').hasMatch(target) ? null : target;
    final flow = await ref.read(auditRepoProvider).payment(appId, method, status, flowId: activeFlowId, target: safeTarget);
    activeFlowId ??= flow;
    return flow;
  }
}

/// FLAG_SECURE on Android while card details are on screen (no screenshots / recents thumbnail).
class SecureWindow {
  static const _channel = MethodChannel('pa/secure_window');

  static Future<void> set(bool secure) async {
    try {
      await _channel.invokeMethod('setSecure', secure);
    } catch (_) {
      // iOS / tests: no-op
    }
  }
}
