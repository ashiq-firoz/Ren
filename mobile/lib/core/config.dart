/// Build-time defaults. The app is standalone: it talks to NVIDIA's API directly and keeps everything else on the
/// phone. The API key is entered on first launch and stored in the platform keystore.
///
/// `--dart-define=NVIDIA_API_KEY=...` pre-fills the key for a personal development build only — a key compiled
/// into an APK can be extracted from it, so never ship a build made that way.
const String kNvidiaBaseUrl = String.fromEnvironment('NVIDIA_BASE_URL', defaultValue: 'https://integrate.api.nvidia.com/v1');
const String kDefaultModel = String.fromEnvironment('NVIDIA_MODEL', defaultValue: 'nvidia/nemotron-3.5-super-vl-120b-a12b');
const String kDevApiKey = String.fromEnvironment('NVIDIA_API_KEY');

const String kAppName = 'Rin';
const String kAppTagline = 'by F69 Labs';
const String kAppVersion = '1.0.0'; // keep in step with pubspec.yaml

/// How long an idle app browser session stays open before it is closed (FR-4.4).
const Duration kBrowserIdleTimeout = Duration(minutes: 5);

/// At most this many app sessions are kept open at once; the least recently used one closes first.
const int kMaxBrowserSessions = 3;

/// Characters of page text sent to the agent per read.
const int kPageTextChars = 6000;

/// Agent loop: model ⇄ tools rounds per message, and conversation messages kept in the prompt.
const int kMaxAgentSteps = 14;
const int kHistoryMessages = 30;

/// Un-filed messages before a conversation is folded into a memory chapter.
const int kChapterEvery = 8;

/// Meeting listener: the transcript is checked every [kMeetingTickMs] and new text goes to NVIDIA as soon as the
/// previous update has finished — never more than [kMeetingMaxRequestsPerMinute] requests a minute (NVIDIA's API is
/// rate-limited per minute; one request per 300 ms would be rejected).
const int kMeetingTickMs = 300;
const int kMeetingMaxRequestsPerMinute = 20;

/// Official agent APIs (Swiggy MCP): the phone catches the OAuth redirect on this loopback port.
const int kOAuthLoopbackPort = 47821;
const String kEnabledServices = String.fromEnvironment('PA_ENABLED_SERVICES', defaultValue: 'swiggy');
