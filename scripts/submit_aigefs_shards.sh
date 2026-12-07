#!/bin/bash
set -euo pipefail

ATLAS_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG_DIR="${LPS_FORECAST_LOG_DIR:-$ATLAS_ROOT/hpc-logs}"
TARGET="${LPS_FORECAST_OUT:-/home/users/kieran/incompass/public/kieran/track_data/LPS/atlas-forecasts-v1}"
PYTHON="${LPS_FORECAST_PYTHON:-/home/users/kieran/miniconda3/envs/py311/bin/python}"
CYCLES="${1:-recent}"
FORCE="${2:-false}"
MEMBER_CACHE="${LPS_AIGEFS_MEMBER_CACHE:-$ATLAS_ROOT/.forecast-runs/aigefs-member-cache}"

mkdir -p "$ATLAS_ROOT/.forecast-runs" "$MEMBER_CACHE"
exec 9>"$ATLAS_ROOT/.forecast-runs/aigefs-submit.lock"
if ! /usr/bin/flock -n 9; then
  echo "Another AIGEFS submission planner is active; no duplicate submitted."
  exit 0
fi

if [[ "$FORCE" != "true" ]]; then
  if ! QUEUED_JOBS="$(timeout 30 squeue -h -u "$USER" -o '%j')"; then
    echo "Could not inspect the Slurm queue; no AIGEFS duplicate-risk submission made."
    exit 0
  fi
  while IFS= read -r job_name; do
    case "$job_name" in
      mla-aigefs-mem|mla-aigefs-final)
        echo "An AIGEFS member-parallel update is already queued or running; no duplicate submitted."
        exit 0
        ;;
    esac
  done <<< "$QUEUED_JOBS"
fi

if [[ "$CYCLES" == "recent" ]]; then
  CYCLES="$(cd "$ATLAS_ROOT" && "$PYTHON" -m forecast_pipeline.aigefs_shards plan --manifest "$TARGET/manifest.json")"
fi
if [[ -z "$CYCLES" ]]; then
  echo "The rolling 72-hour AIGEFS cycle window is complete."
  exit 0
fi
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
RUN_ROOT="${LPS_FORECAST_RUNS_ROOT:-$ATLAS_ROOT/.forecast-runs}/aigefs-shards-$RUN_ID"
JOBS="$RUN_ROOT/jobs.tsv"
mkdir -p "$RUN_ROOT" "$LOG_DIR"
INDEX=0
IFS=',' read -ra CYCLE_VALUES <<< "$CYCLES"
for CYCLE in "${CYCLE_VALUES[@]}"; do
  [[ "$CYCLE" =~ ^[0-9]{10}$ ]]
  for NUMBER in $(seq -w 1 31); do
    INDEX=$((INDEX + 1))
    printf '%d\t%s\tp%s\n' "$INDEX" "$CYCLE" "$NUMBER" >> "$JOBS"
  done
done
cd "$ATLAS_ROOT"
CONCURRENCY="${LPS_AIGEFS_CONCURRENCY:-256}"
PASSES="${LPS_AIGEFS_PASSES:-4}"
[[ "$PASSES" =~ ^[1-5]$ ]] || { echo "LPS_AIGEFS_PASSES must be an integer from 1 to 5" >&2; exit 2; }
ARRAY_IDS=()
PREVIOUS=""
for PASS in $(seq 1 "$PASSES"); do
  DEPENDENCY=()
  if [[ -n "$PREVIOUS" ]]; then
    DEPENDENCY=(--dependency="afterany:$PREVIOUS")
  fi
  ARRAY_ID="$(sbatch --parsable "${DEPENDENCY[@]}" --array="1-$INDEX%$CONCURRENCY" \
    --output="$LOG_DIR/mla-aigefs-member-%A_%a.out" --error="$LOG_DIR/mla-aigefs-member-%A_%a.err" \
    scripts/aigefs_member_shard.slurm "$JOBS" "$RUN_ROOT" "$MEMBER_CACHE")"
  ARRAY_IDS+=("$ARRAY_ID")
  PREVIOUS="$ARRAY_ID"
done
FINAL_ID="$(sbatch --parsable --dependency="afterany:$PREVIOUS" \
  --output="$LOG_DIR/mla-aigefs-final-%j.out" --error="$LOG_DIR/mla-aigefs-final-%j.err" \
  scripts/finalize_aigefs_shards.slurm "$RUN_ROOT" "$CYCLES" "$TARGET" "$MEMBER_CACHE")"
printf 'AIGEFS member arrays %s (%d shards, %d passes); finalizer %s\n' "${ARRAY_IDS[*]}" "$INDEX" "$PASSES" "$FINAL_ID"
