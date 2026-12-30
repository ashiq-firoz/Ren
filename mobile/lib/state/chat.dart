import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/app_context.dart';
import '../models/models.dart';
import '../services/background.dart';
import '../services/notifications.dart';
import 'providers.dart';

class ChatState {
  const ChatState({
    this.conversations = const [],
    this.conversationId,
    this.items = const [],
    this.running = false,
    this.thinking = false,
    this.loading = false,
  });

  final List<Conversation> conversations;
  final String? conversationId;
  final List<ChatItem> items;
  final bool running;
  final bool thinking;
  final bool loading;

  ChatState copyWith({
    List<Conversation>? conversations,
    String? conversationId,
    bool clearConversation = false,
    List<ChatItem>? items,
    bool? running,
    bool? thinking,
    bool? loading,
  }) =>
      ChatState(
        conversations: conversations ?? this.conversations,
        conversationId: clearConversation ? null : conversationId ?? this.conversationId,
        items: items ?? this.items,
        running: running ?? this.running,
        thinking: thinking ?? this.thinking,
        loading: loading ?? this.loading,
      );
}

/// Conversations and agent runs, all on the phone: the runtime streams each step and runs tools locally.
class ChatController extends Notifier<ChatState> {
  final Set<String> _lockedApps = {};
  Timer? _bump;
  int _runSeq = 0;

  @override
  ChatState build() {
    ref.onDispose(() => _bump?.cancel());
    return const ChatState();
  }

  void _refresh() {
    _bump ??= Timer(const Duration(milliseconds: 40), () {
      _bump = null;
      state = state.copyWith(items: List.of(state.items));
    });
  }

  Future<void> init() async {
    await loadConversations();
    final last = ref.read(storeProvider).getString('chat.current');
    if (last != null && state.conversations.any((c) => c.id == last)) await open(last);
    // file chats that were left mid-way into memory (best effort, needs the model)
    for (final c in state.conversations.skip(1).take(3)) {
      unawaited(ref.read(runtimeProvider).maybeChapterize(c.id, force: true));
    }
  }

  Future<void> loadConversations() async {
    final rows = await ref.read(chatRepoProvider).conversations();
    state = state.copyWith(conversations: rows.map(Conversation.fromJson).toList());
  }

  Future<void> open(String id) async {
    state = state.copyWith(conversationId: id, items: const [], loading: true);
    await ref.read(storeProvider).setString('chat.current', id);
    final msgs = await ref.read(chatRepoProvider).messages(id);
    state = state.copyWith(items: _fromHistory(msgs), loading: false);
  }

  /// Starts a fresh conversation; the previous one is folded into the memory palace.
  Future<void> newConversation() async {
    final previous = state.conversationId;
    if (state.running) stop();
    state = state.copyWith(clearConversation: true, items: const []);
    await ref.read(storeProvider).setString('chat.current', null);
    if (previous != null) unawaited(ref.read(runtimeProvider).maybeChapterize(previous, force: true));
  }

  Future<void> deleteConversation(String id, {bool forget = false}) async {
    await ref.read(chatRepoProvider).delete(id);
    if (forget) await ref.read(palaceProvider).deleteConversation(id);
    if (state.conversationId == id) state = state.copyWith(clearConversation: true, items: const []);
    await loadConversations();
  }

  void stop() => ref.read(runtimeProvider).cancel();

  Future<void> send(String text, {List<PickedImage> images = const [], String modality = 'text'}) async {
    if (text.trim().isEmpty && images.isEmpty) return;
    if (state.running) stop(); // a new message interrupts the current run (FR-8.3)
    var cid = state.conversationId;
    if (cid == null) {
      cid = '${(await ref.read(chatRepoProvider).create())['id']}';
      state = state.copyWith(conversationId: cid);
      await ref.read(storeProvider).setString('chat.current', cid);
    }
    final seq = ++_runSeq;
    final stamp = DateTime.now().microsecondsSinceEpoch;
    final user = ChatItem.user(id: 'u$stamp', text: text, images: images.map((i) => i.bytes).toList(), modality: modality);
    final agent = ChatItem.agent(id: 'a$stamp')..streaming = true;
    state = state.copyWith(items: [...state.items, user, agent], running: true);
    final bg = ref.read(profileProvider).section('background');
    if (bg['enabled'] == true && bg['screen_off'] == true) {
      unawaited(AgentForeground.start('Working on: ${text.length > 60 ? '${text.substring(0, 60)}…' : text}'));
    }
    final run = ref.read(runtimeProvider).start(cid, text: text, images: images, modality: modality);
    try {
      await for (final ev in run.events) {
        final d = ev.data;
        switch (ev.event) {
          case 'user_message':
            final content = '${d['content'] ?? ''}';
            if (content.isNotEmpty && content != text) user.parts[0] = content; // what was kept (redacted)
          case 'notice':
            state = state.copyWith(items: [
              ...state.items.where((i) => i != agent),
              ChatItem.notice(id: 'n$stamp', text: '${d['message']}'),
              agent,
            ]);
          case 'thinking':
            if (!state.thinking) state = state.copyWith(thinking: true);
          case 'token':
            agent.appendToken('${d['text']}');
            if (state.thinking) state = state.copyWith(thinking: false);
            _refresh();
          case 'message':
            if (d['role'] == 'assistant') agent.settleSegment('${d['content'] ?? ''}');
            _refresh();
          case 'tool_call':
            agent.parts.add(ToolStep(id: '${d['id']}', name: '${d['name']}'));
            _refresh();
          case 'tool_result':
            for (final s in agent.parts.whereType<ToolStep>()) {
              if (s.id == d['id']) {
                s
                  ..summary = d['summary'] as String?
                  ..ok = d['ok'] as bool?
                  ..running = false;
              }
            }
            _refresh();
          case 'lock.required':
            if (d['app_id'] != null) _lockedApps.add('${d['app_id']}');
          case 'error':
            agent.error = '${d['message']}';
            _refresh();
        }
      }
    } finally {
      agent.streaming = false;
      for (final s in agent.parts.whereType<ToolStep>()) {
        s.running = false;
      }
      final latest = seq == _runSeq; // an interrupted run must not mark the newer one as finished
      state = state.copyWith(items: List.of(state.items), running: latest ? false : null, thinking: latest ? false : null);
      if (latest) await _afterRun(agent);
    }
  }

  Future<void> _afterRun(ChatItem agent) async {
    if (!ref.read(meetingProvider).listening) await AgentForeground.stop();
    final text = agent.text;
    final profile = ref.read(profileProvider);
    if (text.isNotEmpty) {
      if (!AppLifecycle.instance.isForeground && profile.section('notifications')['chat'] != false) {
        await Notifications.show('chat', 'Rin replied', text.length > 140 ? '${text.substring(0, 140)}…' : text);
      }
      if (profile.section('voice')['speak_replies'] == true) await ref.read(voiceProvider).speak(text);
    }
    unawaited(loadConversations());
  }

  /// After the user signs in on the re-auth screen, let the agent pick up where it was locked out.
  Future<void> continueAfterSignIn(CatalogApp app) async {
    if (!_lockedApps.remove(app.id) || state.conversationId == null || state.running) return;
    await send("I've signed in to ${app.name}. Please continue.");
  }

  List<ChatItem> _fromHistory(List<Map<String, dynamic>> messages) {
    final items = <ChatItem>[];
    ChatItem? agent;
    for (final m in messages) {
      final content = '${m['content'] ?? ''}';
      if (m['role'] == 'user') {
        agent = null;
        items.add(ChatItem.user(
          id: '${m['id']}',
          text: content,
          images: [for (final a in (m['attachments'] as List? ?? const [])) '${(a as Map)['path']}'],
          modality: '${m['modality'] ?? 'text'}',
        ));
      } else if (m['role'] == 'assistant') {
        if (agent == null || (m['run_id'] != null && m['run_id'] != agent.runId)) {
          agent = ChatItem.agent(id: '${m['id']}', runId: m['run_id'] as String?);
          items.add(agent);
        }
        if (content.isNotEmpty) agent.parts.add(content);
        for (final tc in (m['tool_calls'] as List? ?? const [])) {
          final call = (tc as Map).cast<String, dynamic>();
          agent.parts.add(ToolStep(id: '${call['id']}', name: '${call['name']}', ok: true, running: false));
        }
      }
    }
    return items;
  }
}
