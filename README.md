# Cape Town Weather & Air Quality Pipeline

A small batch data pipeline, built as a data engineering learning project. Every morning it pulls
hourly weather and air quality for three Cape Town locations from the free
[Open-Meteo](https://open-meteo.com/) APIs, lands the raw responses in S3, models them with dbt
and DuckDB, and publishes a static dashboard.

**Dashboard:** https://darrenconyngham.github.io/weather-pipeline/

**Status:** Phases 1–3 complete. The pipeline runs daily on GitHub Actions against S3. Phase 4
(OIDC, alerts, backfills, Terraform) is next. See `CLAUDE.md` for the full design and roadmap.

## How it works

```
Open-Meteo APIs ──▶ Python ingestion ──▶ S3 raw/ (gzipped JSON, never overwritten)
                                              │
                                              ▼
                                dbt + DuckDB: staging → intermediate → marts
                                              │
                                              ▼
                                 S3 curated/ (Parquet) ──▶ dashboard/build.py ──▶ GitHub Pages
```

| Layer | What it does |
|---|---|
| `ingestion/` | Fetches both datasets for every location in `config/locations.yml`, with retries and response validation. Writes one gzipped JSON file per location per run. S3 writes are conditional (`IfNoneMatch="*"`), so raw files can never be overwritten. |
| `transform/` (dbt) | **Staging** unpacks the JSON into one row per hour. **Intermediate** keeps the latest-ingested value per `(location_id, observed_at_utc)`. **Marts** (`dim_locations`, `fct_hourly_conditions`, `fct_daily_conditions`) are written as Parquet to `{DATA_ROOT}/curated/`. |
| `dashboard/` | Reads the curated Parquet with DuckDB and renders a single static HTML page with Vega-Lite charts. |

`DATA_ROOT` decides where everything lives: a local folder (`./data`) or `s3://bucket/prefix`.
The same code runs against both.

## Automation (GitHub Actions)

| Workflow | When | What |
|---|---|---|
| `pipeline.yml` | Daily at 04:00 UTC, or by hand (Actions → Pipeline → Run workflow) | Ingest → `dbt build` → `dbt source freshness` → build dashboard → deploy to Pages. Any failure turns the run red and skips the deploy. |
| `ci.yml` | Every pull request | ruff, sqlfluff, pytest, then `dbt build` and the dashboard build against the sample files in `tests/fixtures/raw/`. No AWS access needed. |

The pipeline reads AWS credentials from the repository secrets `AWS_ACCESS_KEY_ID` and
`AWS_SECRET_ACCESS_KEY`.

## AWS resources

These were created by hand in the console; Terraform is planned for Phase 4.

- **Bucket** `darren-weather-pipeline` (`eu-west-1`): all public access blocked, versioning on,
  and a lifecycle rule that permanently deletes noncurrent (overwritten) versions after 30 days.
- **IAM user** `weather-pipeline` (no console access) with one policy, `weather-pipeline-s3`:
  `s3:ListBucket` on the bucket, and `s3:GetObject` / `s3:PutObject` on `weather-pipeline/*`.
  It has no delete permission.
- **AWS Budget** alert at $5/month.

## Local development

```bash
uv sync
cp .env.example .env        # then edit it (see below)
mkdir -p data/curated       # DuckDB won't create this folder itself for local Parquet output
```

In `.env`, set `DATA_ROOT=./data` to work locally, or point it at the bucket
(`s3://darren-weather-pipeline/weather-pipeline`) together with `AWS_REGION` and the access key.
S3 credentials are only read from `AWS_*` environment variables, never from `~/.aws`.

```bash
# Ingest (both datasets, all locations, the last 2 days)
uv run --env-file .env python -m ingestion.run --dataset all --past-days 2

# Build models and run data tests, then check raw data freshness
uv run --env-file .env dbt deps  --project-dir transform --profiles-dir transform
uv run --env-file .env dbt build --project-dir transform --profiles-dir transform
uv run --env-file .env dbt source freshness --project-dir transform --profiles-dir transform

# Build the dashboard
uv run --env-file .env python dashboard/build.py
open dashboard/build/index.html
```

Checks (the same as CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run sqlfluff lint transform/models
uv run pytest
```
