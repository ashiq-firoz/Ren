import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/config.dart';
import '../core/theme.dart';
import '../llm/providers.dart';
import '../state/providers.dart';
import '../ui/rin_ui.dart';
import 'providers_screen.dart';
import 'region_screen.dart';
import 'security_log.dart';

class SettingsScreen extends ConsumerWidget {
  const SettingsScreen({super.key});

  Future<void> _patch(WidgetRef ref, Map<String, dynamic> patch) => ref.read(profileProvider.notifier).updateSettings(patch);

  Future<void> _listening(BuildContext context, WidgetRef ref, bool on) async {
    if (!on) return _patch(ref, {'background': {'listening': false}});
    final ok = await showDialog<bool>(
      context: context,
      builder: (d) => AlertDialog(
        icon: const Icon(Icons.mic_outlined),
        title: const Text('Allow hands-free listening?'),
        content: const Text(
          'In hands-free mode the microphone stays open between messages so you can talk to Rin without '
          'tapping. A red indicator shows whenever it is listening, speech is turned into text on your phone, and '
          'audio is not kept. It uses more battery. You can turn this off at any time.',
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Not now')),
          FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('I agree')),
        ],
      ),
    );
    if (ok == true) {
      await _patch(ref, {'background': {'enabled': true, 'listening': true, 'listening_consent_at': DateTime.now().toIso8601String()}});
    }
  }

  Future<void> _rename(BuildContext context, WidgetRef ref) async {
    final c = TextEditingController(text: ref.read(profileProvider).name);
    final name = await showDialog<String>(
      context: context,
      builder: (d) => AlertDialog(
        title: const Text('Your name'),
        content: TextField(controller: c, autofocus: true, textCapitalization: TextCapitalization.words),
        actions: [
          TextButton(onPressed: () => Navigator.pop(d), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(d, c.text.trim()), child: const Text('Save')),
        ],
      ),
    );
    if (name != null && name.isNotEmpty) await ref.read(profileProvider.notifier).setName(name);
  }

  Future<void> _export(BuildContext context, WidgetRef ref) async {
    final messenger = ScaffoldMessenger.of(context);
    final data = {
      'memory': await ref.read(palaceProvider).export(),
      'notes': await ref.read(notesRepoProvider).all(),
      'meetings': await ref.read(meetingRepoProvider).all(),
    };
    await Clipboard.setData(ClipboardData(text: const JsonEncoder.withIndent('  ').convert(data)));
    messenger.showSnackBar(const SnackBar(content: Text('Memory, notes and meeting list copied to the clipboard as JSON.')));
  }

  Future<void> _erase(BuildContext context, WidgetRef ref) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (d) => AlertDialog(
        title: const Text('Erase everything?'),
        content: const Text('Deletes chats, memory, notes, meetings, provider keys and service sign-ins, and '
            'signs every connected app out on this phone. This cannot be undone.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Erase')),
        ],
      ),
    );
    if (ok == true) await ref.read(profileProvider.notifier).eraseAll();
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final p = context.rin;
    final profile = ref.watch(profileProvider);
    final catalog = ref.watch(catalogProvider);
    ref.watch(providersVersion);
    final repo = ref.read(providerRepoProvider);
    final providers = repo.list();
    final active = repo.defaultProvider;
    final bg = profile.section('background');
    final notes = profile.section('notifications');
    final voice = profile.section('voice');
    final meeting = profile.section('meeting');
    final master = bg['enabled'] == true;
    final region = regions.where((r) => r.$1 == profile.region).firstOrNull;
    final isAndroid = defaultTargetPlatform == TargetPlatform.android;
    final rpm = (((meeting['max_requests_per_minute'] as num?)?.toInt() ?? kMeetingMaxRequestsPerMinute) / 5).round() * 5;
    final connected = catalog.connectedApps;
    void push(Widget page) => Navigator.push(context, MaterialPageRoute(builder: (_) => page));

    return Scaffold(
      appBar: RinHeader(tag: 'Settings', actions: [RinAvatar(profile.name)]),
      body: ListView(padding: EdgeInsets.fromLTRB(20, 20, 20, 32 + dockInset(context)), children: [
        // Profile
        RinCard(
          padding: const EdgeInsets.all(16),
          onTap: () => _rename(context, ref),
          child: Row(children: [
            Container(
              padding: const EdgeInsets.all(2),
              decoration: BoxDecoration(shape: BoxShape.circle, border: Border.all(color: p.border)),
              child: RinAvatar(profile.name, size: 48),
            ),
            const SizedBox(width: 14),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Row(children: [
                  Flexible(
                    child: Text(profile.name.isEmpty ? 'You' : profile.name,
                        maxLines: 1, overflow: TextOverflow.ellipsis, style: display(18, color: p.ink, spacing: -0.3)),
                  ),
                  const SizedBox(width: 8),
                  const RinBadge('Owner', accent: true),
                ]),
                const SizedBox(height: 4),
                Row(children: [
                  Icon(Icons.lock_outline, size: 12, color: p.variant),
                  const SizedBox(width: 4),
                  Text('Everything stays on this phone', style: TextStyle(fontSize: 12, color: p.variant)),
                ]),
              ]),
            ),
            RinIconButton(Icons.edit_outlined, tooltip: 'Edit name', onTap: () => _rename(context, ref)),
          ]),
        ),
        const SizedBox(height: 28),

        // Model providers
        SectionLabel('Model providers', trailing: providers.length == 1 ? '1 configured' : '${providers.length} configured'),
        GroupCard(children: [
          for (final x in providers)
            SettingRow(
              title: x.name,
              badge: x.id == active?.id ? const RinBadge('Active', accent: true) : null,
              subtitle: [x.model.isEmpty ? '(no model)' : x.model, if (x.name != kindOf(x.kind).label) kindOf(x.kind).label].join(' · '),
              subtitleMono: true,
              onTap: () => push(const ProvidersScreen()),
            ),
          SettingRow(
            leading: Container(
              width: 32,
              height: 32,
              decoration: BoxDecoration(color: p.subtle, shape: BoxShape.circle),
              child: Icon(Icons.add, size: 18, color: p.variant),
            ),
            title: providers.isEmpty ? 'Add a model provider' : 'Add or manage providers',
            subtitle: 'NVIDIA, OpenAI, OpenRouter, Google, vLLM, Ollama or any OpenAI-compatible API',
            onTap: () => push(const ProvidersScreen()),
          ),
        ]),
        const SizedBox(height: 28),

        // Region & services
        SectionLabel('Region & Services', trailing: '${connected.length} connected'),
        GroupCard(children: [
          SettingRow(
            leading: Container(
              width: 40,
              height: 40,
              alignment: Alignment.center,
              decoration: BoxDecoration(color: p.subtle, borderRadius: BorderRadius.circular(12)),
              child: Text(region?.$2 ?? '🌐', style: const TextStyle(fontSize: 20)),
            ),
            title: region?.$3 ?? 'Region not set',
            badge: region == null ? null : Icon(Icons.verified, size: 15, color: p.success),
            subtitle: connected.isEmpty ? 'No apps connected yet' : connected.map((a) => a.name).join(', '),
            onTap: () => push(const RegionScreen()),
          ),
          for (final s in catalog.services.where((s) => s.enabled))
            SettingRow(
              title: 'Official API · ${s.name}',
              subtitle: switch (s.status) {
                'connected' => 'Connected — orders go through ${s.name}',
                'reauth_required' => 'Sign in again from the Apps tab',
                _ => 'Not connected · connect it from the Apps tab',
              },
              trailing: RinPill(
                s.connected ? 'On' : 'Off',
                dot: s.connected ? p.success : (s.status == 'reauth_required' ? Brand.warning : p.muted),
              ),
            ),
        ]),
        const SizedBox(height: 28),

        // Real-time audio
        const SectionLabel('Real-time Audio', trailing: 'Meetings'),
        GroupCard(children: [
          SettingRow(
            title: 'Speech-to-text on phone',
            subtitle: 'Works offline when your phone has an offline voice model; otherwise uses its online recognizer',
            trailing: RinSwitch(
              value: meeting['prefer_offline'] != false,
              onChanged: (v) => _patch(ref, {'meeting': {'prefer_offline': v}}),
            ),
          ),
          SettingRow(
            title: 'Live-notes sync rate',
            subtitle: 'New speech is checked every 300 ms; at most this many updates a minute go to your provider',
            trailing: RinStepper(
              value: rpm.clamp(5, 60),
              suffix: '/m',
              onChanged: (v) => _patch(ref, {'meeting': {'max_requests_per_minute': v}}),
            ),
          ),
        ]),
        const SizedBox(height: 28),

        // Background
        const SectionLabel('Background', trailing: 'Agent'),
        GroupCard(children: [
          SettingRow(
            title: 'Work in background',
            subtitle: 'Off stops timers, listening and screen-off work',
            trailing: RinSwitch(value: master, onChanged: (v) => _patch(ref, {'background': {'enabled': v}})),
          ),
          SettingRow(
            title: 'Periodic connector check',
            subtitle: 'Reminds you about apps that need a sign-in · every ${bg['check_interval_minutes'] ?? 60} min',
            trailing: RinSwitch(
              value: master && bg['timers'] == true,
              onChanged: master ? (v) => _patch(ref, {'background': {'timers': v}}) : null,
            ),
          ),
          SettingRow(
            title: 'Keep working with screen off',
            subtitle: isAndroid
                ? 'Shows a notification while Rin works, like a music player'
                : 'iOS limits background work; Rin finishes when you reopen the app',
            trailing: RinSwitch(
              value: master && bg['screen_off'] == true,
              onChanged: master ? (v) => _patch(ref, {'background': {'screen_off': v}}) : null,
            ),
          ),
          SettingRow(
            title: 'Hands-free listening in chat',
            subtitle: 'Asks for your consent first · use the ear icon in Chat',
            trailing: RinSwitch(value: bg['listening'] == true, onChanged: (v) => _listening(context, ref, v)),
          ),
        ]),
        const SizedBox(height: 28),

        // Voice & notifications
        const SectionLabel('Voice & notifications'),
        GroupCard(children: [
          SettingRow(
            title: 'Read replies aloud',
            trailing: RinSwitch(
              value: voice['speak_replies'] == true,
              onChanged: (v) => _patch(ref, {'voice': {'speak_replies': v}}),
            ),
          ),
          for (final (key, text) in const [
            ('chat', 'Agent replies'),
            ('memory', 'Memory updates'),
            ('background', 'Reminders'),
            ('security', 'Sign-in, payment and confirmation prompts'),
          ])
            SettingRow(
              title: text,
              trailing: RinSwitch(value: notes[key] != false, onChanged: (v) => _patch(ref, {'notifications': {key: v}})),
            ),
        ]),
        const SizedBox(height: 28),

        // Privacy & security
        const SectionLabel('Privacy & security'),
        GroupCard(children: [
          SettingRow(
            title: 'Security log',
            subtitle: 'Sign-in locks and payment outcomes',
            onTap: () => push(const SecurityLogScreen()),
          ),
          const SettingRow(
            title: 'Credential Lock',
            subtitle: 'Rin never sees, types or stores passwords, codes or card details. Sign-in and payment screens '
                'are always handed to you.',
            trailing: SizedBox(),
          ),
          InkWell(
            onTap: () => _erase(context, ref),
            child: Padding(
              padding: const EdgeInsets.all(16),
              child: Row(children: [
                Expanded(
                  child: Text("Erase this phone's agent data",
                      style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500, color: Theme.of(context).colorScheme.error)),
                ),
                Icon(Icons.delete_outline, size: 18, color: Theme.of(context).colorScheme.error),
              ]),
            ),
          ),
        ]),
        const SizedBox(height: 28),

        // Footer
        Row(children: [
          Icon(Icons.shield_outlined, size: 15, color: p.muted),
          const SizedBox(width: 6),
          Expanded(child: Text('RIN $kAppVersion · F69 LABS', style: mono(p.muted, size: 11))),
          OutlinedButton(
            onPressed: () => _export(context, ref),
            style: OutlinedButton.styleFrom(
              visualDensity: VisualDensity.compact,
              padding: const EdgeInsets.symmetric(horizontal: 14),
              textStyle: display(12, weight: FontWeight.w500),
            ),
            child: const Text('Export memory'),
          ),
        ]),
      ]),
    );
  }
}
