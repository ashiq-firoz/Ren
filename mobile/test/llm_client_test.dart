import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:rin/llm/client.dart';
import 'package:rin/llm/providers.dart';

String sse(List<Map<String, dynamic>> chunks) =>
    '${chunks.map((c) => 'data: ${jsonEncode(c)}\r\n\r\n').join()}data: [DONE]\r\n\r\n';

Map<String, dynamic> delta(Map<String, dynamic> d, {String? finish}) => {
      'choices': [
        {'index': 0, 'delta': d, 'finish_reason': ?finish},
      ],
    };

ProviderConfig nvidia({bool tools = true}) => ProviderConfig(
    id: 'p1', name: 'NVIDIA', kind: 'nvidia', baseUrl: 'https://integrate.api.nvidia.com/v1',
    model: 'nvidia/nemotron-3.5-super-vl-120b-a12b', supportsTools: tools);

void main() {
  test('streams content, reasoning and assembles split tool calls', () async {
    late Map<String, dynamic> sent;
    final client = LlmClient(
      provider: nvidia(),
      apiKey: 'nvapi-test',
      httpClient: MockClient.streaming((req, body) async {
        sent = jsonDecode(await body.bytesToString()) as Map<String, dynamic>;
        expect(req.headers['Authorization'], 'Bearer nvapi-test');
        return http.StreamedResponse(Stream.value(utf8.encode(sse([
          delta({'reasoning_content': 'The user wants a reminder.'}),
          delta({'content': 'Setting '}),
          delta({'content': 'it.'}),
          delta({
            'tool_calls': [
              {'index': 0, 'id': 'call_1', 'function': {'name': 'schedule_', 'arguments': '{"title": "Call'}},
            ],
          }),
          delta({
            'tool_calls': [
              {'index': 0, 'function': {'name': 'reminder', 'arguments': ' Mom"}'}},
            ],
          }, finish: 'tool_calls'),
        ]))), 200);
      }),
    );
    final tokens = <String>[];
    final thoughts = <String>[];
    final r = await client.stream([
      {'role': 'user', 'content': 'remind me to call mom'},
    ], tools: [
      {'type': 'function', 'function': {'name': 'schedule_reminder', 'parameters': {}}},
    ], onToken: tokens.add, onReasoning: thoughts.add);
    expect(tokens.join(), 'Setting it.');
    expect(thoughts.join(), contains('reminder'));
    expect(r.toolCalls.single.name, 'schedule_reminder');
    expect(r.toolCalls.single.arguments, {'title': 'Call Mom'});
    expect(sent['stream'], true);
    expect(sent['chat_template_kwargs'], {'enable_thinking': true}); // Nemotron thinks on agent turns
    expect(r.assistantMessage()['tool_calls'], isNotEmpty);
  });

  test('inline <think> blocks never reach the chat bubble', () async {
    final client = LlmClient(
      provider: ProviderConfig(id: 'o', name: 'Ollama', kind: 'ollama', baseUrl: 'http://x/v1', model: 'qwen3'),
      apiKey: null,
      httpClient: MockClient.streaming((req, body) async => http.StreamedResponse(
          Stream.value(utf8.encode(sse([
            delta({'content': '<thi'}),
            delta({'content': 'nk>hmm</think>Hel'}),
            delta({'content': 'lo'}),
          ]))),
          200)),
    );
    final tokens = <String>[];
    final r = await client.stream([{'role': 'user', 'content': 'hi'}], onToken: tokens.add);
    expect(tokens.join(), 'Hello');
    expect(r.reasoning, 'hmm');
  });

  test('prompted tool calls for models without native tool support', () async {
    late Map<String, dynamic> sent;
    final client = LlmClient(
      provider: nvidia(tools: false),
      apiKey: 'k',
      httpClient: MockClient.streaming((req, body) async {
        sent = jsonDecode(await body.bytesToString()) as Map<String, dynamic>;
        return http.StreamedResponse(
            Stream.value(utf8.encode(sse([
              delta({'content': 'Checking. <tool_call>{"name": "calculate", "arguments": {"expression": "2+2"}}</tool_call>'}),
            ]))),
            200);
      }),
    );
    final tokens = <String>[];
    final r = await client.stream([
      {'role': 'system', 'content': 'sys'},
      {'role': 'user', 'content': 'what is 2+2'},
      {'role': 'tool', 'name': 'x', 'tool_call_id': 'a', 'content': '{}'},
    ], tools: [
      {'type': 'function', 'function': {'name': 'calculate', 'description': 'math', 'parameters': {'properties': {}}}},
    ], onToken: tokens.add);
    expect(sent.containsKey('tools'), isFalse);
    expect((sent['messages'] as List).first['content'], contains('<tool_call>'));
    expect((sent['messages'] as List).last['role'], 'user'); // tool results folded into user turns
    expect(r.toolCalls.single.name, 'calculate');
    expect(r.content, 'Checking.');
    expect(tokens.join(), isNot(contains('tool_call')));
  });

  test('rate limits are retried, auth errors are reported', () async {
    var calls = 0;
    final client = LlmClient(
      provider: nvidia(),
      apiKey: 'k',
      httpClient: MockClient((req) async {
        calls++;
        if (calls == 1) return http.Response('slow down', 429, headers: {'retry-after': '1'});
        return http.Response(jsonEncode({'choices': [{'message': {'content': '{"ok": true}'}}]}), 200);
      }),
    );
    expect(await client.json([{'role': 'user', 'content': 'x'}]), {'ok': true});
    expect(calls, 2);
    final bad = LlmClient(
      provider: nvidia(),
      apiKey: 'wrong',
      httpClient: MockClient((req) async => http.Response('{"detail": "Unauthorized"}', 401)),
    );
    await expectLater(bad.listModels(), throwsA(isA<LlmError>().having((e) => e.unauthorized, 'unauthorized', true)));
  });

  test('loose JSON parsing and provider kinds', () {
    expect(parseJsonLoose('```json\n{"a": 1}\n```'), {'a': 1});
    expect(parseJsonLoose('Sure! {"heading": "x"} hope that helps'), {'heading': 'x'});
    expect(parseJsonLoose('nope'), isEmpty);
    expect(extractPromptedToolCalls('a <tool_call>{"name":"t","arguments":{"x":1}}</tool_call>').$2.single.$1, 't');
    expect(kindOf('nvidia').baseUrl, 'https://integrate.api.nvidia.com/v1');
    expect({for (final k in providerKinds) k.id}, containsAll(['nvidia', 'openai', 'openrouter', 'google', 'vllm', 'ollama', 'custom']));
  });
}
