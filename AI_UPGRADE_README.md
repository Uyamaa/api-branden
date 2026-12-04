# Grounded AI integration — api-branden

Based on the supplied api-branden-main (1).zip (commit cca3d0415815ed15a770ece0f48a6e08cab1bc79). This package contains only changed/new files at their repository-relative paths. Copy them over the corresponding files on a feature branch; do not delete other repository files.

## Deployment order
1. Deploy and verify Kagiso v4-grounded from the previous Uyamaa_AI_Grounded_Upgrade.zip package. Keep HUMAN_APPROVAL disabled until approval integration is fixed. Confirm `/health` reports v4-grounded.
2. Back up PostgreSQL before any schema change. Verify the database name and role (examples below assume hdd/postgres). Keep the backup private. From the Oracle host:

```sh
umask 077
docker exec predictive_maintenance_db pg_dump -U postgres -d hdd -Fc > ~/uyamaa-before-ai-$(date +%F-%H%M%S).dump
# Check that pg_dump completed successfully before continuing.
docker exec predictive_maintenance_db psql -U postgres -d hdd -v ON_ERROR_STOP=1 -c 'ALTER TABLE alert_message ADD COLUMN IF NOT EXISTS prediction_id INTEGER REFERENCES prediction(prediction_id) ON DELETE SET NULL;'
docker exec predictive_maintenance_db psql -U postgres -d hdd -c '\d alert_message'
```

3. Copy these files to a feature branch and run `pip install -r requirements.txt` and `pytest -q` (CI uses an isolated SQLite database). Merge only after tests pass. Existing GitHub Actions builds the API image and recreates services; verify both API and worker are using the new image. If deploying manually, use your normal repository deployment procedure.
4. Check `docker logs --tail 80 uyamaa-prediction-worker`, `docker logs --tail 80 api-branden-container` and `curl -fsS http://127.0.0.1:8002/api/health`.
5. Register/use an isolated test drive and submit a timestamped normal reading, wait for assessment, then a timestamped abnormal reading. Check that the latter's alert refers to the exact reading and includes earlier values where available. Verify a subsequent low score clears the active warning. Never use synthetic data on actual production assets.

## Compatibility and limits
- Existing JSON keys are preserved; the assistant response now also includes `predictionId` and `readingId`.
- Old predictions without a reading ID do not claim SMART evidence. Old active messages without prediction_id are not treated as verified; a grounded template is shown instead. No automatic reassessment of already processed readings is introduced.
- The manual assistant endpoint only accepts a risk/score matching the persisted prediction. If a direct prediction has not been persisted by the worker yet, the old UI may show a write error (422); wait for the worker and refresh. No frontend files are included here.
- This links the active alert message to the prediction; existing Alert rows retain prediction-linked event history. It does not retain all historical AI message text or implement approval/RAG.
- The previous grounded package's Kagiso code is required for accepted LLM output. Older/inconsistent responses fall back to deterministic guidance.
- No secrets or actual database contents are included. No production changes have been performed.

## Verification
Python compile checks passed. A standalone SQLite smoke test passed using mocked ML and disabled remote AI: automatic assessment, previous reading comparison, active prediction link, rejection of altered browser score, manual refresh, retired-drive suppression. Full pytest collection was blocked in this environment by missing bcrypt; run the full suite in GitHub Actions before deploying. PostgreSQL migration, real Groq requests and frontend integration remain untested here.
