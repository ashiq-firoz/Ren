import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../services/notifications.dart';
import '../state/providers.dart';
import '../ui/rin_ui.dart';
import 'apps_screen.dart';
import 'chat_screen.dart';
import 'memory_screen.dart';
import 'settings_screen.dart';

class HomeShell extends ConsumerStatefulWidget {
  const HomeShell({super.key});

  @override
  ConsumerState<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends ConsumerState<HomeShell> {
  int _tab = 0;

  @override
  void initState() {
    super.initState();
    Future.microtask(() async {
      await ref.read(catalogProvider.notifier).load();
      await ref.read(chatProvider.notifier).init();
      await Notifications.requestPermission();
    });
  }

  @override
  Widget build(BuildContext context) {
    final needsSignIn = ref.watch(catalogProvider.select((s) => s.connections.where((c) => c.needsSignIn).length));
    return Scaffold(
      extendBody: true,
      body: IndexedStack(index: _tab, children: const [ChatScreen(), AppsScreen(), MemoryScreen(), SettingsScreen()]),
      bottomNavigationBar: RinDock(
        index: _tab,
        onTap: (i) => setState(() => _tab = i),
        badges: {1: needsSignIn},
        items: const [
          (Icons.chat_bubble_outline, Icons.chat_bubble, 'Chat'),
          (Icons.grid_view_outlined, Icons.grid_view_rounded, 'Apps'),
          (Icons.psychology_outlined, Icons.psychology, 'Memory'),
          (Icons.tune, Icons.tune, 'Settings'),
        ],
      ),
    );
  }
}
