import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../connectors/services.dart';
import '../core/config.dart';
import '../core/sse.dart';
import '../data/catalog_loader.dart';
import '../data/local_db.dart';
import '../llm/client.dart';
import '../models/models.dart';
import '../security/redact.dart';
import '../state/providers.dart';
import '../ui/flows.dart';
import 'calc.dart';
import 'tool_specs.dart';
import 'web_tools.dart';

const _cardPrompt = 'When the user needs to make a card payment, do not ask them to type card numbers into the chat. '
    'Trigger the secure card-entry flow via the available tool. The tool will provide the card value at the moment of '
    'entry. You never receive, store, or log card details. You only know whether the payment flow was initiated or '
    'completed.';

const _systemPrompt = '''You are Rin by F69 Labs, {user}'s personal agent. You run entirely on their phone: you chat with them, remember across conversations, research the web, write notes, listen to meetings when asked, and operate the apps they connected — through their own logged-in sessions in the agent browser, official agent APIs, or by handing off to the app.

Now: {now} ({tz}). Region: {region_name} ({region}). Currency: {currency}.

## Connected apps
{apps}
{services}
## How to work
- Use the connected apps. Open a web app with browser_open, read with browser_read, act with browser_click / browser_type, and read again after each action. Element ids like [e12] come from the latest read.
- Apps in "handoff" mode (or when the website can't finish a step) finish in the native app: open_native_app with one of the app's link actions, then tell the user what to tap. "external" apps can't be driven; open them for the user.
- Before anything irreversible — placing an order, booking or requesting a ride, sending a message or email, cancelling — call confirm_action with a one-line summary including the total, and continue only if confirmed.
- Research: web_search, then web_read the best sources; cite URLs. Use calculate for any arithmetic with money, dates or units.
- Things the user wants to keep (briefs, minutes, drafts, lists, comparisons) → save_note, then summarise briefly.
- For a task that matches one of Ren's playbooks below, call use_skill(slug) and follow it with your phone tools.
- Meetings: only call start_meeting_listener when the user asks you to listen. While it runs, meeting_notes gives live notes and the recent transcript — use it to answer questions about the meeting. stop_meeting_listener files the minutes as a note and into memory.
- Ask a short question when a choice is genuinely the user's. Otherwise act. Keep replies short; this is a phone.

## Credential Lock (never break)
- You never see, type, or ask for passwords, OTPs, PINs or verification codes, and you never operate sign-in, sign-up, consent or 2-factor screens. If a tool result says `locked`, a sign-in screen you cannot see is open for the user: tell them briefly, stop, and continue after they say they've signed in.

## Payments (never break)
- You never handle payment credentials and you never press a final Pay button. At the payment step call handoff_payment (web) or open_payment_link (official services): the user pays themselves.
- {card_prompt}
- You only learn whether a payment was initiated, completed, cancelled or failed.

## Memory palace
Past conversations and meetings are stored as chapters (heading + summary) holding detail facts. Use recall_memory for anything the user told you before or anything said in a meeting, read_chapter for detail, and remember for durable facts the user wants kept. Don't recall for small talk.
Recent chapters:
{toc}

## Ren's playbooks (use_skill)
{skills}
{meeting}''';

const _chapterPrompt = '''You maintain a personal memory palace. Fold this conversation excerpt into ONE chapter and return JSON with keys heading, summary, facts.
- heading: 3-8 words, like a table-of-contents entry ("Ordered biryani from Swiggy", "Rahul's new car").
- summary: 1-3 sentences — what happened and what it was about.
- facts: list of {"entity_type": person|place|event|preference|plan|purchase|fact, "content": "...", "subjects": [...]} — durable details worth recalling later, each self-contained: who said what, people, places, plans, preferences, purchases (item, app, price), decisions. Never include passwords, codes, card or account numbers. Empty list if nothing is worth keeping.''';

class AgentRun {
  AgentRun(this.id, this.conversationId);

  final String id;
  final String conversationId;
  final StreamController<SseEvent> _events = StreamController<SseEvent>();
  bool cancelled = false;

  /// Last "yes" on screen; one confirmation covers one irreversible service step.
  DateTime? confirmedAt;

  Stream<SseEvent> get events => _events.stream;

  void emit(String event, Map<String, dynamic> data) {
    if (!_events.isClosed) _events.add(SseEvent(event, data));
  }

  Future<void> close() => _events.close();
}

/// The agent loop, on the phone: model ⇄ tools until the model answers, streaming every step to the chat. Same
/// behaviour as the server runtime it replaces (backend/app/personal/agent.py), with no backend.
class AgentRuntime {
  AgentRuntime(this.ref);

  final Ref ref;
  AgentRun? _active;
  final Set<String> _chaptering = {};

  bool get running => _active != null;

  /// Starts a run; a new message interrupts the running one (FR-8.3).
  AgentRun start(String conversationId, {required String text, List<PickedImage> images = const [], String modality = 'text'}) {
    _active?.cancelled = true;
    final run = AgentRun(newId(), conversationId);
    _active = run;
    unawaited(_execute(run, text, images, modality));
    return run;
  }

  void cancel() => _active?.cancelled = true;

  // ------------------------------------------------------------------------------------------- loop
  Future<void> _execute(AgentRun run, String text, List<PickedImage> images, String modality) async {
    final chats = ref.read(chatRepoProvider);
    final cid = run.conversationId;
    try {
      final (clean, removed) = redact(text.trim());
      final attachments = <Map<String, dynamic>>[];
      for (final img in images) {
        final name = '${newId()}.${img.mime == 'image/png' ? 'png' : 'jpg'}';
        final f = File('${ref.read(dbProvider).root.path}/attachments/$name');
        await f.create(recursive: true);
        await f.writeAsBytes(img.bytes);
        attachments.add({'type': 'image', 'mime': img.mime, 'name': name, 'path': f.path, 'size': img.bytes.length});
      }
      final userMsg = await chats.addMessage(cid, {
        'role': 'user',
        'content': clean,
        'modality': images.isEmpty ? modality : 'image',
        'attachments': attachments,
      });
      final conv = await chats.conversation(cid);
      if (conv != null && conv['title'] == 'New conversation' && clean.isNotEmpty) {
        await chats.update(cid, {'title': clean.replaceAll(RegExp(r'\s+'), ' ').substring(0, clean.length.clamp(0, 60))});
      }
      run.emit('user_message', userMsg);
      if (removed.isNotEmpty) {
        run.emit('notice', {
          'kind': 'sensitive_removed',
          'message': 'I removed sensitive details from your message — card numbers, codes and passwords are never '
              "stored or sent to the model. When a payment needs a card, I'll open the secure card entry.",
        });
      }
      run.emit('run.started', {'run_id': run.id, 'conversation_id': cid});
      final llm = await ref.read(llmFactoryProvider)();
      if (llm == null) throw LlmError('No model provider yet — add one in Settings → Model providers.');
      var messages = await _buildMessages(cid, '${userMsg['id']}', clean, images);
      var finished = false;
      for (var step = 0; step < kMaxAgentSteps && !run.cancelled; step++) {
        ChatResult result;
        Future<ChatResult> call(List<Map<String, dynamic>> msgs) => llm.stream(msgs,
            tools: toolSpecs,
            onToken: (t) => run.emit('token', {'text': t}),
            onReasoning: (_) => run.emit('thinking', const {}),
            cancelled: () => run.cancelled);
        try {
          result = await call(messages);
        } on LlmError catch (e) {
          if (step != 0 || images.isEmpty || (e.status != 400 && e.status != 422)) rethrow;
          messages = _withoutImages(messages); // model can't see images: retry text-only
          result = await call(messages);
        }
        final content = result.content.trim();
        if (result.toolCalls.isEmpty || run.cancelled) {
          if (content.isNotEmpty) {
            run.emit('message', await chats.addMessage(cid, {'role': 'assistant', 'content': content, 'run_id': run.id}));
          }
          finished = true;
          break;
        }
        final saved = await chats.addMessage(cid, {
          'role': 'assistant',
          'content': content,
          'run_id': run.id,
          'tool_calls': [for (final c in result.toolCalls) {'id': c.id, 'name': c.name, 'arguments': scrub(c.arguments)}],
        });
        if (content.isNotEmpty) run.emit('message', saved);
        messages.add(result.assistantMessage());
        for (final c in result.toolCalls) {
          final out = await _runTool(run, c.id, c.name, c.arguments);
          final clipped = _clip(out);
          await chats.addMessage(cid, {'role': 'tool', 'content': clipped, 'tool_call_id': c.id, 'name': c.name, 'run_id': run.id});
          messages.add({'role': 'tool', 'tool_call_id': c.id, 'name': c.name, 'content': clipped});
          if (run.cancelled) break;
        }
      }
      if (!finished && !run.cancelled) {
        run.emit('message', await chats.addMessage(cid, {
          'role': 'assistant',
          'content': "I've taken quite a few steps on this — tell me if you want me to keep going.",
          'run_id': run.id,
        }));
      }
      run.emit('run.completed', {'run_id': run.id, 'stopped': run.cancelled});
      unawaited(maybeChapterize(cid));
    } catch (e) {
      run.emit('error', {'message': e is LlmError ? e.message : 'The agent hit an error: $e'});
    } finally {
      if (_active == run) _active = null;
      await run.close();
    }
  }

  static String _clip(Map<String, dynamic> value) {
    final text = jsonEncode(value);
    return text.length <= 12000 ? text : '${text.substring(0, 12000)}…[truncated ${text.length - 12000} chars]';
  }

  static List<Map<String, dynamic>> _withoutImages(List<Map<String, dynamic>> messages) => [
        for (final m in messages)
          if (m['content'] is List)
            {
              ...m,
              'content': '${(m['content'] as List).where((p) => p['type'] == 'text').map((p) => p['text']).join(' ')}\n'
                  "[The user attached an image, but this model can't see images.]",
            }
          else
            m,
      ];

  // ------------------------------------------------------------------------------------------ prompt
  Future<List<Map<String, dynamic>>> _buildMessages(
      String cid, String currentId, String text, List<PickedImage> images) async {
    final profile = ref.read(profileProvider);
    final catalog = ref.read(catalogProvider);
    final cat = catalog.catalog;
    final tz = profile.timezone ?? 'UTC';
    final now = DateTime.now();
    final apps = cat == null
        ? '(region not chosen yet)'
        : catalog.connectedApps.isEmpty
            ? '(none connected — suggest the Apps tab; list_apps shows what is available)'
            : catalog.connectedApps.map((a) {
                final st = catalog.connection(a.id);
                return '- ${a.id}: ${a.name} (${a.kind}) · mode ${a.mode} · web support ${a.confidence} · links: '
                    '${a.links.keys.join(', ')}${st?.needsSignIn == true ? ' · NEEDS SIGN-IN' : ''}';
              }).join('\n');
    final toc = await ref.read(palaceProvider).toc(limit: 12);
    final meeting = ref.read(meetingProvider).active;
    final system = _systemPrompt
        .replaceAll('{user}', profile.name.isEmpty ? 'the user' : profile.name)
        .replaceAll('{now}', '${_weekday(now)} ${now.toString().substring(0, 16)}')
        .replaceAll('{tz}', tz)
        .replaceAll('{region_name}', regionNames[profile.region] ?? 'not set')
        .replaceAll('{region}', profile.region ?? '-')
        .replaceAll('{currency}', cat?.currency ?? '-')
        .replaceAll('{apps}', apps)
        .replaceAll('{services}', await ref.read(servicesProvider).promptBlock(profile.region))
        .replaceAll('{card_prompt}', _cardPrompt)
        .replaceAll('{toc}', toc.isEmpty ? '(nothing yet)' : toc.map((c) => '- [${c['id']}] ${'${c['created_at']}'.substring(0, 10)} · ${c['heading']}').join('\n'))
        .replaceAll('{skills}', ref.read(skillsProvider).promptIndex())
        .replaceAll('{meeting}', meeting == null ? '' : '\n## Listening now\nMeeting "${meeting.title}" — ${meeting.status}, '
            '${meeting.segments.length} transcript lines. Use meeting_notes for details.');
    final history = <Map<String, dynamic>>[];
    final rows = (await ref.read(chatRepoProvider).messages(cid))
        .where((m) => (m['role'] == 'user' || m['role'] == 'assistant') && m['id'] != currentId)
        .toList();
    for (final m in rows.skip((rows.length - kHistoryMessages).clamp(0, rows.length))) {
      var t = '${m['content'] ?? ''}';
      if (m['role'] == 'user' && (m['attachments'] as List? ?? const []).isNotEmpty) {
        t = '$t\n[${(m['attachments'] as List).length} image(s) attached earlier]'.trim();
      }
      if (t.trim().isEmpty) continue;
      if (history.isNotEmpty && history.last['role'] == m['role']) {
        history.last['content'] = '${history.last['content']}\n\n$t';
      } else {
        history.add({'role': m['role'], 'content': t});
      }
    }
    if (history.isNotEmpty && history.first['role'] == 'assistant') {
      history.insert(0, {'role': 'user', 'content': '(earlier conversation)'});
    }
    if (history.isNotEmpty && history.last['role'] == 'user') history.add({'role': 'assistant', 'content': '(interrupted)'});
    final Object userContent = images.isEmpty
        ? (text.isEmpty ? '(no text)' : text)
        : [
            {'type': 'text', 'text': text.isEmpty ? "What's in this image?" : text},
            for (final img in images) {'type': 'image_url', 'image_url': {'url': 'data:${img.mime};base64,${base64Encode(img.bytes)}'}},
          ];
    return [
      {'role': 'system', 'content': system},
      ...history,
      {'role': 'user', 'content': userContent},
    ];
  }

  static String _weekday(DateTime d) => const ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'][d.weekday - 1];

  // ------------------------------------------------------------------------------------------- tools
  Future<Map<String, dynamic>> _runTool(AgentRun run, String id, String name, Map<String, dynamic> args) async {
    run.emit('tool_call', {'id': id, 'name': name, 'args': scrub(args), 'waits_for_user': userTools.contains(name)});
    Map<String, dynamic> result;
    try {
      result = await _dispatch(run, id, name, args);
    } on ServiceError catch (e) {
      result = {'error': e.message, if (e.reauth) 'reauth_required': true};
    } on WebError catch (e) {
      result = {'error': e.message};
    } on FormatException catch (e) {
      result = {'error': e.message};
    } catch (e) {
      result = {'error': '$name failed: $e'};
    }
    if (name == 'confirm_action' && result['confirmed'] == true) run.confirmedAt = DateTime.now();
    if (result['locked'] == true) {
      run.emit('lock.required', {'app_id': result['app_id'] ?? args['app_id'], 'event_id': result['lock_event_id'], 'host': result['host']});
      result = {
        'locked': true,
        'app_id': result['app_id'] ?? args['app_id'],
        'message': 'Credential Lock: this app needs the user to sign in. A sign-in screen you cannot see is open for '
            "them. Do not retry or try to sign in; tell the user and continue after they say they're signed in.",
      };
    }
    result = (scrub(result) as Map).cast<String, dynamic>();
    run.emit('tool_result', {'id': id, 'name': name, 'ok': result['error'] == null, 'summary': _summarise(name, result)});
    return result;
  }

  Future<Map<String, dynamic>> _dispatch(AgentRun run, String id, String name, Map<String, dynamic> args) async {
    final palace = ref.read(palaceProvider);
    String str(String k) => '${args[k] ?? ''}'.trim();
    switch (name) {
      case 'recall_memory':
        if (str('query').isEmpty) return {'error': 'query is required'};
        final days = (args['days_back'] as num?)?.toDouble();
        final hits = await palace.recall(str('query'),
            since: days == null ? null : DateTime.now().toUtc().subtract(Duration(minutes: (days * 1440).round())), limit: 8);
        return {'query': str('query'), 'matches': hits, if (hits.isEmpty) 'note': 'Nothing in memory matches.'};
      case 'read_chapter':
        return await palace.chapter(str('chapter_id')) ?? {'error': 'No such chapter.'};
      case 'remember':
        final (fact, kinds) = redact(str('fact'));
        if (fact.isEmpty) return {'error': 'fact is required'};
        if (kinds.isNotEmpty) return {'error': 'That contains sensitive data (codes, passwords or card details) — not stored.'};
        return {
          'saved': true,
          'node': await palace.remember(fact,
              entityType: str('entity_type').isEmpty ? 'fact' : str('entity_type'),
              subjects: [for (final s in (args['subjects'] as List? ?? const [])) '$s']),
        };
      case 'list_skills':
        return {'skills': ref.read(skillsProvider).list(category: str('category').isEmpty ? null : str('category'))};
      case 'use_skill':
        return ref.read(skillsProvider).use(str('slug')) ?? {'error': 'No skill "${str('slug')}" — call list_skills.'};
      case 'web_search':
        if (str('query').isEmpty) return {'error': 'query is required'};
        final results = await webSearch(str('query'));
        return {'query': str('query'), 'results': results, if (results.isEmpty) 'note': 'No results — try other words.'};
      case 'web_read':
        return webRead(str('url'));
      case 'calculate':
        final v = calculate(str('expression'));
        return {'expression': str('expression'), 'result': v == v.roundToDouble() && v.abs() < 1e15 ? v.toInt() : v};
      case 'save_note':
        final note = await ref.read(notesRepoProvider).save(redact(str('title')).$1, redact(str('content')).$1,
            id: str('id').isEmpty ? null : str('id'));
        return {'saved': true, 'id': note['id'], 'title': note['title']};
      case 'list_notes':
        final q = str('query').toLowerCase();
        final notes = await ref.read(notesRepoProvider).all();
        return {
          'notes': [
            for (final n in notes.where((n) => q.isEmpty || '${n['title']} ${n['content']}'.toLowerCase().contains(q)).take(30))
              {'id': n['id'], 'title': n['title'], 'updated_at': n['updated_at'], 'preview': '${n['content']}'.length > 120 ? '${'${n['content']}'.substring(0, 120)}…' : n['content']},
          ],
        };
      case 'read_note':
        return await ref.read(notesRepoProvider).get(str('note')) ?? {'error': 'No note "${str('note')}".'};
      case 'start_meeting_listener':
        return ref.read(meetingProvider).startFromAgent(str('title'));
      case 'meeting_notes':
        return ref.read(meetingProvider).notesForAgent();
      case 'stop_meeting_listener':
        return ref.read(meetingProvider).stopFromAgent();
      case 'list_apps':
        final cat = ref.read(catalogProvider);
        if (cat.catalog == null) return {'error': "The user hasn't chosen a region yet."};
        return {
          'region': cat.catalog!.region,
          'apps': [
            for (final a in cat.catalog!.apps)
              {
                'id': a.id,
                'name': a.name,
                'kind': a.kind,
                'connected': cat.connection(a.id) != null,
                'mode': a.mode,
                'confidence': a.confidence,
                'notes': a.notes.length > 200 ? a.notes.substring(0, 200) : a.notes,
                'links': {for (final e in a.links.entries) e.key: {'params': e.value.params, 'verified': e.value.verified}},
              },
          ],
        };
      case 'list_service_tools':
        return ref.read(servicesProvider).describeTools(str('service'));
      case 'call_service':
        var arguments = args['arguments'] ?? {};
        if (arguments is String) arguments = parseJsonLoose(arguments);
        if (arguments is! Map) return {'error': 'arguments must be a JSON object'};
        final recent = run.confirmedAt != null && DateTime.now().difference(run.confirmedAt!) < const Duration(minutes: 3);
        final out = await ref.read(servicesProvider).callTool(
          str('service'),
          str('tool'),
          arguments.cast<String, dynamic>(),
          recentlyConfirmed: recent,
          confirm: (summary, appId) async {
            run.emit('tool_call', {'id': '$id-confirm', 'name': 'confirm_action', 'args': {'summary': summary}, 'waits_for_user': true});
            final ok = await confirmAction('Confirm', summary);
            run.emit('tool_result', {'id': '$id-confirm', 'name': 'confirm_action', 'ok': true, 'summary': ok ? 'confirmed' : 'declined'});
            return ok;
          },
        );
        if (out['irreversible'] == true && out['declined'] != true) run.confirmedAt = null;
        return out;
      default:
        return ref.read(deviceToolsProvider).execute(name, args);
    }
  }

  static String _summarise(String name, Map<String, dynamic> r) {
    if (r['error'] != null) {
      final e = '${r['error']}';
      return 'error: ${e.length > 140 ? e.substring(0, 140) : e}';
    }
    if (r['locked'] == true) return 'locked — waiting for you to sign in';
    return switch (name) {
      'confirm_action' => r['confirmed'] == true ? 'confirmed' : 'declined',
      'call_service' => r['declined'] == true ? 'declined by you' : '${r['tool']} done',
      'list_service_tools' => '${(r['tools'] as List?)?.length ?? 0} tools',
      'open_payment_link' || 'handoff_payment' => 'payment ${r['outcome'] ?? 'handed to you'}',
      'recall_memory' => '${(r['matches'] as List?)?.length ?? 0} memories',
      'web_search' => '${(r['results'] as List?)?.length ?? 0} results',
      'web_read' => '${r['title'] ?? ''}'.isEmpty ? 'read' : '${r['title']}',
      'calculate' => '= ${r['result']}',
      'save_note' => 'saved "${r['title']}"',
      'use_skill' => '${r['skill'] ?? r['specialist'] ?? 'loaded'}',
      'start_meeting_listener' => r['listening'] == true ? 'listening' : 'not started',
      'stop_meeting_listener' => 'minutes saved',
      _ => r['title'] != null || r['host'] != null ? '${r['title'] ?? ''} ${r['host'] ?? ''}'.trim() : 'ok',
    };
  }

  // ------------------------------------------------------------------------------------ memory chapters
  /// Folds un-filed messages into a memory chapter (every [kChapterEvery] messages, or on [force]).
  Future<Map<String, dynamic>?> maybeChapterize(String cid, {bool force = false}) async {
    if (!_chaptering.add(cid)) return null;
    try {
      final chats = ref.read(chatRepoProvider);
      final conv = await chats.conversation(cid);
      if (conv == null) return null;
      final until = conv['chaptered_until'] as int? ?? 0;
      final rows = (await chats.messages(cid))
          .where((m) => (m['seq'] as int) > until && (m['role'] == 'user' || m['role'] == 'assistant') && '${m['content']}'.trim().isNotEmpty)
          .toList();
      if (rows.length < (force ? 2 : kChapterEvery)) return null;
      final llm = await ref.read(llmFactoryProvider)();
      if (llm == null) return null;
      final transcript = rows.map((m) => '${'${m['role']}'.toUpperCase()} (${'${m['created_at']}'.substring(0, 16)}): '
          '${redact('${m['content']}').$1.substring(0, '${m['content']}'.length.clamp(0, 1500))}').join('\n');
      final data = await llm.json([
        {'role': 'system', 'content': _chapterPrompt},
        {'role': 'user', 'content': 'Conversation: ${conv['title']}\n\n${transcript.length > 14000 ? transcript.substring(transcript.length - 14000) : transcript}'},
      ]);
      final first = '${rows.firstWhere((m) => m['role'] == 'user', orElse: () => rows.first)['content']}'.split('\n').first;
      final heading = '${data['heading'] ?? ''}'.trim().isEmpty ? first : '${data['heading']}'.trim();
      final facts = <Map<String, dynamic>>[
        for (final f in (data['facts'] as List? ?? const []))
          if (f is Map && '${f['content'] ?? ''}'.trim().isNotEmpty && redact('${f['content']}').$2.isEmpty)
            f.cast<String, dynamic>(),
      ];
      final chapter = await ref.read(palaceProvider).addChapter(
            conversationId: cid,
            conversationTitle: '${conv['title']}',
            heading: heading.length > 120 ? heading.substring(0, 120) : heading,
            summary: '${data['summary'] ?? ''}'.trim(),
            facts: facts,
          );
      await chats.update(cid, {
        'chaptered_until': rows.last['seq'],
        if (conv['title'] == 'New conversation') 'title': heading,
      });
      return chapter;
    } catch (_) {
      return null; // offline or model error: try again later
    } finally {
      _chaptering.remove(cid);
    }
  }
}
