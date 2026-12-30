import '../data/local_db.dart';

const pinnedHeading = 'Things you asked me to remember';
const entityTypes = {'person', 'place', 'event', 'preference', 'plan', 'purchase', 'fact'};

const _stop = {
  'the', 'and', 'for', 'with', 'about', 'that', 'this', 'who', 'what', 'when', 'where', 'which', 'told', 'tell',
  'said', 'say', 'few', 'days', 'day', 'back', 'ago', 'last', 'week', 'weeks', 'month', 'me', 'my', 'you', 'your',
  'did', 'does', 'was', 'were', 'has', 'have', 'had', 'from', 'into', 'some', 'any', 'remember', 'recall', 'know',
};

List<String> keywords(String query) {
  final words = <String>[];
  for (final m in RegExp(r'[a-z0-9]+').allMatches(query.toLowerCase())) {
    var w = m.group(0)!;
    if (w.length < 3 || _stop.contains(w)) continue;
    if (w.length > 4 && w.endsWith('ies')) {
      w = '${w.substring(0, w.length - 3)}y';
    } else if (w.length > 3 && w.endsWith('s') && !w.endsWith('ss')) {
      w = w.substring(0, w.length - 1);
    }
    if (!words.contains(w)) words.add(w);
  }
  return words.take(8).toList();
}

List<String> _subjects(Object? raw) {
  final out = <String>[];
  for (final s in (raw is List ? raw : const [])) {
    final v = '$s'.trim();
    if (v.isNotEmpty && !out.any((o) => o.toLowerCase() == v.toLowerCase())) out.add(v.length > 80 ? v.substring(0, 80) : v);
  }
  return out.take(8).toList();
}

/// The memory palace on the phone: chapters (heading + summary, like a table of contents) that CONTAIN detail
/// nodes, with RECALLED_FROM links between facts about the same subject. The agent keeps only headings in its
/// prompt and pulls details on demand (FR-5.3). Same shapes as the server palace in backend/app/personal/memory.py.
class MemoryPalace {
  MemoryPalace(this.db);

  final LocalDb db;

  Future<Map<String, dynamic>> _doc() async =>
      (await db.read<Map>('memory', () => <String, dynamic>{'chapters': [], 'nodes': [], 'links': []}))
          .cast<String, dynamic>();

  List<Map<String, dynamic>> _items(Map<String, dynamic> doc, String key) =>
      (doc[key] as List? ?? const []).cast<Map<String, dynamic>>();

  Future<void> _save(List<Map<String, dynamic>> chapters, List<Map<String, dynamic>> nodes,
          List<Map<String, dynamic>> links) =>
      db.write('memory', {'chapters': chapters, 'nodes': nodes, 'links': links});

  Map<String, dynamic> _chapterOut(Map<String, dynamic> c, int nodeCount) => {...c, 'node_count': nodeCount};

  List<Map<String, dynamic>> _newNodes(String chapterId, List<Map<String, dynamic>> facts, String defaultSource) {
    final out = <Map<String, dynamic>>[];
    for (final f in facts.take(30)) {
      final content = '${f['content'] ?? ''}'.trim();
      if (content.isEmpty) continue;
      final et = '${f['entity_type'] ?? 'fact'}'.toLowerCase();
      out.add({
        'id': newId(),
        'chapter_id': chapterId,
        'entity_type': entityTypes.contains(et) ? et : 'fact',
        'content': content.length > 1000 ? content.substring(0, 1000) : content,
        'subjects': _subjects(f['subjects']),
        'source': '${f['source'] ?? defaultSource}',
        'created_at': nowIso(),
      });
    }
    return out;
  }

  /// RECALLED_FROM: each new fact links to the latest earlier facts sharing a subject.
  List<Map<String, dynamic>> _link(List<Map<String, dynamic>> fresh, List<Map<String, dynamic>> existing) {
    final links = <Map<String, dynamic>>[];
    for (final n in fresh) {
      final subjects = (n['subjects'] as List).map((s) => '$s'.toLowerCase()).toSet();
      if (subjects.isEmpty) continue;
      final prior = existing
          .where((m) => m['chapter_id'] != n['chapter_id'] &&
              (m['subjects'] as List).any((s) => subjects.contains('$s'.toLowerCase())))
          .toList()
        ..sort((a, b) => '${b['created_at']}'.compareTo('${a['created_at']}'));
      for (final p in prior.take(3)) {
        links.add({'from_id': n['id'], 'to_id': p['id'], 'rel': 'RECALLED_FROM'});
      }
    }
    return links;
  }

  Future<Map<String, dynamic>> addChapter({
    String? conversationId,
    String? conversationTitle,
    required String heading,
    required String summary,
    List<Map<String, dynamic>> facts = const [],
    String source = 'conversation',
  }) async {
    final doc = await _doc();
    final chapters = List.of(_items(doc, 'chapters'));
    final nodes = List.of(_items(doc, 'nodes'));
    final seq = chapters.where((c) => c['conversation_id'] == conversationId && conversationId != null).length + 1;
    final ch = {
      'id': newId(),
      'conversation_id': conversationId,
      'conversation_title': conversationTitle,
      'sequence_no': seq,
      'heading': heading.length > 200 ? heading.substring(0, 200) : heading,
      'summary': summary.length > 2000 ? summary.substring(0, 2000) : summary,
      'created_at': nowIso(),
    };
    final fresh = _newNodes(ch['id'] as String, facts, source);
    final links = [..._items(doc, 'links'), ..._link(fresh, nodes)];
    await _save([...chapters, ch], [...nodes, ...fresh], links);
    return {..._chapterOut(ch, fresh.length), 'nodes': fresh};
  }

  Future<Map<String, dynamic>> remember(String content, {String entityType = 'fact', List<String> subjects = const []}) async {
    final doc = await _doc();
    final chapters = List.of(_items(doc, 'chapters'));
    var pinned = chapters.where((c) => c['conversation_id'] == null && c['heading'] == pinnedHeading).firstOrNull;
    if (pinned == null) {
      pinned = {
        'id': newId(),
        'conversation_id': null,
        'conversation_title': null,
        'sequence_no': 0,
        'heading': pinnedHeading,
        'summary': 'Facts saved on request.',
        'created_at': nowIso(),
      };
      chapters.add(pinned);
    }
    final nodes = List.of(_items(doc, 'nodes'));
    final fresh = _newNodes(pinned['id'] as String,
        [{'content': content, 'entity_type': entityType, 'subjects': subjects}], 'user');
    await _save(chapters, [...nodes, ...fresh], [..._items(doc, 'links'), ..._link(fresh, nodes)]);
    return fresh.first;
  }

  Future<List<Map<String, dynamic>>> toc({String? conversationId, int limit = 30}) async {
    final doc = await _doc();
    final nodes = _items(doc, 'nodes');
    var chapters = _items(doc, 'chapters');
    if (conversationId != null) {
      chapters = chapters.where((c) => c['conversation_id'] == conversationId).toList()
        ..sort((a, b) => (a['sequence_no'] as int).compareTo(b['sequence_no'] as int));
    } else {
      chapters = List.of(chapters)..sort((a, b) => '${b['created_at']}'.compareTo('${a['created_at']}'));
    }
    return [
      for (final c in chapters.take(limit)) _chapterOut(c, nodes.where((n) => n['chapter_id'] == c['id']).length),
    ];
  }

  Future<Map<String, dynamic>?> chapter(String id) async {
    final doc = await _doc();
    final ch = _items(doc, 'chapters').where((c) => c['id'] == id).firstOrNull;
    if (ch == null) return null;
    final nodes = _items(doc, 'nodes').where((n) => n['chapter_id'] == id).toList()
      ..sort((a, b) => '${a['created_at']}'.compareTo('${b['created_at']}'));
    return {..._chapterOut(ch, nodes.length), 'nodes': nodes};
  }

  Future<List<Map<String, dynamic>>> recall(String query, {DateTime? since, DateTime? until, int limit = 10}) async {
    final words = keywords(query);
    if (words.isEmpty) return [];
    final doc = await _doc();
    final chapters = {for (final c in _items(doc, 'chapters')) c['id']: c};
    final nodes = {for (final n in _items(doc, 'nodes')) n['id']: n};
    final now = DateTime.now().toUtc();
    final scored = <(double, Map<String, dynamic>, Map<String, dynamic>)>[];
    for (final n in nodes.values) {
      final ch = chapters[n['chapter_id']];
      if (ch == null) continue;
      final created = DateTime.tryParse('${n['created_at']}') ?? now;
      if (since != null && created.isBefore(since)) continue;
      if (until != null && created.isAfter(until)) continue;
      final hay = '${n['content']} ${(n['subjects'] as List).join(' ')} ${ch['heading']} ${ch['summary']}'.toLowerCase();
      final hits = words.where(hay.contains).length;
      if (hits == 0) continue;
      final ageDays = now.difference(created).inMinutes / 1440;
      scored.add((hits + 0.5 / (1 + ageDays / 7), n, ch));
    }
    scored.sort((a, b) => b.$1.compareTo(a.$1));
    final links = _items(doc, 'links');
    return [
      for (final (score, n, ch) in scored.take(limit))
        {
          'score': double.parse(score.toStringAsFixed(3)),
          'node': n,
          'chapter': {
            'id': ch['id'],
            'heading': ch['heading'],
            'summary': ch['summary'],
            'conversation_id': ch['conversation_id'],
            'conversation_title': ch['conversation_title'],
            'created_at': ch['created_at'],
          },
          'related': [
            for (final l in links.where((l) => l['from_id'] == n['id']).take(3))
              if (nodes[l['to_id']] != null) {'id': l['to_id'], 'content': nodes[l['to_id']]!['content']},
          ],
        },
    ];
  }

  Future<Map<String, dynamic>?> updateNode(String id, {String? content, List<String>? subjects}) async {
    final doc = await _doc();
    Map<String, dynamic>? updated;
    final nodes = [
      for (final n in _items(doc, 'nodes'))
        if (n['id'] == id)
          updated = {...n, 'content': ?content?.trim(), if (subjects != null) 'subjects': _subjects(subjects)}
        else
          n,
    ];
    if (updated == null) return null;
    await _save(_items(doc, 'chapters'), nodes, _items(doc, 'links'));
    return updated;
  }

  Future<bool> deleteNode(String id) async {
    final doc = await _doc();
    final nodes = _items(doc, 'nodes');
    if (!nodes.any((n) => n['id'] == id)) return false;
    await _save(_items(doc, 'chapters'), nodes.where((n) => n['id'] != id).toList(),
        _items(doc, 'links').where((l) => l['from_id'] != id && l['to_id'] != id).toList());
    return true;
  }

  Future<int> _deleteChapters(bool Function(Map<String, dynamic>) match) async {
    final doc = await _doc();
    final gone = _items(doc, 'chapters').where(match).map((c) => c['id']).toSet();
    if (gone.isEmpty) return 0;
    final goneNodes = _items(doc, 'nodes').where((n) => gone.contains(n['chapter_id'])).map((n) => n['id']).toSet();
    await _save(
      _items(doc, 'chapters').where((c) => !gone.contains(c['id'])).toList(),
      _items(doc, 'nodes').where((n) => !goneNodes.contains(n['id'])).toList(),
      _items(doc, 'links').where((l) => !goneNodes.contains(l['from_id']) && !goneNodes.contains(l['to_id'])).toList(),
    );
    return gone.length;
  }

  Future<bool> deleteChapter(String id) async => await _deleteChapters((c) => c['id'] == id) > 0;

  Future<int> deleteConversation(String conversationId) =>
      _deleteChapters((c) => c['conversation_id'] == conversationId);

  Future<int> wipe() => _deleteChapters((_) => true);

  Future<Map<String, dynamic>> export() async {
    final chapters = <Map<String, dynamic>>[];
    for (final c in (await toc(limit: 1 << 30)).reversed) {
      final full = await chapter('${c['id']}');
      if (full != null) chapters.add(full);
    }
    return {'store': 'phone', 'exported_at': nowIso(), 'chapters': chapters};
  }
}
