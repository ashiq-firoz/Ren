import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../agent/device_tools.dart';
import '../agent/guards.dart';
import '../agent/runtime.dart';
import '../agent/skills.dart';
import '../browser/agent_browser.dart';
import '../connectors/services.dart';
import '../core/storage.dart';
import '../data/catalog_loader.dart';
import '../data/local_db.dart';
import '../llm/client.dart';
import '../llm/providers.dart';
import '../meeting/meeting_controller.dart';
import '../memory/palace.dart';
import '../services/voice.dart';
import 'catalog.dart';
import 'chat.dart';
import 'profile.dart';

/// Overridden in main() with the opened store, database and Ren's skill library.
final storeProvider = Provider<Store>((ref) => throw UnimplementedError('storeProvider not overridden'));
final dbProvider = Provider<LocalDb>((ref) => throw UnimplementedError('dbProvider not overridden'));
final skillsProvider = Provider<SkillLibrary>((ref) => throw UnimplementedError('skillsProvider not overridden'));

final catalogLoaderProvider = Provider<CatalogLoader>((ref) => CatalogLoader());
final chatRepoProvider = Provider<ChatRepo>((ref) => ChatRepo(ref.watch(dbProvider)));
final connectionRepoProvider = Provider<ConnectionRepo>((ref) => ConnectionRepo(ref.watch(dbProvider)));
final auditRepoProvider = Provider<AuditRepo>((ref) => AuditRepo(ref.watch(dbProvider)));
final notesRepoProvider = Provider<NotesRepo>((ref) => NotesRepo(ref.watch(dbProvider)));
final meetingRepoProvider = Provider<MeetingRepo>((ref) => MeetingRepo(ref.watch(dbProvider)));
final palaceProvider = Provider<MemoryPalace>((ref) => MemoryPalace(ref.watch(dbProvider)));
final providerRepoProvider = Provider<ProviderRepo>((ref) => ProviderRepo(ref.watch(storeProvider)));

/// The default model provider as a ready client (null until one is set up). Keys come from the keystore.
final llmFactoryProvider = Provider<Future<LlmClient?> Function()>((ref) {
  return () async {
    final repo = ref.read(providerRepoProvider);
    final p = repo.defaultProvider;
    if (p == null) return null;
    return LlmClient(provider: p, apiKey: await repo.apiKey(p.id));
  };
});

/// Bumped whenever providers are added, edited or removed (Settings → Model providers).
final providersVersion = StateProvider<int>((ref) => 0);

final servicesProvider = Provider<ServiceManager>((ref) => ServiceManager(
      store: ref.watch(storeProvider),
      audit: ref.watch(auditRepoProvider),
      loader: ref.watch(catalogLoaderProvider),
    ));

final voiceProvider = ChangeNotifierProvider<Voice>((ref) => Voice());
final meetingProvider = ChangeNotifierProvider<MeetingController>((ref) => MeetingController(ref));

final browserProvider = ChangeNotifierProvider<AgentBrowser>(
  (ref) => AgentBrowser(
    onExternalUrl: (session, url) => ref.read(paymentsProvider).onExternalUrl(session, url),
    isPaymentLink: (url) => ref.read(paymentsProvider).isPaymentLink(url),
  ),
);

final paymentsProvider = Provider<PaymentService>((ref) => PaymentService(ref));
final lockProvider = Provider<LockService>((ref) => LockService(ref));
final deviceToolsProvider = Provider<DeviceTools>((ref) => DeviceTools(ref));
final runtimeProvider = Provider<AgentRuntime>((ref) => AgentRuntime(ref));

final profileProvider = NotifierProvider<ProfileController, ProfileState>(ProfileController.new);
final catalogProvider = NotifierProvider<CatalogController, CatalogState>(CatalogController.new);
final chatProvider = NotifierProvider<ChatController, ChatState>(ChatController.new);
