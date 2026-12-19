#!/usr/bin/env bash

set -euo pipefail

PYTHON_BIN="${PYTHON:-python3}"
if [[ -x ".venv/bin/python" && -z "${PYTHON:-}" ]]; then
  PYTHON_BIN=".venv/bin/python"
fi

"$PYTHON_BIN" -m pytest -q \
  tests/test_data_processor.py \
  tests/test_qa_data_processor.py \
  tests/test_garmin_client_details.py \
  tests/test_garmin_client_activity_types.py \
  tests/test_fetch_garmin_raw.py \
  tests/test_contracts.py \
  tests/test_goal_prompt.py \
  tests/test_activity_notification.py \
  tests/test_notifier.py \
  tests/test_line_client.py \
  tests/test_formatter.py \
  tests/test_daily_run.py \
  tests/test_run_daily_pipeline.py \
  tests/test_run_weekly_training_report.py \
  tests/test_runner.py \
  tests/test_activity_payload_provider.py \
  tests/test_ai_report_resolution.py \
  tests/test_activity_coach.py \
  tests/test_coach.py \
  tests/test_check_gemini_models.py \
  tests/test_weekly_coach.py \
  tests/test_coach_context.py \
  tests/test_db_session.py \
  tests/test_dashboard_adapter.py \
  tests/test_dashboard_server.py

if ! command -v npm >/dev/null 2>&1 || ! node -e 'require.resolve("jsdom")' >/dev/null 2>&1; then
  echo "Dashboard DOM tests require Node dependencies. Run: npm ci --ignore-scripts" >&2
  exit 1
fi

npm run test:dashboard --silent
