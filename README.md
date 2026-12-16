# Atlasul Aerului

A public map of attributable air-quality observations in Romania. The snapshot pipeline supports
NO2, PM10, PM2.5, SO2, O3 and CO, with a private database foundation and an activated manual
history pilot.
It does not yet provide national live coverage, pollution scores, an API or a production freshness SLA.

## Current behavior

- The Python importer discovers EEA Parquet series, groups station/pollutant sequences and tries
  newer sequences first. It selects the latest row with validity 1–4; verification 1 is validated,
  2–3 preliminary. Hourly and daily intervals remain distinct.
- Every normalized row binds its sampling point, pollutant and station to the official HTTPS
  series URL. Values/coordinates must be finite; CO uses `mg.m-3`, the other five pollutants
  use `ug.m-3`. Values and units are preserved without conversion. Timestamps use explicit offsets,
  and metadata for one physical station must agree. EEA's timezone-naive timestamps mean fixed
  UTC+1, not Romanian local time. Display uses Europe/Bucharest.
- Official ArcGIS metadata has an exact-ID Dataflow D fallback for no features or transient errors.
  Conflicting table records require a unique station in the linked official Romanian reporting XML;
  unresolved or competing documents fail visibly. Validated metadata expires after 24 hours; optional cache I/O
  failures do not discard a valid observation. Cache writes are atomic.
- Downloads allow only specific official HTTPS hosts and same-host redirects. Compressed Parquet
  is capped at 32 MiB, 200,000 rows, 128 MiB declared/decoded size and a bounded primitive schema.
- Publication rejects empty batches, failed import attempts, inconsistent counts, duplicate
  station/pollutant pairs, missing pairs whose previous observations are less than six hours old,
  and older intervals for common pairs. Expired missing pairs may leave the map snapshot without
  deleting database history. Same-interval value corrections are allowed. Atomic, strict JSON
  writes preserve the old snapshot on failure.
- The map groups physical stations, clusters nearby markers and shows latest-known reported measurements
  with their original intervals and visible age. Recent status applies to intervals that have started,
  last at most one day and end less than six hours ago. In-progress intervals
  are labelled. This window describes freshness, not scientific quality or a health index.
- The frontend validates bounded JSON at runtime, polls the public snapshot once a minute and
  retains the last valid document after errors. Latest-known readings remain visible with their age; recent status expires after six hours. Keyboard-accessible
  markers and a text list provide access when map tiles fail. Source/licence links are visible.
- `collect_history` combines selected normalized series with duplicate/conflict and series-count
  checks. `scripts/sync_eea_history.py` is a manual, private PostgreSQL writer: a matching ETag
  skips history download; a changed full series replaces its accepted observations and ETag in
  one transaction. Source corrections and invalidations are retained; failures roll back.
  Each approved sync also validates station metadata through the 24-hour cache and updates the
  current source-device name/location, including after HTTP 304. Historical observation metadata
  and locations remain unchanged on 304. Metadata failures roll back the stream checkpoint.
  The writer reports new/missing series without automatically deleting or licensing them.
  Scheduled collection still selects latest observations; live history ingestion is manual.
- The private PostgreSQL/PostGIS foundation and bounded pilot tables are reproduced in `supabase/migrations`. RLS is enabled,
  no public policies are installed and application roles have no schema/table/sequence grants.
  Cross-source foreign keys, finite values, positive intervals and public-rights gates are tested.
  The `atlas_ingestor` migration starts without a login and grants only scoped EEA ingestion
  rights; a separate private login is activated for the pilot. The frontend and latest-map importer do not connect to this database.

A [local RNMCA DJ-1 / NO2 pilot](docs/rnmca-pilot.md) validates native QA, reconciles raw
hourly revisions before filtering, assembles accepted observations and reports missing accepted
UTC hours in an explicit window. It preserves corrections and withdrawals without reviving older
values. This source adapter is offline and does not publish RNMCA data.
The [shared DJ-1/NO2 pilot](docs/dj1-no2-pilot.md) adds historical EEA normalization,
explicit ambiguity/conflict handling and eligible per-hour fallback while preserving original inputs.
The [bounded persistence writer](docs/dj1-no2-history.md) saves the reconciled report and
selected observations atomically in PostgreSQL/PostGIS, retaining rejected evidence and replay
versions. It uses dedicated private pilot streams; the public snapshot path remains EEA JSON.
The [metadata incident note](docs/metadata-refresh-incident.md) records the October 27 incident,
XML recovery path, bounded pagination/fast-failure behavior and the disconnected Supabase pilot.
The [accepted reliability/history contract](docs/reliability-and-history-contract.md) owns the
revised delivery order and future approval, degradation and history gates.
The [catalog tools](docs/station-catalog.md) validate reviewed inputs and build offline candidates;
the [2 November national candidate bundle](docs/national-catalog-candidates-2026-11-02.md) includes
exact source evidence and reviewed limitations. The [reviewed local registry checkpoint](docs/catalog-runtime-checkpoint-2026-11-02.md)
adds an opt-in importer path and fixed-inventory gap reports. Its registries are technically
accepted for local trials; production approval and scheduled activation remain pending.

## Development and checks

Use Node.js 24+ and Python 3.13 with [uv](https://docs.astral.sh/uv/).

```bash
npm ci --ignore-scripts
npm run dev
uv sync --locked
uv run --locked python scripts/import_eea.py
```

Run the exact code/data/build gate used by CI:

```bash
bash scripts/check.sh
```

It checks locked dependencies, Ruff lint/format, Python tests, the snapshot contract, ESLint,
frontend tests, npm advisories and the production build. Database CI additionally builds a fresh
PostGIS database from every migration and executes rollback-only fixtures; see
[scripts/check_database.sh](scripts/check_database.sh). Its disposable-database commands must
never be run against the live project.

The Vite base is `/Air-Atlas-RO/`. Production emits `dist/observations.json` separately from JS;
`npm run preview` serves the actual production output. See [operations](docs/operations.md) for
publication, failures and rollback, [roadmap](docs/roadmap.md) for remaining milestones and
[hardening review](docs/production-review-2026-09-30.md) for evidence and limits.

## Automation and hosting

CI runs on pushes, pull requests and a daily schedule. Code releases retain the full gate, including
SQL fixtures and dependency audit. Data refreshes use a separate data gate and approved site artifacts.
Actions and the PostGIS image are pinned to immutable revisions; Dependabot proposes updates.
Collection/build jobs have read access. Separate publication/deployment jobs receive the minimum
write permissions needed. Refresh stages only the snapshot and refuses a racing non-fast-forward push.
Before changing the RNMCA collector, its workflow or the files under `ops/`, read
[Changing the collector](docs/rnmca-national-snapshot.md#changing-the-collector).

GitHub cron requests a run at minute 17 each hour, but actual execution can be delayed. Successful
refreshes trigger Pages through `workflow_run` because `GITHUB_TOKEN` pushes do not trigger normal
push workflows. Data-only Pages runs reuse the approved application artifact and replace only the
validated snapshot. A separate hourly monitor checks served freshness and coverage counts; see
[release separation](docs/release-separation.md) for bootstrap, retention and verification limits. The site and tile
provider have no availability guarantee. Failure-email delivery still requires independent evidence.

## Data attribution and licence

Observations: [European Environment Agency Air Quality Download Service](https://www.eea.europa.eu/en/datahub/datahubitem-view/778ef9f5-6293-4846-badd-56a29c70880d).
Station metadata: [EEA Dataflow D](https://sdi.eea.europa.eu/catalogue/datahub/api/records/83eb503b-d132-4bf4-8f63-df56b7a80370/formatters/xsl-view?approved=true&language=eng&output=pdf).
EEA data is attributed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); Atlasul Aerului
selects, normalizes and filters it. No EEA endorsement is implied. Map data and tiles:
[OpenStreetMap contributors](https://www.openstreetmap.org/copyright), subject to their
[tile usage policy](https://operations.osmfoundation.org/policies/tiles/).
The [MIT licence](LICENSE) covers project code, not third-party data or trademarks.
The offline RNMCA fixture is attributed to [RNMCA](https://www.calitateaer.ro/); it is a
historical, informative and unofficial source extract. Its measurement interval and processing
are preserved in the [local pilot contract](docs/rnmca-pilot.md).

## Verified history pilot — October 1

PR #10 passed PostgreSQL 17/Linux CI and was integrated as `1b6bdf8`. The private Supabase writer
uses a dedicated role through the session pooler with `sslmode=verify-full`. The licensed
EEA series `RO/SPO-RO0008R_00008_100` stored 2,080 accepted observations; a second sync returned
304 and preserved row IDs and ingestion timestamps. A populated private backup was restored
locally with matching values, geography and timestamps. This activates one manual history series;
scheduled national history remains future work. The October 6 metadata path updates current
source-device context independently of the measurement ETag; its new live synchronization
has not yet been exercised.

## Frontend redesign

The local October 8 redesign adds a light map-first interface, station details, pollutant filters,
GeoNames locality search with county disambiguation and explicit geolocation. Modelled hourly
exploration is planned; the current public snapshot is latest-only. See [frontend design](docs/frontend-design.md)
and [locality catalogue](docs/locality-catalogue.md). Local implementation is not deployment evidence.

Exact-address search is implemented behind a dedicated Geoapify browser key; see
[address search setup](docs/address-search.md). Without configuration, locality/station search remains
available. Point coverage/model estimates are not yet implemented.

## Catalog/inventory inspection (local, not activated nationally)

The [station catalog and channel inventory](docs/station-catalog.md) now have offline validation,
bounded discovery reconciliation and an opt-in collection wrapper using catalog metadata without
live metadata/cache calls. A local opt-in [controlled-degradation run](docs/controlled-degradation.md)
writes private bundles only. The scheduled refresh can run it in opt-in shadow or publishing modes
([controlled activation](docs/controlled-activation.md)); neither is enabled, so the refresh continues its current path. A local-only [history pilot](docs/history-pilot.md)
serves one captured DJ-1/NO2 hour through a read API and an opt-in interface panel. [Geoapify configuration](docs/address-search.md)
records the October 30 restriction readback and actual allowed/disallowed-origin results.
