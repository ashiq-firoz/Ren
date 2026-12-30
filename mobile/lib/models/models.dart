import '../security/page_policy.dart';

List<String> _strings(dynamic v) => (v as List? ?? const []).map((e) => '$e').toList();

class LinkTemplate {
  LinkTemplate({required this.template, required this.params, required this.verified});

  factory LinkTemplate.fromJson(Map<String, dynamic> j) => LinkTemplate(
        template: j['template'] as String,
        params: (j['params'] as Map? ?? const {}).map((k, v) => MapEntry('$k', '$v')),
        verified: j['verified'] == true,
      );

  final String template;
  final Map<String, String> params;
  final bool verified;
}

/// One app of the regional catalog (remote config, spec §8).
class CatalogApp {
  CatalogApp({
    required this.id,
    required this.name,
    required this.category,
    required this.kind,
    required this.url,
    required this.domains,
    required this.confidence,
    required this.webSupport,
    required this.notes,
    required this.mode,
    required this.desktopUserAgent,
    required this.fallback,
    required this.brandColor,
    required this.androidPackage,
    required this.links,
    required this.officialApi,
    SignInSpec? signIn,
  }) : signIn = signIn ?? SignInSpec(url: url);

  factory CatalogApp.fromJson(Map<String, dynamic> j) {
    final integration = (j['integration'] as Map?)?.cast<String, dynamic>() ?? const {};
    final handoff = (j['handoff'] as Map?)?.cast<String, dynamic>() ?? const {};
    final links = (handoff['links'] as Map?)?.cast<String, dynamic>() ?? const {};
    return CatalogApp(
      id: j['id'] as String,
      name: j['name'] as String,
      category: j['category'] as String,
      kind: j['kind'] as String? ?? '',
      url: j['url'] as String,
      domains: _strings(j['domains']),
      confidence: j['confidence'] as String? ?? 'U',
      webSupport: j['webSupport'] as String? ?? '',
      notes: j['notes'] as String? ?? '',
      mode: integration['mode'] as String? ?? 'web',
      desktopUserAgent: integration['userAgent'] == 'desktop',
      fallback: integration['fallback'] as String?,
      brandColor: j['brandColor'] as String?,
      androidPackage: handoff['androidPackage'] as String?,
      links: links.map((k, v) => MapEntry(k, LinkTemplate.fromJson((v as Map).cast<String, dynamic>()))),
      officialApi: integration['officialApi'] as String?,
      signIn: j['signIn'] is Map ? SignInSpec.fromJson((j['signIn'] as Map).cast<String, dynamic>(), j['url'] as String) : null,
    );
  }

  final String id;
  final String name;
  final String category;
  final String kind;
  final String url;
  final List<String> domains;
  final String confidence;
  final String webSupport;
  final String notes;

  /// web | web_desktop | handoff | external
  final String mode;
  final bool desktopUserAgent;
  final String? fallback;
  final String? brandColor;
  final String? androidPackage;
  final Map<String, LinkTemplate> links;
  final String? officialApi;

  /// Where and how you sign in to this app on the web (the connect flow opens this directly).
  final SignInSpec signIn;

  bool get agentCanBrowse => mode != 'external';

  String get modeLabel => switch (mode) {
        'web' => 'Agent browser',
        'web_desktop' => 'Agent browser (desktop site)',
        'handoff' => 'Hands off to the app',
        _ => 'Opens for you',
      };

  bool ownsHost(String host) {
    final h = host.toLowerCase();
    return domains.any((d) => h == d || h.endsWith('.$d'));
  }
}

/// How to sign in to an app: its own login page, or (for sites whose login is a pop-up) the site plus the button
/// labels Rin taps to open it. `method: app` = no web sign-in (e.g. Google blocks embedded browsers); Rin uses the app.
class SignInSpec {
  const SignInSpec({required this.url, this.method = 'web', this.click = const [], this.verified = false, this.note = ''});

  factory SignInSpec.fromJson(Map<String, dynamic> j, String fallbackUrl) => SignInSpec(
        method: j['method'] as String? ?? 'web',
        url: j['url'] as String? ?? fallbackUrl,
        click: _strings(j['click']),
        verified: j['verified'] == true,
        note: j['note'] as String? ?? '',
      );

  /// web | app
  final String method;
  final String url;

  /// Button labels that open the site's login pop-up (tried in order) when no login form is showing.
  final List<String> click;

  /// The URL / labels were checked against the live site.
  final bool verified;
  final String note;

  bool get inApp => method == 'app';

  String get host => Uri.tryParse(url)?.host ?? url;
}

class Catalog {
  Catalog({
    required this.region,
    required this.name,
    required this.version,
    required this.currency,
    required this.apps,
    required this.policy,
    required this.etag,
  });

  factory Catalog.fromJson(Map<String, dynamic> j) => Catalog(
        region: j['region'] as String,
        name: j['name'] as String,
        version: j['version'] as String,
        currency: j['currency'] as String?,
        apps: (j['apps'] as List).map((a) => CatalogApp.fromJson((a as Map).cast<String, dynamic>())).toList(),
        policy: PagePolicy.fromJson((j['policy'] as Map).cast<String, dynamic>()),
        etag: j['etag'] as String?,
      );

  final String region;
  final String name;
  final String version;
  final String? currency;
  final List<CatalogApp> apps;
  final PagePolicy policy;
  final String? etag;

  CatalogApp? app(String id) {
    for (final a in apps) {
      if (a.id == id) return a;
    }
    return null;
  }

  CatalogApp? appForHost(String host) {
    for (final a in apps) {
      if (a.ownsHost(host)) return a;
    }
    return null;
  }
}

/// An official agent API for some catalog apps (e.g. Swiggy MCP for Swiggy + Instamart).
class ServiceInfo {
  ServiceInfo({
    required this.id,
    required this.name,
    required this.appIds,
    required this.availability,
    required this.enabled,
    required this.notes,
    required this.status,
    required this.servers,
  });

  factory ServiceInfo.fromJson(Map<String, dynamic> j) => ServiceInfo(
        id: j['id'] as String,
        name: j['name'] as String,
        appIds: _strings(j['app_ids']),
        availability: j['availability'] as String? ?? 'available',
        enabled: j['enabled'] == true,
        notes: j['notes'] as String? ?? '',
        status: j['status'] as String? ?? 'not_connected',
        servers: (j['servers'] as List? ?? const []).map((s) => '${(s as Map)['name']}').toList(),
      );

  final String id;
  final String name;
  final List<String> appIds;
  final String availability;
  final bool enabled;
  final String notes;

  /// not_connected | connected | reauth_required
  final String status;
  final List<String> servers;

  bool get connected => status == 'connected';
}

class Connection {
  Connection({required this.appId, required this.region, required this.status});

  factory Connection.fromJson(Map<String, dynamic> j) =>
      Connection(appId: j['app_id'] as String, region: j['region'] as String, status: j['status'] as String);

  final String appId;
  final String region;

  /// connected | reauth_required
  final String status;

  bool get needsSignIn => status == 'reauth_required';
}

class Conversation {
  Conversation({required this.id, required this.title, required this.lastMessageAt, required this.messageCount});

  factory Conversation.fromJson(Map<String, dynamic> j) => Conversation(
        id: j['id'] as String,
        title: j['title'] as String? ?? 'Conversation',
        lastMessageAt: DateTime.tryParse(j['last_message_at'] as String? ?? '')?.toLocal(),
        messageCount: j['message_count'] as int? ?? 0,
      );

  final String id;
  final String title;
  final DateTime? lastMessageAt;
  final int messageCount;
}

/// An image the user attaches to a message (camera or gallery).
class PickedImage {
  PickedImage(this.bytes) : mime = bytes.length > 4 && bytes[0] == 0x89 && bytes[1] == 0x50 ? 'image/png' : 'image/jpeg';

  final List<int> bytes;
  final String mime;
}

/// A tool step shown inside an agent bubble.
class ToolStep {
  ToolStep({required this.id, required this.name, this.summary, this.ok, this.running = true});

  final String id;
  final String name;
  String? summary;
  bool? ok;
  bool running;

  String get label => switch (name) {
        'browser_open' => 'Opening app',
        'browser_read' => 'Reading the page',
        'browser_click' => 'Tapping',
        'browser_type' => 'Typing',
        'browser_scroll' => 'Scrolling',
        'browser_back' => 'Going back',
        'browser_show' => 'Showing you the page',
        'browser_close' => 'Closing app',
        'open_native_app' => 'Opening the app',
        'confirm_action' => 'Asking you to confirm',
        'request_secure_card_entry' => 'Secure card entry',
        'handoff_payment' => 'Payment — your turn',
        'open_payment_link' => 'Pay in your UPI app',
        'list_service_tools' => 'Checking the service',
        'call_service' => 'Using the official API',
        'list_skills' => "Looking through Ren's skills",
        'use_skill' => 'Following a playbook',
        'web_search' => 'Searching the web',
        'web_read' => 'Reading a page',
        'calculate' => 'Calculating',
        'save_note' => 'Saving a note',
        'list_notes' => 'Checking your notes',
        'read_note' => 'Reading a note',
        'start_meeting_listener' => 'Starting to listen',
        'meeting_notes' => 'Checking the meeting',
        'stop_meeting_listener' => 'Writing the minutes',
        'schedule_reminder' => 'Setting a reminder',
        'recall_memory' => 'Searching memory',
        'read_chapter' => 'Reading a memory chapter',
        'remember' => 'Saving to memory',
        'list_apps' => 'Checking your apps',
        _ => name,
      };
}

/// One bubble in the chat: the user's message, or an agent run (text segments interleaved with tool steps).
class ChatItem {
  ChatItem.user({required this.id, required String text, this.images = const [], this.modality = 'text'})
      : role = 'user',
        runId = null {
    parts.add(text);
  }

  ChatItem.agent({required this.id, this.runId}) : role = 'agent', images = const [], modality = 'text';

  ChatItem.notice({required this.id, required String text})
      : role = 'notice',
        runId = null,
        images = const [],
        modality = 'text' {
    parts.add(text);
  }

  final String id;
  final String role;
  final String? runId;
  final List<Object> images; // Uint8List (just sent) or String attachment names (history)
  final String modality;

  /// String (text segment) or ToolStep, in order.
  final List<Object> parts = [];
  bool streaming = false;
  String? error;

  String get text => parts.whereType<String>().join('\n\n').trim();

  void appendToken(String token) {
    if (parts.isNotEmpty && parts.last is String) {
      parts[parts.length - 1] = (parts.last as String) + token;
    } else {
      parts.add(token);
    }
  }

  /// Replace the streamed text of the current segment with the saved, canonical text.
  void settleSegment(String content) {
    if (content.isEmpty) return;
    if (parts.isNotEmpty && parts.last is String) {
      parts[parts.length - 1] = content;
    } else {
      parts.add(content);
    }
  }
}

class MemoryNode {
  MemoryNode({required this.id, required this.entityType, required this.content, required this.subjects, this.createdAt});

  factory MemoryNode.fromJson(Map<String, dynamic> j) => MemoryNode(
        id: j['id'] as String,
        entityType: j['entity_type'] as String? ?? 'fact',
        content: j['content'] as String? ?? '',
        subjects: _strings(j['subjects']),
        createdAt: DateTime.tryParse(j['created_at'] as String? ?? '')?.toLocal(),
      );

  final String id;
  final String entityType;
  final String content;
  final List<String> subjects;
  final DateTime? createdAt;
}

class MemoryChapter {
  MemoryChapter({
    required this.id,
    required this.heading,
    required this.summary,
    this.conversationTitle,
    this.createdAt,
    this.nodeCount = 0,
    this.nodes = const [],
  });

  factory MemoryChapter.fromJson(Map<String, dynamic> j) => MemoryChapter(
        id: j['id'] as String,
        heading: j['heading'] as String? ?? '',
        summary: j['summary'] as String? ?? '',
        conversationTitle: j['conversation_title'] as String?,
        createdAt: DateTime.tryParse(j['created_at'] as String? ?? '')?.toLocal(),
        nodeCount: j['node_count'] as int? ?? 0,
        nodes: (j['nodes'] as List? ?? const [])
            .map((n) => MemoryNode.fromJson((n as Map).cast<String, dynamic>()))
            .toList(),
      );

  final String id;
  final String heading;
  final String summary;
  final String? conversationTitle;
  final DateTime? createdAt;
  final int nodeCount;
  final List<MemoryNode> nodes;
}
