#!/bin/bash
# TeraMac installer: sets up a private Python environment and puts
# TeraMac.app in your Applications folder. Run it again to update.
set -euo pipefail

APP_NAME="TeraMac"
SRC="$(cd "$(dirname "$0")" && pwd)"
SUPPORT="$HOME/Library/Application Support/$APP_NAME"
APP_DIR="${TERAMAC_APP_DIR:-$HOME/Applications}"
APP="$APP_DIR/$APP_NAME.app"

say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
fail() { printf '\033[31mError: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "This installer is for macOS."

# ---- find Python 3.9 or newer -------------------------------------------------
PY=""
candidates=(
  /opt/homebrew/bin/python3 /usr/local/bin/python3
  /Library/Frameworks/Python.framework/Versions/Current/bin/python3
  "$(command -v python3.13 || true)" "$(command -v python3.12 || true)"
  "$(command -v python3.11 || true)" "$(command -v python3.10 || true)"
)
# Apple's /usr/bin/python3 only works once the Command Line Tools are installed
if xcode-select -p >/dev/null 2>&1; then candidates+=(/usr/bin/python3); fi
for c in "${candidates[@]}"; do
  [ -n "$c" ] && [ -x "$c" ] || continue
  if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  cat >&2 <<'MSG'
TeraMac needs Python 3.9 or newer, and none was found.

Install one of these, then run this installer again:
  • Python from https://www.python.org/downloads/macos/   (easiest)
  • Homebrew:  brew install python
  • Apple's developer tools:  xcode-select --install
MSG
  exit 1
fi
say "Using $("$PY" --version 2>&1) at $PY"

# ---- private environment ----------------------------------------------------------
mkdir -p "$SUPPORT"
if [ -x "$SUPPORT/venv/bin/python" ] && ! "$SUPPORT/venv/bin/python" -c 'import sys' 2>/dev/null; then
  rm -rf "$SUPPORT/venv"   # broken (e.g. the Python it was made from was removed)
fi
if [ ! -x "$SUPPORT/venv/bin/python" ]; then
  say "Creating Python environment"
  "$PY" -m venv "$SUPPORT/venv"
fi
say "Installing libraries (this can take a minute the first time)"
"$SUPPORT/venv/bin/python" -m pip install --quiet --upgrade pip
"$SUPPORT/venv/bin/python" -m pip install --quiet --upgrade -r "$SRC/requirements.txt"

# ---- program files ------------------------------------------------------------------
say "Copying TeraMac"
rm -rf "$SUPPORT/app.new"
mkdir -p "$SUPPORT/app.new"
cp -R "$SRC/teramac" "$SUPPORT/app.new/"
mkdir -p "$SUPPORT/Examples"
cp -n "$SRC"/examples/*.ttl "$SUPPORT/Examples/" 2>/dev/null || true
rm -rf "$SUPPORT/app"
mv "$SUPPORT/app.new" "$SUPPORT/app"
find "$SUPPORT/app" -name '__pycache__' -type d -prune -exec rm -rf {} +

# command-line launcher:  "$SUPPORT/teramac" host /ssh /user=me
cat > "$SUPPORT/teramac" <<'LAUNCH'
#!/bin/bash
SUPPORT="$HOME/Library/Application Support/TeraMac"
export PYTHONPATH="$SUPPORT/app"
exec "$SUPPORT/venv/bin/python" -m teramac "$@"
LAUNCH
chmod +x "$SUPPORT/teramac"

# ---- the .app bundle ------------------------------------------------------------------
say "Creating $APP"
mkdir -p "$APP_DIR"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$SRC/packaging/TeraMac.icns" "$APP/Contents/Resources/TeraMac.icns"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$SRC/teramac/__init__.py")"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>TeraMac</string>
  <key>CFBundleDisplayName</key><string>TeraMac</string>
  <key>CFBundleIdentifier</key><string>local.teramac.terminal</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>TeraMac</string>
  <key>CFBundleIconFile</key><string>TeraMac</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSLocalNetworkUsageDescription</key><string>TeraMac connects to SSH and Telnet hosts on your network.</string>
</dict>
</plist>
PLIST
cat > "$APP/Contents/MacOS/TeraMac" <<'LAUNCH'
#!/bin/bash
SUPPORT="$HOME/Library/Application Support/TeraMac"
export PYTHONPATH="$SUPPORT/app"
export LANG="${LANG:-en_US.UTF-8}"
cd "$HOME"
LOG="$SUPPORT/teramac.log"
if [ -f "$LOG" ] && [ "$(stat -f%z "$LOG" 2>/dev/null || echo 0)" -gt 2000000 ]; then mv -f "$LOG" "$LOG.old"; fi
exec "$SUPPORT/venv/bin/python" -m teramac "$@" >>"$LOG" 2>&1
LAUNCH
chmod +x "$APP/Contents/MacOS/TeraMac"

# Files from a downloaded zip carry Apple's "quarantine" flag; the copies made here
# are created locally, but clear the flag in case it was carried over.
xattr -dr com.apple.quarantine "$APP" "$SUPPORT/app" 2>/dev/null || true
touch "$APP"

# ---- quick self-test -------------------------------------------------------------------
say "Checking the installation"
PYTHONPATH="$SUPPORT/app" "$SUPPORT/venv/bin/python" -W ignore - <<'PYCHECK'
import aiohttp, asyncssh, serial, webview
import teramac.app, teramac.ttl
print("    libraries OK; TeraMac", teramac.__version__)
PYCHECK

echo
say "Done. TeraMac is in $APP_DIR"
echo "    Open it from Finder, Launchpad or Spotlight (search \"TeraMac\")."
echo "    Example macros: $SUPPORT/Examples"
echo "    From Terminal:   \"$SUPPORT/teramac\" myhost /ssh /user=me"
echo
read -r -p "Open TeraMac now? [Y/n] " ans || true
case "${ans:-Y}" in [Nn]*) ;; *) open "$APP" ;; esac
