import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:rin/agent/skills.dart';
import 'package:rin/app.dart';
import 'package:rin/core/storage.dart';
import 'package:rin/data/local_db.dart';
import 'package:rin/screens/home_shell.dart';
import 'package:rin/screens/onboarding_screen.dart';
import 'package:rin/state/providers.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  testWidgets('first run asks for name, region and then a model provider (NVIDIA by default)', (tester) async {
    tester.view.physicalSize = const Size(1200, 3200); // a tall phone, so the whole form is laid out
    tester.view.devicePixelRatio = 2.5;
    addTearDown(tester.view.reset);
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
    final store = await Store.open();
    final dir = await tester.runAsync(() => Directory.systemTemp.createTemp('pa-ui'));
    final db = await tester.runAsync(() => LocalDb.open(dir: dir));
    final skills = await tester.runAsync(() => SkillLibrary.load());
    await tester.pumpWidget(ProviderScope(
      overrides: [
        storeProvider.overrideWithValue(store),
        dbProvider.overrideWithValue(db!),
        skillsProvider.overrideWithValue(skills!),
      ],
      child: const PersonalAgentApp(),
    ));
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 300))); // profile loads
    await tester.pumpAndSettle();
    expect(find.text('Rin'), findsOneWidget);
    expect(find.text('by F69 Labs'), findsOneWidget);
    await tester.tap(find.text('Next: choose a model'));
    await tester.pumpAndSettle();
    expect(find.text('Add your name and pick a region.'), findsOneWidget);
    await tester.enterText(find.byType(TextField).first, 'Asha');
    await tester.tap(find.text('India'));
    await tester.tap(find.text('Next: choose a model'));
    await tester.pumpAndSettle();
    expect(find.text('Model provider'), findsOneWidget);
    expect(find.text('NVIDIA API catalog'), findsWidgets);
    expect(find.widgetWithText(TextField, 'https://integrate.api.nvidia.com/v1'), findsOneWidget);
    await tester.runAsync(() => dir!.delete(recursive: true));
  });

  testWidgets('after setup, the chat stays closed until at least one app is connected', (tester) async {
    debugDefaultTargetPlatformOverride = TargetPlatform.linux; // no notification-permission plugin in tests
    tester.view.physicalSize = const Size(1200, 3200);
    tester.view.devicePixelRatio = 2.5;
    addTearDown(tester.view.reset);
    SharedPreferences.setMockInitialValues({
      'profile': jsonEncode({'name': 'Asha', 'region': 'IN', 'apps_onboarded': false}),
      'providers': jsonEncode([
        {'id': 'p1', 'name': 'NVIDIA API catalog', 'kind': 'nvidia', 'base_url': 'https://integrate.api.nvidia.com/v1', 'model': 'm'},
      ]),
      'providers.default': 'p1',
    });
    FlutterSecureStorage.setMockInitialValues({});
    final store = await Store.open();
    final dir = await tester.runAsync(() => Directory.systemTemp.createTemp('pa-ui'));
    final db = await tester.runAsync(() => LocalDb.open(dir: dir));
    final skills = await tester.runAsync(() => SkillLibrary.load());
    await tester.pumpWidget(ProviderScope(
      overrides: [
        storeProvider.overrideWithValue(store),
        dbProvider.overrideWithValue(db!),
        skillsProvider.overrideWithValue(skills!),
      ],
      child: const PersonalAgentApp(),
    ));
    for (var i = 0; i < 4; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 200))); // profile, catalog
      await tester.pump();
    }
    expect(find.byType(OnboardingScreen), findsOneWidget);
    expect(find.text('Connect your apps'), findsOneWidget);
    expect(find.text('Connect at least one app to continue'), findsOneWidget);
    FilledButton start() => tester.widget<FilledButton>(find.widgetWithText(FilledButton, 'Start chatting'));
    expect(start().onPressed, isNull);

    final container = ProviderScope.containerOf(tester.element(find.byType(OnboardingScreen)));
    await tester.runAsync(() => container.read(catalogProvider.notifier).connect('blinkit'));
    await tester.pump();
    expect(find.textContaining('1 connected'), findsOneWidget);
    expect(start().onPressed, isNotNull);

    await tester.tap(find.text('Start chatting'));
    for (var i = 0; i < 4; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 200))); // home loads chats
      await tester.pump();
    }
    expect(find.byType(HomeShell), findsOneWidget);
    expect(container.read(profileProvider).onboarded, isTrue);
    expect(store.readJson('profile')?['apps_onboarded'], isTrue);
    await tester.pumpWidget(const SizedBox()); // dispose the app before the temp dir goes
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 200)));
    await tester.runAsync(() => dir!.delete(recursive: true));
    debugDefaultTargetPlatformOverride = null;
  });
}
