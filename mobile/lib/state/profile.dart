import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_timezone/flutter_timezone.dart';

import '../llm/providers.dart';
import '../services/background.dart';
import 'providers.dart';

const defaultSettings = <String, dynamic>{
  'background': {'enabled': false, 'timers': true, 'check_interval_minutes': 60, 'listening': false, 'screen_off': false},
  'notifications': {'chat': true, 'memory': true, 'background': true, 'security': true},
  'voice': {'speak_replies': false},
  'meeting': {'prefer_offline': true, 'max_requests_per_minute': 20},
};

Map<String, dynamic> _merge(Map<String, dynamic> base, Map<String, dynamic> patch) {
  final out = Map<String, dynamic>.from(base);
  patch.forEach((k, v) {
    out[k] = v is Map && out[k] is Map ? _merge((out[k] as Map).cast<String, dynamic>(), v.cast<String, dynamic>()) : v;
  });
  return out;
}

class ProfileState {
  const ProfileState({
    this.loaded = false,
    this.name = '',
    this.region,
    this.timezone,
    this.settings = const {},
    this.hasProvider = false,
    this.appsDone = false,
  });

  final bool loaded;
  final String name;
  final String? region;
  final String? timezone;
  final Map<String, dynamic> settings;
  final bool hasProvider;

  /// First run's last step: at least one app connected before the chat opens.
  final bool appsDone;

  /// Name, region and a model provider are set (the first two onboarding steps).
  bool get setupDone => loaded && region != null && hasProvider;

  bool get onboarded => setupDone && appsDone;

  Map<String, dynamic> section(String key) => (settings[key] as Map?)?.cast<String, dynamic>() ?? const {};

  ProfileState copyWith({
    String? name,
    String? region,
    String? timezone,
    Map<String, dynamic>? settings,
    bool? hasProvider,
    bool? appsDone,
  }) =>
      ProfileState(
        loaded: true,
        name: name ?? this.name,
        region: region ?? this.region,
        timezone: timezone ?? this.timezone,
        settings: settings ?? this.settings,
        hasProvider: hasProvider ?? this.hasProvider,
        appsDone: appsDone ?? this.appsDone,
      );
}

/// The user's profile lives on the phone — no account, no server. Name, region, settings in preferences; model
/// provider keys in the keystore.
class ProfileController extends Notifier<ProfileState> {
  @override
  ProfileState build() {
    Future.microtask(_load);
    return const ProfileState();
  }

  Future<void> _load() async {
    final store = ref.read(storeProvider);
    final saved = store.readJson('profile') ?? const {};
    // installs from before the connect-apps step: done if they already connected an app
    final appsDone = saved['apps_onboarded'] == true ||
        (saved['apps_onboarded'] == null &&
            saved['region'] != null &&
            (await ref.read(connectionRepoProvider).all()).isNotEmpty);
    String? tz;
    try {
      tz = (await FlutterTimezone.getLocalTimezone()).identifier;
    } catch (_) {}
    state = ProfileState(
      loaded: true,
      name: '${saved['name'] ?? ''}',
      region: saved['region'] as String?,
      timezone: tz,
      settings: _merge(defaultSettings, (saved['settings'] as Map?)?.cast<String, dynamic>() ?? const {}),
      hasProvider: ref.read(providerRepoProvider).defaultProvider != null,
      appsDone: appsDone,
    );
    if (state.onboarded) unawaited(Background.apply(state.settings));
  }

  Future<void> _persist() => ref.read(storeProvider).writeJson('profile', {
        'name': state.name,
        'region': state.region,
        'settings': state.settings,
        'apps_onboarded': state.appsDone,
      });

  /// First run: name, region and a model provider (NVIDIA by default).
  Future<void> completeOnboarding({
    required String name,
    required String region,
    required ProviderConfig provider,
    String? apiKey,
  }) async {
    await ref.read(providerRepoProvider).save(provider, apiKey: apiKey, makeDefault: true);
    state = state.copyWith(name: name.trim(), region: region, hasProvider: true);
    await _persist();
    await ref.read(catalogProvider.notifier).load();
  }

  /// First run, last step: the user connected at least one app; the chat opens.
  Future<void> completeAppsStep() async {
    state = state.copyWith(appsDone: true);
    await _persist();
  }

  Future<void> setName(String name) async {
    state = state.copyWith(name: name.trim());
    await _persist();
  }

  /// Returns the app ids dropped because they don't exist in the new region (FR-2.5).
  Future<List<String>> setRegion(String code) async {
    state = state.copyWith(region: code);
    await _persist();
    return ref.read(catalogProvider.notifier).load(revalidate: true);
  }

  Future<void> updateSettings(Map<String, dynamic> patch) async {
    var next = _merge(state.settings, patch);
    final bg = (next['background'] as Map).cast<String, dynamic>();
    if (bg['enabled'] == false) next = _merge(next, {'background': {'listening': false, 'screen_off': false}});
    final minutes = (bg['check_interval_minutes'] as num?)?.toInt() ?? 60;
    next = _merge(next, {'background': {'check_interval_minutes': minutes.clamp(15, 1440)}});
    state = state.copyWith(settings: next);
    await _persist();
    await Background.apply(next);
  }

  void providersChanged() => state = state.copyWith(hasProvider: ref.read(providerRepoProvider).defaultProvider != null);

  /// Erases everything this app stored on the phone — chats, memory, notes, meetings, keys, app sign-ins (the
  /// Credential Lock: every app needs signing in again).
  Future<void> eraseAll() async {
    final browser = ref.read(browserProvider);
    await browser.closeAll();
    await browser.clearCookies();
    await Background.cancelAll();
    final repo = ref.read(providerRepoProvider);
    for (final p in repo.list()) {
      await repo.remove(p.id);
    }
    for (final s in await ref.read(servicesProvider).definitions()) {
      await ref.read(servicesProvider).disconnect('${s['id']}');
    }
    await ref.read(dbProvider).wipe();
    await ref.read(storeProvider).clearAll();
    ref.invalidate(catalogProvider);
    ref.invalidate(chatProvider);
    state = ProfileState(loaded: true, settings: defaultSettings, timezone: state.timezone);
  }
}
