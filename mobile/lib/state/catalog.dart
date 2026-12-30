import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../models/models.dart';
import '../security/page_policy.dart';
import 'providers.dart';

class CatalogState {
  const CatalogState({this.catalog, this.connections = const [], this.services = const [], this.loading = false, this.error});

  final Catalog? catalog;
  final List<Connection> connections;
  final List<ServiceInfo> services;
  final bool loading;
  final String? error;

  Connection? connection(String appId) {
    for (final c in connections) {
      if (c.appId == appId) return c;
    }
    return null;
  }

  /// The official agent API that covers this app, if any.
  ServiceInfo? serviceFor(String appId) {
    for (final s in services) {
      if (s.appIds.contains(appId)) return s;
    }
    return null;
  }

  List<CatalogApp> get connectedApps => catalog?.apps.where((a) => connection(a.id) != null).toList() ?? const [];

  CatalogState copyWith({Catalog? catalog, List<Connection>? connections, List<ServiceInfo>? services, bool? loading, String? error}) =>
      CatalogState(
        catalog: catalog ?? this.catalog,
        connections: connections ?? this.connections,
        services: services ?? this.services,
        loading: loading ?? this.loading,
        error: error,
      );
}

/// The regional catalog ships inside the app; connections and official-service sign-ins are kept on the phone.
class CatalogController extends Notifier<CatalogState> {
  @override
  CatalogState build() => const CatalogState();

  PagePolicy get policy => state.catalog?.policy ?? PagePolicy.fallback();

  /// Loads the catalog for the profile's region. With [revalidate], connections to apps the region doesn't have
  /// are dropped (FR-2.5) and their ids returned.
  Future<List<String>> load({bool revalidate = false}) async {
    final region = ref.read(profileProvider).region;
    if (region == null) return const [];
    state = state.copyWith(loading: true);
    try {
      final catalog = Catalog.fromJson(await ref.read(catalogLoaderProvider).region(region));
      final dropped = revalidate
          ? await ref.read(connectionRepoProvider).revalidate(region, catalog.apps.map((a) => a.id).toSet())
          : const <String>[];
      state = CatalogState(catalog: catalog, connections: await _connections(), services: await _services());
      return dropped;
    } catch (e) {
      state = state.copyWith(loading: false, error: '$e');
      return const [];
    }
  }

  Future<List<Connection>> _connections() async =>
      (await ref.read(connectionRepoProvider).all()).map(Connection.fromJson).toList();

  Future<List<ServiceInfo>> _services() async =>
      (await ref.read(servicesProvider).overview(ref.read(profileProvider).region)).map(ServiceInfo.fromJson).toList();

  Future<void> reloadServices() async => state = state.copyWith(services: await _services());

  Future<void> connectService(ServiceInfo service) async {
    await ref.read(servicesProvider).connect(
          service.id,
          openBrowser: (url) => launchUrl(url, mode: LaunchMode.inAppBrowserView),
          closeBrowser: () async {
            if (await supportsCloseForLaunchMode(LaunchMode.inAppBrowserView)) await closeInAppWebView();
          },
        );
    await reloadServices();
  }

  Future<void> disconnectService(String serviceId) async {
    await ref.read(servicesProvider).disconnect(serviceId);
    await reloadServices();
  }

  Future<void> connect(String appId) async {
    await ref.read(connectionRepoProvider).connect(appId, ref.read(profileProvider).region ?? '');
    state = state.copyWith(connections: await _connections());
  }

  Future<void> disconnect(String appId) async {
    await ref.read(connectionRepoProvider).disconnect(appId);
    final browser = ref.read(browserProvider);
    await browser.close(appId);
    await browser.clearCookies(domains: state.catalog?.app(appId)?.domains ?? const []);
    state = state.copyWith(connections: await _connections());
  }

  Future<void> markStatus(String appId, String status) async {
    await ref.read(connectionRepoProvider).setStatus(appId, status);
    state = state.copyWith(connections: await _connections());
  }
}
