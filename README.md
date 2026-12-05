
# Uyamaa Fleet API (api-branden)

The backend the dashboard needs, in one FastAPI service on the shared PostgreSQL database. It also contains the streaming intake (Kafka and an ingest consumer) that feeds drive health readings into the same database.

This repository is the fleet API of the **Predictive Hard Drive Maintenance and Failure Detection System**. For the full system, the database schema and the other services, see the main repository: [Predictive_maintenance](https://github.com/Uyamaa/Predictive_maintenance) (private, so the link only works for members of the `Uyamaa` organisation).

The system works on drive health (SMART) readings from the public [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data) dataset. It simulates a fleet and does not connect to a live one. Backblaze's terms of use apply: attribution is required and the data may not be sold.

## Features

- Reads and writes the shared PostgreSQL database. It uses the same tables as the other services: `users`, `dataCenter`, `hardDrive`, `smartReading`, `prediction`, `maintenance`, `alert` and `replacement`.
- Dashboard summary, a searchable and filterable drive list with paging, and a detail view per drive.
- Alerts that can be filtered by severity and time range.
- Maintenance records and drive replacements, which can be listed and created. The `maintenance` table has `voided_at`, `voided_by` and `void_reason` columns, so a record can be voided (and restored) instead of being deleted.
- A monthly summary report.
- A list of users.
- Sign-in with server-side sessions and three roles (Administrator, Technician, Viewer). See [Signing in and roles](#signing-in-and-roles).
- Data entry for drives, readings and data centres. Proposed maintenance actions for a drive, which a technician can approve or skip. User management and a team report for administrators.
- Written alerts for High and Medium risk drives: the API asks the alert service for a short alert plus fixed next steps, and saves one alert per drive. If the alert service is off or fails, it writes a template message with the same wording.
- Streaming intake: drive readings arrive through Kafka and an ingest consumer, which sends them to the API in batches.
- Interactive API documentation at `/docs`.

### Known gaps

Limits of the data, which the API cannot work around:

- **Rack:** reported as `n/a`.
- **SMART capture time:** readings stored before the `collected_at` column was added have no time, and the API reports `capturedAt` as `null` for them. Readings added through the ingest endpoint or data entry carry the time they were taken or entered.
- **Alert time:** `alert_date` is a date only, so the time of day shows as 00:00.

## Tech Stack

- Python 3.11 (FastAPI) and `uvicorn`
- SQLAlchemy and PostgreSQL (the shared database)
- `httpx` (calls the alert service)
- Apache Kafka and a Python ingest consumer (streaming intake)
- `bcrypt` (password hashing). Sign-in uses server-side sessions with random tokens.
- pytest (tests)
- Docker, Docker Compose and GitHub Actions (build and deployment)

## Installation

You need Python 3.11, `pip` and a PostgreSQL database that already has the project's schema. The schema and seed data live in the main repository.

```bash
git clone https://github.com/Uyamaa/api-branden.git
cd api-branden
python -m venv .venv
# Windows (PowerShell): .venv\Scripts\Activate.ps1
# Linux / macOS:        source .venv/bin/activate
pip install -r requirements.txt
```

For the streaming intake you also need Docker with Docker Compose.

**Database changes made by this API.** The database is shared with the other services, so `app/migrate.py` only adds nullable columns, and the API checks for them when it starts (and again if the database was not ready yet). `/api/health` reports the result as `collectedAt` and `maintenanceVoid` (`present`, `added` or `failed: ...`). It adds only nullable columns, which leaves existing rows as they are and keeps the other services working: `smart_reading.collected_at` (with an index on `drive_id, collected_at`) and the `maintenance` columns `voided_at`, `voided_by` and `void_reason`. If the API's database user is not allowed to alter tables, the change fails with a message in the log, and you run `db/001_smart_reading_collected_at.sql` and `db/002_maintenance_void.sql` as the database owner instead.

## Quickstart and Usage

### Run the API

```bash
DATABASE_URL=postgresql://user:pass@host:5432/db uvicorn app.main:app --reload
```

Replace `user`, `pass`, `host` and `db` with your own values. Then open `/docs` in the browser for the interactive documentation, and check `/api/health`.

On Windows PowerShell, set the variable first:

```powershell
$env:DATABASE_URL = "postgresql://user:pass@host:5432/db"
uvicorn app.main:app --reload
```

### Signing in and roles

| Role | Permissions |
|---|---|
| Administrator (`admin` or `administrator`) | read, write, manage |
| Technician | read, write |
| Viewer (any other role) | read only |

**Who performed a write.** Writes are attributed to the signed-in person. An administrator may send an `X-Acting-As` header with another user's ID to record work for that person; permissions are still checked on the administrator. Only when `AUTH_REQUIRED=false` and nobody is signed in (the tests, or local use) does the API fall back to the `X-User-Id` header, then `DEFAULT_USER_ID`, then the first user. `AUTH_REQUIRED=false` turns sign-in off for every data route, so never use it in production.

```bash
# inside the running API container (the name comes from compose.yaml)
docker exec -it api-branden-container python -m app.set_password someone@example.com '<new password>'

# give every user the same temporary password (first set-up only)
docker exec -it api-branden-container python -m app.set_password --all '<temporary password>'
```

The password is typed on the command line, so it may stay in your shell history. Locally, run the same `python -m app.set_password ...` with `DATABASE_URL` set.

The alert service must be reachable for AI-assisted alerts; otherwise the Fleet API uses a template. Kafka ingestion requires a matching `INGEST_API_KEY`. Keep the unauthenticated Kafka listener on a trusted network.

### Docker Compose

`compose.yaml` defines four services: `api-branden` (this API), `kafka`, `kafka-init` and `ingest-consumer`. It does not include a database, so `DATABASE_URL` must point to one that already exists. Inside a container, `localhost` is the container itself, so use an address the container can reach.

```bash
export DATABASE_URL="postgresql://user:pass@host:5432/db"   # PowerShell: $env:DATABASE_URL = "..."

docker compose up -d                  # the API, Kafka and the ingest consumer
docker compose up -d api-branden      # the API on its own
```

The API container listens on port 8000, and `compose.yaml` publishes it on port 8002 of the host. The images are `ghcr.io/uyamaa/api-branden` and `ghcr.io/uyamaa/ingest-consumer`; `docker compose build` builds them from the `Dockerfile` (the API, which contains only the `app/` folder) and from `streaming/` (the consumer).

## Configuration

Environment variables (names only; never commit real values):

| Name | Used by | What it does |
|---|---|---|
| `DATABASE_URL` | API | PostgreSQL connection string |
| `INGEST_API_KEY` | API and ingest consumer | Key for the ingest endpoint and for creating proposals, sent as the `X-Ingest-Key` header. If it is not set, those routes are switched off and return `503`. The ingest consumer must use the same value. |
| `AUTH_REQUIRED` | API | Sign-in is required unless this is `false`, `0` or `no` (default: required). Only the tests and local use should turn it off. |
| `DEFAULT_USER_ID` | API | Only used when `AUTH_REQUIRED=false`: the user that writes are attributed to when no `X-User-Id` header is sent (default: empty) |
| `KAFKA_BIND` | Kafka | Address the external listener binds to (default `127.0.0.1`) |
| `KAFKA_EXTERNAL_HOST` | Kafka | Address outside collectors use to reach the broker (default `localhost`) |
| `KAFKA_BOOTSTRAP`, `API_URL` | Ingest consumer | Where the consumer finds Kafka and the API (set in `compose.yaml`) |
| `ALERT_SERVICE_URL` | API | Address of the alert service. An empty value switches it off (the tests do this). If it is not set, the code uses a built-in default address. |

## Running Tests

```bash
pytest -q
```

This uses a throw-away SQLite file, not your database, and turns sign-in off (`AUTH_REQUIRED=false`). The `Fleet API` workflow runs the same command.

The streaming intake has its own tests, which use a fake Kafka and the real API, so no broker is needed:

```bash
pytest streaming/tests
```

## Documentation

- [Fleet API reference](http://localhost:8000/docs)
- [OpenAPI specification](http://localhost:8000/openapi.json)
- [Docker Compose configuration](compose.yaml)
- [Main project documentation](https://github.com/Uyamaa/Predictive_maintenance)
- [Contributing guidelines](#contributing)
- [Issue tracker](https://github.com/Uyamaa/api-branden/issues)

Local API reference links require the corresponding service to be running.

## Contributing

This repository is part of a five-person student team project, and the contribution rules are the same as in the main repository: see [Predictive_maintenance](https://github.com/Uyamaa/Predictive_maintenance).

- A merge to `main` is deployed straight to production. There is no staging environment, so run the tests first.
- This repository is public. Never commit API keys, passwords, tokens, database addresses or server addresses.

## Support, License and Contact

Report bugs, documentation issues or feature requests through the [repository issue tracker](https://github.com/Uyamaa/api-branden/issues). Repository access is required. Do not include credentials or confidential data in issue reports.


No license has been chosen for this repository yet. It is part of a student capstone project. The dataset comes from Backblaze, and its terms of use apply (attribution required, no selling).

Contact: The team through the main repository, [Predictive_maintenance](https://github.com/Uyamaa/Predictive_maintenance).
