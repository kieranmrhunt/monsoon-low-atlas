#!/bin/bash
# Build in a separate directory. The active atlas stays readable during validation.
set -euo pipefail
ATLAS_ROOT="${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
cd "$ATLAS_ROOT"
EXT="$(realpath "${1:?extension directory}")"
OUT="$(realpath -m "${2:?staging directory}")"
PYTHON="${LPS_PYTHON:-python}"
IMD="${LPS_IMD_RAINFALL_DIR:-/home/users/kieran/ncas/data/IMD-gauge}"
COMPOSITES="${LPS_COMPOSITE_DIR:-/home/users/kieran/incompass/public/kieran/track_data/LPS/atlas-composites-v5.6-r1}"
INPUTS="${LPS_ATLAS_INPUTS:-$OUT/inputs}"
mkdir -p "$OUT/assets" "$OUT/data"
"$PYTHON" scripts/prepare_atlas_extension.py "$EXT" "$OUT/data"
CATALOGUES=("$EXT"/catalogue/candidate-release/*.parquet)
[[ ${#CATALOGUES[@]} == 1 && -f "${CATALOGUES[0]}" ]]
CATALOGUE="${CATALOGUES[0]}"
NAME="$(basename "$CATALOGUE" .parquet)"
STEM="$OUT/data/${NAME/lps_/lps-}"
CROSSWALK="$OUT/data/lps-v5.6-ibtracs-v04r01-crosswalk.json"
"$PYTHON" scripts/build_ibtracs_crosswalk.py --parquet "$CATALOGUE" \
  --ibtracs "$INPUTS/ibtracs.NI.list.v04r01.csv" --ibtracs "$INPUTS/ibtracs.WP.list.v04r01.csv" \
  --catalogue-version v5.6 --output "$CROSSWALK"
TEMPLATE="$("$PYTHON" -c "import json; print(json.load(open('assets/atlas-build-manifest.json'))['core'])")"
"$PYTHON" scripts/build_v55_assets.py --parquet "$CATALOGUE" \
  --release-manifest "$STEM.release-manifest.json" --metadata "$STEM.metadata.json" \
  --qa "$STEM.qa.json" --completion-audit "$STEM.completion-audit.json" \
  --protocol-amendment "$STEM.calibration-protocol.json" --template-core "assets/$TEMPLATE" \
  --ibtracs-crosswalk "$CROSSWALK" --selection-table "$EXT/catalogue/internal/physical_event_selection.parquet" \
  --rainfall-grd-dir "$IMD" --output-dir "$OUT/assets"
asset_path() {
  "$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$OUT/assets/atlas-build-manifest.json" "$1"
}
CORE="$OUT/assets/$(asset_path core)"
"$PYTHON" scripts/build_climate_filter_asset.py --core "$CORE" \
  --bsiso "$INPUTS/BSISO.INDEX.NORM.LY.data" --rmm "$INPUTS/rmm.74toRealtime.txt" \
  --oni "$INPUTS/oni.ascii.txt" --output-dir "$OUT/assets"
"$PYTHON" scripts/build_forecast_analysis_series.py --core "$CORE" \
  --detail "$OUT/assets/$(asset_path detail)" --output-dir "$OUT/assets"
"$PYTHON" scripts/build_subset_section_asset.py --core "$CORE" \
  --composite-dir "$COMPOSITES" --output-dir "$OUT/assets" --longitude-step 0.5
"$PYTHON" scripts/build_track_diagnostic_figure.py --data "$CATALOGUE" --core "$CORE" \
  --output "$OUT/figures/lps-v5.6-track-diagnostics.png"
"$PYTHON" scripts/build_vorticity_videos.py --catalogue "$CATALOGUE" \
  --write-month-manifest "$OUT/data/v56-weather-active-months.csv" --output-dir "$OUT"
