# Rin by F69 Labs — Flutter app (standalone)

**Rin** — its icon is a Japanese maple leaf — is a phone app where you chat with one agent by text,
photo or voice. It runs entirely on the phone: no backend, no
account. It calls your model provider directly (NVIDIA by default, or any OpenAI-compatible provider you add in
Settings). The agent:
- uses the apps you connect (Swiggy, Zomato, Blinkit, Flipkart, Amazon.in, MakeMyTrip, Uber…)
- follows Ren's playbooks and researches the web
- writes notes and listens to meetings when asked
- remembers across conversations
- never sees your passwords, codes or payment details.

- **How to run it:** [RUN.md](RUN.md)
- **Architecture, security model, plan for app-only services:** [../docs/PERSONAL_AGENT.md](../docs/PERSONAL_AGENT.md)

```bash
flutter pub get
flutter run
flutter analyze
flutter test
```

On first launch, `flutter run` asks for your name, region and model key, then for at least one app to connect.

## Layout

```
lib/
  llm/         model providers (NVIDIA, OpenAI, OpenRouter, Google, vLLM, Ollama, custom) + streaming client
  agent/       runtime (model ⇄ tools loop), tool specs, device tools, web search/read, calculator, Ren's skills,
               Credential Lock + payment services, loopback OAuth receiver
  connectors/  Swiggy official agent API on the phone: OAuth (DCR + PKCE) + Streamable-HTTP MCP client
  meeting/     lite on-device speech-to-text, meeting session (300 ms ticks → live notes), controller
  memory/      memory palace (chapters → facts, RECALLED_FROM links, recall)
  data/        local JSON stores (chats, notes, meetings, audit, connections) + bundled catalog loader
  browser/     agent browser: one WebView per app, moved on screen for sign-in/payment; page scripts
  security/    page policy, redaction, card checks, App Link templates, intent:// parsing
  state/       Riverpod: profile, catalog, chat, providers
  screens/     onboarding, chat, apps, memory (palace / notes / meetings / log), meeting, settings, model providers
  ui/          Rin UI kit (header, dock, cards, switch, stepper, chips) + browser flows
  services/    notifications, background (WorkManager, foreground service), voice (STT/TTS)
assets/
  brand/       the maple leaf icon (photo source + generated icons; tool/make_brand.py)
  fonts/       Space Grotesk + Hanken Grotesk (OFL)
  catalog/     regional app catalog (copied from backend/app/personal/catalog)
  ren/         Ren's 25 playbooks + specialists (copied by tool/sync_assets.py)
```

## Platform notes
- **Android:**
  - minSdk 24, with core library desugaring
  - foreground service (`dataSync|microphone`) for screen-off work and meetings
  - `MainActivity.kt` sets FLAG_SECURE during card and payment screens, and FLAG_KEEP_SCREEN_ON while a meeting is
    being listened to
- **iOS:**
  - needs a Mac to build
  - Info.plist has the mic, speech, camera and photos descriptions
  - background modes `fetch` / `processing` / `audio`; BG task id `pa-background-tick`
