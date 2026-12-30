import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/app_context.dart';
import '../core/config.dart';
import '../services/background.dart';
import '../state/providers.dart';
import 'meeting.dart';
import 'transcriber.dart';

/// Owns the meeting being listened to: consent, the transcriber, the foreground service that keeps listening alive
/// with the screen off (Android), saving transcript + notes on the phone, and filing the minutes when it ends.
class MeetingController extends ChangeNotifier {
  MeetingController(this.ref);

  final Ref ref;
  MeetingSession? active;
  Map<String, dynamic>? lastFinished;
  static const _screen = MethodChannel('pa/secure_window');

  bool get listening => active != null && (active!.status == 'listening' || active!.status == 'paused');

  /// Recording other people needs their knowledge: ask once, and remind the user every time it starts.
  Future<bool> _consent() async {
    final store = ref.read(storeProvider);
    if (store.getBool('meeting.consent')) return true;
    final ctx = navigatorKey.currentContext;
    if (ctx == null || !ctx.mounted) return false;
    final ok = await showDialog<bool>(
      context: ctx,
      builder: (c) => AlertDialog(
        icon: const Icon(Icons.hearing),
        title: const Text('Listen to meetings?'),
        content: const Text(
          'Rin will turn speech into text on this phone and send the text (never audio) to your model '
          'provider to take notes. Tell the people in the meeting that you are taking AI notes — in many places '
          'recording others needs their consent. A red banner shows whenever it is listening, and you can stop at '
          'any time.',
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Not now')),
          FilledButton(onPressed: () => Navigator.pop(c, true), child: const Text('I understand')),
        ],
      ),
    );
    if (ok == true) await store.setBool('meeting.consent', true);
    return ok == true;
  }

  Future<String?> start(String title) async {
    if (listening) return 'Already listening to "${active!.title}".';
    if (!await _consent()) return 'You did not allow meeting listening.';
    final profile = ref.read(profileProvider);
    final meetingSettings = profile.section('meeting');
    final session = MeetingSession(
      id: meetingId(),
      title: title.trim().isEmpty ? 'Meeting ${DateTime.now().toString().substring(0, 16)}' : title.trim(),
      userName: profile.name.isEmpty ? 'the user' : profile.name,
      llm: () => ref.read(llmFactoryProvider)(),
      transcriber: MeetingTranscriber(preferOffline: meetingSettings['prefer_offline'] != false),
      maxPerMinute: (meetingSettings['max_requests_per_minute'] as num?)?.toInt() ?? kMeetingMaxRequestsPerMinute,
      onChanged: _save,
    );
    session.addListener(notifyListeners);
    if (!await session.start()) {
      session.removeListener(notifyListeners);
      return session.lastError ?? 'The microphone could not start.';
    }
    active = session;
    await AgentForeground.start('Listening: ${session.title}', microphone: true);
    try {
      await _screen.invokeMethod('keepScreenOn', true);
    } catch (_) {}
    notifyListeners();
    return null;
  }

  DateTime _lastSave = DateTime.fromMillisecondsSinceEpoch(0);

  Future<void> _save(MeetingSession s) async {
    final now = DateTime.now();
    if (s.status != 'stopped' && now.difference(_lastSave) < const Duration(seconds: 10)) return;
    _lastSave = now;
    await ref.read(meetingRepoProvider).save(s.toJson());
  }

  /// Stops listening, writes final notes, saves minutes as a note and files the meeting into memory.
  Future<Map<String, dynamic>> stop() async {
    final s = active;
    if (s == null) return lastFinished ?? {'error': 'Not listening to a meeting.'};
    await s.stop();
    try {
      await _screen.invokeMethod('keepScreenOn', false);
    } catch (_) {}
    await AgentForeground.stop();
    Map<String, dynamic>? chapter;
    Map<String, dynamic>? note;
    if (s.segments.isNotEmpty) {
      note = await ref.read(notesRepoProvider).save('Minutes — ${s.title}', minutesMarkdown(s.title, s.startedAt, s.endedAt, s.notes));
      chapter = await fileMeetingInMemory(ref.read(palaceProvider), s.id, s.title, s.notes);
    }
    final json = {...s.toJson(), 'chapter_id': chapter?['id'], 'note_id': note?['id']};
    await ref.read(meetingRepoProvider).save(json);
    s.removeListener(notifyListeners);
    active = null;
    lastFinished = {
      'meeting_id': s.id,
      'title': s.title,
      'notes': s.notes,
      'transcript_lines': s.segments.length,
      'minutes_note_id': note?['id'],
      'memory_chapter_id': chapter?['id'],
    };
    notifyListeners();
    return lastFinished!;
  }

  void pause() => active?.pause();
  Future<void> resume() async => active?.resume();

  // --------------------------------------------------------------------------------- agent tools
  Future<Map<String, dynamic>> startFromAgent(String title) async {
    final error = await start(title);
    if (error != null) return {'listening': false, 'error': error};
    final s = active!;
    return {
      'listening': true,
      'title': s.title,
      'speech_to_text': s.transcriber.onDevice ? 'on this phone (works offline when the phone supports it)' : 'phone recognizer',
      'note': 'Live notes update every few seconds. Use meeting_notes to answer questions about it, and '
          'stop_meeting_listener when it ends.',
    };
  }

  Future<Map<String, dynamic>> notesForAgent() async {
    if (active != null) return active!.snapshot();
    if (lastFinished != null) return {...lastFinished!, 'status': 'stopped'};
    final last = (await ref.read(meetingRepoProvider).all()).firstOrNull;
    if (last == null) return {'error': 'No meeting has been recorded yet.'};
    final full = await ref.read(meetingRepoProvider).get('${last['id']}');
    return {'title': full?['title'], 'status': full?['status'], 'notes': full?['notes'], 'started_at': full?['started_at']};
  }

  Future<Map<String, dynamic>> stopFromAgent() async {
    if (active == null) return {'error': 'Not listening to a meeting.'};
    return stop();
  }
}
