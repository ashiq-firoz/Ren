/// The agent's tools (OpenAI function-calling format). All run on the phone.
library;

Map<String, dynamic> _fn(String name, String description, [Map<String, dynamic> props = const {}, List<String> required = const []]) => {
      'type': 'function',
      'function': {
        'name': name,
        'description': description,
        'parameters': {'type': 'object', 'properties': props, 'required': required},
      },
    };

const _s = {'type': 'string'};
Map<String, dynamic> _d(String description, [String type = 'string']) => {'type': type, 'description': description};

/// Tools that wait for the user (dialogs, payment, sign-in) — the UI marks them differently.
const userTools = {'confirm_action', 'request_secure_card_entry', 'handoff_payment', 'open_payment_link'};

final List<Map<String, dynamic>> toolSpecs = [
  // memory palace
  _fn('recall_memory', 'Search the memory palace for facts from past conversations and meetings (people, plans, '
      'purchases, what someone said). Returns matching facts with their chapter.',
      {'query': _d("what to look for, e.g. 'new car'"), 'days_back': _d('only the last N days (optional)', 'number')}, ['query']),
  _fn('read_chapter', 'Read one memory chapter with all its detail facts.', {'chapter_id': _s}, ['chapter_id']),
  _fn('remember', 'Save a durable fact (a preference, an address, a person, a plan).', {
    'fact': _d('self-contained sentence'),
    'subjects': {'type': 'array', 'items': _s, 'description': 'people/places/things it is about'},
    'entity_type': {'type': 'string', 'enum': ['person', 'place', 'event', 'preference', 'plan', 'purchase', 'fact']},
  }, ['fact']),
  // Ren's skills
  _fn('list_skills', "List Ren's playbooks and specialists you can use (optionally by category).",
      {'category': _d('research, productivity, communications, finance, legal, sales, hr, engineering, data, knowledge, operations, specialist')}),
  _fn('use_skill', "Load one of Ren's playbooks (or specialist:<slug> for a specialist's way of working) and follow it.",
      {'slug': _d('e.g. research-company, meeting-minutes, specialist:researcher')}, ['slug']),
  // research
  _fn('web_search', 'Search the web. Returns titles, URLs and snippets.', {'query': _s}, ['query']),
  _fn('web_read', 'Read a public web page as text (title + readable text).', {'url': _s}, ['url']),
  _fn('calculate', 'Exact arithmetic: + - * / % ^, parentheses, sqrt, round(x, digits), min, max, pow, log, ln, pi.',
      {'expression': _d('e.g. (349 + 49) * 1.05')}, ['expression']),
  // notes (Ren's documents become Markdown notes)
  _fn('save_note', 'Save a document as a note (Markdown): briefs, minutes, drafts, lists, tables. Pass id to update.',
      {'title': _s, 'content': _d('Markdown'), 'id': _d('existing note id to update (optional)')}, ['title', 'content']),
  _fn('list_notes', 'List saved notes (optionally matching text).', {'query': _s}),
  _fn('read_note', 'Read a saved note by id or title.', {'note': _d('id or title')}, ['note']),
  // meetings
  _fn('start_meeting_listener', "Start listening to a meeting or conversation through the phone's microphone and "
      'take live notes. Only when the user asks you to listen.', {'title': _d('what the meeting is, e.g. "Design review"')}),
  _fn('meeting_notes', 'Get the live notes and recent transcript of the meeting being listened to (or the last one).'),
  _fn('stop_meeting_listener', 'Stop listening. Final notes are written, saved as minutes and filed into memory.'),
  // apps
  _fn('list_apps', "List the apps in the user's region catalog with connection status, web-support confidence and the "
      'link actions for open_native_app.'),
  _fn('list_service_tools', 'List the tools of a connected official service (swiggy_food, swiggy_instamart, '
      'swiggy_dineout) with arguments and which ones need confirmation.', {'service': _s}, ['service']),
  _fn('call_service', 'Call one tool of a connected official service. Orders, checkout, bookings, cancellations and '
      "address changes ask the user to confirm first.", {
    'service': _s,
    'tool': _s,
    'arguments': {'type': 'object', 'description': "the tool's arguments as listed by list_service_tools"},
  }, ['service', 'tool']),
  _fn('browser_open', 'Open a connected app (its home page, or a URL on its own site) in the agent browser and read it.',
      {'app_id': _s, 'url': _d("optional https URL on the app's own site")}, ['app_id']),
  _fn('browser_read', 'Read the current page: title, URL, visible text and interactive elements as [e<n>] ids.',
      {'app_id': _d('defaults to the last app used'), 'focus': _d('text to prioritise')}),
  _fn('browser_click', 'Click an element from the latest page read; returns the page after the click.',
      {'element_id': _d('e.g. e12'), 'app_id': _s}, ['element_id']),
  _fn('browser_type', 'Type into an input from the latest page read (search, address, notes). Refused for '
      'password, OTP, PIN and card fields.', {'element_id': _s, 'text': _s, 'submit': _d('press Enter after', 'boolean'), 'app_id': _s},
      ['element_id', 'text']),
  _fn('browser_scroll', 'Scroll the page and read it again.', {'direction': {'type': 'string', 'enum': ['down', 'up']}, 'app_id': _s}),
  _fn('browser_back', 'Go back one page in the agent browser.', {'app_id': _s}),
  _fn('browser_show', 'Show the agent browser to the user (they watch or take over), with a note.', {'app_id': _s, 'note': _s}),
  _fn('browser_close', "Close an app's browser session.", {'app_id': _s}),
  _fn('open_native_app', "Hand off to the app installed on the phone (or its website) with one of the app's link "
      'actions from list_apps, e.g. search, ride, open.', {
    'app_id': _s,
    'action': _d("link action, e.g. 'search' or 'open'"),
    'params': {'type': 'object', 'description': 'values for the link template, e.g. {"query": ...}'},
  }, ['app_id']),
  _fn('confirm_action', 'Ask the user to confirm an irreversible step (order, booking, ride, send, cancel). Returns '
      'confirmed true/false.', {'summary': _d('one line incl. total price'), 'app_id': _s}, ['summary']),
  _fn('request_secure_card_entry', 'Open the secure card sheet; the card goes straight into the payment page and you '
      'only learn whether it was filled.', {'app_id': _s, 'reason': _s}),
  _fn('handoff_payment', "Hand the payment step to the user on the app's page (UPI/wallets open their payment app). "
      'Returns completed/cancelled/failed.', {'app_id': _s, 'amount': _d("e.g. '₹349'"), 'note': _s}),
  _fn('open_payment_link', "Open a service's HTTPS payment link outside the app so the user pays in their own UPI app. "
      'Verify with the service\'s payment-status tool afterwards.',
      {'url': _d('payment_link from the service result'), 'app_id': _s, 'amount': _s}, ['url']),
  _fn('schedule_reminder', 'Schedule a local notification (works with the screen off).', {
    'title': _s,
    'body': _s,
    'at': _d('ISO-8601 local time, e.g. 2026-11-02T18:30:00'),
    'in_minutes': _d('alternative to at', 'number'),
  }, ['title']),
];
