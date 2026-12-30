import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

const _ua = 'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Mobile Safari/537.36';

class WebError implements Exception {
  WebError(this.message);

  final String message;

  @override
  String toString() => message;
}

String _decodeEntities(String s) => s
    .replaceAll('&amp;', '&')
    .replaceAll('&lt;', '<')
    .replaceAll('&gt;', '>')
    .replaceAll('&quot;', '"')
    .replaceAll('&#x27;', "'")
    .replaceAll('&#39;', "'")
    .replaceAll('&nbsp;', ' ')
    .replaceAllMapped(RegExp(r'&#(\d+);'), (m) => String.fromCharCode(int.parse(m.group(1)!)));

String _stripTags(String html) => _decodeEntities(html.replaceAll(RegExp(r'<[^>]+>'), '')).replaceAll(RegExp(r'\s+'), ' ').trim();

/// Web search from the phone (DuckDuckGo's HTML endpoint — no key). Ren's search_web, on device.
Future<List<Map<String, String>>> webSearch(String query, {int limit = 8, http.Client? client}) async {
  final c = client ?? http.Client();
  try {
    final res = await c
        .post(Uri.parse('https://html.duckduckgo.com/html/'), headers: {'User-Agent': _ua}, body: {'q': query})
        .timeout(const Duration(seconds: 20));
    if (res.statusCode >= 400) throw WebError('Search answered ${res.statusCode}.');
    return parseDuckDuckGo(res.body, limit: limit);
  } on WebError {
    rethrow;
  } catch (e) {
    throw WebError("Search isn't reachable right now.");
  } finally {
    if (client == null) c.close();
  }
}

List<Map<String, String>> parseDuckDuckGo(String html, {int limit = 8}) {
  final out = <Map<String, String>>[];
  final blocks = html.split(RegExp(r'class="result__body|class="result results_links'));
  for (final b in blocks.skip(1)) {
    final a = RegExp(r'class="result__a"[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>').firstMatch(b);
    if (a == null) continue;
    var href = _decodeEntities(a.group(1)!);
    final redirect = RegExp(r'[?&]uddg=([^&]+)').firstMatch(href);
    if (redirect != null) href = Uri.decodeComponent(redirect.group(1)!);
    if (href.startsWith('//')) href = 'https:$href';
    if (href.contains('duckduckgo.com/y.js')) continue; // ads
    final snippet = RegExp(r'class="result__snippet"[^>]*>([\s\S]*?)</(?:a|div)>').firstMatch(b);
    out.add({'title': _stripTags(a.group(2)!), 'url': href, 'snippet': snippet == null ? '' : _stripTags(snippet.group(1)!)});
    if (out.length >= limit) break;
  }
  return out;
}

bool _privateHost(String host) {
  final h = host.toLowerCase();
  if (h == 'localhost' || h.endsWith('.local') || h.endsWith('.internal')) return true;
  final ip = InternetAddress.tryParse(h);
  if (ip == null) return false;
  if (ip.isLoopback || ip.isLinkLocal) return true;
  final b = ip.rawAddress;
  if (ip.type == InternetAddressType.IPv4) {
    return b[0] == 10 || (b[0] == 172 && b[1] >= 16 && b[1] <= 31) || (b[0] == 192 && b[1] == 168) || b[0] == 0;
  }
  return (b[0] & 0xfe) == 0xfc; // IPv6 unique local
}

/// Reads a public web page as text (title + readable text). Ren's search_fetch, on device.
Future<Map<String, dynamic>> webRead(String url, {int maxChars = 8000, http.Client? client}) async {
  final uri = Uri.tryParse(url.trim());
  if (uri == null || !(uri.scheme == 'https' || uri.scheme == 'http') || uri.host.isEmpty) {
    throw WebError('Give a full http(s) URL.');
  }
  if (_privateHost(uri.host)) throw WebError('Private and local addresses are not fetched.');
  final c = client ?? http.Client();
  try {
    final res = await c.get(uri, headers: {'User-Agent': _ua, 'Accept': 'text/html,text/plain,application/json'})
        .timeout(const Duration(seconds: 25));
    if (res.statusCode >= 400) throw WebError('The page answered ${res.statusCode}.');
    final type = res.headers['content-type'] ?? '';
    final body = res.bodyBytes.length > 3 * 1024 * 1024 ? utf8.decode(res.bodyBytes.sublist(0, 3 * 1024 * 1024), allowMalformed: true) : res.body;
    String title = '';
    String text;
    if (type.contains('html') || body.trimLeft().startsWith('<')) {
      title = _stripTags(RegExp(r'<title[^>]*>([\s\S]*?)</title>', caseSensitive: false).firstMatch(body)?.group(1) ?? '');
      var html = body.replaceAll(RegExp(r'<(script|style|noscript|svg|nav|footer|header|form)[\s\S]*?</\1>', caseSensitive: false), ' ');
      html = html.replaceAll(RegExp(r'<(br|/p|/div|/li|/h[1-6]|/tr)[^>]*>', caseSensitive: false), '\n');
      text = _decodeEntities(html.replaceAll(RegExp(r'<[^>]+>'), ' '))
          .replaceAll(RegExp(r'[ \t]+'), ' ')
          .replaceAll(RegExp(r'\n\s*\n+'), '\n\n')
          .trim();
    } else {
      text = body;
    }
    return {
      'url': uri.toString(),
      'title': title,
      'text': text.length > maxChars ? '${text.substring(0, maxChars)}…' : text,
      if (text.length > maxChars) 'note': 'truncated from ${text.length} characters',
    };
  } on WebError {
    rethrow;
  } catch (e) {
    throw WebError("Couldn't read that page.");
  } finally {
    if (client == null) c.close();
  }
}
