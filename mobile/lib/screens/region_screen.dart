import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../state/providers.dart';

const regions = [
  ('IN', '🇮🇳', 'India', 'Swiggy, Zomato, Blinkit, Flipkart, Amazon.in, MakeMyTrip, Uber, Ola…'),
  ('US', '🇺🇸', 'United States', 'Amazon, Uber, DoorDash, Netflix, Hulu, Disney+, Spotify…'),
  ('AU', '🇦🇺', 'Australia', 'Amazon.com.au, Woolworths, Coles, Uber Eats, Uber…'),
  ('AE', '🇦🇪', 'United Arab Emirates', 'Noon, Talabat, Deliveroo, Amazon.ae, Uber, Careem…'),
];

/// Region choice decides which apps the catalog offers (FR-2.1). Changing it later re-validates connections.
class RegionScreen extends ConsumerStatefulWidget {
  const RegionScreen({super.key, this.firstRun = false});

  final bool firstRun;

  @override
  ConsumerState<RegionScreen> createState() => _RegionScreenState();
}

class _RegionScreenState extends ConsumerState<RegionScreen> {
  String? _busy;

  Future<void> _pick(String code) async {
    setState(() => _busy = code);
    try {
      final dropped = await ref.read(profileProvider.notifier).setRegion(code);
      if (!mounted) return;
      if (dropped.isNotEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(
            content: Text('Not available in the new region, disconnected: ${dropped.join(', ')}')));
      }
      if (!widget.firstRun) Navigator.pop(context);
    } finally {
      if (mounted) setState(() => _busy = null);
    }
  }

  @override
  Widget build(BuildContext context) {
    final current = ref.watch(profileProvider).region;
    return Scaffold(
      appBar: AppBar(title: Text(widget.firstRun ? 'Where are you?' : 'Region')),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        Text('Your region decides which apps Rin can connect to. You can change it later in Settings.',
            style: Theme.of(context).textTheme.bodyMedium),
        const SizedBox(height: 16),
        for (final (code, flag, name, apps) in regions)
          Card(
            child: ListTile(
              contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
              leading: Text(flag, style: const TextStyle(fontSize: 30)),
              title: Text(name),
              subtitle: Text(apps),
              trailing: _busy == code
                  ? const SizedBox(width: 20, height: 20, child: CircularProgressIndicator(strokeWidth: 2))
                  : current == code
                      ? const Icon(Icons.check_circle)
                      : const Icon(Icons.chevron_right),
              onTap: _busy == null ? () => _pick(code) : null,
            ),
          ),
      ]),
    );
  }
}
