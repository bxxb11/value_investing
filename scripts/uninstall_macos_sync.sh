#!/usr/bin/env bash
set -euo pipefail

LABEL="com.investment_agent.robinhood_sync"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
UID_NUM="$(id -u)"

if [[ -f "${PLIST_PATH}" ]]; then
  launchctl bootout "gui/${UID_NUM}" "${PLIST_PATH}" >/dev/null 2>&1 || \
    launchctl unload "${PLIST_PATH}" >/dev/null 2>&1 || true
  rm -f "${PLIST_PATH}"
  echo "Uninstalled launchd job: ${LABEL}"
else
  echo "No launchd job found at ${PLIST_PATH}"
fi
