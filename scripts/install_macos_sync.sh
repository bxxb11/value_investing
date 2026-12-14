#!/usr/bin/env bash
set -euo pipefail

# Install a macOS launchd agent that syncs Robinhood holdings/cash to Supabase
# every weekday after US market close (default 13:30 local time).

HOUR="${1:-13}"
MINUTE="${2:-30}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
LABEL="com.investment_agent.robinhood_sync"
PLIST_DIR="${HOME}/Library/LaunchAgents"
PLIST_PATH="${PLIST_DIR}/${LABEL}.plist"
LOG_DIR="${REPO_DIR}/data/logs"

UV_BIN="$(command -v uv || true)"
if [[ -z "${UV_BIN}" ]]; then
  for candidate in "${HOME}/.local/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv"; do
    if [[ -x "${candidate}" ]]; then
      UV_BIN="${candidate}"
      break
    fi
  done
fi

if [[ -z "${UV_BIN}" ]]; then
  echo "Error: 'uv' executable not found. Install uv first or add it to PATH." >&2
  exit 1
fi

if [[ ! -f "${REPO_DIR}/.env" ]]; then
  echo "Warning: ${REPO_DIR}/.env not found. Make sure SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are set." >&2
fi

mkdir -p "${PLIST_DIR}" "${LOG_DIR}"

cat > "${PLIST_PATH}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>

  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>

  <key>ProgramArguments</key>
  <array>
    <string>${UV_BIN}</string>
    <string>run</string>
    <string>python</string>
    <string>-m</string>
    <string>investment_agent</string>
    <string>sync-robinhood</string>
    <string>--backend</string>
    <string>robin-stocks</string>
    <string>--save-supabase</string>
    <string>--live-prices</string>
  </array>

  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>

  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>${HOUR}</integer><key>Minute</key><integer>${MINUTE}</integer></dict>
    <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>${HOUR}</integer><key>Minute</key><integer>${MINUTE}</integer></dict>
    <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>${HOUR}</integer><key>Minute</key><integer>${MINUTE}</integer></dict>
    <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>${HOUR}</integer><key>Minute</key><integer>${MINUTE}</integer></dict>
    <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>${HOUR}</integer><key>Minute</key><integer>${MINUTE}</integer></dict>
  </array>

  <key>StandardOutPath</key>
  <string>${LOG_DIR}/robinhood_sync.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/robinhood_sync.err.log</string>
</dict>
</plist>
EOF

UID_NUM="$(id -u)"
launchctl bootout "gui/${UID_NUM}" "${PLIST_PATH}" >/dev/null 2>&1 || true
if ! launchctl bootstrap "gui/${UID_NUM}" "${PLIST_PATH}" 2>/dev/null; then
  launchctl unload "${PLIST_PATH}" >/dev/null 2>&1 || true
  launchctl load -w "${PLIST_PATH}"
fi

echo "Installed launchd job: ${LABEL}"
echo "  Plist:    ${PLIST_PATH}"
echo "  Schedule: Mon-Fri at $(printf '%02d:%02d' "${HOUR}" "${MINUTE}")"
echo "  Logs:     ${LOG_DIR}/robinhood_sync.log"
echo ""
echo "Test run right now:"
echo "  launchctl kickstart -k gui/${UID_NUM}/${LABEL}"
