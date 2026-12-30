import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../core/theme.dart';
import '../models/models.dart';
import '../state/providers.dart';
import '../ui/flows.dart';
import '../ui/rin_ui.dart';
import '../ui/sign_in.dart';
import 'region_screen.dart';

/// Category filters over the catalog's `kind`s (only the ones the region has are shown).
const appFilters = <(String, Set<String>)>[
  ('Food & Dining', {'food_delivery'}),
  ('Quick Commerce', {'grocery'}),
  ('Shopping', {'shopping'}),
  ('Mobility', {'ride_hailing', 'travel'}),
  ('Entertainment', {'streaming', 'music'}),
];

String kindLabel(String kind) => switch (kind) {
      'food_delivery' => 'Food delivery',
      'grocery' => 'Groceries',
      'shopping' => 'Shopping',
      'ride_hailing' => 'Rides',
      'travel' => 'Travel',
      'streaming' => 'Streaming',
      'music' => 'Music',
      _ => kind.replaceAll('_', ' '),
    };

/// The regional catalog (spec §8): connect apps, sign in to them yourself, see how the agent can use each one.
class AppsScreen extends ConsumerStatefulWidget {
  const AppsScreen({super.key});

  @override
  ConsumerState<AppsScreen> createState() => _AppsScreenState();
}

class _AppsScreenState extends ConsumerState<AppsScreen> {
  String? _filter;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final state = ref.watch(catalogProvider);
    final profile = ref.watch(profileProvider);
    final catalog = state.catalog;
    final connectedCount = state.connections.where((c) => !c.needsSignIn).length;
    final header = RinHeader(
      tag: 'F69',
      actions: [
        RinPill(connectedCount == 0 ? 'None connected' : '$connectedCount connected',
            dot: connectedCount == 0 ? p.muted : p.success),
        RinAvatar(profile.name),
      ],
    );
    if (catalog == null) {
      return Scaffold(
        appBar: header,
        body: Center(
          child: state.loading
              ? const CircularProgressIndicator()
              : Column(mainAxisSize: MainAxisSize.min, children: [
                  Text(state.error ?? 'No catalog yet.', style: TextStyle(color: p.variant)),
                  TextButton(onPressed: () => ref.read(catalogProvider.notifier).load(), child: const Text('Try again')),
                ]),
        ),
      );
    }
    final filters = [
      for (final f in appFilters)
        if (catalog.apps.any((a) => f.$2.contains(a.kind))) f,
      if (catalog.apps.any((a) => a.category == 'productive')) ('Productivity', <String>{}),
    ];
    bool matches(CatalogApp a) {
      if (_filter == null) return true;
      if (_filter == 'Productivity') return a.category == 'productive';
      return filters.firstWhere((f) => f.$1 == _filter, orElse: () => ('', <String>{})).$2.contains(a.kind);
    }

    // connected first, then the rest in catalog order
    final apps = [
      ...catalog.apps.where((a) => state.connection(a.id) != null && matches(a)),
      ...catalog.apps.where((a) => state.connection(a.id) == null && matches(a)),
    ];
    return Scaffold(
      appBar: header,
      body: RefreshIndicator(
        onRefresh: () => ref.read(catalogProvider.notifier).load(),
        child: ListView(padding: EdgeInsets.fromLTRB(20, 20, 20, 24 + dockInset(context)), children: [
          const RegionTitle(eyebrow: 'Your connectors', title: 'Apps & Connectors'),
          const SizedBox(height: 16),
          SizedBox(
            height: 32,
            child: ListView(scrollDirection: Axis.horizontal, children: [
              RinFilterChip('All', selected: _filter == null, count: catalog.apps.length, onTap: () => setState(() => _filter = null)),
              for (final (name, _) in filters)
                Padding(
                  padding: const EdgeInsets.only(left: 6),
                  child: RinFilterChip(name, selected: _filter == name, onTap: () => setState(() => _filter = name)),
                ),
            ]),
          ),
          const SizedBox(height: 16),
          if (state.error != null)
            Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: Text('Offline — showing the saved catalog (${state.error})', style: TextStyle(fontSize: 12, color: p.variant)),
            ),
          for (final a in apps) Padding(padding: const EdgeInsets.only(bottom: 10), child: ConnectorCard(app: a)),
          if (apps.isEmpty)
            Padding(
              padding: const EdgeInsets.all(24),
              child: Text('No apps in this category here.', textAlign: TextAlign.center, style: TextStyle(color: p.muted)),
            ),
          const SizedBox(height: 6),
          Row(mainAxisAlignment: MainAxisAlignment.center, children: [
            Icon(Icons.lock_outline, size: 14, color: p.muted),
            const SizedBox(width: 6),
            Flexible(
              child: Text('You sign in yourself · sessions stay on this phone',
                  textAlign: TextAlign.center, style: TextStyle(fontSize: 11, color: p.muted)),
            ),
          ]),
          const SizedBox(height: 8),
          Text(
            'Web verified, estimate or uncertain comes from the catalog research. Uncertain apps are never treated as '
            'guaranteed — Rin falls back to opening the real app. Catalog ${catalog.version}.',
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 11, height: 1.5, color: p.muted),
          ),
        ]),
      ),
    );
  }
}

/// Page title with the region switcher on the right; the switcher opens an inline drawer of regions.
class RegionTitle extends ConsumerStatefulWidget {
  const RegionTitle({super.key, required this.eyebrow, required this.title, this.subtitle});

  final String eyebrow;
  final String title;
  final String? subtitle;

  @override
  ConsumerState<RegionTitle> createState() => _RegionTitleState();
}

class _RegionTitleState extends ConsumerState<RegionTitle> {
  bool _open = false;
  String? _busy;

  Future<void> _pick(String code) async {
    if (code == ref.read(profileProvider).region) return setState(() => _open = false);
    setState(() => _busy = code);
    final messenger = ScaffoldMessenger.of(context);
    try {
      final dropped = await ref.read(profileProvider.notifier).setRegion(code);
      if (dropped.isNotEmpty) {
        messenger.showSnackBar(SnackBar(content: Text('Not available in the new region, disconnected: ${dropped.join(', ')}')));
      }
    } finally {
      if (mounted) {
        setState(() {
          _busy = null;
          _open = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final current = ref.watch(profileProvider).region;
    final region = regions.where((r) => r.$1 == current).firstOrNull;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(widget.eyebrow.toUpperCase(), style: label(p.muted, size: 11).copyWith(fontWeight: FontWeight.w500)),
            const SizedBox(height: 4),
            FittedBox(
              fit: BoxFit.scaleDown,
              alignment: Alignment.centerLeft,
              child: Text(widget.title, maxLines: 1, style: display(26, color: p.ink, spacing: -0.5, height: 1.15)),
            ),
          ]),
        ),
        const SizedBox(width: 12),
        Material(
          color: p.surface,
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: BorderSide(color: p.border)),
          child: InkWell(
            borderRadius: BorderRadius.circular(12),
            onTap: () => setState(() => _open = !_open),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                Text(region?.$2 ?? '🌐', style: const TextStyle(fontSize: 15)),
                const SizedBox(width: 6),
                Text(region == null ? 'Region' : (region.$1 == 'AE' ? 'UAE' : region.$3),
                    style: display(12, weight: FontWeight.w500, color: p.ink)),
                Icon(_open ? Icons.expand_less : Icons.expand_more, size: 16, color: p.variant),
              ]),
            ),
          ),
        ),
      ]),
      if (widget.subtitle != null)
        Padding(
          padding: const EdgeInsets.only(top: 8),
          child: Text(widget.subtitle!, style: TextStyle(fontSize: 13, height: 1.5, color: p.variant)),
        ),
      AnimatedSize(
        duration: const Duration(milliseconds: 180),
        alignment: Alignment.topCenter,
        child: !_open
            ? const SizedBox(width: double.infinity)
            : Padding(
                padding: const EdgeInsets.only(top: 12),
                child: RinCard(
                  padding: const EdgeInsets.all(12),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                    Row(children: [
                      Expanded(child: Text('REGION', style: label(p.muted, size: 10))),
                      Text('APPS', style: label(p.muted, size: 10)),
                    ]),
                    const SizedBox(height: 8),
                    for (final (code, flag, name, apps) in regions)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 6),
                        child: Material(
                          color: code == current ? p.primarySoft : Colors.transparent,
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(12),
                            side: BorderSide(color: code == current ? p.primary.withValues(alpha: 0.2) : Colors.transparent),
                          ),
                          child: InkWell(
                            borderRadius: BorderRadius.circular(12),
                            onTap: _busy == null ? () => _pick(code) : null,
                            child: Padding(
                              padding: const EdgeInsets.all(8),
                              child: Row(children: [
                                Text(flag, style: const TextStyle(fontSize: 18)),
                                const SizedBox(width: 10),
                                Expanded(
                                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                                    Text(name, style: display(13, weight: FontWeight.w500, color: p.ink)),
                                    Text(apps, maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 11, color: p.variant)),
                                  ]),
                                ),
                                if (_busy == code)
                                  const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                                else if (code == current)
                                  Icon(Icons.check, size: 16, color: p.primary),
                              ]),
                            ),
                          ),
                        ),
                      ),
                  ]),
                ),
              ),
      ),
    ]);
  }
}

/// One connector: tile, name + status dot, what Rin can do with it, the check / add toggle, and a footer with
/// the catalog's web-support tag and how Rin reaches the app.
class ConnectorCard extends ConsumerWidget {
  const ConnectorCard({super.key, required this.app, this.onToggle});

  final CatalogApp app;

  /// Overrides the default (opening the app sheet), e.g. onboarding connects in place.
  final VoidCallback? onToggle;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final p = context.rin;
    final conn = ref.watch(catalogProvider.select((s) => s.connection(app.id)));
    final service = ref.watch(catalogProvider.select((s) => s.serviceFor(app.id)));
    final connected = conn != null;
    final status = !connected
        ? (app.signIn.inApp || !app.agentCanBrowse
            ? 'Not connected · uses the ${app.name} app'
            : 'Not connected · sign in on ${app.signIn.host}')
        : conn.needsSignIn
            ? 'Signed out — sign in again'
            : service?.connected == true
                ? 'Connected · ordering through ${service!.name}'
                : app.agentCanBrowse
                    ? 'Connected · Rin can act in it'
                    : 'Connected · opens the app for you';
    final tagColor = switch (app.confidence) {
      'F' => p.success,
      'E' => Brand.warning,
      _ => Brand.danger,
    };
    void open() => showModalBottomSheet<void>(
          context: context,
          isScrollControlled: true,
          builder: (_) => AppSheet(app: app),
        );
    // + goes straight to the app's sign-in; ✓ opens the details
    final toggle = onToggle ?? (connected && !conn.needsSignIn ? open : () => connectAndTell(context, ref, app));
    return RinCard(
      onTap: open,
      child: Column(children: [
        Row(children: [
          AppTile(app),
          const SizedBox(width: 12),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [
                Flexible(
                  child: Text(app.name, maxLines: 1, overflow: TextOverflow.ellipsis, style: display(15, weight: FontWeight.w500, color: p.ink)),
                ),
                if (connected) ...[
                  const SizedBox(width: 6),
                  Container(
                    width: 6,
                    height: 6,
                    decoration: BoxDecoration(color: conn.needsSignIn ? Brand.warning : p.success, shape: BoxShape.circle),
                  ),
                ],
              ]),
              const SizedBox(height: 1),
              Text(status, maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 12, color: p.variant)),
            ]),
          ),
          const SizedBox(width: 8),
          Semantics(
            button: true,
            label: connected ? '${app.name} connected' : 'Connect ${app.name}',
            child: InkWell(
              customBorder: const CircleBorder(),
              onTap: toggle,
              child: Container(
                width: 32,
                height: 32,
                decoration: BoxDecoration(color: connected ? p.primarySoft : p.subtle, shape: BoxShape.circle),
                child: Icon(connected ? Icons.check : Icons.add, size: 18, color: connected ? p.primary : p.variant),
              ),
            ),
          ),
        ]),
        const SizedBox(height: 10),
        Divider(height: 1, color: p.border.withValues(alpha: 0.6)),
        const SizedBox(height: 8),
        Row(children: [
          Text(confidenceLabel(app.confidence), style: TextStyle(fontSize: 11, fontWeight: FontWeight.w500, color: tagColor)),
          Text('  •  ', style: TextStyle(fontSize: 11, color: p.muted)),
          Expanded(
            child: Text(app.modeLabel, maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 11, color: p.muted)),
          ),
          Text(service != null && service.enabled ? 'Official API' : kindLabel(app.kind),
              style: TextStyle(fontSize: 11, color: p.muted)),
        ]),
      ]),
    );
  }
}

/// The app's official agent API (e.g. Swiggy MCP). Connecting signs you in on the provider's own page in the
/// system browser; the agent then uses the provider's tools instead of driving the website.
class _ServiceCard extends ConsumerStatefulWidget {
  const _ServiceCard({required this.service});

  final ServiceInfo service;

  @override
  ConsumerState<_ServiceCard> createState() => _ServiceCardState();
}

class _ServiceCardState extends ConsumerState<_ServiceCard> {
  bool _busy = false;

  Future<void> _connect() async {
    setState(() => _busy = true);
    final messenger = ScaffoldMessenger.of(context);
    final catalog = ref.read(catalogProvider.notifier);
    try {
      await catalog.connectService(widget.service);
      messenger.showSnackBar(SnackBar(content: Text('${widget.service.name} connected — Rin can order through it now.')));
    } catch (e) {
      messenger.showSnackBar(SnackBar(content: Text('$e')));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final s = widget.service;
    final (text, color) = !s.enabled
        ? ('Needs ${s.name} approval', p.muted)
        : switch (s.status) {
            'connected' => ('Connected', p.success),
            'reauth_required' => ('Sign in again', Brand.danger),
            _ => ('Not connected', Brand.gold),
          };
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(color: p.surface, borderRadius: BorderRadius.circular(16), border: Border.all(color: p.border)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Icon(Icons.verified_outlined, size: 17, color: p.variant),
          const SizedBox(width: 6),
          Expanded(child: Text('Official agent API · ${s.name}', style: display(13, weight: FontWeight.w500, color: p.ink))),
          RinPill(text, dot: color),
        ]),
        const SizedBox(height: 8),
        Text(s.notes, style: TextStyle(fontSize: 12, height: 1.45, color: p.variant)),
        if (s.servers.isNotEmpty) ...[
          const SizedBox(height: 4),
          Text('Covers: ${s.servers.join(', ')}', style: TextStyle(fontSize: 12, color: p.variant)),
        ],
        if (s.enabled) ...[
          const SizedBox(height: 12),
          Row(children: [
            Expanded(
              child: OutlinedButton(
                onPressed: _busy ? null : _connect,
                child: _busy
                    ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2))
                    : Text(s.connected ? 'Reconnect' : 'Connect with ${s.name}'),
              ),
            ),
            if (s.status != 'not_connected') ...[
              const SizedBox(width: 8),
              TextButton(
                onPressed: _busy ? null : () => ref.read(catalogProvider.notifier).disconnectService(s.id),
                child: const Text('Disconnect'),
              ),
            ],
          ]),
        ],
      ]),
    );
  }
}

/// Runs [connectApp] and confirms the result with a snack bar.
Future<void> connectAndTell(BuildContext context, WidgetRef ref, CatalogApp app) async {
  final messenger = ScaffoldMessenger.of(context);
  if (await connectApp(context, ref, app)) {
    messenger.showSnackBar(SnackBar(content: Text('${app.name} connected — ask Rin to use it.')));
  }
}

/// One app: what it is, how connecting works (its own sign-in page, opened directly), and connect / sign in again /
/// open / disconnect.
class AppSheet extends ConsumerStatefulWidget {
  const AppSheet({super.key, required this.app});

  final CatalogApp app;

  @override
  ConsumerState<AppSheet> createState() => _AppSheetState();
}

class _AppSheetState extends ConsumerState<AppSheet> {
  bool _busy = false;

  CatalogApp get app => widget.app;

  Future<void> _run(Future<void> Function() action) async {
    setState(() => _busy = true);
    try {
      await action();
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('$e')));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _connect() => _run(() async {
        final nav = Navigator.of(context);
        final messenger = ScaffoldMessenger.of(context);
        if (await connectApp(context, ref, app)) {
          messenger.showSnackBar(SnackBar(content: Text('${app.name} connected — ask Rin to use it.')));
          if (mounted) nav.pop();
        }
      });

  /// Browse the app yourself in Rin's browser (the same session the agent uses).
  Future<void> _open() => _run(() async {
        if (app.signIn.inApp || !app.agentCanBrowse) {
          await launchUrl(Uri.parse(app.url), mode: LaunchMode.externalApplication);
          return;
        }
        final nav = Navigator.of(context);
        final session = await ref.read(browserProvider).open(app, url: app.url);
        if (!mounted) return;
        nav.pop();
        await showUserBrowser(session, mode: BrowserMode.manual);
      });

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final conn = ref.watch(catalogProvider.select((s) => s.connection(app.id)));
    final service = ref.watch(catalogProvider.select((s) => s.serviceFor(app.id)));
    final inApp = app.signIn.inApp || !app.agentCanBrowse;
    final (statusText, statusDot) = conn == null
        ? ('Not connected', p.muted)
        : conn.needsSignIn
            ? ('Signed out', Brand.warning)
            : ('Connected', p.success);
    final steps = inApp
        ? [
            (Icons.open_in_new, 'Uses the ${app.name} app', app.signIn.note),
            (Icons.verified_user_outlined, "You're signed in there", 'Rin opens it at the right page when you ask.'),
          ]
        : [
            (
              Icons.login,
              'Opens ${app.signIn.host}',
              app.signIn.note.isNotEmpty ? app.signIn.note : "Rin opens ${app.name}'s own sign-in page.",
            ),
            (
              Icons.visibility_off_outlined,
              'You sign in yourself',
              "Rin can't see that screen and never stores passwords or OTPs. App-store pop-ups are blocked.",
            ),
            (
              Icons.check_circle_outline,
              'Rin keeps the session',
              'On this phone only — to search, fill carts and check out with your OK.',
            ),
          ];
    return SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 12, 20, 16),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Center(
            child: Container(
                width: 36, height: 4, decoration: BoxDecoration(color: p.border, borderRadius: BorderRadius.circular(4))),
          ),
          const SizedBox(height: 16),
          Row(children: [
            AppTile(app, size: 48),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(app.name, style: display(20, color: p.ink, spacing: -0.3)),
                Text(Uri.parse(app.url).host, style: mono(p.variant, size: 11)),
              ]),
            ),
            RinPill(statusText, dot: statusDot),
          ]),
          const SizedBox(height: 12),
          Wrap(spacing: 6, runSpacing: 6, children: [
            RinPill(confidenceLabel(app.confidence), dot: confidenceColor(app.confidence)),
            RinPill(app.modeLabel),
            RinPill(kindLabel(app.kind)),
          ]),
          const SizedBox(height: 12),
          Text(app.notes, style: TextStyle(fontSize: 13, height: 1.5, color: p.variant)),
          const SizedBox(height: 16),
          const SectionLabel('How connecting works'),
          RinCard(
            padding: const EdgeInsets.fromLTRB(14, 12, 14, 4),
            child: Column(children: [
              for (final (icon, title, detail) in steps)
                Padding(
                  padding: const EdgeInsets.only(bottom: 10),
                  child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Container(
                      width: 28,
                      height: 28,
                      decoration: BoxDecoration(color: p.primarySoft, shape: BoxShape.circle),
                      child: Icon(icon, size: 15, color: p.primary),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Text(title, style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.ink)),
                        const SizedBox(height: 1),
                        Text(detail, style: TextStyle(fontSize: 12, height: 1.4, color: p.variant)),
                      ]),
                    ),
                  ]),
                ),
            ]),
          ),
          if (service != null) ...[
            const SizedBox(height: 14),
            _ServiceCard(service: service),
          ],
          if (app.links.isNotEmpty) ...[
            const SizedBox(height: 10),
            Text('Shortcuts Rin can open: ${app.links.keys.join(', ')}', style: TextStyle(fontSize: 12, color: p.variant)),
          ],
          const SizedBox(height: 20),
          if (conn == null || conn.needsSignIn)
            FilledButton.icon(
              onPressed: _busy ? null : _connect,
              icon: Icon(inApp ? Icons.link : Icons.login),
              label: Text(inApp
                  ? 'Connect ${app.name}'
                  : conn == null
                      ? 'Sign in to ${app.name}'
                      : 'Sign in again'),
              style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(48)),
            )
          else
            OutlinedButton.icon(
              onPressed: _busy ? null : _open,
              icon: const Icon(Icons.open_in_new),
              label: Text('Open ${app.name}'),
              style: OutlinedButton.styleFrom(minimumSize: const Size.fromHeight(48)),
            ),
          if (conn != null) ...[
            const SizedBox(height: 4),
            Row(children: [
              if (!conn.needsSignIn && !inApp)
                Expanded(child: TextButton(onPressed: _busy ? null : _connect, child: const Text('Sign in again'))),
              Expanded(
                child: TextButton(
                  onPressed: _busy
                      ? null
                      : () => _run(() async {
                            final nav = Navigator.of(context);
                            await ref.read(catalogProvider.notifier).disconnect(app.id);
                            if (mounted) nav.pop();
                          }),
                  style: TextButton.styleFrom(foregroundColor: Theme.of(context).colorScheme.error),
                  child: const Text('Disconnect'),
                ),
              ),
            ]),
            Text('Disconnecting signs ${app.name} out on this phone.',
                textAlign: TextAlign.center, style: TextStyle(fontSize: 11, color: p.muted)),
          ],
        ]),
      ),
    );
  }
}
