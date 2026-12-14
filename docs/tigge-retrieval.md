# Retrieve the TIGGE forecasts

## ECMWF

The scheduler checks for a free ECDS slot every five minutes. It waits for all active requests on the account to finish. The collector checks for results every 15 minutes.

Give the first trial a model and a date with two available starts. Both starts must have the same lead times. For the June–September 2026 plan, use the options below with `python -m forecast_pipeline.prioritise_tigge_genesis`.

```text
--year 2026 --pair-trial tigge-dwd 20260630 --batch-days 4
```

The trial must pass the GRIB checks and both runs must appear in the public archive before the scheduler can combine other runs. Each centre starts with one day. The scheduler can double the number of consecutive days if the elapsed time per start beats the median of the centre’s last 12 successful single requests. The limit is four days for most centres and two for ECMWF. If two successive daily pairs take longer per start than the single requests, the scheduler reverts to single starts for that centre. Use `--batch-days 0` to disable further batches.

Each request covers one centre, one set of lead times and both daily starts. The collector checks the receipt, file size and checksum. It separates the GRIB messages by initialisation, checks each ensemble member and retains each run in the private archive. If a batch fails validation, the scheduler retries those starts individually.

Compare elapsed times in `ecds-submit-state.json`. Count each `job_id` once and divide the elapsed time by the number of starts in `pair_cycles`. For a single request this field is absent.

## NCEP

From 2017 the tracker uses NOAA GEFS for the NCEP series. Check the existing GEFS archive before downloading more files. Set `PUBLIC` to the public forecast directory and `PLAN` to the active TIGGE plan. Use a new private directory for `STAGE`.

```bash
python -m forecast_pipeline.tigge_ncep_reuse \
  --public-root "$PUBLIC" --plan "$PLAN" --year 2026 \
  --include-dynamical --stage "$STAGE"
```

Omit `--stage` for a dry run. The command checks the grid, tracker settings, model version, 31 members, 65 lead times and both copies of the tracks. It preserves the GEFS source and records its file checksum in `archive_reuse`.

`--include-dynamical` also accepts NOAA GRIB files indexed by dynamical.org. In seven overlapping starts, the two readers agreed on all 153 track identities and ERA5 matches. Six coordinates differed by 0.001°.

Inspect the summary and the staged files. If the stage contains a manifest, add the checked runs to the NCEP archive.

```bash
python -m forecast_pipeline.merge_archives --target "$PUBLIC" \
  --collection tigge --plan "$PLAN" --allow-incomplete "$STAGE"
```

The remaining NCEP starts are in `$STAGE/jobs.tsv`. Use this table with `scripts/backfill_forecast_cycle.slurm` in `tigge` mode. The ECDS scheduler skips forecasts that use NOAA or WeatherBench.
