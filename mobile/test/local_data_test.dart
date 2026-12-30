import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:rin/agent/calc.dart';
import 'package:rin/agent/skills.dart';
import 'package:rin/agent/web_tools.dart';
import 'package:rin/data/catalog_loader.dart';
import 'package:rin/data/local_db.dart';
import 'package:rin/memory/palace.dart';
import 'package:rin/models/models.dart';
import 'package:rin/security/redact.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late Directory dir;
  late LocalDb db;

  setUp(() async {
    dir = await Directory.systemTemp.createTemp('pa-test');
    db = await LocalDb.open(dir: dir);
  });
  tearDown(() async => dir.delete(recursive: true));

  test('chats persist across reopen with ordered messages and counts', () async {
    final chats = ChatRepo(db);
    final c = await chats.create();
    await chats.addMessage('${c['id']}', {'role': 'user', 'content': 'hi'});
    await chats.addMessage('${c['id']}', {'role': 'tool', 'content': '{}'});
    await chats.addMessage('${c['id']}', {'role': 'assistant', 'content': 'hello'});
    final reopened = ChatRepo(await LocalDb.open(dir: dir));
    final msgs = await reopened.messages('${c['id']}');
    expect(msgs.map((m) => m['seq']), [1, 2, 3]);
    expect((await reopened.conversation('${c['id']}'))!['message_count'], 2); // tool messages don't count
    await reopened.delete('${c['id']}');
    expect(await reopened.conversations(), isEmpty);
  });

  test('memory palace recalls across conversations with RECALLED_FROM links', () async {
    final palace = MemoryPalace(db);
    await palace.addChapter(conversationId: 'c1', conversationTitle: 'Weekend', heading: 'Dinner plans with Rahul',
        summary: 'Planned dinner.', facts: [{'entity_type': 'plan', 'content': 'Dinner with Rahul on Saturday at 8', 'subjects': ['Rahul']}]);
    final ch = await palace.addChapter(conversationId: 'c2', conversationTitle: 'Catch-up', heading: "Rahul's new car",
        summary: 'Rahul talked about buying a car.', facts: [
      {'entity_type': 'event', 'content': 'Rahul told the user he bought a new Tata Nexon EV car', 'subjects': ['Rahul', 'Tata Nexon EV']},
      {'entity_type': 'preference', 'content': 'User prefers window seats', 'subjects': <String>[]},
    ]);
    final hits = await palace.recall('who told me about the new car a few days back?',
        since: DateTime.now().toUtc().subtract(const Duration(days: 7)));
    expect(hits.first['node']['content'], startsWith('Rahul told the user'));
    expect(hits.first['related'].first['content'], contains('Dinner with Rahul'));
    expect((await palace.toc()).map((c) => c['heading']), ["Rahul's new car", 'Dinner plans with Rahul']);
    final node = (await palace.chapter('${ch['id']}'))!['nodes'][1];
    expect((await palace.updateNode('${node['id']}', content: 'User prefers aisle seats'))!['content'], 'User prefers aisle seats');
    expect(await palace.deleteNode('${node['id']}'), isTrue);
    await palace.remember('Home is HSR Layout', entityType: 'place', subjects: ['home']);
    expect((await palace.export())['chapters'], hasLength(3));
    expect(await palace.deleteConversation('c1'), 1);
    expect(await palace.wipe(), 2);
    expect(await palace.toc(), isEmpty);
  });

  test('notes, audit and region revalidation', () async {
    final notes = NotesRepo(db);
    final n = await notes.save('Brief — Acme', '# Acme\n- point');
    await notes.save('Brief — Acme v2', 'updated', id: '${n['id']}');
    expect((await notes.get('acme'))!['content'], 'updated');
    final audit = AuditRepo(db);
    final id = await audit.lock('swiggy', 'reauth', 'www.swiggy.com', reason: 'login');
    await audit.resolveLock(id, 'completed');
    expect((await audit.locks()).first['resolution'], 'completed');
    await audit.payment('swiggy', 'upi', 'initiated', target: 'phonepe');
    expect((await audit.payments()).first['method'], 'upi');
    final conns = ConnectionRepo(db);
    await conns.connect('zomato', 'IN');
    await conns.connect('uber', 'IN');
    expect(await conns.revalidate('US', {'uber', 'amazon_us'}), ['zomato']);
    expect((await conns.all()).single['region'], 'US');
  });

  test("bundled catalog and Ren's skills load from assets", () async {
    final india = Catalog.fromJson(await CatalogLoader().region('IN'));
    for (final id in ['zomato', 'swiggy', 'makemytrip', 'uber', 'amazon_in', 'flipkart', 'blinkit']) {
      expect(india.app(id), isNotNull, reason: id);
    }
    expect(india.app('google_search')!.url, 'https://www.google.co.in');
    final services = (await CatalogLoader().region('IN'))['services'] as List;
    expect(services.firstWhere((s) => s['id'] == 'swiggy')['enabled'], isTrue);
    expect(services.firstWhere((s) => s['id'] == 'zomato')['enabled'], isFalse);
    final skills = await SkillLibrary.load();
    expect(skills.skills, hasLength(25));
    final brief = skills.use('research-company')!;
    expect(brief['instructions'], contains('Snapshot'));
    expect(brief['phone_tools'], contains('web_search / web_read'));
    expect(skills.use('specialist:researcher')!['how_to_work'], contains('research analyst'));
    expect(skills.list(category: 'specialist').length, skills.specialists.length);
    expect(skills.promptIndex(), contains('meeting-minutes'));
  });

  test('calculator, search parsing and redaction', () {
    expect(calculate('(349 + 49) * 1.05'), closeTo(417.9, 1e-9));
    expect(calculate('round(10/3, 2)'), 3.33);
    expect(calculate('2^10 - sqrt(16)'), 1020);
    expect(calculate('1,24,999 + 12,000'), 136999);
    expect(calculate('max(3,7)'), 7);
    expect(() => calculate('1/0'), throwsFormatException);
    const html = '<div class="result results_links"><div class="result__body">'
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.swiggy.com%2Fbiryani&amp;rut=x">Best <b>Biryani</b></a>'
        '<a class="result__snippet" href="#">Order biryani &amp; more</a></div></div>';
    final r = parseDuckDuckGo(html).single;
    expect(r['url'], 'https://www.swiggy.com/biryani');
    expect(r['title'], 'Best Biryani');
    expect(r['snippet'], 'Order biryani & more');
    final (text, kinds) = redact('card 4111 1111 1111 1111, OTP is 482913, password: hunter2');
    expect(text, isNot(contains('4111')));
    expect(kinds, containsAll(['card_number', 'otp', 'password']));
    expect(scrub({'cvv': '123', 'note': 'ok'}), {'cvv': '[removed]', 'note': 'ok'});
  });
}
