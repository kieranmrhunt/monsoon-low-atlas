#!/bin/bash
#SBATCH --account=ncas_climate
#SBATCH --partition=standard
#SBATCH --qos=standard
#SBATCH --cpus-per-task=1
#SBATCH --mem=4G
#SBATCH --time=23:30:00
#SBATCH --job-name=mla-stage-storage

# Copy-only first pass. Keep the original paths in service until a later
# quiesced delta sync and validation explicitly authorise cutover.
set -euo pipefail

ATLAS_ROOT="${SLURM_SUBMIT_DIR:?submit from the atlas repository}"
RUNTIME_ROOT="/gws/ssde/j25a/incompass/users/kieran/monsoon-low-atlas-runtime"
MODE="${1:?expected reanalyses or repo-runs}"
case "$MODE" in
  reanalyses)
    SOURCE="$ATLAS_ROOT/data/reanalyses"
    DEST="$RUNTIME_ROOT/data/reanalyses"
    ;;
  repo-runs)
    SOURCE="$ATLAS_ROOT/.forecast-runs"
    # The live runtime .forecast-runs is a different directory. Never merge
    # the repository's old run history into it as part of this staging copy.
    DEST="$RUNTIME_ROOT/repo-forecast-runs"
    ;;
  *) echo "Unknown mode: $MODE" >&2; exit 2 ;;
esac

[[ -d "$SOURCE" && ! -L "$SOURCE" ]] || {
  echo "Missing or symlinked source: $SOURCE" >&2
  exit 2
}
[[ ! -L "$DEST" ]] || {
  echo "Refusing symlinked destination: $DEST" >&2
  exit 2
}
mkdir -p "$RUNTIME_ROOT/locks" "$DEST"
exec 9>"$RUNTIME_ROOT/locks/stage-storage-$MODE.lock"
flock -n 9 || {
  echo "A staging copy is already running for $MODE" >&2
  exit 1
}

echo "Copying $SOURCE/ to $DEST/ at $(date -u +%FT%TZ)"
rsync -a --no-owner --no-group --one-file-system --partial --append-verify \
  --human-readable --stats "$SOURCE/" "$DEST/"
echo "First-pass copy complete for $MODE at $(date -u +%FT%TZ); source retained"
