#!/bin/bash
# Removes TeraMac. Your settings, logs and macros are kept unless you pass --all.
set -euo pipefail
SUPPORT="$HOME/Library/Application Support/TeraMac"
APP_DIR="${TERAMAC_APP_DIR:-$HOME/Applications}"

rm -rf "$APP_DIR/TeraMac.app" "/Applications/TeraMac.app" 2>/dev/null || true
rm -rf "$SUPPORT/venv" "$SUPPORT/app" "$SUPPORT/teramac" "$SUPPORT/teramac.log"
if [ "${1:-}" = "--all" ]; then
  rm -rf "$SUPPORT"
  echo "TeraMac and its settings were removed. (Log files in ~/Documents/TeraMac Logs were kept.)"
else
  echo "TeraMac was removed. Settings and example macros are still in: $SUPPORT"
  echo "Run  bash uninstall.sh --all  to remove those too."
fi
