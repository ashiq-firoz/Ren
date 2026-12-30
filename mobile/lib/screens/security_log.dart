import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/theme.dart';
import '../state/providers.dart';
import '../ui/rin_ui.dart';

/// Credential Lock events and payment outcomes, newest first.
final securityLogProvider = FutureProvider.autoDispose<(List<Map<String, dynamic>>, List<Map<String, dynamic>>)>((ref) async {
  final audit = ref.read(auditRepoProvider);
  return (await audit.locks(), await audit.payments());
});

/// The security log as a list (Memory → Log, Settings → Security log).
class SecurityLogView extends ConsumerWidget {
  const SecurityLogView({super.key, this.padding = const EdgeInsets.fromLTRB(20, 16, 20, 24)});

  final EdgeInsets padding;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final p = context.rin;
    final log = ref.watch(securityLogProvider);
    String when(Object? iso) {
      final d = DateTime.tryParse('$iso')?.toLocal();
      return d == null ? '' : '${MaterialLocalizations.of(context).formatShortDate(d)} · ${TimeOfDay.fromDateTime(d).format(context)}';
    }

    Widget empty(String text) => Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: DashedBox(child: Center(child: Text(text, style: TextStyle(fontSize: 12, color: p.muted)))),
        );

    Widget row(IconData icon, String title, String subtitle, {bool open = false}) => Padding(
          padding: const EdgeInsets.only(bottom: 8),
          child: RinCard(
            padding: const EdgeInsets.all(12),
            child: Row(children: [
              Container(
                width: 32,
                height: 32,
                decoration: BoxDecoration(color: open ? p.primarySoft : p.subtle, shape: BoxShape.circle),
                child: Icon(icon, size: 16, color: open ? p.primary : p.variant),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(title, style: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: p.ink)),
                  const SizedBox(height: 2),
                  Text(subtitle, maxLines: 2, overflow: TextOverflow.ellipsis, style: mono(p.variant, size: 11)),
                ]),
              ),
            ]),
          ),
        );

    return log.when(
      loading: () => const Center(child: CircularProgressIndicator()),
      error: (e, _) => Center(child: Text('$e')),
      data: (data) {
        final (locks, pays) = data;
        return RefreshIndicator(
          onRefresh: () async => ref.invalidate(securityLogProvider),
          child: ListView(padding: padding + EdgeInsets.only(bottom: dockInset(context)), children: [
            const SectionLabel('Credential Lock'),
            if (locks.isEmpty) empty('No sign-in or payment screens handed to you yet'),
            for (final e in locks)
              row(
                e['resolved_at'] == null ? Icons.lock_outline : Icons.lock_open_outlined,
                '${e['app_id'] ?? 'app'} · ${e['event_type']}',
                '${e['host'] ?? ''} · ${when(e['occurred_at'])} · ${e['resolution'] ?? 'open'}',
                open: e['resolved_at'] == null,
              ),
            const SizedBox(height: 12),
            const SectionLabel('Payment outcomes'),
            if (pays.isEmpty) empty('No payments yet'),
            for (final x in pays)
              row(Icons.payments_outlined, '${x['app_id'] ?? 'app'} · ${x['method']} · ${x['status']}',
                  '${x['target'] ?? ''} ${when(x['occurred_at'])}'.trim()),
            const SizedBox(height: 8),
            Text('Rin never sees, types or stores passwords, codes or card details — those screens are always handed to you.',
                textAlign: TextAlign.center, style: TextStyle(fontSize: 11, height: 1.5, color: p.muted)),
          ]),
        );
      },
    );
  }
}

class SecurityLogScreen extends StatelessWidget {
  const SecurityLogScreen({super.key});

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Security log')),
        body: const SecurityLogView(),
      );
}
