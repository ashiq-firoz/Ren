import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/theme.dart';
import '../data/local_db.dart';
import '../llm/client.dart';
import '../llm/providers.dart';
import '../state/providers.dart';

/// Settings → Model providers: the same idea as Ren's Settings → Models. Add any OpenAI-compatible provider (NVIDIA,
/// OpenAI, OpenRouter, Google AI Studio, vLLM, Ollama, custom), test it, and choose the default the agent uses.
class ProvidersScreen extends ConsumerStatefulWidget {
  const ProvidersScreen({super.key});

  @override
  ConsumerState<ProvidersScreen> createState() => _ProvidersScreenState();
}

class _ProvidersScreenState extends ConsumerState<ProvidersScreen> {
  @override
  Widget build(BuildContext context) {
    final repo = ref.watch(providerRepoProvider);
    ref.watch(providersVersion);
    final items = repo.list();
    final defaultId = repo.defaultProvider?.id;
    return Scaffold(
      appBar: AppBar(title: const Text('Model providers')),
      floatingActionButton: FloatingActionButton.extended(
        icon: const Icon(Icons.add),
        label: const Text('Add provider'),
        onPressed: () => _edit(context, null),
      ),
      body: ListView(padding: const EdgeInsets.fromLTRB(12, 8, 12, 96), children: [
        Padding(
          padding: const EdgeInsets.all(8),
          child: Text(
            'Rin calls the default provider directly from this phone. Keys stay in the phone\'s keystore and are '
            'only sent to that provider.',
            style: Theme.of(context).textTheme.bodySmall,
          ),
        ),
        if (items.isEmpty) const Padding(padding: EdgeInsets.all(24), child: Text('No provider yet — add one.')),
        for (final p in items)
          Card(
            margin: const EdgeInsets.symmetric(vertical: 4),
            child: ListTile(
              leading: Icon(p.id == defaultId ? Icons.star : Icons.memory_outlined,
                  color: p.id == defaultId ? Brand.gold : null),
              title: Text(p.name),
              subtitle: Text('${kindOf(p.kind).label} · ${p.model}${p.supportsTools ? '' : ' · prompted tools'}'),
              trailing: PopupMenuButton<String>(
                onSelected: (v) async {
                  if (v == 'default') await repo.setDefault(p.id);
                  if (v == 'edit' && context.mounted) await _edit(context, p);
                  if (v == 'delete') await repo.remove(p.id);
                  _changed();
                },
                itemBuilder: (_) => [
                  if (p.id != defaultId) const PopupMenuItem(value: 'default', child: Text('Use as default')),
                  const PopupMenuItem(value: 'edit', child: Text('Edit')),
                  const PopupMenuItem(value: 'delete', child: Text('Delete')),
                ],
              ),
              onTap: () => _edit(context, p),
            ),
          ),
      ]),
    );
  }

  void _changed() {
    ref.read(providersVersion.notifier).state++;
    ref.read(profileProvider.notifier).providersChanged();
    setState(() {});
  }

  Future<void> _edit(BuildContext context, ProviderConfig? existing) async {
    final saved = await Navigator.push<bool>(
        context, MaterialPageRoute(builder: (_) => ProviderEditor(existing: existing)));
    if (saved == true) _changed();
  }
}

/// Add / edit one provider. Also used by onboarding (with [onboarding] = true it returns the config instead of saving).
class ProviderEditor extends ConsumerStatefulWidget {
  const ProviderEditor({super.key, this.existing, this.onboarding = false, this.onSubmit});

  final ProviderConfig? existing;
  final bool onboarding;
  final Future<void> Function(ProviderConfig config, String? key)? onSubmit;

  @override
  ConsumerState<ProviderEditor> createState() => ProviderEditorState();
}

class ProviderEditorState extends ConsumerState<ProviderEditor> {
  late String kind = widget.existing?.kind ?? 'nvidia';
  late final _name = TextEditingController(text: widget.existing?.name ?? kindOf(kind).label);
  late final _url = TextEditingController(text: widget.existing?.baseUrl ?? kindOf(kind).baseUrl);
  late final _model = TextEditingController(text: widget.existing?.model ?? kindOf(kind).model);
  final _key = TextEditingController();
  late bool tools = widget.existing?.supportsTools ?? true;
  late bool thinking = widget.existing?.thinking ?? true;
  bool _busy = false;
  String? _status;
  bool? _ok;
  List<String> _models = const [];

  @override
  void initState() {
    super.initState();
    if (widget.existing != null) {
      ref.read(providerRepoProvider).apiKey(widget.existing!.id).then((k) {
        if (mounted && k != null) setState(() => _key.text = k);
      });
    }
  }

  void setDevKey(String key) {
    if (_key.text.isEmpty && kind == 'nvidia') setState(() => _key.text = key);
  }

  @override
  void dispose() {
    for (final c in [_name, _url, _model, _key]) {
      c.dispose();
    }
    super.dispose();
  }

  void _pickKind(String k) {
    final def = kindOf(k);
    setState(() {
      kind = k;
      _name.text = def.label;
      _url.text = def.baseUrl;
      _model.text = def.model;
      _models = const [];
      _status = null;
    });
  }

  ProviderConfig _config() => ProviderConfig(
        id: widget.existing?.id ?? newId(),
        name: _name.text.trim().isEmpty ? kindOf(kind).label : _name.text.trim(),
        kind: kind,
        baseUrl: _url.text.trim(),
        model: _model.text.trim(),
        supportsTools: tools,
        thinking: thinking,
      );

  /// Lists the models this key can use, then sends a one-line test message to the chosen model.
  Future<bool> test() async {
    setState(() {
      _busy = true;
      _status = 'Testing…';
      _ok = null;
    });
    final client = LlmClient(provider: _config(), apiKey: _key.text.trim());
    try {
      try {
        _models = await client.listModels();
      } catch (_) {
        _models = const []; // some providers don't list models
      }
      final reply = await client.complete([
        {'role': 'user', 'content': 'Reply with the single word: ready'},
      ], maxTokens: 20);
      setState(() {
        _ok = true;
        _status = 'Works · ${_model.text} replied "${reply.length > 40 ? reply.substring(0, 40) : reply}"'
            '${_models.isEmpty ? '' : ' · ${_models.length} models available'}';
      });
      return true;
    } on LlmError catch (e) {
      setState(() {
        _ok = false;
        _status = e.unauthorized ? 'The key was rejected (${e.status}).' : e.message;
      });
      return false;
    } finally {
      client.close();
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _save() async {
    final def = kindOf(kind);
    if (_url.text.trim().isEmpty || _model.text.trim().isEmpty) {
      setState(() => _status = 'Base URL and model are required.');
      return;
    }
    if (def.needsKey && _key.text.trim().isEmpty) {
      setState(() => _status = '${def.label} needs an API key.');
      return;
    }
    if (widget.onSubmit != null) {
      await widget.onSubmit!(_config(), _key.text.trim());
      return;
    }
    await ref.read(providerRepoProvider).save(_config(), apiKey: _key.text.trim());
    if (mounted) Navigator.pop(context, true);
  }

  @override
  Widget build(BuildContext context) {
    final def = kindOf(kind);
    final form = ListView(padding: const EdgeInsets.all(16), children: [
      DropdownButtonFormField<String>(
        initialValue: kind,
        decoration: const InputDecoration(labelText: 'Provider'),
        items: [for (final k in providerKinds) DropdownMenuItem(value: k.id, child: Text(k.label))],
        onChanged: widget.existing == null ? (v) => _pickKind(v!) : null,
      ),
      if (def.hint.isNotEmpty)
        Padding(padding: const EdgeInsets.fromLTRB(4, 6, 4, 0), child: Text(def.hint, style: Theme.of(context).textTheme.bodySmall)),
      const SizedBox(height: 12),
      TextField(controller: _name, decoration: const InputDecoration(labelText: 'Name')),
      const SizedBox(height: 12),
      TextField(
        controller: _key,
        obscureText: true,
        enableSuggestions: false,
        autocorrect: false,
        decoration: InputDecoration(labelText: def.needsKey ? 'API key' : 'API key (optional)'),
      ),
      const SizedBox(height: 12),
      TextField(controller: _url, keyboardType: TextInputType.url, decoration: const InputDecoration(labelText: 'Base URL')),
      const SizedBox(height: 12),
      TextField(controller: _model, decoration: const InputDecoration(labelText: 'Model')),
      if (_models.isNotEmpty)
        SizedBox(
          height: 44,
          child: ListView(scrollDirection: Axis.horizontal, children: [
            for (final m in _models.take(40))
              Padding(
                padding: const EdgeInsets.only(right: 6, top: 6),
                child: ActionChip(label: Text(m, style: const TextStyle(fontSize: 11)), onPressed: () => setState(() => _model.text = m)),
              ),
          ]),
        ),
      SwitchListTile(
        contentPadding: EdgeInsets.zero,
        title: const Text('Model supports tool calling'),
        subtitle: const Text('Off: tools are described in the prompt (for models without native tools)'),
        value: tools,
        onChanged: (v) => setState(() => tools = v),
      ),
      SwitchListTile(
        contentPadding: EdgeInsets.zero,
        title: const Text('Let it think'),
        subtitle: const Text('Reasoning models (e.g. Nemotron) think on agent turns — better answers, slower'),
        value: thinking,
        onChanged: (v) => setState(() => thinking = v),
      ),
      if (_status != null)
        Padding(
          padding: const EdgeInsets.symmetric(vertical: 8),
          child: Text(_status!, style: TextStyle(color: _ok == false ? Theme.of(context).colorScheme.error : _ok == true ? Brand.success : null)),
        ),
      const SizedBox(height: 8),
      Row(children: [
        Expanded(child: OutlinedButton(onPressed: _busy ? null : test, child: const Text('Test'))),
        const SizedBox(width: 12),
        Expanded(
          child: FilledButton(
            onPressed: _busy ? null : _save,
            child: Text(widget.onboarding ? 'Continue' : 'Save'),
          ),
        ),
      ]),
    ]);
    if (widget.onboarding) return form;
    return Scaffold(appBar: AppBar(title: Text(widget.existing == null ? 'Add provider' : 'Edit provider')), body: form);
  }
}
