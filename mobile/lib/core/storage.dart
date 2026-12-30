import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Secrets (model provider keys, service tokens) live in the platform keystore (iOS Keychain / Android
/// Keystore-backed storage); everything else that is safe in plain app storage lives in shared preferences.
class Store {
  Store._(this._prefs, this._secure);

  final SharedPreferences _prefs;
  final FlutterSecureStorage _secure;

  static Future<Store> open({FlutterSecureStorage secure = const FlutterSecureStorage()}) async =>
      Store._(await SharedPreferences.getInstance(), secure);

  // ---- secure
  Future<String?> readSecret(String key) => _secure.read(key: key);
  Future<void> writeSecret(String key, String? value) =>
      value == null ? _secure.delete(key: key) : _secure.write(key: key, value: value);

  // ---- plain
  Map<String, dynamic>? readJson(String key) {
    final raw = _prefs.getString(key);
    if (raw == null) return null;
    try {
      return jsonDecode(raw) as Map<String, dynamic>;
    } catch (_) {
      return null;
    }
  }

  Future<void> writeJson(String key, Map<String, dynamic>? value) =>
      value == null ? _prefs.remove(key) : _prefs.setString(key, jsonEncode(value));

  String? getString(String key) => _prefs.getString(key);
  Future<void> setString(String key, String? value) =>
      value == null ? _prefs.remove(key) : _prefs.setString(key, value);
  bool getBool(String key, {bool fallback = false}) => _prefs.getBool(key) ?? fallback;
  Future<void> setBool(String key, bool value) => _prefs.setBool(key, value);

  /// Settings → Erase this phone's data.
  Future<void> clearAll() async {
    await _prefs.clear();
    await _secure.deleteAll();
  }
}
