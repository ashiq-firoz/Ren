import 'dart:ui';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:workmanager/workmanager.dart';

import '../core/storage.dart';
import '../data/local_db.dart';
import 'notifications.dart';

const _tickTask = 'pa-background-tick';

/// Periodic background check (FR-7.1): runs in its own isolate via WorkManager (Android) / BGTaskScheduler (iOS)
/// and reminds the user about apps waiting for them to sign in. It only reads the phone's data (the app files
/// conversations into memory itself), so it never races the app's own writes.
@pragma('vm:entry-point')
void backgroundDispatcher() {
  Workmanager().executeTask((task, input) async {
    WidgetsFlutterBinding.ensureInitialized();
    DartPluginRegistrant.ensureInitialized();
    try {
      final store = await Store.open();
      final profile = store.readJson('profile') ?? const {};
      final notes = ((profile['settings'] as Map?)?['notifications'] as Map?) ?? const {};
      if (notes['security'] == false) return true;
      final db = await LocalDb.open();
      final open = (await AuditRepo(db).locks()).where((e) => e['resolved_at'] == null && e['event_type'] == 'reauth');
      final told = (store.getString('bg.notified') ?? '').split(',').toSet();
      final fresh = open.where((e) => !told.contains('${e['id']}')).toList();
      if (fresh.isNotEmpty) {
        final apps = {for (final e in fresh) '${e['app_id'] ?? 'An app'}'}.join(', ');
        await Notifications.show('security', 'Sign-in needed', '$apps needs you to sign in again before Rin can use it.');
        await store.setString('bg.notified', {...told, for (final e in fresh) '${e['id']}'}.take(200).join(','));
      }
    } catch (_) {
      // try again next period
    }
    return true;
  });
}

class Background {
  static Future<void> init() async {
    if (kIsWeb) return;
    await Workmanager().initialize(backgroundDispatcher);
    AgentForeground.init();
  }

  /// Applies the user's background settings (FR-7.4: the master switch stops timers, listening and screen-off work).
  static Future<void> apply(Map<String, dynamic> settings) async {
    if (kIsWeb) return;
    final bg = (settings['background'] as Map?)?.cast<String, dynamic>() ?? const {};
    final on = bg['enabled'] == true;
    if (on && bg['timers'] == true) {
      final minutes = (bg['check_interval_minutes'] as num?)?.toInt() ?? 60;
      await Workmanager().registerPeriodicTask(
        _tickTask,
        _tickTask,
        frequency: Duration(minutes: minutes < 15 ? 15 : minutes),
        constraints: Constraints(networkType: NetworkType.connected),
        existingWorkPolicy: ExistingPeriodicWorkPolicy.update,
      );
    } else {
      await Workmanager().cancelByUniqueName(_tickTask);
    }
    if (!on) await AgentForeground.stop();
  }

  static Future<void> cancelAll() async {
    if (kIsWeb) return;
    await Workmanager().cancelByUniqueName(_tickTask);
    await AgentForeground.stop();
  }
}

@pragma('vm:entry-point')
void foregroundTaskStart() {
  FlutterForegroundTask.setTaskHandler(_KeepAlive());
}

class _KeepAlive extends TaskHandler {
  @override
  Future<void> onStart(DateTime timestamp, TaskStarter starter) async {}

  @override
  void onRepeatEvent(DateTime timestamp) {}

  @override
  Future<void> onDestroy(DateTime timestamp, bool isTimeout) async {}
}

/// Screen-off interaction (FR-7.3), Spotify-style: while Rin works (or hands-free listening is on) an Android
/// foreground service with a visible notification keeps the process alive with the screen off. iOS gives no
/// equivalent for general work, so there Rin finishes when the app is reopened (documented limitation).
class AgentForeground {
  static bool _initialised = false;

  static void init() {
    if (_initialised || defaultTargetPlatform != TargetPlatform.android) return;
    FlutterForegroundTask.initCommunicationPort();
    FlutterForegroundTask.init(
      androidNotificationOptions: AndroidNotificationOptions(
        channelId: 'pa_agent_session',
        channelName: 'Rin at work',
        channelDescription: 'Shown while Rin works or listens with the screen off',
      ),
      iosNotificationOptions: const IOSNotificationOptions(showNotification: false),
      foregroundTaskOptions: ForegroundTaskOptions(
        eventAction: ForegroundTaskEventAction.nothing(),
        allowWakeLock: true,
      ),
    );
    _initialised = true;
  }

  static Future<void> start(String text, {bool microphone = false}) async {
    if (!_initialised) return;
    if (await FlutterForegroundTask.isRunningService) {
      await FlutterForegroundTask.updateService(notificationTitle: 'Rin', notificationText: text);
      return;
    }
    await FlutterForegroundTask.startService(
      serviceTypes: [ForegroundServiceTypes.dataSync, if (microphone) ForegroundServiceTypes.microphone],
      notificationTitle: 'Rin',
      notificationText: text,
      callback: foregroundTaskStart,
    );
  }

  static Future<void> stop() async {
    if (!_initialised) return;
    if (await FlutterForegroundTask.isRunningService) await FlutterForegroundTask.stopService();
  }
}
