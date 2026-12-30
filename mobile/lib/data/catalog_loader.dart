import 'dart:convert';

import 'package:flutter/services.dart';

import '../core/config.dart';

const regionNames = {'IN': 'India', 'US': 'United States', 'AU': 'Australia', 'AE': 'United Arab Emirates'};

/// The regional app catalog ships with the app (assets/catalog, copied from the backend catalog). Merges a region's
/// consumer apps with the shared productive apps and their per-region overrides — the same rules as the server.
class CatalogLoader {
  CatalogLoader([AssetBundle? bundle]) : _bundle = bundle ?? rootBundle;

  final AssetBundle _bundle;
  Map<String, dynamic>? _common;

  Future<Map<String, dynamic>> common() async =>
      _common ??= jsonDecode(await _bundle.loadString('assets/catalog/common.json')) as Map<String, dynamic>;

  Future<Map<String, dynamic>> region(String code) async {
    code = code.toUpperCase();
    if (!regionNames.containsKey(code)) throw ArgumentError('Unknown region $code');
    final c = await common();
    final local = jsonDecode(await _bundle.loadString('assets/catalog/$code.json')) as Map<String, dynamic>;
    final apps = [
      for (final a in (local['apps'] as List)) {...(a as Map).cast<String, dynamic>(), 'region': code},
      for (final base in (c['productive_apps'] as List))
        () {
          final app = Map<String, dynamic>.from(base as Map);
          final override = ((app.remove('regions') as Map?) ?? const {})[code];
          if (override is Map) app.addAll(override.cast<String, dynamic>());
          return {...app, 'region': code};
        }(),
    ];
    final enabled = kEnabledServices.split(',').map((s) => s.trim().toLowerCase()).toSet();
    return {
      'region': code,
      'name': regionNames[code],
      'version': '${c['version']}'.compareTo('${local['version']}') >= 0 ? c['version'] : local['version'],
      'currency': local['currency'],
      'apps': apps,
      'services': [
        for (final s in (c['services'] as List? ?? const []))
          if (((s as Map)['regions'] as List).contains(code)) {...s.cast<String, dynamic>(), 'enabled': enabled.contains(s['id'])},
      ],
      'policy': c['policy'],
      'etag': c['version'],
    };
  }
}
