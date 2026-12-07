#!/bin/bash
set -euo pipefail

ATLAS_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG_DIR="${LPS_FORECAST_LOG_DIR:-$ATLAS_ROOT/hpc-logs}"
PYTHON="${LPS_FORECAST_PYTHON:-/home/users/kieran/miniconda3/envs/py311/bin/python}"
OUTPUT="${LPS_FORECAST_OUT:-/home/users/kieran/incompass/public/kieran/track_data/LPS/atlas-forecasts-v1}"

mkdir -p "$ATLAS_ROOT/.forecast-runs"
exec 9>"$ATLAS_ROOT/.forecast-runs/recent-submit.lock"
if ! /usr/bin/flock -n 9; then
  echo "Another rolling forecast-cycle planner is active; no duplicate submitted."
  exit 0
fi

if ! QUEUED_JOBS="$(timeout 30 squeue -h -u "$USER" -o '%j')"; then
  echo "Could not inspect the Slurm queue; no rolling duplicate-risk submission made."
  exit 0
fi
while IFS= read -r job_name; do
  case "$job_name" in
    mla-fc-recent|mla-fc-recent-final)
      echo "A rolling forecast-cycle repair is already queued or running; no duplicate submitted."
      exit 0
      ;;
  esac
done <<< "$QUEUED_JOBS"

RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
RUN_ROOT="${LPS_FORECAST_RUNS_ROOT:-$ATLAS_ROOT/.forecast-runs}/recent-backfill-$RUN_ID"
PLAN="$RUN_ROOT/plan.json"
JOBS="$RUN_ROOT/jobs.tsv"
mkdir -p "$RUN_ROOT" "$LOG_DIR"
cd "$ATLAS_ROOT"

"$PYTHON" -m forecast_pipeline.plan_recent \
  --manifest "$OUTPUT/manifest.json" \
  --output "$PLAN" \
  --jobs "$JOBS" \
  --exclude-model aigefs \
  --exclude-model gefs-extended \
  --exclude-model weathernext2

COUNT="$(wc -l < "$JOBS")"
if [[ "$COUNT" == "0" ]]; then
  echo "The rolling 72-hour forecast-cycle window is complete."
  exit 0
fi

CONCURRENCY="${LPS_FORECAST_RECENT_CONCURRENCY:-24}"
ARRAY_ID="$(sbatch --parsable --job-name=mla-fc-recent \
  --array="1-$COUNT%$CONCURRENCY" \
  --output="$LOG_DIR/mla-fc-recent-%A_%a.out" --error="$LOG_DIR/mla-fc-recent-%A_%a.err" \
  scripts/backfill_forecast_cycle.slurm "$JOBS" "$RUN_ROOT" recent "$OUTPUT")"
FINAL_ID="$(sbatch --parsable --dependency="afterany:$ARRAY_ID" \
  --output="$LOG_DIR/mla-fc-recent-final-%j.out" --error="$LOG_DIR/mla-fc-recent-final-%j.err" \
  scripts/finalize_forecast_recent_backfill.slurm "$RUN_ROOT" "$PLAN" "$OUTPUT")"
echo "Submitted rolling 72-hour repair array $ARRAY_ID ($COUNT cycles) and finalizer $FINAL_ID"
