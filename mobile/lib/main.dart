import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'agent/skills.dart';
import 'app.dart';
import 'core/app_context.dart';
import 'core/storage.dart';
import 'data/local_db.dart';
import 'services/background.dart';
import 'services/notifications.dart';
import 'state/providers.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  AppLifecycle.instance.attach();
  final store = await Store.open();
  final db = await LocalDb.open();
  final skills = await SkillLibrary.load();
  try {
    await Notifications.init();
    await Background.init();
  } catch (e) {
    debugPrint('background services unavailable: $e');
  }
  runApp(ProviderScope(
    overrides: [
      storeProvider.overrideWithValue(store),
      dbProvider.overrideWithValue(db),
      skillsProvider.overrideWithValue(skills),
    ],
    child: const PersonalAgentApp(),
  ));
}
