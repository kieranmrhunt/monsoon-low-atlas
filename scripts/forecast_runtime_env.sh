#!/bin/bash
# Source on the cron host before submitting forecast/TIGGE jobs. No credentials.
# Keep raw research inputs outside the public web tree and off the full NCAS GWS.
export LPS_FORECAST_RUNTIME_ROOT="${LPS_FORECAST_RUNTIME_ROOT:-/gws/ssde/j25a/incompass/users/kieran/monsoon-low-atlas-runtime}"
export LPS_FORECAST_RUNS_ROOT="$LPS_FORECAST_RUNTIME_ROOT/.forecast-runs"
export LPS_FORECAST_LOG_DIR="${LPS_FORECAST_LOG_DIR:-$LPS_FORECAST_RUNTIME_ROOT/logs/$(date -u +%Y-%m)}"
export LPS_TIGGE_SUBMIT_RUN_ROOT="$LPS_FORECAST_RUNS_ROOT/tigge-india-priority-20260831T220116Z"
export LPS_TIGGE_RECOVERY_RUN_ROOT="$LPS_TIGGE_SUBMIT_RUN_ROOT"
# One combined plan lets the sequential ECDS pump prioritise JJAS 2026 while
# the harvester still recognises successful requests from the older backlog.
export LPS_TIGGE_ACTIVE_PLAN="${LPS_TIGGE_ACTIVE_PLAN:-$ATLAS_ROOT/.forecast-runs/tigge-jjas2026-audit/active-plan.json}"
export LPS_TIGGE_SUBMIT_PLAN="${LPS_TIGGE_SUBMIT_PLAN:-$LPS_TIGGE_ACTIVE_PLAN}"
export LPS_TIGGE_RECOVERY_PLAN="${LPS_TIGGE_RECOVERY_PLAN:-$LPS_TIGGE_ACTIVE_PLAN}"
export LPS_TIGGE_INPUT_ARCHIVE="$LPS_FORECAST_RUNTIME_ROOT/inputs/tigge"
export LPS_AIGEFS_MEMBER_CACHE="$LPS_FORECAST_RUNS_ROOT/aigefs-member-cache"
export LPS_DYNAMICAL_INPUT_CACHE="$LPS_FORECAST_RUNS_ROOT/dynamical-inputs"
export TMPDIR="$LPS_FORECAST_RUNTIME_ROOT/tmp"
export PYTHONDONTWRITEBYTECODE=1
