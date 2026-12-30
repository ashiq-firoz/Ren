import 'dart:convert';

import '../core/config.dart';
import '../core/storage.dart';

/// Model provider kinds — the same set Ren supports (all OpenAI-compatible chat-completions endpoints).
class ProviderKind {
  const ProviderKind(this.id, this.label, this.baseUrl, this.model, {this.needsKey = true, this.hint = ''});

  final String id;
  final String label;
  final String baseUrl;
  final String model;
  final bool needsKey;
  final String hint;
}

const providerKinds = <ProviderKind>[
  ProviderKind('nvidia', 'NVIDIA API catalog', kNvidiaBaseUrl, kDefaultModel, hint: 'Key from build.nvidia.com'),
  ProviderKind('openai', 'OpenAI', 'https://api.openai.com/v1', 'gpt-4.1-mini', hint: 'Key from platform.openai.com'),
  ProviderKind('openrouter', 'OpenRouter', 'https://openrouter.ai/api/v1', 'openai/gpt-4.1-mini',
      hint: 'One key for many models · openrouter.ai/keys'),
  ProviderKind('google', 'Google AI Studio', 'https://generativelanguage.googleapis.com/v1beta/openai',
      'gemma-4-26b-a4b-it', hint: 'Key from aistudio.google.com · model ids without "google/"'),
  ProviderKind('vllm', 'vLLM (your server)', 'http://192.168.1.20:8000/v1', 'default', needsKey: false,
      hint: 'Serve with --enable-auto-tool-choice for tool calls'),
  ProviderKind('ollama', 'Ollama (your server)', 'http://192.168.1.20:11434/v1', 'qwen3:8b', needsKey: false,
      hint: 'Run `ollama serve` on your computer; same Wi-Fi'),
  ProviderKind('custom', 'Other OpenAI-compatible', 'https://', '', needsKey: false,
      hint: 'Any /v1/chat/completions endpoint'),
];

ProviderKind kindOf(String id) => providerKinds.firstWhere((k) => k.id == id, orElse: () => providerKinds.last);

class ProviderConfig {
  ProviderConfig({
    required this.id,
    required this.name,
    required this.kind,
    required this.baseUrl,
    required this.model,
    this.supportsTools = true,
    this.thinking = true,
  });

  factory ProviderConfig.fromJson(Map<String, dynamic> j) => ProviderConfig(
        id: j['id'] as String,
        name: j['name'] as String,
        kind: j['kind'] as String,
        baseUrl: j['base_url'] as String,
        model: j['model'] as String,
        supportsTools: j['supports_tools'] != false,
        thinking: j['thinking'] != false,
      );

  final String id;
  final String name;
  final String kind;
  final String baseUrl;
  final String model;

  /// Native tool calling. When off, tools are described in the prompt and parsed from the reply (like Ren).
  final bool supportsTools;

  /// Let reasoning models think on agent turns (quick structured work never thinks).
  final bool thinking;

  Map<String, dynamic> toJson() => {
        'id': id,
        'name': name,
        'kind': kind,
        'base_url': baseUrl,
        'model': model,
        'supports_tools': supportsTools,
        'thinking': thinking,
      };

  ProviderConfig copyWith({String? name, String? baseUrl, String? model, bool? supportsTools, bool? thinking}) =>
      ProviderConfig(
        id: id,
        name: name ?? this.name,
        kind: kind,
        baseUrl: baseUrl ?? this.baseUrl,
        model: model ?? this.model,
        supportsTools: supportsTools ?? this.supportsTools,
        thinking: thinking ?? this.thinking,
      );
}

/// Providers live in app preferences; their API keys in the keystore (`provider.<id>.key`).
class ProviderRepo {
  ProviderRepo(this.store);

  final Store store;

  List<ProviderConfig> list() {
    final raw = store.getString('providers');
    if (raw == null) return [];
    return (jsonDecode(raw) as List).map((p) => ProviderConfig.fromJson((p as Map).cast<String, dynamic>())).toList();
  }

  String? get defaultId => store.getString('providers.default');

  ProviderConfig? get defaultProvider {
    final all = list();
    if (all.isEmpty) return null;
    return all.firstWhere((p) => p.id == defaultId, orElse: () => all.first);
  }

  Future<void> save(ProviderConfig p, {String? apiKey, bool makeDefault = false}) async {
    final all = list()..removeWhere((x) => x.id == p.id);
    all.add(p);
    await store.setString('providers', jsonEncode([for (final x in all) x.toJson()]));
    if (apiKey != null) await store.writeSecret('provider.${p.id}.key', apiKey.trim().isEmpty ? null : apiKey.trim());
    if (makeDefault || defaultId == null) await store.setString('providers.default', p.id);
  }

  Future<void> remove(String id) async {
    final all = list()..removeWhere((x) => x.id == id);
    await store.setString('providers', jsonEncode([for (final x in all) x.toJson()]));
    await store.writeSecret('provider.$id.key', null);
    if (defaultId == id) await store.setString('providers.default', all.isEmpty ? null : all.first.id);
  }

  Future<void> setDefault(String id) => store.setString('providers.default', id);

  Future<String?> apiKey(String id) => store.readSecret('provider.$id.key');
}
