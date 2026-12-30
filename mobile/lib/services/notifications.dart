import 'package:flutter/foundation.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:flutter_timezone/flutter_timezone.dart';
import 'package:timezone/data/latest_all.dart' as tzdata;
import 'package:timezone/timezone.dart' as tz;

/// Local notifications: agent replies while the app is in the background, reminders the agent schedules (they fire
/// with the screen off), security prompts (sign-in needed) and background-check results (FR-8.1).
class Notifications {
  static final FlutterLocalNotificationsPlugin _plugin = FlutterLocalNotificationsPlugin();
  static bool _ready = false;

  static const _channels = {
    'chat': ('Messages from Rin', 'Replies from Rin while the app is closed'),
    'memory': ('Memory', 'Memory palace updates'),
    'background': ('Background & reminders', 'Reminders and background check results'),
    'security': ('Security', 'Sign-in needed, payment and confirmation prompts'),
  };

  static Future<void> init() async {
    if (_ready) return;
    tzdata.initializeTimeZones();
    try {
      tz.setLocalLocation(tz.getLocation((await FlutterTimezone.getLocalTimezone()).identifier));
    } catch (_) {
      // keep UTC
    }
    await _plugin.initialize(
      settings: const InitializationSettings(
        android: AndroidInitializationSettings('@drawable/ic_stat_rin'),
        iOS: DarwinInitializationSettings(
          requestAlertPermission: false,
          requestBadgePermission: false,
          requestSoundPermission: false,
        ),
      ),
    );
    _ready = true;
  }

  static Future<void> requestPermission() async {
    if (defaultTargetPlatform == TargetPlatform.android) {
      await _plugin.resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>()
          ?.requestNotificationsPermission();
    } else if (defaultTargetPlatform == TargetPlatform.iOS) {
      await _plugin.resolvePlatformSpecificImplementation<IOSFlutterLocalNotificationsPlugin>()
          ?.requestPermissions(alert: true, badge: true, sound: true);
    }
  }

  static NotificationDetails _details(String channel) {
    final (name, description) = _channels[channel] ?? _channels['chat']!;
    return NotificationDetails(
      android: AndroidNotificationDetails(
        'pa_$channel',
        name,
        channelDescription: description,
        importance: channel == 'security' ? Importance.high : Importance.defaultImportance,
        priority: channel == 'security' ? Priority.high : Priority.defaultPriority,
      ),
      iOS: const DarwinNotificationDetails(),
    );
  }

  static int _id() => DateTime.now().millisecondsSinceEpoch.remainder(1 << 31);

  static Future<void> show(String channel, String title, String body) async {
    await init();
    await _plugin.show(id: _id(), title: title, body: body, notificationDetails: _details(channel));
  }

  /// Schedules a reminder (inexact while idle, so no exact-alarm permission is needed). Returns the local time.
  static Future<DateTime> schedule(String title, String body, DateTime at) async {
    await init();
    final when = tz.TZDateTime.from(at, tz.local);
    await _plugin.zonedSchedule(
      id: _id(),
      scheduledDate: when,
      notificationDetails: _details('background'),
      androidScheduleMode: AndroidScheduleMode.inexactAllowWhileIdle,
      title: title,
      body: body,
    );
    return when;
  }
}
