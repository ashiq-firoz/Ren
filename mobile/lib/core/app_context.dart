import 'package:flutter/material.dart';

/// Lets device tools show dialogs and screens (confirmations, sign-in, payment) from outside the widget tree.
final GlobalKey<NavigatorState> navigatorKey = GlobalKey<NavigatorState>();
final GlobalKey<ScaffoldMessengerState> messengerKey = GlobalKey<ScaffoldMessengerState>();

/// Whether the app is on screen — when it isn't, prompts are mirrored as notifications.
class AppLifecycle with WidgetsBindingObserver {
  AppLifecycle._();

  static final AppLifecycle instance = AppLifecycle._();
  AppLifecycleState _state = AppLifecycleState.resumed;
  final List<VoidCallback> _onResume = [];

  void attach() => WidgetsBinding.instance.addObserver(this);

  bool get isForeground => _state == AppLifecycleState.resumed;

  void onResume(VoidCallback cb) => _onResume.add(cb);
  void removeOnResume(VoidCallback cb) => _onResume.remove(cb);

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _state = state;
    if (state == AppLifecycleState.resumed) {
      for (final cb in List.of(_onResume)) {
        cb();
      }
    }
  }
}

void toast(String message) {
  messengerKey.currentState
    ?..hideCurrentSnackBar()
    ..showSnackBar(SnackBar(content: Text(message), behavior: SnackBarBehavior.floating));
}
