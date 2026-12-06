#!/bin/bash
# Builds a signed, notarized Remyy 2.app zip that other people can download and open without warnings.
#
# One-time setup (see README: "Releasing a download"):
#   * a "Developer ID Application" certificate in your keychain
#   * a Developer ID provisioning profile for com.paulwagner.Remyy2 (iCloud key-value storage on)
#   * notarization login saved:  xcrun notarytool store-credentials "remyy-notary"
#
# Usage, from the folder with the Remyy files and the Developer ID .provisionprofile:
#   bash release_remyy_mac.sh
#   REMYY_PROFILE=/path/to/DeveloperID.provisionprofile bash release_remyy_mac.sh
# Result: ./release/Remyy2-<version>.zip (built in a temporary folder, then copied here)
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
PROFILE_NAME="${REMYY_NOTARY_PROFILE:-remyy-notary}"
FINAL="$HERE/release"
# Build in a temporary folder outside Desktop/Documents: when those sync to iCloud, macOS keeps attaching hidden
# metadata to files there, and signing then fails with "resource fork, Finder information, or similar detritus".
OUT="$(mktemp -d "${TMPDIR:-/tmp}/remyy_release.XXXXXX")"
VERSION="$(sed -n 's/^const APP_VERSION = "\([0-9.]*\)".*/\1/p' "$HERE/remyy.html" | head -1)"
[ -n "$VERSION" ] || VERSION="dev"

# pick a Developer ID profile (those allow all devices); an explicit REMYY_PROFILE wins
if [ -z "${REMYY_PROFILE:-}" ]; then
  for f in "$HERE"/*.provisionprofile "$HOME"/Downloads/*.provisionprofile; do
    [ -f "$f" ] || continue
    P="$(security cms -D -i "$f" 2>/dev/null)"
    if echo "$P" | grep -q "<key>ProvisionsAllDevices</key>" && echo "$P" | grep -q "com\.paulwagner\.Remyy2</string>"; then REMYY_PROFILE="$f"; break; fi
  done
fi
[ -n "${REMYY_PROFILE:-}" ] || { echo "No Developer ID provisioning profile found. Put it next to this script, or set REMYY_PROFILE=..."; exit 1; }
export REMYY_PROFILE

bash "$HERE/install_remyy_native.sh" "$OUT"
APP="$OUT/Remyy 2.app"
[ -d "$APP" ] || { echo "Build failed."; exit 1; }
codesign --verify --deep --strict "$APP" || { echo "The app is not signed correctly."; exit 1; }
codesign -dv "$APP" 2>&1 | grep -q "flags=.*runtime" || { echo "Not a release build (no hardened runtime). Is the profile a Developer ID profile, with its certificate in your keychain?"; exit 1; }

ZIP="$OUT/Remyy2-$VERSION.zip"
echo "Sending to Apple for notarization (usually a few minutes)..."
ditto -c -k --norsrc --keepParent "$APP" "$OUT/submit.zip"
xcrun notarytool submit "$OUT/submit.zip" --keychain-profile "$PROFILE_NAME" --wait
rm -f "$OUT/submit.zip"
xcrun stapler staple "$APP"
xcrun stapler validate "$APP"
spctl -a -vv -t exec "$APP" || true
ditto -c -k --norsrc --keepParent "$APP" "$ZIP"
mkdir -p "$FINAL"; rm -f "$FINAL/Remyy2-$VERSION.zip"; cp -X "$ZIP" "$FINAL/"
# the temporary build was registered with macOS (Spotlight, app pickers): forget it before deleting it, so no ghost copy is left behind
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -u "$APP" >/dev/null 2>&1 || true
rm -rf "$OUT"
echo
echo "Done: $FINAL/Remyy2-$VERSION.zip"
echo "Upload it to your GitHub Release. People unzip it, drag Remyy 2.app to Applications and open it."
