# RNMCA national snapshot

The RNMCA map is separate from the EEA snapshot. Build with `VITE_RNMCA_MAP=1` to expose the RNMCA link. A normal build keeps the RNMCA route disabled. `scripts.history_api --rnmca-snapshot PATH` serves the approved snapshot with `Cache-Control: no-store`; the file is outside the static build directory. The linked route is `/Air-Atlas-RO/?source=rnmca` and reads `rnmca-preview.json` on the same origin. Use the existing HTTPS termination in front of this service. The browser never calls RNMCA and receives no account credentials.

## Collector

The worker uses a verified catalog capture and one recursive network request for twelve hours. Its local budget is one attempted request every six hours, including failed attempts. This is a conservative starting assumption, not the RNMCA account quota. Do not run another collector under the same account while assessing the budget. The worker does not retry immediately and pauses persistently on HTTP 401, 403 or 429. Inspect the worker status before an explicit `--resume`. Resuming preserves the most recent attempt timestamp and performs no request.

Install `ops/rnmca/atlas-rnmca-snapshot.service` and `.timer` only on the chosen host. Use the paths in the service or adjust all paths together. Grant its dedicated account write access to the private state and public snapshot directories. Keep the private directory and credential file restricted. Give the web service read access only to the generated snapshot. Put the approved `catalog.json.gz` and its manifest in the catalog directory; refresh that catalog under the same account budget when inventory changes. A mismatch fails without replacing the snapshot.

Initialize the private state once with `--initialize-last-attempt` set to the last actual authenticated request time in ISO 8601. Keep that state across restarts. Seed the public snapshot from the verified archived capture with `build_rnmca_preview.py` or leave the endpoint unavailable until a successful fetch. A real request after initialization is eligible only when the six-hour minimum has elapsed.

## Acceptance on the target

1. Run the separate snapshot health check from outside the target: `python3 -m scripts.check_rnmca_snapshot HTTPS_SNAPSHOT_URL`. It fails if the capture exceeds nine hours, the newest measurement exceeds eleven hours, or the inventory/timestamps are invalid. Connect the nonzero exit to the existing external alert channel. Test an alert and recovery without deliberately rate-limiting the real account.
2. Verify the initial public JSON and the next scheduled cycle. Compare the public hour, inventory and BC-1 instruments with the recorded source. A collector check that exits successfully because of its budget is not a successful ingestion.
3. After the worker completes, take a coordinated backup of its private state, served snapshot, reviewed catalog and manifest. Store the encrypted backup off the host using the approved destination. Run an isolated restore and verify both that the snapshot matches and that a recorded pause or budget survives. Target restoration within 24 hours with a backup at most 24 hours old. Provision credentials separately through the approved mechanism.
4. Recovery: stop the timer, preserve the current files, restore the coordinated backup and validate before serving it. To remove the RNMCA route, deploy the build with `VITE_RNMCA_MAP=0` and stop its timer. The EEA path is independent of the RNMCA worker.

A local rehearsal exercises synthetic success, HTTP 503, HTTP 429, and restore. It does not certify target timing, off-site storage, or public delivery.

## GitHub Actions and Pages

The first launch runs without a host. `.github/workflows/refresh-rnmca.yml` ticks on `main` each time the hourly EEA refresh is requested; the worker still decides alone and attempts at most one authenticated request every six hours, including failed attempts. Expect a capture every 6 to 7 hours. This repository receives only a few GitHub `schedule` events per day, so the cron entry is a fallback and the reliable tick is the externally dispatched EEA refresh. If that dispatch is retired, dispatch `refresh-rnmca.yml` from the same external scheduler, as `ops/checkly/refresh.json` does for EEA. The systemd units above stay available for a later host and must not run under the same account at the same time.

State and the served snapshot live on the public `rnmca-state` branch as `state.json` and `snapshot.json`; neither contains credentials. One job reads the branch, reserves the attempt, pushes that reservation without force, makes the request, and pushes the result even after a failure. A rejected reservation push means no request. A reservation left without a result pauses the collector on the next tick. Only the run that fails or enters a pause exits nonzero; later ticks exit zero and print `skipped`, `paused` or `uninitialized`. A repository rule forbids deleting or rewriting the branch.

`RNMCA_USERNAME` and `RNMCA_PASSWORD` are secrets of the `rnmca` environment, limited to `main`, and reach only the request step. Create that environment with its branch policy before the workflow is on `main`; a workflow that names a missing environment creates it without protection.

Manual operations use `workflow_dispatch` with `operation`:

- `initialize` with `last-attempt` set to the last real authenticated request. It refuses an existing branch and makes no request.
- `resume` after inspecting a pause. It makes no request and keeps the last attempt time.
- `collect` behaves like a scheduled tick.

Every Pages deployment adds `rnmca-preview.json` from `rnmca-state` after the approved site artifact is stored, so that artifact never contains RNMCA data. A missing or invalid snapshot is left out and the EEA files deploy unchanged. A branch that cannot be read fails that deployment and leaves the served site as it is. The collector requests a data-only deployment (`deploy-pages.yml`, `mode=data`) only after it wrote a new snapshot.

`.env.production` holds `VITE_RNMCA_MAP`. Changing it is a code release: the code fingerprint changes and the approved site is rebuilt. The Docker build keeps its own `VITE_RNMCA_MAP` build argument.

`python3 -m scripts.check_rnmca_snapshot URL` fails when the capture is older than nine hours or the newest measurement older than eleven. `ops/checkly/rnmca-snapshot.check.js` applies the same limits from outside GitHub every 30 minutes; `ops/checkly/rnmca-snapshot.json` is its configuration reference. A stopped collector therefore alerts within nine and a half hours of the last good capture. One failed attempt leaves the map without an update for 12 to 13 hours and alerts.

Inventory changes: a station returned by RNMCA that is not in the catalog is left off the map, and a catalog station absent from the response is shown without data and without a retained value. Both are recorded as `drift` in `state.json`, printed in the run log and flagged with a warning. The capture is still refused when more than a tenth of the catalog stations are absent, which indicates a truncated response, or when a returned code differs from the catalog code for the same ID. To add a new station to the map by hand, disable the workflow, wait six hours after the last attempt, capture `/airquality/simplified/config/all` once, replace the catalog and its manifest through a pull request, and enable the workflow no earlier than six hours after that capture.

Recovery: the branch history holds every state and snapshot. To restore, read `state.json` and `snapshot.json` from the chosen commit and validate with `python3 -m scripts.check_rnmca_snapshot --file snapshot.json --no-freshness`. If the branch is lost, run `initialize` with the time of the last request shown in the workflow runs. The approved site artifact expires 90 days after the last code release; run `deploy-pages.yml` with `mode=build` to rebuild it. To stop collection, disable the workflow; to hide the map, set `VITE_RNMCA_MAP=0` through a pull request.
