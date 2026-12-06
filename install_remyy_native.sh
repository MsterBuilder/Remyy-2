#!/bin/bash
# Builds the native Remyy 2.app: its own window and Dock icon, no Chrome needed.
#
# Usage (Terminal, from the folder holding these files):
#   bash install_remyy_native.sh                 -> installs to ~/Applications/Remyy 2.app
#   bash install_remyy_native.sh /Applications   -> installs for all users (may need sudo)
#
# Needs next to this script: remyy_mac.swift, remyy.html, remyy_server.py, remyy_icon.png (icon is optional).
# Needs Apple's Command Line Tools (for the Swift compiler). If missing: xcode-select --install
# Re-run it any time you update these files.
#
# Optional: share Remyy's memory with the iPhone app through iCloud. Put the Mac provisioning profile for
# com.paulwagner.Remyy2 (a .provisionprofile file from developer.apple.com > Profiles) next to this script, or in ~/Downloads.
# The script then signs the app with your Apple Development certificate and turns the sync on. See README: "iCloud memory".
# Without a profile the app is built exactly as before and keeps its memory on this Mac only.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
APP_VER="$(sed -n 's/^const APP_VERSION = "\([0-9.]*\)".*/\1/p' "$HERE/remyy.html" | head -1)"   # the version lives in remyy.html
[ -n "$APP_VER" ] || APP_VER="2.0.0"
BUILD_NUM="$(echo "$APP_VER" | awk -F. '{printf "%d", $1*10000 + $2*100 + $3}')"
DEST="${1:-$HOME/Applications}"
APP="$DEST/Remyy 2.app"

for f in remyy_mac.swift remyy.html remyy_server.py; do
  [ -f "$HERE/$f" ] || { echo "Missing $f. Put it in the same folder as this script."; exit 1; }
done
command -v swiftc >/dev/null 2>&1 || { echo "The Swift compiler was not found. Run: xcode-select --install   then run this script again."; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 was not found. Run: xcode-select --install   then run this script again."; exit 1; }

# ---------- optional: iCloud memory sync (needs your provisioning profile) ----------
BUNDLE_ID="local.remyy2.native"; SIGN_ID=""; PROFILE=""; TEAM=""; KVID=""; RELEASE=""
if [ -n "${REMYY_PROFILE:-}" ]; then PROFILE="$REMYY_PROFILE"; else
  for f in "$HERE"/*.provisionprofile "$HOME"/Downloads/*.provisionprofile; do
    [ -f "$f" ] || continue
    security cms -D -i "$f" 2>/dev/null | grep -q "com\.paulwagner\.Remyy2</string>" && PROFILE="$f" && break
  done
fi
if [ -n "$PROFILE" ]; then
  PINFO="$(python3 - "$PROFILE" <<'PY'
import sys, subprocess, plistlib, hashlib, re
try:
    raw = subprocess.run(["security", "cms", "-D", "-i", sys.argv[1]], capture_output=True, check=True).stdout
    p = plistlib.loads(raw)
    ent = p.get("Entitlements", {})
    app = ent.get("com.apple.application-identifier", "")
    team = ent.get("com.apple.developer.team-identifier", "")
    fp = {hashlib.sha1(c).hexdigest().upper() for c in p.get("DeveloperCertificates", [])}
    ids = subprocess.run(["security", "find-identity", "-v", "-p", "codesigning"], capture_output=True, text=True).stdout
    sign = next((m.group(1) for m in re.finditer(r"\)\s+([0-9A-F]{40})\s+\"", ids) if m.group(1) in fp), "")
    print(team + "|" + app[len(team) + 1:] + "|" + sign + "|" + ("1" if p.get("ProvisionsAllDevices") else ""))
except Exception:
    print("|||")
PY
)"
  TEAM="${PINFO%%|*}"; R1="${PINFO#*|}"; PB="${R1%%|*}"; R2="${R1#*|}"; SIGN_ID="${R2%%|*}"; RELEASE="${R2#*|}"
  if [ -n "$TEAM" ] && [ -n "$PB" ] && [ -n "$SIGN_ID" ]; then
    BUNDLE_ID="$PB"; KVID="${REMYY_KVID:-$TEAM.com.paulwagner.Remyy}"      # Remyy 2 has its own app ID but reads and writes the iPhone app's iCloud memory store
    echo "iCloud memory: using profile $(basename "$PROFILE") (team $TEAM, app $PB)."
    [ -n "$RELEASE" ] && echo "This is a Developer ID profile: building a release (hardened runtime, ready for notarization)."
    [ "$PB" = "com.paulwagner.Remyy2" ] || echo "Note: the profile is for $PB, not com.paulwagner.Remyy2."
  else
    PROFILE=""
    echo "iCloud memory: found a profile but no matching signing certificate in your keychain, so it was skipped."
    echo "  (Open Xcode > Settings > Accounts > Manage Certificates and add an Apple Development certificate, then re-run.)"
  fi
fi

mkdir -p "$DEST"
# quit a running Remyy 2 only when this build replaces an installed copy (a release build goes to a temporary folder)
if [ -d "$DEST/Remyy 2.app" ]; then
  for id in local.remyy2.native "$BUNDLE_ID"; do osascript -e "tell application id \"$id\" to quit" >/dev/null 2>&1 || true; done
  sleep 0.5
fi

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$HERE/remyy.html" "$HERE/remyy_server.py" "$APP/Contents/Resources/"

echo "Compiling (this takes a few seconds)..."
# build for this Mac's chip and macOS 12 or newer. Without -target, swiftc uses the newest macOS of the installed
# SDK, and a Mac running an older macOS then says "not supported on this Mac".
swiftc -O -target "$(uname -m)-apple-macos12.0" -o "$APP/Contents/MacOS/Remyy2" "$HERE/remyy_mac.swift" -framework Cocoa -framework WebKit -framework Speech -framework AVFoundation -framework Security

# ---------- icon ----------
ICON_KEY=""
if [ -f "$HERE/remyy_icon.png" ] && command -v sips >/dev/null 2>&1 && command -v iconutil >/dev/null 2>&1; then
  SET="$(mktemp -d)/Remyy2.iconset"; mkdir -p "$SET"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$HERE/remyy_icon.png" --out "$SET/icon_${s}x${s}.png" >/dev/null
    sips -z $((s*2)) $((s*2)) "$HERE/remyy_icon.png" --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$SET" -o "$APP/Contents/Resources/Remyy2.icns" && ICON_KEY="<key>CFBundleIconFile</key><string>Remyy2</string>" && echo "Icon: built from $HERE/remyy_icon.png (changed $(stat -f '%Sm' -t '%Y-%m-%d %H:%M' "$HERE/remyy_icon.png"))."
else
  echo "Icon: remyy_icon.png was not found next to this script, so the app has a plain icon."
fi

# ---------- Info.plist ----------
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleDevelopmentRegion</key><string>en</string>
  <key>CFBundleSupportedPlatforms</key><array><string>MacOSX</string></array>
  <key>NSPrincipalClass</key><string>NSApplication</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
  <key>CFBundleName</key><string>Remyy 2</string>
  <key>CFBundleDisplayName</key><string>Remyy 2</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>CFBundleExecutable</key><string>Remyy2</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>$BUILD_NUM</string>
  <key>CFBundleShortVersionString</key><string>$APP_VER</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Remyy 2 listens to you through the microphone.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Remyy 2 listens for its name while it is on standby, so you can wake it by voice.</string>
  <key>NSCameraUsageDescription</key><string>Remyy 2 can see through your camera when you switch it on.</string>
  <key>NSAppleEventsUsageDescription</key><string>Remyy 2 controls Calendar, Reminders, Notes, music players and other apps when you ask it to.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  $ICON_KEY
</dict></plist>
PLIST

xattr -cr "$APP" 2>/dev/null || true
SIGNED_ICLOUD=0
if [ -n "$SIGN_ID" ]; then
  ENT="$(mktemp -d)/ent.plist"
  SIGN_FLAGS=""; RELEASE_ENTS=""
  if [ -n "$RELEASE" ]; then       # the hardened runtime (needed for notarization) blocks mic, camera and app control unless allowed
    SIGN_FLAGS="--options runtime --timestamp"
    RELEASE_ENTS='  <key>com.apple.security.device.audio-input</key><true/>
  <key>com.apple.security.device.camera</key><true/>
  <key>com.apple.security.automation.apple-events</key><true/>'
  fi
  cat > "$ENT" <<ENTS
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>com.apple.application-identifier</key><string>$TEAM.$BUNDLE_ID</string>
  <key>com.apple.developer.team-identifier</key><string>$TEAM</string>
  <key>com.apple.developer.ubiquity-kvstore-identifier</key><string>$KVID</string>
$RELEASE_ENTS
</dict></plist>
ENTS
  cp -X "$PROFILE" "$APP/Contents/embedded.provisionprofile"
  xattr -cr "$APP" 2>/dev/null || true       # downloaded files carry Finder/quarantine metadata that strict signing rejects
  if codesign --force --deep $SIGN_FLAGS -s "$SIGN_ID" --entitlements "$ENT" "$APP" >/dev/null 2>&1 && codesign --verify --deep "$APP" >/dev/null 2>&1; then
    SIGNED_ICLOUD=1
  else
    echo "Signing with your certificate failed, so this build is not signed for iCloud. Falling back to a local build."
    rm -f "$APP/Contents/embedded.provisionprofile"
    sed -i '' "s|<string>$BUNDLE_ID</string>|<string>local.remyy2.native</string>|" "$APP/Contents/Info.plist"
    BUNDLE_ID="local.remyy2.native"
  fi
  rm -f "$ENT"
fi
[ "$SIGNED_ICLOUD" = 1 ] || codesign --force --deep -s - "$APP" >/dev/null 2>&1 || true
touch "$APP"
# make macOS forget anything it cached about an older app at this path (e.g. the Chrome launcher), then re-register
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
[ -x "$LSREG" ] && "$LSREG" -f -R -trusted "$APP" >/dev/null 2>&1 || true

echo "Built for: $(uname -m), macOS 12 or newer. This Mac runs macOS $(sw_vers -productVersion)."
echo "Installed: $APP"
echo "Open it from Finder or Spotlight (type Remyy 2), or drag it to your Dock."
echo "If the icon looks old, run: killall Dock Finder   (macOS caches icons)"
echo "First launch: macOS asks for microphone and camera access. Your Gemini key and settings"
echo "need entering once, because this app keeps its own settings. Your memories carry over."
if [ "$SIGNED_ICLOUD" = 1 ]; then
  echo "iCloud memory: ON. Memory now syncs with the iPhone app. Be signed in to iCloud on this Mac (System Settings > Apple ID)."
  echo "Because the app ID changed, macOS asks for microphone/camera/speech access again and the Gemini key needs entering once."
else
  echo "iCloud memory: off (memory stays on this Mac). See README: iCloud memory."
fi
echo "Quit with Cmd+Q. Full screen: Ctrl+Cmd+F."
