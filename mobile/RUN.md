# Running Rin by F69 Labs (Flutter)

Rin runs entirely on the phone. You don't need a backend, an account or Docker. The app calls your
model provider (NVIDIA by default) directly, and keeps chats, memory, notes and meetings in the app's private
storage.

## 1. One-time setup

| You need | Check with |
|---|---|
| Flutter 3.41+ (stable channel) | `flutter --version` |
| Android: Android SDK 36 + a phone with USB debugging, or an emulator (Android Studio → Device Manager) | `flutter doctor` |
| iOS: a Mac with Xcode 16+ and CocoaPods | `flutter doctor` |
| A model API key. NVIDIA: [build.nvidia.com](https://build.nvidia.com) → any model → **Get API Key** (starts with `nvapi-`). Others work too (see step 4). | — |

Run `flutter doctor` and fix anything red for the platform you want. Accept the Android licences if asked:

```bash
flutter doctor --android-licenses
```

## 2. Run it

```bash
cd mobile
flutter pub get
flutter devices
flutter run
```

`flutter devices` lists phones and emulators. Use `flutter run -d <device-id>` to pick one.

On first launch the app asks for:
1. **Your name and region**: India, US, Australia or UAE. The region decides the app catalog (Swiggy, Zomato,
   Blinkit, Flipkart, Amazon.in, MakeMyTrip, Uber…).
2. **A model provider**: NVIDIA API catalog is pre-selected with `nvidia/nemotron-3.5-super-vl-120b-a12b`.
   Paste your key. **Continue** tests the key with a one-word request and only moves on if it works.
3. **Your apps**: tap **+** on one — Rin opens that app's own sign-in page (Flipkart, Zomato, Swiggy…); you sign
   in yourself and tap **I've signed in**. **Start chatting** unlocks once one is connected;
   add more later in the Apps tab.

The key is stored in the phone's keystore and sent only to the provider.

**Development shortcut (your own builds only).** This pre-fills the NVIDIA key on the onboarding screen:

```bash
flutter run --dart-define=NVIDIA_API_KEY=nvapi-xxxxxxxx
```

A key passed this way is compiled into the app and can be extracted from the APK. Never share or publish a
build made like this. To keep the key out of your shell history, put it in `mobile/dev.json` (gitignored):

```json
{ "NVIDIA_API_KEY": "nvapi-xxxxxxxx" }
```

```bash
flutter run --dart-define-from-file=dev.json
```

Other build-time switches:
- `--dart-define=NVIDIA_MODEL=<model id>` sets the default model.
- `--dart-define=PA_ENABLED_SERVICES=swiggy` sets which official agent APIs are on (Zomato stays off until Zomato
  approves the app).

### On an Android phone
1. Settings → About phone → tap **Build number** 7 times. Then Developer options → enable **USB debugging**.
2. Plug in the phone and accept the prompt, then run `flutter devices` and `flutter run`.
3. To work without a cable (Android 11+), use Developer options → **Wireless debugging**:

```bash
adb pair <ip>:<pairing-port>
adb connect <ip>:<port>
```

### On the Android emulator
- Create one in Android Studio → Device Manager (Pixel, API 34+, Google Play image), or from the command line:

```bash
flutter emulators --launch <id>
```

- For meetings and voice, turn on the emulator's microphone: Extended controls (⋯) → Microphone → **Virtual
  microphone uses host audio input**.
- Google sign-in, UPI apps and app handoffs need real apps, so test those on a phone.

### On iOS (Mac only)

```bash
cd ios && pod install && cd ..
flutter run -d <iphone-id>
```

The first run needs a development team: open `ios/Runner.xcworkspace` → Signing & Capabilities → Team.

## 3. Try it

| Feature | Steps |
|---|---|
| Chat | Type, attach a photo (camera/gallery), or tap the mic. Replies stream in, and tool steps show as small lines inside the bubble. |
| Ren's skills | "Research Zerodha as a company", "draft a customer email…", "meeting brief for…". The agent loads Ren's playbook (`use_skill`) and works with on-phone tools: web search/read, notes, calculator, memory. |
| Connect apps | **Apps** tab → an app → **Connect and sign in**. You sign in yourself; the agent can't see that screen. |
| Swiggy (official API) | Apps → Swiggy → **Connect with Swiggy**. Sign in with phone + OTP in the browser that opens, then come back. Then try "order my usual biryani from Swiggy". Orders always ask you to confirm. You pay with UPI in your own app, or cash. |
| Meetings | Chat → **group icon** (top right) → Start listening, or just ask "listen to this meeting". A red banner shows while it listens. Ask "what did they decide about the launch?" during the meeting. **Stop & save** writes minutes to **Memory → Notes** and files the meeting into memory. |
| Memory | **Memory** tab: chapters, search ("who told me about the new car?"), notes, meetings, export, forget. |
| Model providers | Settings → **Model providers** → **Add provider**: NVIDIA, OpenAI, OpenRouter, Google AI Studio, vLLM, Ollama or any OpenAI-compatible URL. **Test** lists the key's models, so you can pick one. The ★ marks the default. |

### Meetings: how the listening works
- Speech becomes text on the phone. With *Settings → Meetings → Speech-to-text on the phone* on, it keeps working
  offline if your phone has an offline voice model (Android 13+ / iOS). Audio never leaves the phone; only text
  does.
- New text is checked every **300 ms**. It goes to the model as soon as the previous update has finished, up to the
  *updates per minute* limit (default 20; NVIDIA's API is rate-limited per minute).
- Offline, text queues up and goes out when the network returns.
- **In-person meetings:** put the phone on the table.
- **Online calls:** run the call on a laptop near the phone. Phones don't let one app capture another app's call
  audio.
- Tell people you're taking AI notes; recording others can require their consent.
- On Android the screen stays on while listening, and a notification shows it's active.

### Local models on your network (vLLM / Ollama)
Add the provider with a URL like `http://192.168.1.20:11434/v1`. Debug builds allow plain HTTP. Release builds
need HTTPS, for example through a reverse proxy or a tunnel.

## 4. Build an installable app

```bash
flutter build apk --release
flutter build appbundle --release
flutter build ipa
```

- `build apk` produces `build/app/outputs/flutter-apk/app-release.apk`.
- `build appbundle` is for the Play Store.
- `build ipa` needs a Mac and signing.

The release build uses debug signing until you add a keystore: see `android/app/build.gradle.kts` → `signingConfigs`
and [flutter.dev/deployment/android](https://docs.flutter.dev/deployment/android).

## 5. Tests and maintenance

```bash
flutter analyze
flutter test
```

`flutter test` covers:
- the LLM client
- local data and the memory palace
- meetings
- the Swiggy connector
- a full agent turn
- security rules
- onboarding

The app catalog and Ren's skills/specialists ship as copies in `assets/`. After changing them in the backend,
re-copy them (run from the repo root):

```bash
backend/.venv/Scripts/python.exe mobile/tool/sync_assets.py
```

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| Gradle runs out of memory | `android/gradle.properties` caps the heap at 3 GB for small machines. Close apps, or raise `-Xmx` if you have the RAM. |
| "The key was rejected (401)" | Wrong or expired key. Create a new one at build.nvidia.com. |
| 404 / "model not found" | Your key can't use that model. Tap **Test**, pick one from the listed models, and save. |
| Replies stop with 429 | Provider rate limit. Lower *Settings → Meetings → updates per minute*, or wait a minute. |
| "Speech recognition is not available" | Allow the microphone permission. On Android, install or enable Google's speech services. |
| "Port 47821 is busy" when connecting Swiggy | Close other apps using that port and retry; the sign-in listener needs it for a few minutes. |
| A site keeps showing a sign-in screen | That's the Credential Lock: sign in on the screen the app shows, tap **I'm signed in**, and the agent continues. |
| Start over | Settings → **Erase this phone's agent data** deletes everything, including keys and app sign-ins. |

Architecture, security model and the plan for app-only services: [../docs/PERSONAL_AGENT.md](../docs/PERSONAL_AGENT.md).
