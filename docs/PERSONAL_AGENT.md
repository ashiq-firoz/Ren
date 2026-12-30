# Rin by F69 Labs — standalone personal agent app

**Rin** — its icon is a Japanese maple leaf — is a phone app where you chat (text, photo or voice)
with one agent. It is a separate product from Ren that lives in
the same repo. The agent:
- uses the apps you connect: Swiggy, Zomato, Blinkit, Flipkart, Amazon.in, MakeMyTrip, Uber…
- researches the web and writes notes
- listens to meetings when you ask
- remembers across conversations in a memory palace
- never sees, types or stores a password, one-time code or payment detail.

**It runs entirely on the phone.** No backend, no account. The app calls the model provider directly (NVIDIA by
default; any OpenAI-compatible provider can be added in Settings). Everything else stays in the app's private
storage. How to run it: [mobile/RUN.md](../mobile/RUN.md).

| Part | Where |
|---|---|
| App | `mobile/lib/` — Riverpod, `flutter_inappwebview`, local notifications, WorkManager, foreground service |
| Model providers + client (streaming, tool calls, prompted-tool fallback, retries) | `lib/llm/` |
| Agent loop + tools | `lib/agent/runtime.dart`, `tool_specs.dart`, `device_tools.dart`, `web_tools.dart`, `calc.dart`, `skills.dart` |
| Memory palace, chats, notes, meetings, audit (JSON stores in app storage) | `lib/memory/palace.dart`, `lib/data/local_db.dart` |
| Meeting listener (on-device STT, 300 ms ticks, live notes) | `lib/meeting/` |
| Swiggy official agent API (OAuth + MCP client, on the phone) | `lib/connectors/` |
| App catalog + Ren's skills and specialists (copies) | `mobile/assets/` (re-copy with `mobile/tool/sync_assets.py`) |
| Tests (49) | `mobile/test/` |

The product spec this implements is *Flutter Personal Agent System — Product Specification* v0.1 (31 Oct 2026).

## Brand
- **Name:** Rin, by F69 Labs. Android/iOS id `com.f69labs.rin`; Dart package `rin`.
- **Colours** (`lib/core/theme.dart`, from the Rin UI designs): maple red `#C83228` on a warm almond canvas
  `#FAF7F2`, white cards with `#EBE6DC` hairlines, charcoal ink `#191816`, muted `#736E66` / `#9E9990`, green
  `#2D6A4F` for "connected". The launcher icon keeps the beige paper `#F3E6D6`. Dark mode mirrors the tokens
  (`#141110` canvas, `#E5574B` maple).
- **Type:** Space Grotesk for display text and labels, Hanken Grotesk for body text. Both are bundled under
  `mobile/assets/fonts` (SIL OFL), so the app looks the same offline.
- **UI kit** (`lib/ui/rin_ui.dart`): header (leaf emblem, "Rin", tag), floating pill dock (Chat · Apps · Memory ·
  Settings), hairline cards, grouped setting rows, maple switch, stepper, filter chips, app tiles, dashed notes.
- **Screens** follow the four designs (Chat hub, Apps & Connectors, Memory Palace, Settings & Models) but show only
  real data: the activity card is the newest memory chapter or the live meeting; the hub lists the apps actually
  connected; Settings lists your real providers; the design's "Swarm Logs" tab is the security log (Credential
  Lock and payment outcomes). Mock-only numbers (latency, context size, vault version) are left out.
- **First run:** name and region → model provider → **connect at least one app**. The chat opens only after the
  third step (`apps_onboarded` in the profile). Installs from before this step count as done if they already have a
  connected app.

## Connecting apps (India)
Tapping **+** on an app (or **Sign in to …** in its sheet) opens that app's **own sign-in page** inside Rin's
browser — you never have to find the Login/Account button yourself. The app counts as connected only after you
tap **I've signed in**. Each app's entry is the `signIn` block in `backend/app/personal/catalog/IN.json` (copied to
`mobile/assets/catalog/` by `mobile/tool/sync_assets.py`):

| App | Opens | Checked against the live site (7 Nov 2026) |
|---|---|---|
| Flipkart | `flipkart.com/account/login` | yes → `/login` |
| Amazon.in | `amazon.in/gp/sign-in.html` | yes → "Sign in" |
| Swiggy, Swiggy Instamart | `swiggy.com/auth` | yes → "LOGIN" page (one Swiggy account) |
| Zomato | `zomato.com/login` | yes → "Login \| Zomato" |
| BigBasket | `bigbasket.com/auth/login/` | yes (login route) |
| MakeMyTrip | `makemytrip.com/login/page/` | yes (login route); also taps "Login" |
| Uber | `auth.uber.com/v2/?next_url=m.uber.com` | yes → "Sign up or Log in with Uber" |
| Netflix | `netflix.com/in/login` | yes |
| Spotify | `accounts.spotify.com/login` → web player | yes |
| Blinkit, Zepto, Ola | the site, then Rin taps its **Login** button | no login address exists (pop-up login); unverified labels |
| YouTube | the YouTube app | Google blocks sign-in inside embedded browsers |

Why sites showed the Play Store before: Android's WebView user agent says "; wv", so Indian sites treat Rin as an
in-app browser and push their app. Rin now:
- sends a normal mobile Chrome user agent (same engine version) and no `X-Requested-With` header;
- blocks app-store and "open in app" redirects (`play.google.com/store`, `market://`, OneLink, Branch, Firebase,
  Singular `sng.link`, Adjust…) and app deep links, following an `intent://` link's web fallback when it has one.
  The page stays on the website and a note says so, with an **Open app** button if you'd rather use the app;
- still sends UPI / wallet payment links and `tel:` / `mailto:` to the phone, as before.

The sign-in screen watches the page's *structure* (is a login form or a Login button showing?) — never what you
type — to say "Looks like you're signed in". You still confirm it.
- **Icon:** the Japanese maple leaf photo `mobile/assets/brand/rin_leaf_photo.png` (interim — swap in a
  higher-resolution or illustrated version later). `mobile/tool/make_brand.py` cuts the leaf out of the paper and
  writes every icon from it: in-app, store 1024 px, Android launcher/adaptive/themed, notification silhouette,
  iOS AppIcon set. Re-run it after replacing the photo:

  ```bash
  backend/.venv/Scripts/python.exe mobile/tool/make_brand.py
  ```

  The source photo is about 430 px, so the 1024 px store icon is upscaled and slightly soft.

## Architecture

```
                        ┌──────────────────────────────── the phone ────────────────────────────────┐
 you ── text/photo/voice┤ Chat ─▶ Agent runtime (model ⇄ tools loop, streamed) ──▶ model provider ───┼──▶ NVIDIA / OpenAI /
                        │            │ tools                                         (HTTPS, your key) │   OpenRouter / Google /
                        │            ├─ memory palace · notes · Ren's skills · calculator           │   vLLM / Ollama / custom
                        │            ├─ web_search / web_read ───────────────────────────────────────┼──▶ the web
                        │            ├─ agent browser: one WebView per connected app (your sessions)─┼──▶ swiggy.com, flipkart.com…
                        │            ├─ Swiggy MCP (OAuth in the system browser, tokens in keystore) ┼──▶ mcp.swiggy.com
                        │            ├─ handoff to native apps · reminders · payments (outside app)  │
                        │            └─ meeting listener: on-device STT → 300 ms ticks → live notes  │
                        │ Guards: Credential Lock · payment rules · confirm-before-irreversible ·     │
                        │         redaction of card/OTP/password text before storage or the model     │
                        │ Storage: keystore (keys, tokens) · prefs (settings) · JSON stores (data)    │
                        └─────────────────────────────────────────────────────────────────────────────┘
```

### How a turn runs
1. The chat hands your message to the runtime. Card numbers, CVVs, OTPs and spoken passwords are removed first,
   and you're told why.
2. The runtime builds the prompt. It includes:
   - your region, connected apps and connected services
   - the latest memory chapter headings (details are fetched with `recall_memory` / `read_chapter` only when needed)
   - the index of Ren's playbooks
   - meeting status
3. It streams the model's reply. When the model calls tools, they run on the phone, results go back to the model,
   and this repeats (up to 14 rounds).
4. Every step is saved locally. After 8 messages, or when you start a new chat, the conversation is folded into a
   memory chapter.

### Tools
- **Memory:** `recall_memory`, `read_chapter`, `remember`
- **Ren's skills:** `list_skills`, `use_skill`
- **Research:** `web_search`, `web_read`, `calculate`
- **Notes:** `save_note`, `list_notes`, `read_note`
- **Meetings:** `start_meeting_listener`, `meeting_notes`, `stop_meeting_listener`
- **Apps:** `list_apps`, `browser_open/read/click/type/scroll/back/show/close`, `open_native_app`
- **Official services:** `list_service_tools`, `call_service`
- **Asking you:** `confirm_action`, `request_secure_card_entry`, `handoff_payment`, `open_payment_link`
- **Reminders:** `schedule_reminder`

### Ren's skill set on the phone
The 25 playbooks from `backend/app/skills/builtin.py` and 9 of Ren's specialist personas are copied into
`assets/ren/`:
- **Playbooks:** research a company, competitive analysis, meeting brief and minutes, customer emails, contract
  review, market sizing…
- **Specialists:** Researcher, Writer, Personal Assistant, Analyst, Coder, Operations, Legal, Finance, Sales.
  The Fund Manager is left out because it depends on Ren's server-side market-data tools.

`use_skill` returns the playbook plus a mapping from Ren's server tools to phone tools: search → `web_search` /
`web_read`, knowledge base → memory and notes, `.docx` / `.xlsx` → Markdown notes, audio → the meeting transcript.

### Model providers (Settings → Model providers)
This works like Ren's Settings → Models. Supported kinds:
- NVIDIA API catalog (default: `nvidia/nemotron-3.5-super-vl-120b-a12b`)
- OpenAI, OpenRouter, Google AI Studio
- vLLM and Ollama on your network
- any OpenAI-compatible URL

Per provider you can set:
- **API key**, stored in the keystore
- **Model**: **Test** lists the models the key can use, then sends a one-word check
- **Tool calling**: when off, tools are described in the prompt and `<tool_call>` blocks are parsed from the reply,
  as in Ren
- **Thinking**: Nemotron reasons on agent turns; notes and chapters always skip it for speed

One provider is the default.

## Meetings — listening with a lite STT
- **Speech-to-text runs on the phone.** It uses the platform recognizer, on-device when the phone has an offline
  model (Android 13+, iOS), so it works without internet. It restarts after every pause, because platform
  recognizers stop at silence. Audio never leaves the phone; only text does.
- **Every 300 ms** the session checks for new transcript text. As soon as the previous update has finished, the
  new lines go to the model, which returns updated notes:
  - running summary, key points
  - decisions, action items (owner/item/due)
  - questions for you, people mentioned
- **Rate limit:** requests are capped per minute (default 20; Settings → Meetings), because providers rate-limit
  per minute. A literal request every 300 ms (200 a minute) would just get 429s.
- **Offline:** lines queue up with growing back-off and are sent when the network returns.
- **Asking during a meeting:** "What did Priya say about the launch?" uses `meeting_notes` (live notes plus recent
  transcript).
- **Stopping** writes a final pass, saves the minutes as a note, and files the meeting into the memory palace.
  Decisions, action items and people become facts you can recall later.
- **Visible and consented:** a one-time consent screen reminds you to tell participants. A red banner shows while
  listening. On Android a foreground notification keeps it running and the screen stays on.
- **Online calls:** run the call on another device near the phone. Mobile OSes don't let one app capture another
  app's call audio.

## Official agent APIs — Swiggy MCP (on the phone) and Zomato (blocked by its terms)
Swiggy publishes official MCP servers for Food, Instamart and Dineout. The connection runs entirely from the phone:
1. Read Swiggy's OAuth metadata.
2. Register as a public client (RFC 7591), once.
3. Create the PKCE S256 verifier and challenge on the device.
4. Swiggy's sign-in page (phone + OTP) opens in the **system browser**, never the agent browser.
5. A one-shot listener on `http://localhost:47821/callback` catches the redirect.
6. Exchange the code (JSON body, as Swiggy documents).
7. Store the tokens in the keystore.

Refresh tokens rotate. A 401 refreshes once. A 419 (revoked) marks Swiggy "needs sign-in" and logs a Credential
Lock event.

A small Dart MCP client speaks Streamable HTTP: JSON or SSE replies, and `Mcp-Session-Id`. The agent uses two
compact tools (`list_service_tools`, `call_service`) rather than all of Swiggy's tools in every prompt. Guards
enforced in code:
- Placing orders, Instamart checkout, bookings, cancellations and address changes need your tap. One confirmation
  covers one step.
- Payment must be **UPI**, which you approve in your own app through `open_payment_link`, or **cash**. Wallet debits
  such as Swiggy Money are refused.
- Arguments carrying credentials are rejected, and results are scrubbed.

*Status:* `http://localhost` redirects are allowed for personal and development use, so it works with your own
account now. Offering it to other users needs Swiggy Builders Club production access: an allowlisted redirect,
staging first. **Zomato** is wired the same way but off (`PA_ENABLED_SERVICES`). Its MCP terms currently forbid
third-party apps, and its sign-in only accepts Claude, ChatGPT, VS Code and Postman redirects.

## Credential Lock & payments (how the spec's rules are enforced)

| Rule | Enforcement |
|---|---|
| Agent never operates login UI (FR-6.1) | `PagePolicy.classify` locks the agent out on auth hosts, auth paths (`/login`, `/ap/signin`, `/auth`, `/otp`…), password/OTP fields, login forms and CAPTCHAs. The lists come from the bundled catalog's `policy` section. |
| Never receives credentials (FR-6.2) | Sensitive fields are never exposed or typed into (checked in JS and again in Dart). Card numbers (Luhn), CVV, expiry, OTP/PIN and passwords are redacted from messages, page reads, tool results, memory and meeting transcripts. |
| Re-auth shown to the user (FR-6.4/6.5) | The same live WebView is moved on screen under a "your agent is paused" banner. Agent tools refuse to touch it until you finish. |
| Audit (FR-6.6) | Local security log (Settings → Security log). Hosts only, never URLs; resolved or dismissed. |
| Erase (FR-1.4 analogue) | Settings → Erase deletes all data, keys and tokens and clears every app's cookies, so each app needs signing in again. |
| UPI / wallets outside the app (P-1..P-5) | `upi://`, `tez://`, `phonepe://`, `paytmmp://` and `intent://…;package=<upi app>` open the payment app. Swiggy's UPI `bridgeUrl` opens in the browser. Only outcomes are logged. |
| Card entry (P-6..P-13) | Native secure sheet (FLAG_SECURE, no autofill). Values go straight into the page's card fields and are dropped. |
| Agent never pays (P-14) | Pay buttons refused; payment pages handed to you; Swiggy wallet methods refused. |
| §14.6 prompt | Verbatim in the system prompt. |

## Deviations from the spec (and why)
1. **No backend.** You asked for full independence: the agent loop, memory palace, catalog and audit all run on the
   phone. Push notifications through FCM/APNs need a server, so the app uses local notifications and a periodic
   on-device check.
2. **In-app WebView, not Chrome Custom Tabs, for the agent browser.** A host app can't read or drive Custom Tabs or
   SFSafariViewController. Custom Tabs are still used for Swiggy's official API sign-in and for apps the agent
   can't drive. App sign-ins happen in the agent browser so the session is the one Rin uses.
3. **Google apps are "external".** Google blocks sign-in inside embedded WebViews. Agent access needs Google's APIs
   (planned connector).
4. **Memory palace as JSON stores, not Neo4j.** Same graph shape (chapters CONTAIN nodes, RECALLED_FROM links), sized
   for one person on one phone. The server module's Neo4j store remains available if a sync server is added later.
5. **The catalog ships with the app.** It was remote config in the server version. Updating it needs an app update
   until a remote-config URL is added.

## The `/api/pa` server module (optional, not used by the app)
`backend/app/personal/` (FastAPI routes under `/api/pa`, with tests) was the first version's backend. The
standalone app doesn't call it. It's kept for a possible future multi-device sync or managed deployment, and can
be removed if that isn't wanted.

---

## Plan for apps without full web support

The catalog records how the agent should use each app (`integration.mode`: `web`, `web_desktop`, `handoff` or
`external`, plus `fallback`). For apps whose websites can't complete a flow, use these routes, best first:

| Tier | Route | Use it for | Status |
|---|---|---|---|
| 1 | **Official agent APIs / MCP servers.** OAuth in the system browser; the phone keeps the tokens in its keystore; the agent never sees a password. | **Swiggy MCP** (Food, Instamart, Dineout; payment by UPI link or cash). **Zomato MCP**, once Zomato allows third-party apps. Gmail, Drive and Calendar APIs, and Microsoft Graph, for the productivity apps. | **Swiggy built**, on the phone. Personal use works now; real users need Swiggy production access. Zomato is wired but off (its terms). Google/Microsoft are next. |
| 2 | **Open networks.** Act as an ONDC buyer app (retail, food, grocery; TRV10 mobility, e.g. Namma Yatri on Beckn). | One integration reaches many sellers and drivers. Good for groceries and autos/cabs where apps are app-only. | Medium term. Needs ONDC network-participant registration — a business/legal step, and a server for the network's callbacks. |
| 3 | **Drive the website, with fallbacks.** Mobile site, then the desktop site (`web_desktop`), then handoff. | Flipkart, Amazon.in, Blinkit, MakeMyTrip, Uber and BigBasket work on the web today. Swiggy and Zomato browsing works; logged-in checkout is unverified. | **Built.** |
| 4 | **Prepared handoff.** The agent does the research, then opens the native app at the right screen through an App Link (Swiggy and Blinkit search, Zomato dish page, Uber ride link, MakeMyTrip flight search, Ola web link). You finish and pay there. | App-only steps such as Instamart, Careem, and any app checkout. | **Built** (`open_native_app`). |
| 5 | **Observe outcomes without driving the app.** Read confirmations from email (Gmail/Outlook API). On Android, with consent, read order-status notifications. | Order and ride tracking without reopening apps. | To build. |
| 6 | **Platform agent hooks.** iOS App Intents through Shortcuts and Android App Functions as apps adopt them. | Future native actions with OS-level consent. | Watch. Android App Functions are limited to privileged/assistant callers today. |

**Not recommended:**
- *AccessibilityService automation.* Play policy restricts it, it is brittle, it can read login and OTP fields,
  and iOS has no equivalent.
- *A cloud headless browser carrying your cookies.* It moves your sessions off the phone.

Amazon's PA-API was retired on 15 May 2026. Its replacement, the Creators API, gives product data only, not ordering.

## Verification status (1 Nov 2026)
- **`flutter analyze`:** clean.
- **`flutter test`:** 32 tests pass:
  - LLM client: streaming, split tool calls, reasoning and `<think>` filtering, prompted tools, 429 retry, 401
  - local data and memory palace: persistence, recall with RECALLED_FROM, notes, audit, region revalidation
  - bundled catalog and Ren's 25 skills, calculator, search parsing, redaction
  - meeting pipeline: 300 ms dispatch, per-minute cap, offline queue and back-off, final pass, minutes, memory filing
  - Swiggy on the phone against a fake Swiggy: registration, PKCE, loopback redirect, JSON tokens, MCP JSON and
    SSE replies, wallet refusal, confirmation, UPI link, refresh rotation, 419 → re-auth
  - an end-to-end agent turn: tool calls, redaction, memory, notes, persistence
  - security rules, loopback receiver, onboarding UI
- **Android debug APK:** builds.
- **Swiggy:** its live OAuth metadata matches what the code expects.
- **Not yet verified on a real phone:**
  - a real NVIDIA call from the app
  - a real Swiggy sign-in and order
  - the agent browser on live sites, including each app's sign-in page in the WebView (the URLs were checked
    with a mobile Chrome user agent from a PC; Blinkit, Zepto and Ola's Login-button labels are unverified)
  - long continuous on-device STT in a real meeting
  - foreground service and screen-off behaviour
  - iOS (needs a Mac)
