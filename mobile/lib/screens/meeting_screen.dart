import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/theme.dart';
import '../meeting/meeting.dart';
import '../state/providers.dart';

/// Live meeting view: transcript as it is heard, live notes as the model updates them, pause / stop.
class MeetingScreen extends ConsumerStatefulWidget {
  const MeetingScreen({super.key});

  @override
  ConsumerState<MeetingScreen> createState() => _MeetingScreenState();
}

class _MeetingScreenState extends ConsumerState<MeetingScreen> {
  final _title = TextEditingController();
  bool _starting = false;

  @override
  void dispose() {
    _title.dispose();
    super.dispose();
  }

  Future<void> _start() async {
    setState(() => _starting = true);
    final error = await ref.read(meetingProvider).start(_title.text);
    if (mounted) {
      setState(() => _starting = false);
      if (error != null) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(error)));
    }
  }

  @override
  Widget build(BuildContext context) {
    final controller = ref.watch(meetingProvider);
    final s = controller.active;
    return Scaffold(
      appBar: AppBar(title: Text(s?.title ?? 'Listen to a meeting')),
      body: s == null ? _idle(context, controller.lastFinished) : _live(context, s),
    );
  }

  Widget _idle(BuildContext context, Map<String, dynamic>? last) {
    final t = Theme.of(context).textTheme;
    return ListView(padding: const EdgeInsets.all(20), children: [
      Text('Rin listens through the microphone, turns speech into text on this phone, and keeps live notes: '
          'summary, decisions, action items and questions for you. Ask it anything about the meeting while it runs.',
          style: t.bodyMedium),
      const SizedBox(height: 8),
      Text('In-person meetings: put the phone on the table. Online calls: run the call on another device (laptop) '
          'near the phone — phones don\'t let one app hear another app\'s call audio.', style: t.bodySmall),
      const SizedBox(height: 20),
      TextField(controller: _title, decoration: const InputDecoration(labelText: 'Meeting name (optional)')),
      const SizedBox(height: 16),
      FilledButton.icon(
        style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(48)),
        onPressed: _starting ? null : _start,
        icon: const Icon(Icons.hearing),
        label: Text(_starting ? 'Starting…' : 'Start listening'),
      ),
      if (last != null) ...[
        const SizedBox(height: 24),
        Text('Last meeting: ${last['title']}', style: t.titleSmall),
        const SizedBox(height: 6),
        Text('${(last['notes'] as Map?)?['summary'] ?? ''}'),
        const SizedBox(height: 6),
        Text('Minutes saved as a note and filed into your memory palace.', style: t.bodySmall),
      ],
    ]);
  }

  Widget _live(BuildContext context, MeetingSession s) {
    final t = Theme.of(context).textTheme;
    final notes = s.notes;
    final listening = s.status == 'listening';
    return Column(children: [
      Container(
        width: double.infinity,
        color: (listening ? Brand.danger : Brand.gold).withValues(alpha: 0.12),
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
        child: Row(children: [
          Icon(listening ? Icons.mic : Icons.mic_off, color: listening ? Brand.danger : Brand.gold, size: 18),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              [
                switch (s.status) {
                  'listening' => 'Listening',
                  'paused' => 'Paused',
                  'stopping' => 'Writing final notes…',
                  _ => s.status,
                },
                '${s.segments.length} lines',
                if (s.updating) 'updating notes',
                if (s.queuedOffline) '${s.pendingSegments} lines waiting for the network',
                if (s.transcriber.onDevice) 'speech-to-text on this phone',
              ].join(' · '),
              style: t.bodySmall,
            ),
          ),
        ]),
      ),
      if (s.lastError != null || s.info != null)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 6, 16, 0),
          child: Text(s.lastError ?? s.info!, style: t.bodySmall?.copyWith(color: s.lastError != null ? Brand.warning : null)),
        ),
      Expanded(
        child: ListView(padding: const EdgeInsets.all(16), children: [
          Text('Live notes', style: t.titleSmall),
          const SizedBox(height: 6),
          Text('${notes['summary']}'.isEmpty ? 'Notes appear after the first few sentences.' : '${notes['summary']}'),
          for (final (label, key) in const [
            ('Decisions', 'decisions'),
            ('Action items', 'action_items'),
            ('Questions for you', 'questions_for_user'),
            ('Key points', 'key_points'),
          ])
            if ((notes[key] as List? ?? const []).isNotEmpty) ...[
              const SizedBox(height: 12),
              Text(label, style: t.labelLarge),
              for (final item in notes[key] as List)
                Padding(
                  padding: const EdgeInsets.only(top: 4),
                  child: Text(item is Map
                      ? '• ${item['owner'] ?? ''}${item['owner'] != null ? ' — ' : ''}${item['item'] ?? item}'
                          '${'${item['due'] ?? ''}'.isEmpty ? '' : ' (due ${item['due']})'}'
                      : '• $item'),
                ),
            ],
          const Divider(height: 32),
          Text('Transcript', style: t.titleSmall),
          const SizedBox(height: 6),
          for (final seg in s.segments.reversed.take(60).toList().reversed)
            Padding(
              padding: const EdgeInsets.only(bottom: 4),
              child: Text('${seg['text']}', style: t.bodySmall),
            ),
          if (s.partial.isNotEmpty) Text(s.partial, style: t.bodySmall?.copyWith(fontStyle: FontStyle.italic, color: Brand.muted)),
        ]),
      ),
      SafeArea(
        top: false,
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Row(children: [
            Expanded(
              child: OutlinedButton.icon(
                onPressed: s.status == 'stopping' ? null : () => listening ? ref.read(meetingProvider).pause() : ref.read(meetingProvider).resume(),
                icon: Icon(listening ? Icons.pause : Icons.play_arrow),
                label: Text(listening ? 'Pause' : 'Resume'),
              ),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: FilledButton.icon(
                onPressed: s.status == 'stopping'
                    ? null
                    : () async {
                        final messenger = ScaffoldMessenger.of(context);
                        await ref.read(meetingProvider).stop();
                        messenger.showSnackBar(const SnackBar(content: Text('Minutes saved to Notes and filed into memory.')));
                      },
                icon: const Icon(Icons.stop),
                label: const Text('Stop & save'),
              ),
            ),
          ]),
        ),
      ),
    ]);
  }
}

String meetingDuration(MeetingSession s) => '${DateTime.now().difference(s.startedAt).inMinutes} min';
