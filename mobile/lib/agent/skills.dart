import 'dart:convert';

import 'package:flutter/services.dart';

/// Ren's skill set, copied into the app (assets/ren, via tool/sync_assets.py): 25 playbooks and Ren's specialist
/// personas. The single on-phone agent loads a playbook or a specialist's way of working when a task needs it.
class SkillLibrary {
  SkillLibrary(this.skills, this.specialists);

  final List<Map<String, dynamic>> skills;
  final List<Map<String, dynamic>> specialists;

  static Future<SkillLibrary> load([AssetBundle? bundle]) async {
    final b = bundle ?? rootBundle;
    final s = jsonDecode(await b.loadString('assets/ren/skills.json')) as Map<String, dynamic>;
    final p = jsonDecode(await b.loadString('assets/ren/specialists.json')) as Map<String, dynamic>;
    return SkillLibrary((s['skills'] as List).cast<Map<String, dynamic>>(),
        (p['specialists'] as List).cast<Map<String, dynamic>>());
  }

  /// One line per skill for the system prompt.
  String promptIndex() => [
        for (final s in skills) '- ${s['slug']}: ${s['description']}',
        for (final p in specialists) '- specialist:${p['slug']}: work like Ren\'s ${p['name']} (${p['role']})',
      ].join('\n');

  List<Map<String, dynamic>> list({String? category}) => [
        for (final s in skills)
          if (category == null || s['category'] == category)
            {'slug': s['slug'], 'name': s['name'], 'category': s['category'], 'description': s['description']},
        for (final p in specialists)
          if (category == null || category == 'specialist')
            {'slug': 'specialist:${p['slug']}', 'name': p['name'], 'category': 'specialist', 'description': p['description']},
      ];

  /// The playbook (or specialist brief) for the agent to follow, adapted to the phone's tools.
  Map<String, dynamic>? use(String slug) {
    if (slug.startsWith('specialist:')) {
      final p = specialists.where((x) => x['slug'] == slug.substring('specialist:'.length)).firstOrNull;
      if (p == null) return null;
      return {
        'specialist': p['name'],
        'how_to_work': p['prompt'],
        'phone_note': 'Apply this way of working with the tools you have on the phone (web_search, web_read, '
            'the agent browser, save_note, recall_memory, calculate). Deliverables become notes (save_note).',
      };
    }
    final s = skills.where((x) => x['slug'] == slug).firstOrNull;
    if (s == null) return null;
    final specialist = specialists.where((x) => x['slug'] == s['specialist']).firstOrNull;
    return {
      'skill': s['name'],
      'inputs': s['inputs'],
      'instructions': s['instructions'],
      'phone_tools': s['phone_tools'],
      'specialist_brief': ?specialist?['prompt'],
      'phone_note': "These steps were written for Ren's server tools. On the phone use: "
          "${(s['phone_tools'] as List).join('; ')}. Files like output/x.docx or .xlsx become a note via save_note "
          '(Markdown; tables for spreadsheets). Skip steps that need a tool the phone lacks and say so briefly.',
    };
  }
}
