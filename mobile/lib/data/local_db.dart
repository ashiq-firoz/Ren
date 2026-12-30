import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:path_provider/path_provider.dart';

final _rand = Random.secure();

String newId() =>
    '${DateTime.now().millisecondsSinceEpoch.toRadixString(36)}${List.generate(10, (_) => _rand.nextInt(36).toRadixString(36)).join()}';

String nowIso() => DateTime.now().toUtc().toIso8601String();

/// Everything the agent keeps lives on the phone, in the app's private storage: one JSON document per collection
/// (conversations, memory palace, notes, meetings, audit, connections) and one per conversation's messages.
/// Writes are atomic (temp file + rename) and serialised per document; reads are cached in memory.
class LocalDb {
  LocalDb(this.root);

  final Directory root;
  final Map<String, dynamic> _cache = {};
  final Map<String, Future<void>> _writes = {};

  static Future<LocalDb> open({Directory? dir}) async {
    final base = dir ?? Directory('${(await getApplicationDocumentsDirectory()).path}/rin');
    await base.create(recursive: true);
    return LocalDb(base);
  }

  File _file(String name) => File('${root.path}/$name.json');

  Future<T> read<T>(String name, T Function() empty) async {
    if (_cache.containsKey(name)) return _cache[name] as T;
    await _writes[name];
    final f = _file(name);
    T value;
    if (await f.exists()) {
      try {
        value = jsonDecode(await f.readAsString()) as T;
      } catch (_) {
        value = empty(); // a corrupt document should not brick the app
      }
    } else {
      value = empty();
    }
    _cache[name] = value;
    return value;
  }

  Future<void> write(String name, Object value) {
    _cache[name] = value;
    final previous = _writes[name] ?? Future<void>.value();
    final next = previous.then((_) async {
      final f = _file(name);
      await f.parent.create(recursive: true);
      final tmp = File('${f.path}.tmp');
      await tmp.writeAsString(jsonEncode(value), flush: true);
      await tmp.rename(f.path);
    });
    _writes[name] = next.catchError((_) {});
    return next;
  }

  Future<void> remove(String name) async {
    _cache.remove(name);
    await _writes[name];
    final f = _file(name);
    if (await f.exists()) await f.delete();
  }

  /// Erase everything (Settings → Erase this phone's data).
  Future<void> wipe() async {
    _cache.clear();
    await Future.wait(_writes.values);
    if (await root.exists()) await root.delete(recursive: true);
    await root.create(recursive: true);
  }

  Future<List<Map<String, dynamic>>> list(String name) async =>
      (await read<List>(name, () => <dynamic>[])).cast<Map<String, dynamic>>();

  Future<void> saveList(String name, List<Map<String, dynamic>> items) => write(name, items);
}

// --------------------------------------------------------------------------------------------- chats
class ChatRepo {
  ChatRepo(this.db);

  final LocalDb db;

  Future<List<Map<String, dynamic>>> conversations() async {
    final items = List.of(await db.list('conversations'));
    items.sort((a, b) => '${b['last_message_at']}'.compareTo('${a['last_message_at']}'));
    return items;
  }

  Future<Map<String, dynamic>?> conversation(String id) async {
    for (final c in await db.list('conversations')) {
      if (c['id'] == id) return c;
    }
    return null;
  }

  Future<Map<String, dynamic>> create({String title = 'New conversation'}) async {
    final items = await db.list('conversations');
    final c = {
      'id': newId(),
      'title': title,
      'started_at': nowIso(),
      'last_message_at': nowIso(),
      'message_count': 0,
      'chaptered_until': 0,
    };
    await db.saveList('conversations', [...items, c]);
    return c;
  }

  Future<void> update(String id, Map<String, dynamic> patch) async {
    final items = await db.list('conversations');
    await db.saveList('conversations', [for (final c in items) c['id'] == id ? {...c, ...patch} : c]);
  }

  Future<void> delete(String id) async {
    final items = await db.list('conversations');
    await db.saveList('conversations', items.where((c) => c['id'] != id).toList());
    await db.remove('messages/$id');
  }

  Future<List<Map<String, dynamic>>> messages(String conversationId) => db.list('messages/$conversationId');

  Future<Map<String, dynamic>> addMessage(String conversationId, Map<String, dynamic> message) async {
    final msgs = await db.list('messages/$conversationId');
    final m = {
      'id': newId(),
      'conversation_id': conversationId,
      'seq': msgs.isEmpty ? 1 : (msgs.last['seq'] as int) + 1,
      'modality': 'text',
      'content': '',
      'attachments': <dynamic>[],
      'tool_calls': <dynamic>[],
      'created_at': nowIso(),
      ...message,
    };
    await db.saveList('messages/$conversationId', [...msgs, m]);
    final conv = await conversation(conversationId);
    if (conv != null) {
      final counts = (m['role'] == 'user' || m['role'] == 'assistant') && '${m['content']}'.trim().isNotEmpty;
      await update(conversationId, {
        'last_message_at': m['created_at'],
        if (counts) 'message_count': (conv['message_count'] as int? ?? 0) + 1,
      });
    }
    return m;
  }
}

// ------------------------------------------------------------------------------------- connections
class ConnectionRepo {
  ConnectionRepo(this.db);

  final LocalDb db;

  Future<List<Map<String, dynamic>>> all() => db.list('connections');

  Future<void> connect(String appId, String region) async {
    final items = (await all()).where((c) => c['app_id'] != appId).toList();
    await db.saveList('connections', [
      ...items,
      {'app_id': appId, 'region': region, 'status': 'connected', 'connected_at': nowIso()},
    ]);
  }

  Future<void> disconnect(String appId) async =>
      db.saveList('connections', (await all()).where((c) => c['app_id'] != appId).toList());

  Future<void> setStatus(String appId, String status) async => db.saveList('connections', [
        for (final c in await all()) c['app_id'] == appId ? {...c, 'status': status} : c,
      ]);

  /// Changing region keeps the apps that exist in the new region (FR-2.5); returns the dropped ids.
  Future<List<String>> revalidate(String region, Set<String> appIds) async {
    final keep = <Map<String, dynamic>>[];
    final dropped = <String>[];
    for (final c in await all()) {
      if (appIds.contains(c['app_id'])) {
        keep.add({...c, 'region': region});
      } else {
        dropped.add('${c['app_id']}');
      }
    }
    await db.saveList('connections', keep);
    return dropped;
  }
}

// ------------------------------------------------------------------------------------------- audit
/// Credential Lock and payment-outcome audit (FR-6.6, P-18) — hosts and outcomes only, never credentials.
class AuditRepo {
  AuditRepo(this.db);

  final LocalDb db;

  Future<String> lock(String? appId, String eventType, String? host, {String? reason}) async {
    final id = newId();
    await db.saveList('audit_locks', [
      {
        'id': id,
        'app_id': appId,
        'event_type': eventType,
        'host': host,
        'details': {'reason': ?reason},
        'occurred_at': nowIso(),
        'resolved_at': null,
        'resolution': null,
      },
      ...await db.list('audit_locks'),
    ].take(500).toList());
    return id;
  }

  Future<void> resolveLock(String id, String resolution) async => db.saveList('audit_locks', [
        for (final e in await db.list('audit_locks'))
          e['id'] == id && e['resolved_at'] == null ? {...e, 'resolved_at': nowIso(), 'resolution': resolution} : e,
      ]);

  Future<void> resolveAppLocks(String appId) async => db.saveList('audit_locks', [
        for (final e in await db.list('audit_locks'))
          e['app_id'] == appId && e['resolved_at'] == null
              ? {...e, 'resolved_at': nowIso(), 'resolution': 'completed'}
              : e,
      ]);

  Future<List<Map<String, dynamic>>> locks() => db.list('audit_locks');

  Future<String> payment(String? appId, String method, String status, {String? flowId, String? target}) async {
    final flow = flowId ?? newId();
    await db.saveList('audit_payments', [
      {
        'id': newId(),
        'flow_id': flow,
        'app_id': appId,
        'method': method,
        'status': status,
        'target': target,
        'occurred_at': nowIso(),
      },
      ...await db.list('audit_payments'),
    ].take(500).toList());
    return flow;
  }

  Future<List<Map<String, dynamic>>> payments() => db.list('audit_payments');
}

// ------------------------------------------------------------------------------------------- notes
/// Documents the agent writes (briefs, minutes, drafts) — Ren's .docx deliverables become Markdown notes here.
class NotesRepo {
  NotesRepo(this.db);

  final LocalDb db;

  Future<List<Map<String, dynamic>>> all() async {
    final items = List.of(await db.list('notes'));
    items.sort((a, b) => '${b['updated_at']}'.compareTo('${a['updated_at']}'));
    return items;
  }

  Future<Map<String, dynamic>> save(String title, String content, {String? id}) async {
    final items = await db.list('notes');
    final existing = id == null ? null : items.where((n) => n['id'] == id).firstOrNull;
    final note = {
      'id': existing?['id'] ?? newId(),
      'title': title.trim().isEmpty ? 'Untitled' : title.trim(),
      'content': content,
      'created_at': existing?['created_at'] ?? nowIso(),
      'updated_at': nowIso(),
    };
    await db.saveList('notes', [...items.where((n) => n['id'] != note['id']), note]);
    return note;
  }

  Future<Map<String, dynamic>?> get(String idOrTitle) async {
    final items = await db.list('notes');
    final q = idOrTitle.toLowerCase();
    return items.where((n) => n['id'] == idOrTitle).firstOrNull ??
        items.where((n) => '${n['title']}'.toLowerCase() == q).firstOrNull ??
        items.where((n) => '${n['title']}'.toLowerCase().contains(q)).firstOrNull;
  }

  Future<void> delete(String id) async => db.saveList('notes', (await db.list('notes')).where((n) => n['id'] != id).toList());
}

// ----------------------------------------------------------------------------------------- meetings
class MeetingRepo {
  MeetingRepo(this.db);

  final LocalDb db;

  Future<List<Map<String, dynamic>>> all() async {
    final items = List.of(await db.list('meetings'));
    items.sort((a, b) => '${b['started_at']}'.compareTo('${a['started_at']}'));
    return items;
  }

  Future<Map<String, dynamic>?> get(String id) async {
    final index = await db.list('meetings');
    if (!index.any((m) => m['id'] == id)) return null;
    return (await db.read<Map>('meeting/$id', () => <String, dynamic>{})).cast<String, dynamic>();
  }

  /// Saves the full meeting (transcript + notes) and its index entry.
  Future<void> save(Map<String, dynamic> meeting) async {
    await db.write('meeting/${meeting['id']}', meeting);
    final summary = {
      for (final k in ['id', 'title', 'started_at', 'ended_at', 'status', 'chapter_id']) k: meeting[k],
      'summary': (meeting['notes'] as Map?)?['summary'],
    };
    await db.saveList('meetings', [...(await db.list('meetings')).where((m) => m['id'] != meeting['id']), summary]);
  }

  Future<void> delete(String id) async {
    await db.saveList('meetings', (await db.list('meetings')).where((m) => m['id'] != id).toList());
    await db.remove('meeting/$id');
  }
}
