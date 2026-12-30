import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';

import '../core/config.dart';
import '../data/local_db.dart';
import '../llm/client.dart';
import '../memory/palace.dart';
import '../security/redact.dart';
import 'transcriber.dart';

typedef LlmFactory = Future<LlmClient?> Function();

Map<String, dynamic> emptyNotes() => {
      'summary': '',
      'key_points': <dynamic>[],
      'decisions': <dynamic>[],
      'action_items': <dynamic>[],
      'questions_for_user': <dynamic>[],
      'people': <dynamic>[],
    };

const _liveNotesPrompt = '''You are {user}'s note-taker. You are listening to a meeting through {user}'s phone. You get
the current notes and the newest transcript lines (speech-to-text: may contain recognition errors; speakers are not
labelled). Return the UPDATED notes as JSON with exactly these keys:
- summary: the meeting so far in at most 4 sentences
- key_points: short strings
- decisions: short strings
- action_items: [{"owner": "...", "item": "...", "due": "..."}] (owner "?" if unknown, due "" if none)
- questions_for_user: things someone asked {user}, or that need {user}'s input
- people: [{"name": "...", "context": "..."}] for people named
Merge with the current notes, keep entries short, drop duplicates, never invent facts, and never copy passwords, codes or
card numbers.''';

/// One meeting the agent is listening to. The transcript is checked every [tickMs] (300 ms): as soon as there is
/// new text and the previous update has finished, the new lines go to the model for live notes — capped at
/// [maxPerMinute] requests a minute, because providers rate-limit per minute. Without a connection the text queues
/// up and is sent when the network is back; the speech recognizer itself runs on the phone.
class MeetingSession extends ChangeNotifier {
  MeetingSession({
    required this.id,
    required this.title,
    required this.userName,
    required this.llm,
    required this.transcriber,
    this.onChanged,
    this.tickMs = kMeetingTickMs,
    this.maxPerMinute = kMeetingMaxRequestsPerMinute,
    DateTime? startedAt,
  }) : startedAt = startedAt ?? DateTime.now();

  final String id;
  String title;
  final String userName;
  final LlmFactory llm;
  final MeetingTranscriber transcriber;
  final Future<void> Function(MeetingSession)? onChanged;
  final int tickMs;
  final int maxPerMinute;
  final DateTime startedAt;
  DateTime? endedAt;

  final List<Map<String, dynamic>> segments = [];
  String partial = '';
  Map<String, dynamic> notes = emptyNotes();
  String status = 'idle'; // idle | listening | paused | stopping | stopped
  String? lastError;
  String? info;
  bool updating = false;
  int sentUpTo = 0;
  int updates = 0;
  DateTime? _backoffUntil;
  Duration _backoff = const Duration(seconds: 5);
  final List<DateTime> _requests = [];
  Timer? _tick;
  StreamSubscription<TranscriptEvent>? _sub;

  int get pendingSegments => segments.length - sentUpTo;
  bool get queuedOffline => _backoffUntil != null && pendingSegments > 0;

  String transcriptText({int? last}) {
    final items = last == null || segments.length <= last ? segments : segments.sublist(segments.length - last);
    return items.map((s) => '[${'${s['t']}'.substring(11, 19)}] ${s['text']}').join('\n');
  }

  Future<bool> start() async {
    _sub = transcriber.events.listen(_onTranscript);
    if (!await transcriber.start()) {
      status = 'stopped';
      notifyListeners();
      return false;
    }
    status = 'listening';
    _tick = Timer.periodic(Duration(milliseconds: tickMs), (_) => onTick());
    notifyListeners();
    return true;
  }

  void _onTranscript(TranscriptEvent e) {
    switch (e.kind) {
      case 'partial':
        partial = e.text;
      case 'final':
        final (clean, _) = redact(e.text);
        segments.add({'t': DateTime.now().toIso8601String(), 'text': clean});
        partial = '';
      case 'status':
        info = e.text;
      case 'error':
        lastError = e.text;
    }
    notifyListeners();
  }

  /// Runs every [tickMs]: dispatch new transcript text when the model is free and the minute budget allows.
  @visibleForTesting
  Future<void> onTick() async {
    if (updating || pendingSegments <= 0 || (status != 'listening' && status != 'paused')) return;
    final now = DateTime.now();
    if (_backoffUntil != null && now.isBefore(_backoffUntil!)) return;
    _requests.removeWhere((t) => now.difference(t) > const Duration(minutes: 1));
    if (_requests.length >= maxPerMinute) return;
    _requests.add(now);
    await _update();
  }

  Future<void> _update({bool finalPass = false}) async {
    updating = true;
    notifyListeners();
    final end = segments.length;
    try {
      final client = await llm();
      if (client == null) throw LlmError('No model provider is set up.');
      final fresh = segments.sublist(sentUpTo, end).map((s) => s['text']).join('\n');
      final context = sentUpTo > 0
          ? segments.sublist((sentUpTo - 6).clamp(0, sentUpTo), sentUpTo).map((s) => s['text']).join('\n')
          : '';
      final result = await client.json([
        {'role': 'system', 'content': _liveNotesPrompt.replaceAll('{user}', userName)},
        {
          'role': 'user',
          'content': finalPass
              ? 'The meeting "$title" has ended. Produce the final notes from the current notes and the full '
                  'transcript.\n\nCURRENT NOTES:\n${jsonEncode(notes)}\n\nTRANSCRIPT:\n${_tail(transcriptText(), 12000)}'
              : 'Meeting: "$title"\n\nCURRENT NOTES:\n${jsonEncode(notes)}\n\nEARLIER LINES (context):\n$context'
                  '\n\nNEW LINES:\n$fresh',
        },
      ], maxTokens: 1000);
      if (result.isNotEmpty) notes = _merge(result);
      sentUpTo = end;
      updates++;
      lastError = null;
      _backoffUntil = null;
      _backoff = const Duration(seconds: 5);
    } catch (e) {
      // offline or rate-limited: keep the text queued and retry later with growing back-off
      lastError = e is LlmError ? e.message : 'Notes paused: $e';
      _backoffUntil = DateTime.now().add(_backoff);
      _backoff = Duration(seconds: (_backoff.inSeconds * 2).clamp(5, 60));
    } finally {
      updating = false;
      notifyListeners();
      await onChanged?.call(this);
    }
  }

  static String _tail(String s, int n) => s.length <= n ? s : '…${s.substring(s.length - n)}';

  Map<String, dynamic> _merge(Map<String, dynamic> r) {
    List<dynamic> list(String k, int max) => ((r[k] is List ? r[k] as List : notes[k] as List)).take(max).toList();
    return {
      'summary': redact('${r['summary'] ?? notes['summary']}').$1,
      'key_points': list('key_points', 15),
      'decisions': list('decisions', 15),
      'action_items': list('action_items', 25),
      'questions_for_user': list('questions_for_user', 10),
      'people': list('people', 20),
    };
  }

  void pause() {
    if (status != 'listening') return;
    status = 'paused';
    transcriber.stop();
    notifyListeners();
  }

  Future<void> resume() async {
    if (status != 'paused') return;
    if (await transcriber.start()) status = 'listening';
    notifyListeners();
  }

  /// Stops listening, flushes queued text and writes the final notes.
  Future<void> stop() async {
    if (status == 'stopped' || status == 'stopping') return;
    status = 'stopping';
    notifyListeners();
    _tick?.cancel();
    await transcriber.stop();
    await _sub?.cancel();
    if (segments.isNotEmpty) {
      for (var i = 0; i < 3 && updating; i++) {
        await Future<void>.delayed(const Duration(seconds: 1));
      }
      await _update(finalPass: true);
    }
    endedAt = DateTime.now();
    status = 'stopped';
    notifyListeners();
    await onChanged?.call(this);
  }

  Map<String, dynamic> toJson() => {
        'id': id,
        'title': title,
        'started_at': startedAt.toUtc().toIso8601String(),
        'ended_at': endedAt?.toUtc().toIso8601String(),
        'status': status,
        'segments': segments,
        'notes': notes,
        'updates': updates,
      };

  /// What the agent sees when asked about the meeting.
  Map<String, dynamic> snapshot({int lastLines = 40}) => {
        'meeting_id': id,
        'title': title,
        'status': status,
        'listening_for': '${DateTime.now().difference(startedAt).inMinutes} min',
        'notes': notes,
        'recent_transcript': transcriptText(last: lastLines),
        'live_partial': partial,
        if (pendingSegments > 0) 'not_yet_in_notes': '$pendingSegments new lines',
        if (lastError != null) 'notes_status': lastError,
      };

  @override
  void dispose() {
    _tick?.cancel();
    _sub?.cancel();
    super.dispose();
  }
}

/// Minutes in Markdown (saved as a note when a meeting ends).
String minutesMarkdown(String title, DateTime started, DateTime? ended, Map<String, dynamic> notes) {
  final b = StringBuffer('# $title\n\n')
    ..writeln('${started.toLocal().toString().substring(0, 16)}'
        '${ended == null ? '' : ' – ${ended.toLocal().toString().substring(11, 16)}'}\n');
  if ('${notes['summary']}'.isNotEmpty) b.writeln('## Summary\n${notes['summary']}\n');
  void section(String heading, String key, String Function(dynamic) fmt) {
    final items = notes[key] as List? ?? const [];
    if (items.isEmpty) return;
    b.writeln('## $heading');
    for (final i in items) {
      b.writeln('- ${fmt(i)}');
    }
    b.writeln();
  }

  section('Decisions', 'decisions', (d) => '$d');
  section('Action items', 'action_items',
      (a) => a is Map ? '**${a['owner'] ?? '?'}** — ${a['item']}${'${a['due'] ?? ''}'.isEmpty ? '' : ' (due ${a['due']})'}' : '$a');
  section('Key points', 'key_points', (k) => '$k');
  section('Questions for you', 'questions_for_user', (q) => '$q');
  section('People', 'people', (p) => p is Map ? '${p['name']} — ${p['context'] ?? ''}' : '$p');
  return b.toString();
}

/// Files a finished meeting into the memory palace (decisions, action items and people become facts).
Future<Map<String, dynamic>> fileMeetingInMemory(MemoryPalace palace, String meetingId, String title,
    Map<String, dynamic> notes) {
  final facts = <Map<String, dynamic>>[
    for (final d in (notes['decisions'] as List? ?? const []))
      {'entity_type': 'event', 'content': 'Decided in "$title": $d', 'subjects': [title]},
    for (final a in (notes['action_items'] as List? ?? const []))
      if (a is Map)
        {
          'entity_type': 'plan',
          'content': 'Action from "$title": ${a['owner'] ?? '?'} — ${a['item']}${'${a['due'] ?? ''}'.isEmpty ? '' : ' (due ${a['due']})'}',
          'subjects': [title, if (a['owner'] != null && a['owner'] != '?') '${a['owner']}'],
        },
    for (final p in (notes['people'] as List? ?? const []))
      if (p is Map && p['name'] != null)
        {'entity_type': 'person', 'content': '${p['name']} (in "$title"): ${p['context'] ?? ''}', 'subjects': ['${p['name']}']},
  ];
  return palace.addChapter(
    conversationId: 'meeting:$meetingId',
    conversationTitle: title,
    heading: 'Meeting: $title',
    summary: '${notes['summary'] ?? ''}',
    facts: facts.map((f) => {...f, 'content': redact('${f['content']}').$1}).toList(),
    source: 'meeting',
  );
}

String meetingId() => newId();
