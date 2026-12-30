import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:rin/data/local_db.dart';
import 'package:rin/llm/client.dart';
import 'package:rin/llm/providers.dart';
import 'package:rin/meeting/meeting.dart';
import 'package:rin/meeting/transcriber.dart';
import 'package:rin/memory/palace.dart';

class FakeTranscriber extends MeetingTranscriber {
  final StreamController<TranscriptEvent> ctrl = StreamController<TranscriptEvent>.broadcast();

  @override
  Stream<TranscriptEvent> get events => ctrl.stream;

  @override
  Future<bool> start() async => true;

  @override
  Future<void> stop() async {}

  @override
  bool get onDevice => true;

  void say(String text) => ctrl.add(TranscriptEvent.finalText(text));
}

void main() {
  test('300 ms ticks send new speech, respect the per-minute cap, queue offline and write final notes', () async {
    final prompts = <String>[];
    var offline = false;
    var calls = 0;
    final llm = LlmClient(
      provider: ProviderConfig(id: 'p', name: 'NVIDIA', kind: 'nvidia', baseUrl: 'https://x/v1', model: 'nemotron'),
      apiKey: 'k',
      httpClient: MockClient((req) async {
        if (offline) throw const SocketException('no network');
        calls++;
        final body = jsonDecode(req.body) as Map<String, dynamic>;
        expect(body['chat_template_kwargs'], {'enable_thinking': false}); // notes never wait on reasoning
        prompts.add('${(body['messages'] as List)[1]['content']}');
        final notes = {
          'summary': 'Launch moves to 5 Dec.',
          'key_points': ['QA needs a week'],
          'decisions': ['Launch on 5 Dec'],
          'action_items': [{'owner': 'Priya', 'item': 'Update the release plan', 'due': 'Friday'}],
          'questions_for_user': ['Can Asha approve the budget?'],
          'people': [{'name': 'Priya', 'context': 'release manager'}],
        };
        return http.Response(jsonEncode({'choices': [{'message': {'content': jsonEncode(notes)}}]}), 200);
      }),
    );
    final transcriber = FakeTranscriber();
    final session = MeetingSession(
      id: 'm1',
      title: 'Release sync',
      userName: 'Asha',
      llm: () async => llm,
      transcriber: transcriber,
      tickMs: 3600 * 1000, // ticks are driven by the test
      maxPerMinute: 2,
    );
    expect(await session.start(), isTrue);
    await session.onTick();
    expect(calls, 0); // nothing heard yet

    transcriber.say('Priya says QA needs another week so launch moves to December fifth');
    await Future<void>.delayed(Duration.zero);
    await session.onTick();
    expect(calls, 1);
    expect(prompts.last, contains('NEW LINES:\nPriya says QA'));
    expect(session.notes['decisions'], ['Launch on 5 Dec']);

    transcriber.say('Card 4111 1111 1111 1111 was mentioned');
    await Future<void>.delayed(Duration.zero);
    expect(session.segments.last['text'], isNot(contains('4111'))); // redacted before it is kept or sent
    await session.onTick();
    expect(calls, 2);

    transcriber.say('Asha please approve the budget');
    await Future<void>.delayed(Duration.zero);
    await session.onTick();
    expect(calls, 2); // capped at 2 requests a minute
    expect(session.pendingSegments, 1);

    // offline: the text stays queued with back-off
    final capped = MeetingSession(
        id: 'm2', title: 't', userName: 'Asha', llm: () async => llm, transcriber: FakeTranscriber(), tickMs: 3600 * 1000);
    await capped.start();
    (capped.transcriber as FakeTranscriber).say('hello');
    await Future<void>.delayed(Duration.zero);
    offline = true;
    await capped.onTick();
    expect(capped.pendingSegments, 1);
    expect(capped.queuedOffline, isTrue);
    expect(capped.lastError, contains("Can't reach"));
    await capped.onTick(); // still backing off: no request
    offline = false;

    await session.stop();
    expect(session.status, 'stopped');
    expect(prompts.last, contains('has ended'));
    expect(session.pendingSegments, 0);

    final md = minutesMarkdown(session.title, session.startedAt, session.endedAt, session.notes);
    expect(md, contains('## Action items'));
    expect(md, contains('**Priya** — Update the release plan (due Friday)'));

    final dir = await Directory.systemTemp.createTemp('pa-meeting');
    try {
      final palace = MemoryPalace(await LocalDb.open(dir: dir));
      final ch = await fileMeetingInMemory(palace, 'm1', session.title, session.notes);
      expect(ch['heading'], 'Meeting: Release sync');
      final hits = await palace.recall('what did Priya say about the release plan');
      expect(hits.first['node']['content'], contains('Priya'));
    } finally {
      await dir.delete(recursive: true);
    }
  });
}
