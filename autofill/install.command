#!/bin/bash
# Keeps the autofill dashboard always on: double-click once, then
# http://localhost:8765 works from then on, including after a restart.
# Run it again after changing the code. To undo it:
#   autofill/install.command --uninstall
#
# The app is copied to ~/.internship-autofill because macOS doesn't let
# background programs read ~/Documents.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$HOME/.internship-autofill"
URL="http://localhost:8765"
LABEL="com.internship-bot.autofill"
JOB="gui/$UID/$LABEL"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

stop_service() {
  launchctl bootout "$JOB" 2>/dev/null || return 0
  for _ in $(seq 1 40); do launchctl print "$JOB" >/dev/null 2>&1 || return 0; sleep 0.25; done
}

if [ "${1:-}" = "--uninstall" ]; then
  stop_service
  rm -f "$PLIST"; rm -rf "$DIR/app" "$DIR/venv"
  echo "Turned off. Your profile, resume, queue and sign-ins are still in $DIR"
  exit 0
fi

[ -d "/Applications/Google Chrome.app" ] || { echo "Google Chrome isn't in /Applications."; exit 1; }

echo "Setting up..."
mkdir -p "$DIR" "$HOME/Library/LaunchAgents"; chmod 700 "$DIR"
[ -x "$DIR/venv/bin/python" ] || python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --disable-pip-version-check -r "$SRC/requirements-autofill.txt"

# Build the new copy first, so a failure here leaves the running one alone.
NEW="$DIR/app.new"; rm -rf "$NEW"; mkdir -p "$NEW/autofill/web"
cp "$SRC"/{bot,filters,sources,state}.py "$SRC/direct_boards.json" "$NEW/"
for f in "$SRC"/autofill/*.py "$SRC"/autofill/forms.js; do
  case "$f" in *" 2."*) ;; *) cp "$f" "$NEW/autofill/";; esac  # skip iCloud duplicates
done
cp "$SRC"/autofill/web/{index.html,app.js,app.css} "$NEW/autofill/web/"
(cd "$NEW" && AUTOFILL_HOME="$DIR" "$DIR/venv/bin/python" -c "import autofill.server")

stop_service
if lsof -nP -iTCP:8765 -sTCP:LISTEN >/dev/null 2>&1; then
  rm -rf "$NEW"
  echo "Something is already using port 8765. Quit that program, then run this again."
  exit 1
fi
rm -rf "$DIR/app"; mv "$NEW" "$DIR/app"
rm -f "$DIR/claude-check.txt"; : > "$DIR/app.log"; chmod 600 "$DIR/app.log"

cat > "$PLIST" <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$DIR/venv/bin/python</string><string>-m</string><string>autofill.server</string></array>
  <key>WorkingDirectory</key><string>$DIR/app</string>
  <key>EnvironmentVariables</key><dict><key>AUTOFILL_HOSTS</key><string>${AUTOFILL_HOSTS:-}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>StandardOutPath</key><string>$DIR/app.log</string>
  <key>StandardErrorPath</key><string>$DIR/app.log</string>
</dict></plist>
PLIST_END
plutil -lint -s "$PLIST"
launchctl bootstrap "gui/$UID" "$PLIST"

for _ in $(seq 1 60); do curl -fsS -o /dev/null "$URL/" 2>/dev/null && UP=1 && break; sleep 0.5; done
[ -n "${UP:-}" ] || { echo "It didn't start. Last lines of $DIR/app.log:"; tail -20 "$DIR/app.log"; exit 1; }
for _ in $(seq 1 60); do [ -s "$DIR/claude-check.txt" ] && break; sleep 0.5; done
echo "Always on at $URL"
echo "Claude: $(cat "$DIR/claude-check.txt" 2>/dev/null || echo "no answer yet, see $DIR/app.log")"
[ -n "${AUTOFILL_NO_OPEN:-}" ] || open "$URL/"
