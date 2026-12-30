import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:gpt_markdown/gpt_markdown.dart';

import '../core/theme.dart';
import '../memory/palace.dart' show pinnedHeading;
import '../models/models.dart';
import '../security/redact.dart';
import '../state/providers.dart';
import '../ui/rin_ui.dart';
import 'security_log.dart';

final _chaptersProvider = FutureProvider.autoDispose<List<MemoryChapter>>(
  (ref) async => (await ref.read(palaceProvider).toc(limit: 300)).map(MemoryChapter.fromJson).toList(),
);
final _notesProvider = FutureProvider.autoDispose<List<Map<String, dynamic>>>(
  (ref) => ref.read(notesRepoProvider).all(),
);
final _meetingsProvider = FutureProvider.autoDispose<List<Map<String, dynamic>>>(
  (ref) => ref.read(meetingRepoProvider).all(),
);

const _weekdays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const _months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/// "Sun, Nov 1" (adds the year when it isn't this year).
String shortDate(DateTime d) {
  final s = '${_weekdays[d.weekday - 1]}, ${_months[d.month - 1]} ${d.day}';
  return d.year == DateTime.now().year ? s : '$s ${d.year}';
}

/// Everything the agent keeps on this phone: the memory palace (FR-5.5: view, search, edit, delete, export),
/// the notes it wrote (briefs, minutes, drafts), the meetings it listened to, and the security log.
class MemoryScreen extends ConsumerStatefulWidget {
  const MemoryScreen({super.key});

  @override
  ConsumerState<MemoryScreen> createState() => _MemoryScreenState();
}

class _MemoryScreenState extends ConsumerState<MemoryScreen> {
  final _query = TextEditingController();
  List<Map<String, dynamic>>? _hits;
  bool _oldestFirst = false;

  @override
  void dispose() {
    _query.dispose();
    super.dispose();
  }

  void _snack(String text) {
    if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(text)));
  }

  Future<void> _search() async {
    final q = _query.text.trim();
    final hits = q.isEmpty ? null : await ref.read(palaceProvider).recall(q);
    setState(() => _hits = hits);
  }

  Future<void> _ask() async {
    final voice = ref.read(voiceProvider);
    if (voice.listening) return voice.stop();
    final text = await voice.listenOnce();
    if (text == null) {
      if (!await voice.ensureReady()) _snack('Speech recognition is not available on this phone.');
      return;
    }
    _query.text = text;
    await _search();
  }

  Future<void> _remember() async {
    final c = TextEditingController();
    final text = await showDialog<String>(
      context: context,
      builder: (d) => AlertDialog(
        title: const Text('Remember something'),
        content: TextField(
          controller: c,
          autofocus: true,
          maxLines: 3,
          decoration: const InputDecoration(hintText: 'e.g. My gym is Cult HSR'),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(d), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(d, c.text.trim()), child: const Text('Save')),
        ],
      ),
    );
    if (text == null || text.isEmpty) return;
    if (redact(text).$2.isNotEmpty) return _snack("Memory can't hold codes, passwords or card details.");
    await ref.read(palaceProvider).remember(text);
    ref.invalidate(_chaptersProvider);
  }

  Future<void> _menu(String choice) async {
    final palace = ref.read(palaceProvider);
    if (choice == 'export') {
      final data = {
        'memory': await palace.export(),
        'notes': await ref.read(notesRepoProvider).all(),
        'meetings': await ref.read(meetingRepoProvider).all(),
      };
      await Clipboard.setData(ClipboardData(text: const JsonEncoder.withIndent('  ').convert(data)));
      _snack('Memory, notes and meeting list copied to the clipboard as JSON.');
    } else if (choice == 'wipe') {
      final ok = await showDialog<bool>(
        context: context,
        builder: (d) => AlertDialog(
          title: const Text('Forget everything?'),
          content: const Text('Every chapter and fact Rin remembers will be deleted. Chats and notes stay.'),
          actions: [
            TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
            FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Forget everything')),
          ],
        ),
      );
      if (ok == true) {
        await palace.wipe();
        ref.invalidate(_chaptersProvider);
        setState(() => _hits = null);
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final profile = ref.watch(profileProvider);
    return DefaultTabController(
      length: 4,
      child: Scaffold(
        appBar: RinHeader(
          tag: 'Memory',
          actions: [
            RinPill('On-device', dot: p.primary, background: p.subtle),
            PopupMenuButton<String>(
              tooltip: 'More',
              onSelected: _menu,
              icon: Icon(Icons.more_horiz, color: p.variant),
              itemBuilder: (_) => const [
                PopupMenuItem(value: 'export', child: Text('Export (copy JSON)')),
                PopupMenuItem(value: 'wipe', child: Text('Forget everything')),
              ],
            ),
            RinAvatar(profile.name, size: 28),
          ],
        ),
        // lifted above the floating dock (Flutter already keeps it clear of the system inset)
        floatingActionButton: Builder(
          builder: (c) => AnimatedBuilder(
            animation: DefaultTabController.of(c),
            builder: (_, _) => DefaultTabController.of(c).index != 0
                ? const SizedBox()
                : Padding(
                    padding: EdgeInsets.only(
                      bottom: (dockInset(context) - MediaQuery.viewPaddingOf(context).bottom).clamp(0, double.infinity),
                    ),
                    child: FloatingActionButton(
                      tooltip: 'Remember something',
                      onPressed: _remember,
                      backgroundColor: p.primary,
                      foregroundColor: Colors.white,
                      elevation: 3,
                      shape: const CircleBorder(),
                      child: const Icon(Icons.add),
                    ),
                  ),
          ),
        ),
        body: Column(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 8, 20, 0),
              child: TabBar(
                labelPadding: EdgeInsets.zero,
                labelStyle: display(14, weight: FontWeight.w500),
                unselectedLabelStyle: display(14, weight: FontWeight.w500),
                labelColor: p.ink,
                unselectedLabelColor: p.variant,
                indicatorColor: p.primary,
                indicatorSize: TabBarIndicatorSize.label,
                indicatorWeight: 2,
                dividerColor: p.border,
                overlayColor: WidgetStatePropertyAll(p.subtle),
                tabs: const [
                  Tab(text: 'Palace'),
                  Tab(text: 'Notes'),
                  Tab(text: 'Meetings'),
                  Tab(text: 'Log'),
                ],
              ),
            ),
            Expanded(
              child: TabBarView(
                children: [
                  _palace(context),
                  _notes(context),
                  _meetings(context),
                  const SecurityLogView(padding: EdgeInsets.fromLTRB(20, 20, 20, 24)),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _palace(BuildContext context) {
    final p = context.rin;
    final chapters = ref.watch(_chaptersProvider);
    final meetings = ref.watch(_meetingsProvider).valueOrNull?.length ?? 0;
    final listening = ref.watch(voiceProvider).listening;
    return RefreshIndicator(
      onRefresh: () async => ref.invalidate(_chaptersProvider),
      child: ListView(
        padding: EdgeInsets.fromLTRB(20, 20, 20, 96 + dockInset(context)),
        children: [
          Container(
            decoration: BoxDecoration(
              color: p.surface,
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: p.border),
              boxShadow: [
                BoxShadow(color: Colors.black.withValues(alpha: 0.02), blurRadius: 3, offset: const Offset(0, 1)),
              ],
            ),
            padding: const EdgeInsets.only(left: 14, right: 4),
            child: Row(
              children: [
                Icon(Icons.search, size: 19, color: p.muted),
                const SizedBox(width: 10),
                Expanded(
                  child: TextField(
                    controller: _query,
                    textInputAction: TextInputAction.search,
                    onSubmitted: (_) => _search(),
                    style: TextStyle(fontSize: 14, color: p.ink),
                    decoration: InputDecoration(
                      hintText: 'Ask your memory…',
                      hintStyle: TextStyle(fontSize: 14, color: p.muted),
                      filled: false,
                      isDense: true,
                      border: InputBorder.none,
                      enabledBorder: InputBorder.none,
                      focusedBorder: InputBorder.none,
                      contentPadding: const EdgeInsets.symmetric(vertical: 12),
                    ),
                  ),
                ),
                if (_hits != null)
                  IconButton(
                    tooltip: 'Clear',
                    icon: Icon(Icons.close, size: 18, color: p.muted),
                    onPressed: () => setState(() {
                      _query.clear();
                      _hits = null;
                    }),
                  )
                else
                  IconButton(
                    tooltip: listening ? 'Stop' : 'Ask by voice',
                    icon: Icon(
                      listening ? Icons.stop_circle_outlined : Icons.mic_none,
                      size: 19,
                      color: listening ? p.primary : p.muted,
                    ),
                    onPressed: _ask,
                  ),
              ],
            ),
          ),
          const SizedBox(height: 14),
          if (_hits != null) ...[
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 4),
              child: Text(
                '${_hits!.length} ${_hits!.length == 1 ? 'match' : 'matches'}',
                style: TextStyle(fontSize: 12, color: p.variant),
              ),
            ),
            const SizedBox(height: 10),
            if (_hits!.isEmpty)
              DashedBox(
                child: Center(
                  child: Text('Nothing in memory matches.', style: TextStyle(fontSize: 12, color: p.muted)),
                ),
              ),
            for (final h in _hits!)
              Padding(
                padding: const EdgeInsets.only(bottom: 10),
                child: _HitCard(hit: h),
              ),
          ] else
            chapters.when(
              loading: () => const Padding(
                padding: EdgeInsets.all(32),
                child: Center(child: CircularProgressIndicator()),
              ),
              error: (e, _) => Text('$e'),
              data: (items) {
                final facts = items.fold<int>(0, (n, c) => n + c.nodeCount);
                final sorted = _oldestFirst ? items.reversed.toList() : items;
                return Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 4),
                      child: Row(
                        children: [
                          Expanded(
                            child: Text.rich(
                              TextSpan(
                                style: TextStyle(fontSize: 12, color: p.variant),
                                children: [
                                  TextSpan(
                                    text: '$facts',
                                    style: TextStyle(fontWeight: FontWeight.w500, color: p.ink),
                                  ),
                                  TextSpan(text: facts == 1 ? ' fact retained' : ' facts retained'),
                                  TextSpan(
                                    text: '  •  ',
                                    style: TextStyle(color: p.muted.withValues(alpha: 0.6)),
                                  ),
                                  TextSpan(
                                    text: '$meetings',
                                    style: TextStyle(fontWeight: FontWeight.w500, color: p.ink),
                                  ),
                                  TextSpan(text: meetings == 1 ? ' meeting indexed' : ' meetings indexed'),
                                ],
                              ),
                            ),
                          ),
                          InkWell(
                            borderRadius: BorderRadius.circular(8),
                            onTap: () => setState(() => _oldestFirst = !_oldestFirst),
                            child: Padding(
                              padding: const EdgeInsets.all(4),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Text(
                                    _oldestFirst ? 'Oldest' : 'Recent',
                                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: p.variant),
                                  ),
                                  Icon(Icons.swap_vert, size: 14, color: p.variant),
                                ],
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 12),
                    for (final c in sorted)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 12),
                        child: _ChapterCard(
                          chapter: c,
                          onOpen: () async {
                            await Navigator.push(
                              context,
                              MaterialPageRoute(builder: (_) => ChapterScreen(chapterId: c.id)),
                            );
                            ref.invalidate(_chaptersProvider);
                          },
                        ),
                      ),
                    DashedBox(
                      child: Row(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Icon(Icons.auto_stories_outlined, size: 15, color: p.muted),
                          const SizedBox(width: 8),
                          Flexible(
                            child: Text(
                              items.isEmpty
                                  ? 'Nothing remembered yet. Chats are filed here as chapters; meetings when they end.'
                                  : 'Chats are filed here as chapters; meetings when they end.',
                              textAlign: TextAlign.center,
                              style: TextStyle(fontSize: 12, color: p.muted),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                );
              },
            ),
        ],
      ),
    );
  }

  Widget _notes(BuildContext context) {
    final p = context.rin;
    final notes = ref.watch(_notesProvider);
    return notes.when(
      loading: () => const Center(child: CircularProgressIndicator()),
      error: (e, _) => Center(child: Text('$e')),
      data: (items) => ListView(
        padding: EdgeInsets.fromLTRB(20, 20, 20, 24 + dockInset(context)),
        children: [
          if (items.isEmpty)
            DashedBox(
              child: Center(
                child: Text(
                  'Briefs, minutes and drafts Rin writes appear here.',
                  style: TextStyle(fontSize: 12, color: p.muted),
                ),
              ),
            ),
          for (final n in items)
            Padding(
              padding: const EdgeInsets.only(bottom: 10),
              child: RinCard(
                padding: const EdgeInsets.all(16),
                onTap: () async {
                  await Navigator.push(context, MaterialPageRoute(builder: (_) => NoteScreen(note: n)));
                  ref.invalidate(_notesProvider);
                },
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        RinBadge('${n['kind'] ?? 'Note'}'.toUpperCase()),
                        const SizedBox(width: 8),
                        if (DateTime.tryParse('${n['updated_at'] ?? n['created_at']}') case final d?)
                          Text(shortDate(d.toLocal()), style: TextStyle(fontSize: 12, color: p.muted)),
                      ],
                    ),
                    const SizedBox(height: 8),
                    Text(
                      '${n['title']}',
                      style: display(15, weight: FontWeight.w500, color: p.ink, spacing: -0.2),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      '${n['content']}'.replaceAll('\n', ' '),
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 13, height: 1.45, color: p.variant),
                    ),
                  ],
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _meetings(BuildContext context) {
    final p = context.rin;
    final meetings = ref.watch(_meetingsProvider);
    return meetings.when(
      loading: () => const Center(child: CircularProgressIndicator()),
      error: (e, _) => Center(child: Text('$e')),
      data: (items) => ListView(
        padding: EdgeInsets.fromLTRB(20, 20, 20, 24 + dockInset(context)),
        children: [
          if (items.isEmpty)
            DashedBox(
              child: Center(
                child: Text('Meetings Rin listened to appear here.', style: TextStyle(fontSize: 12, color: p.muted)),
              ),
            ),
          for (final m in items)
            Padding(
              padding: const EdgeInsets.only(bottom: 10),
              child: RinCard(
                padding: const EdgeInsets.all(16),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        const RinBadge('MEETING'),
                        const SizedBox(width: 8),
                        if (DateTime.tryParse('${m['started_at']}') case final d?)
                          Text(
                            '${shortDate(d.toLocal())} · ${TimeOfDay.fromDateTime(d.toLocal()).format(context)}',
                            style: TextStyle(fontSize: 12, color: p.muted),
                          ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    Text(
                      '${m['title']}',
                      style: display(15, weight: FontWeight.w500, color: p.ink, spacing: -0.2),
                    ),
                    if ('${m['summary'] ?? ''}'.isNotEmpty) ...[
                      const SizedBox(height: 4),
                      Text(
                        '${m['summary']}',
                        maxLines: 3,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 13, height: 1.45, color: p.variant),
                      ),
                    ],
                  ],
                ),
              ),
            ),
        ],
      ),
    );
  }
}

/// One memory chapter: kind badge + date, fact count, heading, summary, and where it came from.
class _ChapterCard extends StatelessWidget {
  const _ChapterCard({required this.chapter, required this.onOpen});

  final MemoryChapter chapter;
  final VoidCallback onOpen;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final c = chapter;
    final (kind, accent, icon) = c.heading == pinnedHeading
        ? ('Pinned', true, Icons.push_pin_outlined)
        : c.heading.startsWith('Meeting: ')
        ? ('Meeting', false, Icons.groups_outlined)
        : ('Chat', false, Icons.chat_bubble_outline);
    final source = c.heading == pinnedHeading
        ? 'Saved on request'
        : c.conversationTitle == null
        ? 'From a chat'
        : kind == 'Meeting'
        ? 'Listened on this phone'
        : 'From "${c.conversationTitle}"';
    return RinCard(
      padding: const EdgeInsets.all(16),
      onTap: onOpen,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                decoration: BoxDecoration(
                  color: accent ? p.primarySoft : p.subtle,
                  borderRadius: BorderRadius.circular(5),
                ),
                child: Text(
                  kind,
                  style: display(11, weight: FontWeight.w500, color: accent ? p.primary : p.variant),
                ),
              ),
              const SizedBox(width: 8),
              if (c.createdAt != null) Text(shortDate(c.createdAt!), style: TextStyle(fontSize: 12, color: p.muted)),
              const Spacer(),
              Text(
                '${c.nodeCount} ${c.nodeCount == 1 ? 'fact' : 'facts'}',
                style: TextStyle(fontSize: 12, color: p.muted),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Text(
            c.heading.startsWith('Meeting: ') ? c.heading.substring(9) : c.heading,
            style: display(16, weight: FontWeight.w500, color: p.ink, spacing: -0.2),
          ),
          if (c.summary.isNotEmpty) ...[
            const SizedBox(height: 6),
            Text(
              c.summary,
              maxLines: 3,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 13, height: 1.5, color: p.variant),
            ),
          ],
          const SizedBox(height: 10),
          Divider(height: 1, color: p.subtle),
          const SizedBox(height: 8),
          Row(
            children: [
              Icon(icon, size: 13, color: p.variant),
              const SizedBox(width: 5),
              Expanded(
                child: Text(
                  source,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 12, color: p.muted),
                ),
              ),
              InkResponse(
                radius: 16,
                onTap: () {
                  Clipboard.setData(ClipboardData(text: '${c.heading}\n\n${c.summary}'));
                  ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Chapter copied')));
                },
                child: Padding(
                  padding: const EdgeInsets.all(2),
                  child: Icon(Icons.ios_share, size: 16, color: p.muted),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

class _HitCard extends StatelessWidget {
  const _HitCard({required this.hit});

  final Map<String, dynamic> hit;

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final node = (hit['node'] as Map).cast<String, dynamic>();
    final chapter = (hit['chapter'] as Map).cast<String, dynamic>();
    final related = (hit['related'] as List? ?? const []).cast<Map>();
    final when = DateTime.tryParse('${node['created_at']}')?.toLocal();
    return RinCard(
      padding: const EdgeInsets.all(16),
      onTap: () =>
          Navigator.push(context, MaterialPageRoute(builder: (_) => ChapterScreen(chapterId: '${chapter['id']}'))),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('${node['content']}', style: TextStyle(fontSize: 14, height: 1.45, color: p.ink)),
          const SizedBox(height: 8),
          Text(
            ['From "${chapter['heading']}"', if (when != null) shortDate(when)].join(' · '),
            style: TextStyle(fontSize: 12, color: p.muted),
          ),
          if (related.isNotEmpty) ...[
            const SizedBox(height: 8),
            Divider(height: 1, color: p.subtle),
            const SizedBox(height: 8),
            Text(
              'Related: ${related.map((r) => r['content']).join(' · ')}',
              maxLines: 3,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 12, color: p.variant),
            ),
          ],
        ],
      ),
    );
  }
}

class NoteScreen extends ConsumerWidget {
  const NoteScreen({super.key, required this.note});

  final Map<String, dynamic> note;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final p = context.rin;
    return Scaffold(
      appBar: AppBar(
        title: Text('${note['title']}'),
        actions: [
          IconButton(
            tooltip: 'Copy',
            icon: const Icon(Icons.copy),
            onPressed: () {
              Clipboard.setData(ClipboardData(text: '${note['content']}'));
              ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Copied')));
            },
          ),
          IconButton(
            tooltip: 'Delete',
            icon: const Icon(Icons.delete_outline),
            onPressed: () async {
              await ref.read(notesRepoProvider).delete('${note['id']}');
              if (context.mounted) Navigator.pop(context);
            },
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(20, 8, 20, 32),
        children: [
          RinCard(
            padding: const EdgeInsets.all(18),
            child: GptMarkdown('${note['content']}', style: TextStyle(fontSize: 14, height: 1.5, color: p.ink)),
          ),
        ],
      ),
    );
  }
}

class ChapterScreen extends ConsumerStatefulWidget {
  const ChapterScreen({super.key, required this.chapterId});

  final String chapterId;

  @override
  ConsumerState<ChapterScreen> createState() => _ChapterScreenState();
}

class _ChapterScreenState extends ConsumerState<ChapterScreen> {
  MemoryChapter? _chapter;
  bool _missing = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final r = await ref.read(palaceProvider).chapter(widget.chapterId);
    if (!mounted) return;
    setState(() {
      _chapter = r == null ? null : MemoryChapter.fromJson(r);
      _missing = r == null;
    });
  }

  Future<void> _edit(MemoryNode n) async {
    final c = TextEditingController(text: n.content);
    final text = await showDialog<String>(
      context: context,
      builder: (d) => AlertDialog(
        title: const Text('Edit memory'),
        content: TextField(controller: c, maxLines: 4, autofocus: true),
        actions: [
          TextButton(onPressed: () => Navigator.pop(d), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(d, c.text.trim()), child: const Text('Save')),
        ],
      ),
    );
    if (text == null || text.isEmpty) return;
    if (redact(text).$2.isNotEmpty) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text("Memory can't hold codes, passwords or card details.")));
      }
      return;
    }
    await ref.read(palaceProvider).updateNode(n.id, content: text);
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    final p = context.rin;
    final ch = _chapter;
    return Scaffold(
      appBar: AppBar(
        title: const Text('Chapter'),
        actions: [
          if (ch != null)
            IconButton(
              tooltip: 'Delete chapter',
              icon: const Icon(Icons.delete_outline),
              onPressed: () async {
                await ref.read(palaceProvider).deleteChapter(ch.id);
                if (context.mounted) Navigator.pop(context);
              },
            ),
        ],
      ),
      body: ch == null
          ? Center(child: _missing ? const Text('This chapter no longer exists.') : const CircularProgressIndicator())
          : ListView(
              padding: const EdgeInsets.fromLTRB(20, 4, 20, 32),
              children: [
                Text(ch.heading, style: display(24, color: p.ink, spacing: -0.4, height: 1.2)),
                const SizedBox(height: 6),
                Text(
                  [
                    if (ch.createdAt != null) shortDate(ch.createdAt!),
                    if (ch.conversationTitle != null) 'From "${ch.conversationTitle}"',
                  ].join(' · '),
                  style: TextStyle(fontSize: 12, color: p.muted),
                ),
                const SizedBox(height: 14),
                Text(ch.summary, style: TextStyle(fontSize: 15, height: 1.55, color: p.ink)),
                const SizedBox(height: 24),
                SectionLabel('Facts', trailing: '${ch.nodes.length}'),
                for (final n in ch.nodes)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: RinCard(
                      padding: const EdgeInsets.fromLTRB(14, 12, 6, 12),
                      onTap: () => _edit(n),
                      child: Row(
                        children: [
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(n.content, style: TextStyle(fontSize: 14, height: 1.45, color: p.ink)),
                                const SizedBox(height: 4),
                                Text([n.entityType, ...n.subjects].join(' · '), style: mono(p.variant, size: 11)),
                              ],
                            ),
                          ),
                          IconButton(
                            tooltip: 'Forget this',
                            icon: Icon(Icons.close, size: 18, color: p.muted),
                            onPressed: () async {
                              await ref.read(palaceProvider).deleteNode(n.id);
                              await _load();
                            },
                          ),
                        ],
                      ),
                    ),
                  ),
                if (ch.nodes.isEmpty)
                  DashedBox(
                    child: Center(
                      child: Text('No detail facts in this chapter.', style: TextStyle(fontSize: 12, color: p.muted)),
                    ),
                  ),
              ],
            ),
    );
  }
}
