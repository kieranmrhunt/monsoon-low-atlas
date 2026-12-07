#!/bin/bash
set -euo pipefail

if [[ "$(hostname -f)" != "sci-vm-04.jasmin.ac.uk" ]]; then
  echo "Refusing to edit a crontab outside sci-vm-04.jasmin.ac.uk." >&2
  exit 2
fi

current="$(crontab -l)"
patterns=(
  '^15 4,10,16,22 \* \* \* .*scripts/submit_forecast_update\.sh'
  '^12,27,42,57 \* \* \* \* .*scripts/pump_tigge_submissions\.sh'
  '^2,32 \* \* \* \* .*scripts/pump_tigge_recovery\.sh'
  '^43 \* \* \* \* .*scripts/rebuild_forecast_verification\.sh'
)
for pattern in "${patterns[@]}"; do
  count="$(printf '%s\n' "$current" | grep -Ec "$pattern" || true)"
  if [[ "$count" != 1 ]]; then
    echo "Expected exactly one legacy entry matching $pattern; found $count. No changes made." >&2
    exit 2
  fi
done
total_targets="$(printf '%s\n' "$current" | grep -Ec 'scripts/(submit_forecast_update|pump_tigge_submissions|pump_tigge_recovery|rebuild_forecast_verification)\.sh' || true)"
if [[ "$total_targets" != 4 ]]; then
  echo "Expected exactly four forecast/TIGGE command lines; found $total_targets. No changes made." >&2
  exit 2
fi

filtered="$(printf '%s\n' "$current" | awk '
  !/scripts\/(submit_forecast_update|pump_tigge_submissions|pump_tigge_recovery|rebuild_forecast_verification)\.sh/ &&
  !/^# Forecast\/TIGGE-only schedule restored on sci-vm-04/ &&
  !/^# Reanalysis schedules in forecast\.crontab are deliberately not activated here\./
')"
if [[ "$(crontab -l)" != "$current" ]]; then
  echo "Crontab changed during migration; no changes made." >&2
  exit 2
fi

printf '%s\n' "$filtered" | crontab -
if [[ "$(crontab -l)" != "$filtered" ]]; then
  echo "Installed crontab did not match the expected filtered contents." >&2
  exit 1
fi
echo "Removed four forecast/TIGGE entries from sci-vm-04; unrelated cron jobs were retained."
