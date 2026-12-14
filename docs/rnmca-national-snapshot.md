# RNMCA national snapshot

The RNMCA map is separate from the EEA snapshot. Build with `VITE_RNMCA_MAP=1` to expose the RNMCA link. A normal build keeps the RNMCA route disabled. `scripts.history_api --rnmca-snapshot PATH` serves the approved snapshot with `Cache-Control: no-store`; the file is outside the static build directory. The linked route is `/Air-Atlas-RO/?source=rnmca` and reads `rnmca-preview.json` on the same origin. Use the existing HTTPS termination in front of this service. The browser never calls RNMCA and receives no account credentials.

## Collector

The worker uses a verified catalog capture and one recursive network request for twelve hours. Its local budget is one attempted request every six hours, including failed attempts. This is a conservative starting assumption, not the RNMCA account quota. Do not run another collector under the same account while assessing the budget. The worker does not retry immediately and pauses persistently on HTTP 401, 403 or 429. Inspect the worker status before an explicit `--resume`. Resuming preserves the most recent attempt timestamp and performs no request.

Install `ops/rnmca/atlas-rnmca-snapshot.service` and `.timer` only on the chosen host. Use the paths in the service or adjust all paths together. Grant its dedicated account write access to the private state and public snapshot directories. Keep the private directory and credential file restricted. Give the web service read access only to the generated snapshot. Put the approved `catalog.json.gz` and its manifest in the catalog directory; refresh that catalog under the same account budget when inventory changes. A mismatch fails without replacing the snapshot.

Initialize the private state once with `--initialize-last-attempt` set to the last actual authenticated request time in ISO 8601. Keep that state across restarts. Seed the public snapshot from the verified archived capture with `build_rnmca_preview.py` or leave the endpoint unavailable until a successful fetch. A real request after initialization is eligible only when the six-hour minimum has elapsed.

## Acceptance on the target

1. Run the separate snapshot health check from outside the target: `python3 -m scripts.check_rnmca_snapshot HTTPS_SNAPSHOT_URL`. It fails if the capture exceeds seven hours, the newest measurement exceeds eight hours, or the inventory/timestamps are invalid. Connect the nonzero exit to the existing external alert channel. Test an alert and recovery without deliberately rate-limiting the real account.
2. Verify the initial public JSON and the next scheduled cycle. Compare the public hour, inventory and BC-1 instruments with the recorded source. A collector check that exits successfully because of its budget is not a successful ingestion.
3. After the worker completes, take a coordinated backup of its private state, served snapshot, reviewed catalog and manifest. Store the encrypted backup off the host using the approved destination. Run an isolated restore and verify both that the snapshot matches and that a recorded pause or budget survives. Target restoration within 24 hours with a backup at most 24 hours old. Provision credentials separately through the approved mechanism.
4. Recovery: stop the timer, preserve the current files, restore the coordinated backup and validate before serving it. To remove the RNMCA route, deploy the build with `VITE_RNMCA_MAP=0` and stop its timer. The EEA path is independent of the RNMCA worker.

A local rehearsal exercises synthetic success, HTTP 503, HTTP 429, and restore. It does not certify target timing, off-site storage, or public delivery.
