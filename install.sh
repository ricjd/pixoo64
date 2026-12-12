#!/bin/zsh
# Install/refresh the Pixoo64 PS5 service as a LaunchAgent (runs at login, restarts if it dies).
# Run this on the machine that should run it full time (an always-on Mac), from this folder.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL=com.pixoo64.ps5
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

[[ -f "$DIR/config.json" ]] || { cp "$DIR/config.example.json" "$DIR/config.json"; echo "Created config.json - edit it, then re-run."; exit 1; }

python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$DIR/.venv/bin/python</string><string>-u</string><string>$DIR/pixoo_ps5.py</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$DIR/pixoo_ps5.err.log</string>
  <key>StandardErrorPath</key><string>$DIR/pixoo_ps5.err.log</string>
</dict></plist>
PL

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed. Logs: tail -f $DIR/pixoo_ps5.log  (crashes: $DIR/pixoo_ps5.err.log)"
echo "Stop:  launchctl bootout gui/$(id -u)/$LABEL"
