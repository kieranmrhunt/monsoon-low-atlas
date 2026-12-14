# Update the ERA5 catalogue

Run these commands from the repository root. The example uses the [September 2026 release](https://doi.org/10.5281/zenodo.25084269). The build needs the tracking pipeline’s extension directory, including the internal event selection table, the assembly manifest and the Zenodo receipt.

## Build the atlas

Set `EXT` to the extension directory. Set `OUT` to a new staging directory outside the public web tree. Put the NOAA IBTrACS v04r01 NI and WP basin CSVs in `$OUT/inputs`. The build also needs the IMD daily rainfall grids and the storm composites for all tracks.

```bash
EXT=../extension-202609-monthly
OUT=.forecast-runs/atlas-202609-build
mkdir -p "$OUT/inputs"
cp inputs/climate/* "$OUT/inputs/"
export LPS_IMD_RAINFALL_DIR=/path/to/IMD-gauge
export LPS_COMPOSITE_DIR=/path/to/atlas-composites-v5.6-r1
bash scripts/build_atlas_extension.sh "$EXT" "$OUT"
```

Check `$OUT/assets/atlas-build-manifest.json` against the release. The September build has 2,133 tracks and 354,778 hourly positions. The IMD grids cover 2,115 complete tracks. The first new track starts at 16 UTC on 31 December 2025.

Copy the staged assets, data and figure into their repository directories. Update the filenames, date limits, quality report and DOI in `index.html`. Run `node scripts/test_forecast_era5.cjs` and check the September weather fields before deployment.

## Refresh forecast matches

Set `ARCHIVE` to the forecast archive and `STAGE` to a new private directory on the same filesystem. Set `--since` to the first changed track position. Run without `--publish` for a trial. Use a fresh staging directory for each run.

```bash
CORE=$(python -c 'import json; print(json.load(open("assets/atlas-build-manifest.json"))["core"])')
python -m forecast_pipeline.refresh_catalogue \
  --archive-root "$ARCHIVE" --core "assets/$CORE" --staging "$STAGE" \
  --since 2025-12-31T16:00:00Z --workers 4 --publish
LPS_FORECAST_OUT="$ARCHIVE" bash scripts/rebuild_forecast_verification.sh
```

The refresh keeps the previous payloads and indexes under `$STAGE/previous`. It stops if a source file changes during staging. Check the reported number of unreadable forecasts before using the summary.
