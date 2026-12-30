import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/config.dart';
import '../core/theme.dart';
import '../state/providers.dart';
import '../ui/rin_ui.dart';
import 'apps_screen.dart';
import 'providers_screen.dart';
import 'region_screen.dart';

/// First run — no account, no server: your name and region, the model provider Rin will call directly from this
/// phone (NVIDIA by default), then at least one app to connect before the chat opens.
class OnboardingScreen extends ConsumerStatefulWidget {
  const OnboardingScreen({super.key});

  @override
  ConsumerState<OnboardingScreen> createState() => _OnboardingScreenState();
}

class _OnboardingScreenState extends ConsumerState<OnboardingScreen> {
  final _name = TextEditingController();
  final _editor = GlobalKey<ProviderEditorState>();
  String? _region;
  int _step = 0;
  String? _error;
  bool _finishing = false;

  @override
  void initState() {
    super.initState();
    final profile = ref.read(profileProvider);
    _name.text = profile.name;
    _region = profile.region;
    if (profile.setupDone) {
      _step = 2; // set up earlier but no app connected yet
      Future.microtask(() => ref.read(catalogProvider.notifier).load());
    }
    WidgetsBinding.instance.addPostFrameCallback((_) {
      // personal development builds may pre-fill the key with --dart-define=NVIDIA_API_KEY=...
      if (kDevApiKey.isNotEmpty) _editor.currentState?.setDevKey(kDevApiKey);
    });
  }

  @override
  void dispose() {
    _name.dispose();
    super.dispose();
  }

  void _next() {
    if (_name.text.trim().isEmpty || _region == null) {
      setState(() => _error = 'Add your name and pick a region.');
      return;
    }
    setState(() {
      _error = null;
      _step = 1;
    });
  }

  Future<void> _finish() async {
    setState(() => _finishing = true);
    try {
      await ref.read(profileProvider.notifier).completeAppsStep();
    } finally {
      if (mounted) setState(() => _finishing = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: SafeArea(
        child: switch (_step) {
          0 => _welcome(context),
          1 => _model(context),
          _ => _apps(context),
        },
      ),
    );
  }

  Widget _welcome(BuildContext context) {
    final p = context.rin;
    return ListView(padding: const EdgeInsets.fromLTRB(24, 16, 24, 24), children: [
      const _Progress(step: 0),
      const SizedBox(height: 32),
      Center(
        child: Container(
          width: 76,
          height: 76,
          padding: const EdgeInsets.all(18),
          decoration: BoxDecoration(
            color: p.surface,
            shape: BoxShape.circle,
            border: Border.all(color: p.border),
            boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.03), blurRadius: 16, offset: const Offset(0, 4))],
          ),
          child: Image.asset('assets/brand/rin_leaf.png', filterQuality: FilterQuality.medium),
        ),
      ),
      const SizedBox(height: 16),
      Text(kAppName, textAlign: TextAlign.center, style: display(34, color: p.ink, spacing: -0.8, height: 1.1)),
      const SizedBox(height: 4),
      Text(kAppTagline, textAlign: TextAlign.center, style: label(p.muted, size: 11)),
      const SizedBox(height: 16),
      Text(
        'Your own agent, running on this phone. Rin chats, remembers, researches, listens to meetings when you ask, '
        'and uses your apps — it never sees your passwords or payment details. No account, no server.',
        textAlign: TextAlign.center,
        style: TextStyle(fontSize: 14, height: 1.55, color: p.variant),
      ),
      const SizedBox(height: 28),
      TextField(
        controller: _name,
        textCapitalization: TextCapitalization.words,
        decoration: const InputDecoration(labelText: 'What should Rin call you?'),
      ),
      const SizedBox(height: 24),
      const SectionLabel('Your region'),
      for (final (code, flag, name, apps) in regions)
        Padding(
          padding: const EdgeInsets.only(bottom: 8),
          child: Material(
            color: _region == code ? p.primarySoft : p.surface,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(16),
              side: BorderSide(color: _region == code ? p.primary.withValues(alpha: 0.3) : p.border),
            ),
            child: InkWell(
              borderRadius: BorderRadius.circular(16),
              onTap: () => setState(() => _region = code),
              child: Padding(
                padding: const EdgeInsets.all(14),
                child: Row(children: [
                  Text(flag, style: const TextStyle(fontSize: 24)),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Text(name, style: display(15, weight: FontWeight.w500, color: p.ink)),
                      const SizedBox(height: 2),
                      Text(apps, maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 12, color: p.variant)),
                    ]),
                  ),
                  Icon(_region == code ? Icons.check_circle : Icons.circle_outlined,
                      size: 20, color: _region == code ? p.primary : p.border),
                ]),
              ),
            ),
          ),
        ),
      if (_error != null)
        Padding(
          padding: const EdgeInsets.only(top: 8),
          child: Text(_error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
        ),
      const SizedBox(height: 20),
      FilledButton(
        style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(50)),
        onPressed: _next,
        child: const Text('Next: choose a model'),
      ),
    ]);
  }

  Widget _model(BuildContext context) {
    final p = context.rin;
    return Column(children: [
      Padding(
        padding: const EdgeInsets.fromLTRB(24, 16, 24, 0),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const _Progress(step: 1),
          const SizedBox(height: 20),
          Row(children: [
            RinIconButton(Icons.arrow_back, tooltip: 'Back', size: 36, onTap: () => setState(() => _step = 0)),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('STEP 2 OF 3', style: label(p.muted, size: 10)),
                Text('Model provider', style: display(22, color: p.ink, spacing: -0.4)),
              ]),
            ),
          ]),
          const SizedBox(height: 8),
          Text('NVIDIA by default — you can add more in Settings later. The key stays in this phone\'s keystore.',
              style: TextStyle(fontSize: 13, height: 1.5, color: p.variant)),
        ]),
      ),
      Expanded(
        child: ProviderEditor(
          key: _editor,
          onboarding: true,
          onSubmit: (config, key) async {
            final ok = await _editor.currentState?.test() ?? false;
            if (!ok) return;
            await ref.read(profileProvider.notifier).completeOnboarding(
                  name: _name.text,
                  region: _region!,
                  provider: config,
                  apiKey: key,
                );
            if (mounted) setState(() => _step = 2);
          },
        ),
      ),
    ]);
  }

  Widget _apps(BuildContext context) {
    final p = context.rin;
    final state = ref.watch(catalogProvider);
    final apps = state.catalog?.apps ?? const [];
    final connected = state.connections.length;
    return Column(children: [
      Expanded(
        child: ListView(padding: const EdgeInsets.fromLTRB(24, 16, 24, 16), children: [
          const _Progress(step: 2),
          const SizedBox(height: 20),
          const RegionTitle(
            eyebrow: 'Step 3 of 3',
            title: 'Connect your apps',
            subtitle: 'Rin works inside the apps you connect. Connect at least one to start — you sign in yourself, '
                'and Rin never sees passwords or card details.',
          ),
          const SizedBox(height: 20),
          if (state.catalog == null)
            Padding(
              padding: const EdgeInsets.all(32),
              child: Center(
                child: state.loading
                    ? const CircularProgressIndicator()
                    : TextButton(
                        onPressed: () => ref.read(catalogProvider.notifier).load(),
                        child: Text(state.error ?? 'Load the app list'),
                      ),
              ),
            ),
          for (final a in [
            ...apps.where((a) => state.connection(a.id) != null),
            ...apps.where((a) => state.connection(a.id) == null),
          ])
            Padding(padding: const EdgeInsets.only(bottom: 10), child: ConnectorCard(app: a)),
        ]),
      ),
      Container(
        padding: const EdgeInsets.fromLTRB(24, 12, 24, 16),
        decoration: BoxDecoration(color: p.background, border: Border(top: BorderSide(color: p.border))),
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          Text(
            connected == 0
                ? 'Connect at least one app to continue'
                : '$connected connected · you can add more any time in Apps',
            style: TextStyle(fontSize: 12, color: connected == 0 ? p.muted : p.success),
          ),
          const SizedBox(height: 10),
          FilledButton(
            style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(50)),
            onPressed: connected == 0 || _finishing ? null : _finish,
            child: const Text('Start chatting'),
          ),
        ]),
      ),
    ]);
  }
}

/// Three hairline segments; the done and current ones are maple.
class _Progress extends StatelessWidget {
  const _Progress({required this.step});

  final int step;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Semantics(
      label: 'Step ${step + 1} of 3',
      child: Row(children: [
        for (var i = 0; i < 3; i++) ...[
          if (i > 0) const SizedBox(width: 6),
          Expanded(
            child: AnimatedContainer(
              duration: const Duration(milliseconds: 200),
              height: 3,
              decoration: BoxDecoration(color: i <= step ? p.primary : p.border, borderRadius: BorderRadius.circular(3)),
            ),
          ),
        ],
      ]),
    );
  }
}
