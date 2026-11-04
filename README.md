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
- Written alerts for High and Medium risk drives: the API asks the alert service for a short alert plus fixed next steps, and saves one alert per drive. If the alert service is off or fails, it writes a template message with the same wording. See [Alerts on the drive page](#alerts-on-the-drive-page).
- Streaming intake: drive readings arrive through Kafka and an ingest consumer, which sends them to the API in batches (see [Streaming intake](#streaming-intake-kafka)).
- Interactive API documentation at `/docs`.

### Endpoints

**Needs** says who may call the route: *signed in* means a valid session token, *write* means a technician or an administrator, and *manage* means an administrator only (see [Signing in and roles](#signing-in-and-roles)). The last column keeps the dashboard's integration points from the earlier README.

| Method | Path | Needs | Frontend insert point |
|---|---|---|---|
| GET | `/api/health` | nothing | health check |
| POST | `/api/auth/login` | nothing | sign in |
| GET | `/api/auth/me` | signed in | current user |
| POST | `/api/auth/logout` | signed in | |
| POST | `/api/auth/logout-all` | signed in | |
| GET | `/api/dashboard?scope=` | signed in | 1 |
| GET | `/api/drives?q=&status=&scope=&page=&page_size=` | signed in | 2, 2b |
| GET | `/api/drives/{serial}` | signed in | 3 (404 if unknown) |
| POST | `/api/drives` | write | |
| PUT | `/api/drives/{serial}` | write | |
| DELETE | `/api/drives/{serial}` | manage | |
| POST | `/api/drives/{serial}/readings` | write | |
| POST | `/api/drives/{serial}/assistant` | write | writes (or rewrites) the drive's alert |
| GET | `/api/drives/{serial}/proposals` | signed in | |
| POST | `/api/drives/{serial}/proposals` | the ingest key (`X-Ingest-Key` header), not a sign-in | creates a proposal (meant to be called by another service) |
| POST | `/api/proposals/{proposal_id}/approve` | write | |
| POST | `/api/proposals/{proposal_id}/skip` | write | |
| GET | `/api/data-centres` | signed in | |
| POST | `/api/data-centres` | manage | |
| GET | `/api/alerts?severity=&range=&scope=` | signed in | 4 |
| GET | `/api/maintenance` | signed in | 5 |
| POST | `/api/maintenance` | write | 6 |
| PATCH | `/api/maintenance/{maintenance_id}` | write | |
| POST | `/api/maintenance/{maintenance_id}/void` | write | |
| POST | `/api/maintenance/{maintenance_id}/restore` | write | |
| GET | `/api/replacements?scope=&month=YYYY-MM` | signed in | 7 |
| POST | `/api/replacements` | write | 8 |
| GET | `/api/reports/summary?scope=&month=YYYY-MM` | signed in | 10 |
| GET | `/api/reports/team?days=&role=` | manage | `days` defaults to 30 (0 = all time); voided maintenance is not counted |
| GET | `/api/users` | manage | 9 |
| POST | `/api/users` | manage | |
| PUT | `/api/users/{user_id}/role` | manage | nobody can change their own role |
| DELETE | `/api/users/{user_id}/sessions` | manage | ends every live session of that person |
| GET | `/api/users/{user_id}/activity` | manage | |
| GET | `/api/admin/overview` | manage | |
| POST | `/api/ingest/readings` | the ingest key (`X-Ingest-Key` header), not a sign-in | used by the streaming intake |

Sign-in is not enforced when `AUTH_REQUIRED=false`. Request and response fields, and what `scope` accepts, are in the interactive documentation at `/docs`, which is the complete reference.

Two other endpoints are already deployed elsewhere in the system and are not part of this service: `/predict` (the failure predictor) and `/api/ai/logs/{userid}`.

### Known gaps

Limits of the data, which the API cannot work around:

- **Rack:** reported as `n/a`.
- **SMART capture time:** readings stored before the `collected_at` column was added have no time, and the API reports `capturedAt` as `null` for them. Readings added through the ingest endpoint or data entry carry the time they were taken or entered.
- **Alert time:** `alert_date` is a date only, so the time of day shows as 00:00.



## Tech stack

- Python 3.11 (FastAPI) and `uvicorn`
- SQLAlchemy and PostgreSQL (the shared database)
- `httpx` (calls the alert service)
- Apache Kafka and a Python ingest consumer (streaming intake)
- `bcrypt` (password hashing). Sign-in uses server-side sessions with random tokens.
- pytest (tests)
- Docker, Docker Compose and GitHub Actions (build and deployment)

## Installation / prerequisites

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

## Usage and examples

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

Passwords are stored only as bcrypt hashes. Signing in creates a session on the server and gives the browser a random token, which it sends as `Authorization: Bearer <token>`. The server keeps only a hash of the token, so a session can be ended at any time (sign out, sign out everywhere, or an administrator removing someone).

- A session lasts at most 12 hours, and ends sooner after 120 minutes without use.
- After 8 wrong passwords for the same email within 10 minutes, further attempts are refused for a while. This counter is kept in memory, so it resets when the service restarts and is not shared between several API processes.

**Roles.** The role is read from the user's `role` text (not case-sensitive). Anything that is not an administrator or a technician is treated as a viewer.

| Role | Can |
|---|---|
| Administrator (`admin` or `administrator`) | read, write, manage |
| Technician | read, write |
| Viewer (any other role) | read only |

**Who performed a write.** Writes are attributed to the signed-in person. An administrator may send an `X-Acting-As` header with another user's ID to record work for that person; permissions are still checked on the administrator. Only when `AUTH_REQUIRED=false` and nobody is signed in (the tests, or local use) does the API fall back to the `X-User-Id` header, then `DEFAULT_USER_ID`, then the first user. `AUTH_REQUIRED=false` turns sign-in off for every data route, so never use it in production.

**Managing users.** Administrators can add people with `POST /api/users` (name, email, a role of `admin`, `technician` or `viewer`, and a temporary password of 8 to 72 characters). Emails are stored in lower case and must be unique. An administrator can change another person's role (never their own) and can end every live session of a person, for example after a lost laptop.

**Setting passwords.** Users who were not created through the API (for example the first administrator) come from the `users` table and cannot sign in until they have a password. Set one with `app.set_password` (the password must be at least 8 characters, and the email is matched without regard to case). It creates the `user_credential` table if it does not exist yet.

```bash
# inside the running API container (the name comes from compose.yaml)
docker exec -it api-branden-container python -m app.set_password someone@example.com '<new password>'

# give every user the same temporary password (first set-up only)
docker exec -it api-branden-container python -m app.set_password --all '<temporary password>'
```

The password is typed on the command line, so it may stay in your shell history. Locally, run the same `python -m app.set_password ...` with `DATABASE_URL` set.

### Alerts on the drive page

- The risk comes from the drive's latest prediction. Low risk gives no alert. High and Medium do.
- The next steps are fixed. High: back up the drive's data, then schedule replacement as soon as possible. Medium: schedule an inspection and keep monitoring the drive.
- The abnormal readings shown with the alert (and passed to the alert service) are: a temperature of 45 °C or more, and any non-zero value for reallocated sectors, pending sectors, uncorrectable errors, offline uncorrectable sectors, spin retries, end-to-end errors or command timeouts. These are the same thresholds as the SMART tiles on the drive page.
- The API asks the alert service at `ALERT_SERVICE_URL` and waits up to 12 seconds. If the address is empty (which switches the alert service off), the service is unreachable, or it returns an error or no message, the API writes a template message instead: "Drive *N* has a *P*% failure probability, driven by *the abnormal readings*."
- An alert is generated with `POST /api/drives/{serial}/assistant` (write permission). One alert is saved per drive, and generating it again replaces it. Until one has been generated, the drive page shows a template message that is not saved.
- The drive page also shows the days until the predicted failure date from the latest prediction. This is an estimate from the stored prediction, not a guarantee.
- The request to the alert service does not send an API key. This works only while the alert service's own login (`ALERT_API_KEY` in that service) is switched off. If it is on, the service refuses the request and the API falls back to the template message.

### Docker Compose

`compose.yaml` defines four services: `api-branden` (this API), `kafka`, `kafka-init` and `ingest-consumer`. It does not include a database, so `DATABASE_URL` must point to one that already exists. Inside a container, `localhost` is the container itself, so use an address the container can reach.

```bash
export DATABASE_URL="postgresql://user:pass@host:5432/db"   # PowerShell: $env:DATABASE_URL = "..."

docker compose up -d                  # the API, Kafka and the ingest consumer
docker compose up -d api-branden      # the API on its own
```

The API container listens on port 8000, and `compose.yaml` publishes it on port 8002 of the host. The images are `ghcr.io/uyamaa/api-branden` and `ghcr.io/uyamaa/ingest-consumer`; `docker compose build` builds them from the `Dockerfile` (the API, which contains only the `app/` folder) and from `streaming/` (the consumer).

### How database values are interpreted

- `hardDrive.status` is free text: if it contains "crit" or "fail" the drive is reported as critical, if it contains "warn", "risk" or "degrad" as warning, and anything else as healthy.
- `alert.severity`: "crit" or "high" becomes critical, "warn" or "med" becomes warning, otherwise info.
- An alert is open until `alert.outcome` is Resolved, Closed or Dismissed.
- `hardDrive.capacity` is reported as terabytes.

### Streaming intake (Kafka)

```text
collectors -> Kafka topic smart.readings -> ingest-consumer -> POST /api/ingest/readings -> database
                                  \-> smart.readings.dlq   (messages that can never be delivered)
```

- **Message format:** one JSON reading per message, with the same fields as `/api/ingest/readings` (`serial`, `dc`, `temperature`, `powerOnHours`, and so on). Use the serial number as the message key so a drive's readings stay in order.
- **Guarantees:** at-least-once. Offsets are committed only after the API accepted the batch. Replays are harmless because the intake skips a reading it already has (same drive, same `collected_at`). If the API is down, the consumer backs off and Kafka keeps the data (7 days). Bad messages go to the dead-letter topic (kept for 30 days) instead of blocking the stream.
- **Run:** `docker compose up -d` starts the API (`api-branden`) and `kafka`, creates the topics (`kafka-init`) and starts `ingest-consumer`. `INGEST_API_KEY` must be set (the same key the API uses).
- **Try it:** `pip install confluent-kafka`, then `python streaming/producer.py --bootstrap localhost:9094 --dc "London DC-01" --every 5`
- **Watch it:** `docker logs -f uyamaa-ingest-consumer` (one line per batch). Inspect rejected messages with:

  ```bash
  docker exec uyamaa-kafka /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server kafka:9092 --topic smart.readings.dlq --from-beginning
  ```

- **Scale:** run more consumers with `docker compose up -d --scale ingest-consumer=3`. The topic has 3 partitions.
- **Security:** the broker listener has no login or encryption and is bound to localhost by default. Before real collectors connect from other sites, add SASL/TLS or put them on a VPN, then set `KAFKA_BIND` and `KAFKA_EXTERNAL_HOST`.

### Deployment and CI

The `Fleet API` workflow in `.github/workflows` runs on pushes to `main` and on pull requests. It has two jobs:

1. **test**: sets up Python 3.11, installs `requirements.txt` and runs `pytest -q`.
2. **deploy**: runs only on `main`, after `test` passes, on the team's self-hosted runner. It logs in to GitHub Container Registry, then runs `docker compose build`, `docker compose push` and `docker compose up -d`. A merge to `main` therefore publishes new images (`api-branden` and `ingest-consumer`) and restarts the services on the server.

There is no staging environment, so a merge to `main` goes straight to production.

The deploy passes two secrets to Compose: `DATABASE_URL` and `INGEST_API_KEY`. It does not set `DEFAULT_USER_ID`, `KAFKA_BIND` or `KAFKA_EXTERNAL_HOST`, so those use the defaults in `compose.yaml` (an empty user ID, and a Kafka listener on localhost only), unless the server sets them itself.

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


## Running tests

```bash
pytest -q
```

This uses a throw-away SQLite file, not your database, and turns sign-in off (`AUTH_REQUIRED=false`). The `Fleet API` workflow runs the same command.

The streaming intake has its own tests, which use a fake Kafka and the real API, so no broker is needed:

```bash
pytest streaming/tests
```

## Contributing guidelines

This repository is part of a five-person student team project, and the contribution rules are the same as in the main repository: see [Predictive_maintenance](https://github.com/Uyamaa/Predictive_maintenance).

- A merge to `main` is deployed straight to production. There is no staging environment, so run the tests first.
- This repository is public. Never commit API keys, passwords, tokens, database addresses or server addresses.

## License and contact

No license has been chosen for this repository yet. It is part of a student capstone project. The dataset comes from Backblaze, and its terms of use apply (attribution required, no selling).

Contact: The team through the main repository, [Predictive_maintenance](https://github.com/Uyamaa/Predictive_maintenance).