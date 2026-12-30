import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:gpt_markdown/gpt_markdown.dart';
import 'package:image_picker/image_picker.dart';
import 'package:url_launcher/url_launcher.dart';

import '../core/theme.dart';
import '../models/models.dart';
import '../security/card.dart';
import '../services/background.dart';
import '../state/providers.dart';
import '../ui/rin_ui.dart';
import 'meeting_screen.dart';
import 'memory_screen.dart';

/// The newest memory chapter, for the chat hub's activity card.
final latestChapterProvider = FutureProvider.autoDispose<MemoryChapter?>((ref) async {
  ref.watch(chatProvider.select((s) => s.running)); // a finished turn may have written a chapter
  final toc = await ref.read(palaceProvider).toc(limit: 1);
  return toc.isEmpty ? null : MemoryChapter.fromJson(toc.first);
});

class ChatScreen extends ConsumerStatefulWidget {
  const ChatScreen({super.key});

  @override
  ConsumerState<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends ConsumerState<ChatScreen> {
  final _input = TextEditingController();
  final _scroll = ScrollController();
  final List<Uint8List> _images = [];
  bool _handsFree = false;

  @override
  void dispose() {
    _handsFree = false;
    _input.dispose();
    _scroll.dispose();
    super.dispose();
  }

  void _toBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scroll.hasClients) {
        _scroll.animateTo(_scroll.position.maxScrollExtent,
            duration: const Duration(milliseconds: 200), curve: Curves.easeOut);
      }
    });
  }

  Future<void> _send({String? text, String modality = 'text'}) async {
    final message = (text ?? _input.text).trim();
    if (message.isEmpty && _images.isEmpty) return;
    if (containsCardNumber(message)) {
      await showDialog<void>(
        context: context,
        builder: (c) => AlertDialog(
          icon: const Icon(Icons.credit_card_off_outlined),
          title: const Text("Don't type card numbers here"),
          content: const Text('Card details never go into the chat. When a payment needs a card, Rin opens a '
              "secure card sheet that fills the payment page directly — Rin never sees it."),
          actions: [FilledButton(onPressed: () => Navigator.pop(c), child: const Text('OK'))],
        ),
      );
      return;
    }
    final images = _images.map(PickedImage.new).toList();
    setState(() {
      _input.clear();
      _images.clear();
    });
    _toBottom();
    await ref.read(chatProvider.notifier).send(message, images: images, modality: modality);
    _toBottom();
  }

  Future<void> _attach() async {
    final source = await showModalBottomSheet<ImageSource>(
      context: context,
      builder: (c) => SafeArea(
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          ListTile(leading: const Icon(Icons.photo_camera_outlined), title: const Text('Camera'),
              onTap: () => Navigator.pop(c, ImageSource.camera)),
          ListTile(leading: const Icon(Icons.photo_library_outlined), title: const Text('Photos'),
              onTap: () => Navigator.pop(c, ImageSource.gallery)),
        ]),
      ),
    );
    if (source == null) return;
    final file = await ImagePicker().pickImage(source: source, maxWidth: 1600, imageQuality: 82);
    if (file == null) return;
    final bytes = await file.readAsBytes();
    if (_images.length < 4) setState(() => _images.add(bytes));
  }

  Future<void> _dictate() async {
    final voice = ref.read(voiceProvider);
    if (voice.listening) return voice.stop();
    final text = await voice.listenOnce();
    if (text == null) {
      if (!await voice.ensureReady() && mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(const SnackBar(content: Text('Speech recognition is not available on this phone.')));
      }
      return;
    }
    await _send(text: text, modality: 'audio');
  }

  /// Hands-free mode (opt-in ambient listening, FR-7.2): listen → send → speak the reply → listen again.
  Future<void> _toggleHandsFree() async {
    final voice = ref.read(voiceProvider);
    if (_handsFree) {
      setState(() => _handsFree = false);
      await voice.stop();
      await AgentForeground.stop();
      return;
    }
    if (!await voice.ensureReady()) return;
    setState(() => _handsFree = true);
    final bg = ref.read(profileProvider).section('background');
    if (bg['enabled'] == true && bg['screen_off'] == true) {
      await AgentForeground.start('Listening for you', microphone: true);
    }
    while (_handsFree && mounted) {
      final text = await voice.listenOnce(pauseFor: const Duration(seconds: 2));
      if (!_handsFree || !mounted) break;
      if (text == null) {
        await Future<void>.delayed(const Duration(milliseconds: 600)); // silence or a mic error: don't spin
        continue;
      }
      await _send(text: text, modality: 'audio');
      final reply = ref.read(chatProvider).items.lastOrNull?.text ?? '';
      if (reply.isNotEmpty && ref.read(profileProvider).section('voice')['speak_replies'] != true) {
        await voice.speak(reply);
      }
      while (voice.speaking && _handsFree && mounted) {
        await Future<void>.delayed(const Duration(milliseconds: 300));
      }
    }
  }

  void _openMeeting() => Navigator.push(context, MaterialPageRoute(builder: (_) => const MeetingScreen()));

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final chat = ref.watch(chatProvider);
    final voice = ref.watch(voiceProvider);
    final profile = ref.watch(profileProvider);
    final listeningAllowed = profile.section('background')['listening'] == true;
    final meeting = ref.watch(meetingProvider);
    ref.watch(providersVersion);
    final model = ref.read(providerRepoProvider).defaultProvider;
    ref.listen(chatProvider.select((s) => s.items.length), (_, _) => _toBottom());
    final title = chat.conversations.where((c) => c.id == chat.conversationId).firstOrNull?.title;
    final inChat = chat.items.isNotEmpty;
    return Scaffold(
      appBar: RinHeader(
        subtitle: inChat ? (title ?? 'New chat') : 'F69 Labs · ${model == null ? 'No model set' : 'Ready'}',
        actions: [
          if (listeningAllowed)
            RinIconButton(_handsFree ? Icons.hearing : Icons.hearing_disabled_outlined,
                tooltip: _handsFree ? 'Stop hands-free' : 'Hands-free',
                color: _handsFree ? p.primary : null,
                onTap: _toggleHandsFree),
          RinIconButton(Icons.groups_outlined,
              tooltip: 'Listen to a meeting', color: meeting.listening ? p.primary : null, onTap: _openMeeting),
          if (inChat)
            RinIconButton(Icons.edit_outlined,
                tooltip: 'New chat', onTap: () => ref.read(chatProvider.notifier).newConversation()),
          Builder(
            builder: (c) => RinIconButton(Icons.history, tooltip: 'Conversations', onTap: () => Scaffold.of(c).openEndDrawer()),
          ),
          RinAvatar(profile.name),
        ],
      ),
      endDrawer: const _ConversationsDrawer(),
      body: Column(children: [
        if (meeting.active != null && inChat)
          _Banner(
            icon: Icons.hearing,
            text: 'Listening to "${meeting.active!.title}" · ${meeting.active!.segments.length} lines — ask me about it',
            onTap: _openMeeting,
          ),
        if (voice.listening || _handsFree)
          _Banner(
            icon: Icons.mic,
            text: voice.listening ? (voice.partial.isEmpty ? 'Listening…' : voice.partial) : 'Hands-free is on',
          ),
        SizedBox(height: 2, child: chat.thinking ? const LinearProgressIndicator(minHeight: 2) : null),
        Expanded(
          child: chat.loading
              ? const Center(child: CircularProgressIndicator())
              : !inChat
                  ? _Hub(onPick: (s) => _send(text: s), onMeeting: _openMeeting)
                  : ListView.builder(
                      controller: _scroll,
                      padding: const EdgeInsets.fromLTRB(16, 16, 16, 8),
                      itemCount: chat.items.length,
                      itemBuilder: (_, i) => _Bubble(item: chat.items[i]),
                    ),
        ),
        if (_images.isNotEmpty)
          SizedBox(
            height: 76,
            child: ListView(
              scrollDirection: Axis.horizontal,
              padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 6),
              children: [
                for (var i = 0; i < _images.length; i++)
                  Padding(
                    padding: const EdgeInsets.only(right: 8),
                    child: Stack(children: [
                      ClipRRect(
                          borderRadius: BorderRadius.circular(12),
                          child: Image.memory(_images[i], width: 64, height: 64, fit: BoxFit.cover)),
                      Positioned(
                        right: 2,
                        top: 2,
                        child: GestureDetector(
                          onTap: () => setState(() => _images.removeAt(i)),
                          child: CircleAvatar(
                              radius: 10, backgroundColor: p.ink, child: Icon(Icons.close, size: 12, color: p.background)),
                        ),
                      ),
                    ]),
                  ),
              ],
            ),
          ),
        SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 6, 16, 8),
            child: Column(mainAxisSize: MainAxisSize.min, children: [
              _Composer(
                controller: _input,
                listening: voice.listening,
                running: chat.running,
                onAttach: _attach,
                onMic: _dictate,
                onSend: _send,
                onStop: () => ref.read(chatProvider.notifier).stop(),
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(12, 8, 12, 0),
                child: Row(children: [
                  Icon(Icons.lock_outline, size: 13, color: p.muted),
                  const SizedBox(width: 4),
                  Expanded(
                    child: Text('On-device keys & memory',
                        maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 11, color: p.muted)),
                  ),
                  if (model != null)
                    ConstrainedBox(
                      constraints: const BoxConstraints(maxWidth: 140),
                      child: Text(model.model.split('/').last,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: display(11, weight: FontWeight.w500, color: p.variant)),
                    ),
                ]),
              ),
            ]),
          ),
        ),
      ]),
    );
  }
}

class _Banner extends StatelessWidget {
  const _Banner({required this.icon, required this.text, this.onTap});

  final IconData icon;
  final String text;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 10, 16, 0),
      child: Material(
        color: p.primarySoft,
        shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14), side: BorderSide(color: p.primary.withValues(alpha: 0.18))),
        child: InkWell(
          customBorder: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
            child: Row(children: [
              Icon(icon, color: p.primary, size: 17),
              const SizedBox(width: 8),
              Expanded(
                child: Text(text, maxLines: 2, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 13, color: p.ink)),
              ),
              if (onTap != null) Icon(Icons.chevron_right, size: 18, color: p.variant),
            ]),
          ),
        ),
      ),
    );
  }
}

/// The pill composer: attach · text · mic · send (or stop while a turn runs).
class _Composer extends StatelessWidget {
  const _Composer({
    required this.controller,
    required this.listening,
    required this.running,
    required this.onAttach,
    required this.onMic,
    required this.onSend,
    required this.onStop,
  });

  final TextEditingController controller;
  final bool listening;
  final bool running;
  final VoidCallback onAttach;
  final VoidCallback onMic;
  final VoidCallback onSend;
  final VoidCallback onStop;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    Widget round(IconData icon, String tip, VoidCallback onTap, {Color? color}) => Tooltip(
          message: tip,
          child: InkResponse(
            onTap: onTap,
            radius: 20,
            child: SizedBox(width: 34, height: 34, child: Icon(icon, size: 20, color: color ?? p.variant)),
          ),
        );
    return Container(
      padding: const EdgeInsets.fromLTRB(8, 5, 5, 5),
      decoration: BoxDecoration(
        color: p.surface,
        borderRadius: BorderRadius.circular(26),
        border: Border.all(color: p.border),
        boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.04), blurRadius: 16, offset: const Offset(0, 4))],
      ),
      child: Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
        round(Icons.attach_file, 'Add image', onAttach),
        const SizedBox(width: 4),
        Expanded(
          child: TextField(
            controller: controller,
            minLines: 1,
            maxLines: 5,
            textCapitalization: TextCapitalization.sentences,
            style: TextStyle(fontSize: 14, color: p.ink),
            decoration: InputDecoration(
              hintText: 'Ask Rin anything…',
              hintStyle: TextStyle(fontSize: 14, color: p.muted),
              filled: false,
              isDense: true,
              border: InputBorder.none,
              enabledBorder: InputBorder.none,
              focusedBorder: InputBorder.none,
              contentPadding: const EdgeInsets.symmetric(vertical: 8),
            ),
            onSubmitted: (_) => onSend(),
          ),
        ),
        round(listening ? Icons.stop_circle_outlined : Icons.mic_none, listening ? 'Stop listening' : 'Speak', onMic,
            color: listening ? p.primary : null),
        const SizedBox(width: 4),
        Tooltip(
          message: running ? 'Stop' : 'Send',
          child: Material(
            color: running ? p.ink : p.primary,
            shape: const CircleBorder(),
            elevation: 1,
            shadowColor: p.primary.withValues(alpha: 0.3),
            child: InkWell(
              customBorder: const CircleBorder(),
              onTap: running ? onStop : onSend,
              child: SizedBox(
                width: 36,
                height: 36,
                child: Icon(running ? Icons.stop_rounded : Icons.arrow_upward, size: 18, color: Colors.white),
              ),
            ),
          ),
        ),
      ]),
    );
  }
}

/// The empty-chat hub: greeting, what Rin did last, suggested questions, the apps it can use.
class _Hub extends ConsumerStatefulWidget {
  const _Hub({required this.onPick, required this.onMeeting});

  final void Function(String) onPick;
  final VoidCallback onMeeting;

  @override
  ConsumerState<_Hub> createState() => _HubState();
}

class _HubState extends ConsumerState<_Hub> {
  int _page = 0;

  String _greeting() {
    final h = DateTime.now().hour;
    if (h >= 5 && h < 12) return 'Good morning';
    if (h >= 12 && h < 17) return 'Good afternoon';
    return 'Good evening';
  }

  List<(String, IconData)> _ideas(Set<String> apps) => [
        if (apps.contains('swiggy') || apps.contains('zomato'))
          ('Find a biryani place that delivers in 30 minutes', Icons.restaurant_outlined),
        if (apps.contains('blinkit')) ('Add milk, eggs and bread to my Blinkit cart', Icons.shopping_basket_outlined),
        if (apps.contains('uber') || apps.contains('ola')) ('How much is a cab to the airport right now?', Icons.directions_car_outlined),
        if (apps.contains('makemytrip')) ('Cheapest flight to Mumbai next Friday morning', Icons.flight_takeoff),
        if (apps.contains('amazon_in') || apps.contains('flipkart')) ('Compare prices for AirPods Pro', Icons.compare_arrows),
        ('Who told me about the new car a few days back?', Icons.chat_bubble_outline),
        ('Remind me to call Mom at 7 pm', Icons.schedule),
        ('Summarise my last meeting', Icons.description_outlined),
        ('What do you remember about me?', Icons.psychology_outlined),
        ('Draft a polite reply declining an invite', Icons.edit_outlined),
      ];

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final profile = ref.watch(profileProvider);
    final catalog = ref.watch(catalogProvider);
    final meeting = ref.watch(meetingProvider);
    final latest = ref.watch(latestChapterProvider).valueOrNull;
    final connected = catalog.connectedApps;
    final ideas = _ideas(connected.map((a) => a.id).toSet());
    final start = (_page * 4) % ideas.length;
    final shown = [for (var i = 0; i < 4 && i < ideas.length; i++) ideas[(start + i) % ideas.length]];
    final name = profile.name.trim().split(RegExp(r'\s+')).first;

    Widget? activity;
    if (meeting.active != null) {
      activity = _ActivityCard(
        icon: Icons.groups_outlined,
        title: meeting.active!.title,
        state: meeting.listening ? 'Listening' : 'Meeting',
        live: meeting.listening,
        detail: '${meeting.active!.segments.length} lines heard · ask me about it',
        when: meeting.active!.startedAt,
        onTap: widget.onMeeting,
      );
    } else if (latest != null) {
      activity = _ActivityCard(
        icon: Icons.psychology_outlined,
        title: latest.heading,
        state: 'Remembered',
        detail: latest.summary.replaceAll('\n', ' '),
        when: latest.createdAt,
        onTap: () => Navigator.push(context, MaterialPageRoute(builder: (_) => ChapterScreen(chapterId: latest.id))),
      );
    }

    return ListView(padding: const EdgeInsets.fromLTRB(20, 20, 20, 12), children: [
      Center(
        child: Container(
          width: 80,
          height: 80,
          padding: const EdgeInsets.all(20),
          decoration: BoxDecoration(
            color: p.surface,
            shape: BoxShape.circle,
            border: Border.all(color: p.border),
            boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.03), blurRadius: 16, offset: const Offset(0, 4))],
          ),
          child: Image.asset('assets/brand/rin_leaf.png', filterQuality: FilterQuality.medium),
        ),
      ),
      const SizedBox(height: 20),
      Text.rich(
        TextSpan(children: [
          TextSpan(text: name.isEmpty ? '${_greeting()}.' : '${_greeting()}, '),
          if (name.isNotEmpty) ...[
            TextSpan(text: name, style: TextStyle(color: p.primary, fontWeight: FontWeight.w500)),
            const TextSpan(text: '.'),
          ],
        ]),
        textAlign: TextAlign.center,
        style: display(26, color: p.ink, spacing: -0.5, height: 1.2),
      ),
      const SizedBox(height: 6),
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: 24),
        child: Text(
          connected.isEmpty
              ? 'Connect an app in the Apps tab and I can act in it for you. What can I help you with today?'
              : 'Ready across ${connected.length == 1 ? 'your connected app' : 'your ${connected.length} connected apps'}. '
                  'What can I help you with today?',
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 13, height: 1.5, color: p.variant),
        ),
      ),
      const SizedBox(height: 24),
      if (activity != null) ...[activity, const SizedBox(height: 24)],
      SectionLabel(
        'Suggested inquiries',
        action: ideas.length > 4
            ? InkWell(
                onTap: () => setState(() => _page++),
                borderRadius: BorderRadius.circular(8),
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                  child: Row(mainAxisSize: MainAxisSize.min, children: [
                    Icon(Icons.refresh, size: 13, color: p.variant),
                    const SizedBox(width: 4),
                    Text('Refresh', style: display(11, weight: FontWeight.w500, color: p.variant)),
                  ]),
                ),
              )
            : null,
      ),
      for (final (text, icon) in shown)
        Padding(
          padding: const EdgeInsets.only(bottom: 10),
          child: RinCard(
            onTap: () => widget.onPick(text),
            child: Row(children: [
              Icon(icon, size: 17, color: p.muted),
              const SizedBox(width: 12),
              Expanded(
                child: Text(text, maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 13, color: p.ink)),
              ),
              const SizedBox(width: 8),
              Icon(Icons.arrow_outward, size: 16, color: p.muted),
            ]),
          ),
        ),
      const SizedBox(height: 6),
      _AppsStrip(apps: connected, needsSignIn: {for (final c in catalog.connections) if (c.needsSignIn) c.appId}),
    ]);
  }
}

class _ActivityCard extends StatelessWidget {
  const _ActivityCard({
    required this.icon,
    required this.title,
    required this.state,
    required this.detail,
    required this.onTap,
    this.when,
    this.live = false,
  });

  final IconData icon;
  final String title;
  final String state;
  final String detail;
  final DateTime? when;
  final bool live;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    return RinCard(
      onTap: onTap,
      child: Row(children: [
        Container(
          width: 32,
          height: 32,
          decoration: BoxDecoration(color: p.subtle, shape: BoxShape.circle, border: Border.all(color: p.border)),
          child: Icon(icon, size: 17, color: live ? p.primary : p.variant),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Flexible(
                child: Text(title,
                    maxLines: 1, overflow: TextOverflow.ellipsis, style: display(13, weight: FontWeight.w500, color: p.ink)),
              ),
              const SizedBox(width: 6),
              Container(width: 4, height: 4, decoration: BoxDecoration(color: p.primary.withValues(alpha: 0.7), shape: BoxShape.circle)),
              const SizedBox(width: 6),
              Text(state.toUpperCase(), style: label(p.variant, size: 10)),
            ]),
            const SizedBox(height: 2),
            Text(detail, maxLines: 1, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 12, color: p.variant)),
          ]),
        ),
        const SizedBox(width: 8),
        if (when != null) Text(timeAgo(when!), style: TextStyle(fontSize: 11, color: p.muted)),
        Icon(Icons.chevron_right, size: 16, color: p.muted),
      ]),
    );
  }
}

/// "5m ago" style relative time.
String timeAgo(DateTime t) {
  final d = DateTime.now().difference(t);
  if (d.inMinutes < 1) return 'now';
  if (d.inMinutes < 60) return '${d.inMinutes}m ago';
  if (d.inHours < 24) return '${d.inHours}h ago';
  if (d.inDays < 7) return '${d.inDays}d ago';
  return '${t.day}/${t.month}';
}

/// The apps Rin can use right now, as quiet dots under the suggestions.
class _AppsStrip extends StatelessWidget {
  const _AppsStrip({required this.apps, required this.needsSignIn});

  final List<CatalogApp> apps;
  final Set<String> needsSignIn;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    if (apps.isEmpty) return const SizedBox();
    Widget dot(String text, Color color) => Row(mainAxisSize: MainAxisSize.min, children: [
          Container(width: 6, height: 6, decoration: BoxDecoration(color: color, shape: BoxShape.circle)),
          const SizedBox(width: 6),
          Text(text, style: TextStyle(fontSize: 11, color: p.variant)),
        ]);
    final shown = apps.take(4).toList();
    return Wrap(alignment: WrapAlignment.center, spacing: 16, runSpacing: 8, children: [
      for (final a in shown)
        Tooltip(
          message: needsSignIn.contains(a.id) ? '${a.name}: sign in again' : '${a.name}: connected',
          child: dot(a.name, needsSignIn.contains(a.id) ? p.muted.withValues(alpha: 0.5) : p.variant.withValues(alpha: 0.4)),
        ),
      if (apps.length > shown.length) dot('+${apps.length - shown.length} more', p.primary.withValues(alpha: 0.7)),
    ]);
  }
}

class _Bubble extends ConsumerWidget {
  const _Bubble({required this.item});

  final ChatItem item;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final p = context.rin;
    if (item.role == 'notice') {
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 4),
        child: Row(children: [
          Icon(Icons.shield_outlined, size: 15, color: Theme.of(context).colorScheme.secondary),
          const SizedBox(width: 8),
          Expanded(child: Text(item.text, style: TextStyle(fontSize: 12, color: p.variant))),
        ]),
      );
    }
    final mine = item.role == 'user';
    final body = <Widget>[
      if (item.images.isNotEmpty)
        Wrap(spacing: 6, runSpacing: 6, children: [
          for (final img in item.images)
            ClipRRect(
              borderRadius: BorderRadius.circular(12),
              child: img is String
                  ? Image.file(File(img), width: 140, height: 140, fit: BoxFit.cover,
                      errorBuilder: (_, _, _) => const SizedBox(width: 140, height: 40, child: Icon(Icons.image)))
                  : Image.memory(Uint8List.fromList(img as List<int>), width: 140, height: 140, fit: BoxFit.cover),
            ),
        ]),
      for (final part in item.parts)
        if (part is String && part.trim().isNotEmpty)
          mine
              ? Text(part, style: const TextStyle(color: Colors.white, fontSize: 14, height: 1.4))
              : GptMarkdown(part,
                  style: TextStyle(color: p.ink, fontSize: 14, height: 1.45),
                  onLinkTap: (url, _) => launchUrl(Uri.parse(url), mode: LaunchMode.externalApplication))
        else if (part is ToolStep)
          _ToolChip(step: part),
      if (!mine && item.streaming && item.parts.isEmpty)
        Padding(
          padding: const EdgeInsets.all(4),
          child: SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2, color: p.primary)),
        ),
      if (item.error != null)
        Text(item.error!, style: TextStyle(color: Theme.of(context).colorScheme.error, fontSize: 13)),
      if (mine && item.modality == 'audio')
        Row(mainAxisSize: MainAxisSize.min, children: [
          Icon(Icons.mic, size: 12, color: Colors.white.withValues(alpha: 0.75)),
          Text(' voice', style: TextStyle(fontSize: 11, color: Colors.white.withValues(alpha: 0.75))),
        ]),
    ];
    const r = Radius.circular(18);
    const tail = Radius.circular(6);
    return Align(
      alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 5),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        constraints: BoxConstraints(maxWidth: MediaQuery.of(context).size.width * (mine ? 0.8 : 0.88)),
        decoration: BoxDecoration(
          color: mine ? p.primary : p.surface,
          borderRadius: BorderRadius.only(
            topLeft: r,
            topRight: r,
            bottomLeft: mine ? r : tail,
            bottomRight: mine ? tail : r,
          ),
          border: mine ? null : Border.all(color: p.border),
          boxShadow: mine ? null : [BoxShadow(color: Colors.black.withValues(alpha: 0.02), blurRadius: 3, offset: const Offset(0, 1))],
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (var i = 0; i < body.length; i++) ...[if (i > 0) const SizedBox(height: 6), body[i]],
          ],
        ),
      ),
    );
  }
}

class _ToolChip extends StatelessWidget {
  const _ToolChip({required this.step});

  final ToolStep step;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final color = step.running
        ? Theme.of(context).colorScheme.secondary
        : step.ok == false
            ? Brand.danger
            : p.success;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 5),
      decoration: BoxDecoration(color: p.subtle, borderRadius: BorderRadius.circular(99)),
      child: Row(mainAxisSize: MainAxisSize.min, children: [
        step.running
            ? SizedBox(width: 11, height: 11, child: CircularProgressIndicator(strokeWidth: 1.5, color: color))
            : Icon(step.ok == false ? Icons.error_outline : Icons.check_circle_outline, size: 13, color: color),
        const SizedBox(width: 6),
        Flexible(
          child: Text(
            step.summary == null || step.summary == 'ok' ? step.label : '${step.label} · ${step.summary}',
            style: TextStyle(fontSize: 11.5, color: p.variant),
            overflow: TextOverflow.ellipsis,
          ),
        ),
      ]),
    );
  }
}

class _ConversationsDrawer extends ConsumerWidget {
  const _ConversationsDrawer();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final p = context.rin;
    final chat = ref.watch(chatProvider);
    final ctl = ref.read(chatProvider.notifier);
    return Drawer(
      backgroundColor: p.background,
      child: SafeArea(
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(20, 16, 12, 8),
            child: Row(children: [
              Expanded(child: Text('Conversations', style: display(20, color: p.ink, spacing: -0.3))),
              RinIconButton(Icons.refresh, tooltip: 'Reload', onTap: ctl.loadConversations),
            ]),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 4, 16, 12),
            child: FilledButton.icon(
              onPressed: () {
                Navigator.pop(context);
                ctl.newConversation();
              },
              icon: const Icon(Icons.add, size: 18),
              label: const Text('New chat'),
            ),
          ),
          Divider(color: p.border),
          Expanded(
            child: chat.conversations.isEmpty
                ? Center(child: Text('No conversations yet', style: TextStyle(color: p.muted)))
                : ListView(padding: const EdgeInsets.symmetric(vertical: 8), children: [
                    for (final c in chat.conversations)
                      Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 2),
                        child: Material(
                          color: c.id == chat.conversationId ? p.primarySoft : Colors.transparent,
                          borderRadius: BorderRadius.circular(14),
                          child: ListTile(
                            shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
                            dense: true,
                            leading: Icon(Icons.chat_bubble_outline,
                                size: 18, color: c.id == chat.conversationId ? p.primary : p.muted),
                            title: Text(c.title,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500, color: p.ink)),
                            subtitle: c.lastMessageAt == null
                                ? null
                                : Text(timeAgo(c.lastMessageAt!), style: TextStyle(fontSize: 11, color: p.muted)),
                            onTap: () {
                              Navigator.pop(context);
                              ctl.open(c.id);
                            },
                            onLongPress: () async {
                              final choice = await showDialog<String>(
                                context: context,
                                builder: (d) => SimpleDialog(title: Text(c.title), children: [
                                  SimpleDialogOption(
                                      onPressed: () => Navigator.pop(d, 'delete'), child: const Text('Delete chat')),
                                  SimpleDialogOption(
                                      onPressed: () => Navigator.pop(d, 'forget'),
                                      child: const Text('Delete chat and forget its memories')),
                                ]),
                              );
                              if (choice != null) await ctl.deleteConversation(c.id, forget: choice == 'forget');
                            },
                          ),
                        ),
                      ),
                  ]),
          ),
          Padding(
            padding: const EdgeInsets.all(16),
            child: Text('Long-press a chat to delete it.', textAlign: TextAlign.center, style: TextStyle(fontSize: 11, color: p.muted)),
          ),
        ]),
      ),
    );
  }
}
