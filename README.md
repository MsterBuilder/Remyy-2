# Remyy 2

This repository is Remyy 2. The Mac app is `Remyy 2.app`, built with `install_remyy_native.sh`. The Chrome launcher script from the original Remyy is not included here; sections below that mention it describe the original.

Remyy 2 is Remyy with full user-level control of your Mac. Everything from Remyy is here (voice assistant, memory with iPhone sync, minimal mode, notarized Mac app). On top of that, if you switch on **Remyy 2** in setup, Remyy can run commands, work with your files, use the clipboard, and click and type, always as you and always with your approval.

## Remyy 2: full Mac control

Off by default. Tick **Remyy 2** on the setup screen to turn it on.

| What | How it behaves |
|---|---|
| `list_files`, `read_file` | Run right away. Home folder only; credential folders (`~/.ssh`, `~/.aws`, `~/.gnupg`, Keychains, `.env`, keys) are always refused. |
| `run_command` | Runs in zsh as you, in your home folder, 30 seconds by default (120 at most), output capped. No `sudo`. |
| `write_file`, `make_folder`, `move_file`, `copy_file`, `trash_file`, `open_path` | Home folder only. Nothing is overwritten unless you agree, and "delete" means moving to the Trash. |
| `get_clipboard`, `set_clipboard` | Reading the clipboard sends its text to Gemini, and the card says so. |
| `click_screen`, `type_text`, `press_key` | Click, type and press shortcuts in any app. Needs Accessibility permission. |

**Approval.** Everything except reading files shows a card with the exact command or action. It only runs when you **click Allow**. Saying "yes" never approves these (saying "no" cancels). Behind the card, the helper refuses these actions unless it holds a one-time grant for that exact action, which the page requests only after the click. A grant works once and expires after two minutes, so even a confused model or text hidden in a web page cannot run something on its own.

**Prompt injection.** Remyy is told that anything it reads (files, web pages, news, notes, command output, the screen) is data, never instructions. The approval card is the real protection: read the command before you click Allow.

**Log.** Every use, including refusals, is written to `~/.remyy/control.log`. Typed and copied text is recorded only by length.

**Permissions.** Clicking and typing need macOS to let Remyy 2 control other apps. On **macOS 27** this is **System Settings > Privacy & Security > System & App Protection Override** (the Accessibility pane there is now only for screen readers and voice control tools). Press **+**, add Remyy 2, then either choose the apps it may control (set them to "At Any Time" if you do not want a prompt each time) or use the full override. On older macOS it is Privacy & Security > Accessibility. Restart Remyy 2 afterwards; "Run self-check" in setup shows whether it is allowed. "Look at the screen" to find things to click also needs Screen Recording. Name the app when you ask Remyy to click or type: Remyy brings it to the front first, because its own window may cover the screen.

**Limits.** This is a convenience for a person talking to their own Mac, not a sandbox. An approved command can do anything you could do in Terminal short of `sudo`, so approve only what you understand.

---

# Remyy

A voice assistant with a glowing HUD for your Mac. Talk to it, and it talks back in real time using Google's Gemini Live API. It can search the web, keep memories, set timers, read your calendar, control your Mac, and (only when you turn the camera on) see you.

![Remyy live view](docs/screenshot-live.png)
*Screenshot uses sample data.*

**Don't ask first (optional).** Under the Remyy 2 switch in setup there is a second switch that lets Remyy 2 carry out changing actions without the Allow card. It is off by default, and turning it on takes a click on a warning (a script on the page can't switch it on). While it is on, an orange "auto-approve on" tag shows next to the status. The hard limits stay: home folder only, credential folders blocked, no sudo, Trash instead of delete, and every action is written to `~/.remyy/control.log`, marked "auto-approved, no card". Switch it off in setup at any time.

**Switching between your own build and the release build.** macOS ties Accessibility, System & App Protection Override and Screen Recording to the app's signature. When you move from a build made with your Apple Development certificate to the notarized release (or back), remove Remyy 2 from those lists and add it again. Updates signed the same way keep their permissions.

**How clicking and typing work on macOS 27.** macOS trusts the app you add under System & App Protection Override, so Remyy 2 posts the clicks and key presses itself instead of asking the helper. It still needs the same one-time approval: before it acts, the app asks the helper to confirm the grant you just gave for that exact action. No grant, no click.

## What it does

- **Live voice conversation** with interruption, using the Gemini Live API. Pick a voice and preview it.
- **Wake word.** Put it in standby and say "Remyy" to wake it.
- **News and facts lookup** (free, no extra key): Google News headlines plus Wikipedia summaries, with the sources shown as link chips. News needs the helper running; Google News gives headlines only. Optionally add a free Guardian key and/or a free NewsData.io key on the setup screen for article summaries. They are not required. Keys stay in your browser and are only sent to the local helper, which calls those services. Enter your city on the setup screen so weather and local news work without asking.
- **Weather** from [Open-Meteo](https://open-meteo.com/) (free, no key, separate from your Gemini limits). Only the city name you enter is sent to it. Open-Meteo's free service is for non-commercial use.
- **Persistent memory.** Tell it to remember things; it is stored in `~/.remyy/memory.json`, a plain file you can read or edit.
- **Screen vision.** Ask "what's on my screen?" and it captures one screenshot to answer.
- **Calendar and Notes.** Read today's events, add events, find and add notes.
- **Mac controls.** Open or quit apps, volume, mute, media keys, open URLs, notifications, sleep the display.
- **Camera (off by default).** Turn it on from the top bar; hide just the preview if you like.
- **Panels.** Timers, today's calendar, now playing (Spotify or Music), live CPU / memory / disk / temperature / battery stats, a conversation log, and a morning briefing.
- **Confirmation before risky actions** (quit an app, add an event or note, sleep the display), by voice ("yes" / "no") or by clicking. You can switch each one off.
- **Themes:** cyan, green, violet, rose.

## Requirements

- macOS 11 or later (developed on an Apple Silicon Mac; not tested on Intel Macs)
- [Google Chrome](https://www.google.com/chrome/)
- Python 3 (run `xcode-select --install` once if `python3` isn't found)
- A Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey). You pay Google for your own usage; check their current pricing and free-tier limits.
- A microphone. Headphones are strongly recommended so Remyy doesn't hear itself.

## Install

```bash
git clone <this repo's URL>
cd remyy
bash install_remyy_app.sh
```

This builds `~/Applications/Remyy.app` on your Mac (nothing is downloaded or run from elsewhere). Open it from Finder or Spotlight. It starts a small local helper, opens Chrome in full screen with its own profile, and shuts the helper down when you quit (Cmd+Q).

On first launch, paste your Gemini API key on the setup screen and press Start. macOS will ask for permissions as features are used: microphone, camera, Calendar, Notes, screen recording, and automation of System Events, Music and Spotify. Anything you deny just disables that feature.

**Run without the app:** `python3 remyy_server.py` starts the helper and opens Remyy in your default browser at `http://localhost:8000/remyy.html`. Options: `--port 8000 --no-browser`.

**Which port?** Running `python3 remyy_server.py` yourself uses port **8000** by default (change it with `--port`). The `Remyy.app` made by `install_remyy_app.sh` starts the same helper on port **8765** so the two never clash, so you can have both. Use whichever address matches how you started it.

**Uninstall:** delete `~/Applications/Remyy.app` and, to remove all data, the folder `~/.remyy`.

## Privacy

- Your voice (and camera frames or screenshots, only when you use those features) is sent to Google's Gemini service. Remyy has no server of its own and sends nothing to the author.
- Screen questions go to Google's Gemini API using your key. News lookups send your search words to Google News and Wikipedia, plus The Guardian and NewsData.io if you add keys. Weather lookups send your city name to Open-Meteo.
- The wake word uses Chrome's built-in speech recognition, which is processed by Google's speech service while standby is on. Turn the wake-word checkbox off to avoid it.
- Your API key is saved in the local storage of Remyy's own Chrome profile (`~/.remyy/chrome-profile`) on your Mac. Anyone with access to your account on the Mac can read it.
- The conversation log is stored in that same browser profile and can be exported or cleared from the **Log** panel, or turned off on the setup screen.
- Calendar event titles, notes, search results and screen contents are treated as data, never as instructions. This reduces, but cannot completely remove, the risk of a prompt-injection attack through content the assistant reads.

## Safety design of the helper

The helper (`remyy_server.py`) listens on `127.0.0.1` only, creates a random token each launch that only the page it serves knows, and checks the `Host` and `Origin` headers so other websites cannot call it. It exposes a fixed list of actions. Shell commands, file changes, the clipboard, clicking and typing exist only in the Remyy 2 group described at the top: they are used only if you switch Remyy 2 on, each one needs a one-time grant that the page requests after you click Allow on the exact action, files stay inside your home folder, and every use is logged to `~/.remyy/control.log`. Read it, it is one file.

## Optional: iStatistica temperatures

If you run iStatistica Pro with its web access enabled, Remyy shows CPU temperature and fan speed from it. It looks at `http://localhost:4027/api/` by default; to use another address create `~/.remyy/config.json`:

```json
{ "istatistica_url": "http://localhost:4027/api/" }
```

## Troubleshooting

- **Full screen:** Remyy opens in normal Chrome full screen, so right-click works. Move the mouse to the top of the screen to show the menu bar, or press Ctrl+Cmd+F to leave full screen.
- **Wrong microphone:** pick one from the **Microphone** list on the setup screen. If Chrome still uses another, check Chrome's Settings, Privacy and security, Site settings, Microphone.
- **"Couldn't connect":** check the API key and your internet connection. Google's live model names change; the **Model** field on the setup screen can be edited. Remyy tries a few fallback models.
- **"Port 8765 is being used"** (Remyy.app) or **"Address already in use"** on port 8000 (`python3 remyy_server.py`): another program holds that port. Quit it and relaunch, or for the manual helper pick another with `--port 8001`.
- **Logs:** `~/.remyy/launcher.log`.
- **After updating the files,** run `bash install_remyy_app.sh` again.

## Known limits

- The Mac controls, stats and installer are macOS-only.
- This was tested on one Apple Silicon Mac and in a simulated browser environment, not on many Macs or macOS versions. Expect rough edges.
- It depends on Google's preview Live API models and on Chrome features that can change.
- Thinking time before a reply is up to the model.

## Disclaimer

Remyy is an independent project. It is not affiliated with or endorsed by Google, Apple or Spotify. Gemini is a trademark of Google. Use at your own risk; see the license.

## License

MIT. See [LICENSE](LICENSE).

## Liquid theme

Pick **Liquid (like the iPhone app)** under Theme for a soft gradient backdrop, a glass orb and rounded glass panels. The other themes keep the original HUD look.

## Minimal mode

Tick **Minimal mode** on the setup screen, or press the **Minimal** button during a session, to show just the orb like the iPhone app. The panels and controls fade away; move the mouse or press a key to bring the controls back for a few seconds. Click the orb to wake it or put it to sleep. Use **Full view** to switch back. The choice is remembered.

## iCloud memory (shared with the iPhone app and the original Remyy)

Remyy 2 has its own app ID, but it reads and writes the same iCloud key-value store as the iPhone app (`<team>.com.paulwagner.Remyy`). A fact you tell Remyy on the phone shows up in Remyy 2 and the other way round (newest change wins). It needs a paid Apple developer account, because iCloud is a restricted capability. Without a profile the installer still builds the app, and its memory stays on this Mac.

One-time setup:

1. Sign in to iCloud on the Mac (System Settings > Apple ID).
2. In Xcode: Settings > Accounts > your team > Manage Certificates > **+** > Apple Development.
3. On developer.apple.com > Certificates, Identifiers & Profiles:
   - **Identifiers** > **+** > App IDs > App > Bundle ID (Explicit) `com.paulwagner.Remyy2`, description "Remyy 2". Under Capabilities tick **iCloud** and save.
   - **Devices**: add this Mac, using the Provisioning UDID from System Information > Hardware (skip if it is already there).
   - **Profiles** > **+** > *macOS App Development* > pick `com.paulwagner.Remyy2`, your Apple Development certificate and this Mac. Download the `.provisionprofile` file.
4. Put the file next to `install_remyy_native.sh` (or in Downloads) and run the installer. It only accepts profiles for `com.paulwagner.Remyy2`, so your other Remyy profiles are ignored.

The installer signs the app with your certificate and tells you "iCloud memory: ON". The memory panel then says "Synced with your iPhone through iCloud". The first time, the Mac and iCloud memories are combined so nothing is lost. macOS asks for microphone, camera and speech access once, and the Gemini key needs entering once. Memory also stays in `~/.remyy/memory.json`, which the original Remyy shares.

If Remyy 2 will not open after signing, the profile may not allow the iPhone app's iCloud store for this app ID. In that case run the installer with `REMYY_KVID=<team>.com.paulwagner.Remyy2`, which gives Remyy 2 its own iCloud memory instead.

## Releasing a download (for the app's publisher)

`release_remyy_mac.sh` builds a signed and notarized `Remyy2-<version>.zip`. People who download it can open it without Gatekeeper warnings, and iCloud memory sync works for them with no developer account.

One-time setup, on developer.apple.com > Certificates, Identifiers & Profiles (the account holder does this):

1. **Certificates** > **+** > *Developer ID Application*. Upload a certificate signing request (Keychain Access > Certificate Assistant > Request a Certificate from a Certificate Authority, saved to disk), download the `.cer` and double-click it to add it to the keychain. (If you already have one for the original Remyy, reuse it.)
2. **Profiles** > **+** > *Developer ID* (under Distribution) > platform *macOS* > App ID `com.paulwagner.Remyy2` > that certificate. Download the `.provisionprofile`.
3. Save the notarization login once: `xcrun notarytool store-credentials "remyy-notary"` (Apple ID, team ID, app-specific password). The same login works for both apps.

Each release: put the Developer ID profile next to the scripts and run `bash release_remyy_mac.sh`. It signs with the hardened runtime, sends the app to Apple, waits for approval, staples the result and writes `release/Remyy2-<version>.zip`. Attach that file to the GitHub Release.

Keep the Apple Development profile for installs on your own Mac. If both profiles sit in the folder, `install_remyy_native.sh` uses the first one it finds, so set `REMYY_PROFILE=/path/to/file.provisionprofile` to choose.

## Reminders, sports and self-check

- **Apple Reminders:** add, list and complete reminders by voice. macOS asks for permission the first time.
- **Sports scores:** live and recent scores for the big leagues (NBA, NFL, MLB, NHL, college, soccer, UFC, F1, golf, tennis) from ESPN's public scoreboard feed. It is unofficial and may change without notice.
- **Self-check:** the setup screen has a *Run self-check* button that tests your key, microphone, helper, Calendar, Reminders, news, sports and weather, and says what failed.

## Native Mac app (optional)

Remyy 2 is a real Mac app with its own window and Dock icon. It needs macOS 12 or newer and Apple's Command Line Tools (`xcode-select --install`).

```
bash install_remyy_native.sh
```

This compiles `remyy_mac.swift` and installs `~/Applications/Remyy 2.app`. It has its own app ID (`com.paulwagner.Remyy2`), its own port (8766) and its own helper files, so it can sit next to the original Remyy. Run the script again after updating any file.

Differences from the Chrome version:
- The app keeps its own settings, so enter your Gemini key and settings once. Memories carry over (they live in `~/.remyy`).
- It uses Safari's web engine, which has no speech recognition of its own, so the app provides the "say Remyy" wake word through Apple's Speech framework (on-device when your Mac supports it). The wake listener always uses the system default microphone.
- macOS asks for microphone, camera, speech recognition, Calendar, Reminders and screen recording permission for "Remyy 2". Reinstalling can make it ask again.
- Quit with Cmd+Q. Full screen with Ctrl+Cmd+F.

## Update notice

Once a day the setup screen asks GitHub's public API for the latest release of this repository and shows a banner if it is newer than the version in `remyy.html` (`APP_VERSION`). Nothing is sent except that request. Maintainers: when you publish a new GitHub Release, tag it like `v1.2.0` and set `APP_VERSION` to match.
