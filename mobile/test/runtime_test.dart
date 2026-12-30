import 'dart:convert';
import 'dart:io';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:rin/agent/skills.dart';
import 'package:rin/core/storage.dart';
import 'package:rin/data/local_db.dart';
import 'package:rin/llm/client.dart';
import 'package:rin/llm/providers.dart';
import 'package:rin/state/providers.dart';
import 'package:shared_preferences/shared_preferences.dart';

String sse(List<Map<String, dynamic>> deltas) =>
    '${deltas.map((d) => 'data: ${jsonEncode({'choices': [{'index': 0, 'delta': d}]})}\n\n').join()}data: [DONE]\n\n';

Map<String, dynamic> toolCall(int i, String id, String name, Map<String, dynamic> args) => {
      'tool_calls': [
        {'index': i, 'id': id, 'function': {'name': name, 'arguments': jsonEncode(args)}},
      ],
    };

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('a full agent turn runs on the phone: tools, memory, notes, persistence', () async {
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
    final store = await Store.open();
    await store.writeJson('profile', {'name': 'Asha', 'region': 'IN'});
    final dir = await Directory.systemTemp.createTemp('pa-run');
    final requests = <Map<String, dynamic>>[];
    final turns = [
      sse([
        {'content': 'On it. '},
        toolCall(0, 'c1', 'remember', {'fact': "Asha's gym is Cult HSR", 'subjects': ['gym'], 'entity_type': 'place'}),
        toolCall(1, 'c2', 'calculate', {'expression': '349 * 2 + 40'}),
      ]),
      sse([toolCall(0, 'c3', 'save_note', {'title': 'Order plan', 'content': '- 2 × biryani = ₹738'})]),
      sse([{'content': 'Saved your gym and the plan: ₹738 total.'}]),
    ];
    final llm = LlmClient(
      provider: ProviderConfig(id: 'p', name: 'NVIDIA', kind: 'nvidia', baseUrl: 'https://x/v1', model: 'nemotron'),
      apiKey: 'k',
      httpClient: MockClient.streaming((req, body) async {
        requests.add(jsonDecode(await body.bytesToString()) as Map<String, dynamic>);
        return http.StreamedResponse(Stream.value(utf8.encode(turns[requests.length - 1])), 200);
      }),
    );
    final container = ProviderContainer(overrides: [
      storeProvider.overrideWithValue(store),
      dbProvider.overrideWithValue(await LocalDb.open(dir: dir)),
      skillsProvider.overrideWithValue(await SkillLibrary.load()),
      llmFactoryProvider.overrideWithValue(() async => llm),
    ]);
    try {
      container.read(profileProvider);
      while (!container.read(profileProvider).loaded) {
        await Future<void>.delayed(const Duration(milliseconds: 5));
      }
      await container.read(catalogProvider.notifier).load();
      final cid = '${(await container.read(chatRepoProvider).create())['id']}';
      final run = container.read(runtimeProvider).start(cid, text: 'remember my gym is Cult HSR; card 4111 1111 1111 1111');
      final events = await run.events.toList();
      final kinds = events.map((e) => e.event).toList();
      expect(kinds.first, 'user_message');
      expect(kinds, containsAllInOrder(['run.started', 'tool_call', 'tool_result', 'message', 'run.completed']));
      expect(events.where((e) => e.event == 'tool_result').map((e) => e.data['summary']),
          ['ok', '= 738', 'saved "Order plan"']);

      // the model never saw the card number; it saw the region, Ren's skills and the tool results
      final firstPrompt = jsonEncode(requests.first['messages']);
      expect(firstPrompt, isNot(contains('4111')));
      expect(firstPrompt, contains('India'));
      expect(firstPrompt, contains('research-company'));
      expect((requests.first['tools'] as List).length, greaterThan(25));
      final secondTurn = requests[1]['messages'] as List;
      expect(secondTurn.where((m) => m['role'] == 'tool').map((m) => m['name']), ['remember', 'calculate']);

      final hits = await container.read(palaceProvider).recall('gym');
      expect(hits.single['node']['content'], "Asha's gym is Cult HSR");
      expect((await container.read(notesRepoProvider).get('Order plan'))!['content'], contains('₹738'));
      final msgs = await container.read(chatRepoProvider).messages(cid);
      expect(msgs.map((m) => m['role']), ['user', 'assistant', 'tool', 'tool', 'assistant', 'tool', 'assistant']);
      expect(msgs.first['content'], contains('[card number removed]'));
      expect(msgs.last['content'], 'Saved your gym and the plan: ₹738 total.');
      final conv = await container.read(chatRepoProvider).conversation(cid);
      expect(conv!['title'], startsWith('remember my gym'));
    } finally {
      container.dispose();
      await dir.delete(recursive: true);
    }
  });
}
