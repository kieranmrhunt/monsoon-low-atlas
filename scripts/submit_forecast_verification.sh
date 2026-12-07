#!/bin/bash
set -euo pipefail

ATLAS_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -n "${LPS_FORECAST_RUNTIME_ROOT:-}" ]]; then
  LOG_DIR="${LPS_FORECAST_LOG_DIR:-$LPS_FORECAST_RUNTIME_ROOT/logs/$(date -u +%Y-%m)}"
else
  LOG_DIR="$ATLAS_ROOT/hpc-logs"
fi
mkdir -p "$LOG_DIR"
cd "$ATLAS_ROOT"

if ! queued_jobs="$(/usr/bin/timeout 15s /usr/bin/squeue -h -u "$(id -un)" -n mla-fc-verify)"; then
  echo "Could not inspect verification jobs; no duplicate-risk submission made." >&2
  exit 1
fi
if [[ -n "$queued_jobs" ]]; then
  echo "A forecast-verification refresh is already queued or running."
  exit 0
fi

job_id="$(/usr/bin/timeout 30s /usr/bin/sbatch --parsable \
  --output="$LOG_DIR/mla-fc-verify-%j.out" \
  --error="$LOG_DIR/mla-fc-verify-%j.err" \
  scripts/rebuild_forecast_verification.slurm)"
echo "Submitted forecast-verification refresh $job_id."
