#!/bin/bash
set -euo pipefail

ATLAS_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ATLAS_ROOT/scripts/forecast_runtime_env.sh"
LOG_DIR="$LPS_FORECAST_LOG_DIR"
LOCK_DIR="$LPS_FORECAST_RUNTIME_ROOT/locks"
mkdir -p "$LOG_DIR" "$LOCK_DIR"
cd "$ATLAS_ROOT"
ACTION="${1:-}"
case "$ACTION" in
  forecast|tigge-submit|tigge-recovery|verification) ;;
  *) echo "Usage: $0 {forecast|tigge-submit|tigge-recovery|verification}" >&2; exit 2 ;;
esac
exec >> "$LOG_DIR/$ACTION-cron.log" 2>&1

case "$ACTION" in
  forecast)
    /usr/bin/flock -n "$LOCK_DIR/forecast-submit.lock" \
      /usr/bin/bash scripts/submit_forecast_update.sh
    ;;
  tigge-submit)
    /usr/bin/flock -n "$LOCK_DIR/tigge-submit.lock" \
      /usr/bin/bash scripts/pump_tigge_submissions.sh
    ;;
  tigge-recovery)
    /usr/bin/flock -n "$LOCK_DIR/tigge-recovery.lock" \
      /usr/bin/bash scripts/pump_tigge_recovery.sh
    ;;
  verification)
    /usr/bin/flock -n "$LOCK_DIR/verification-submit.lock" \
      /usr/bin/bash scripts/submit_forecast_verification.sh
    ;;
esac
