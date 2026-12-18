# Deployment readiness and rollback runbook

**Status:** preparation only. This document does not authorize or perform a deployment. Keep `STORAGE_MODE=local`; do not apply database migrations or enable cloud storage as part of this phase.

## Production environment

Set values in the hosting provider's environment/secret manager, not in Git:

| Variable | Production value/source | Sensitive |
|---|---|---|
| `APP_ENV` | `production` | No |
| `STORAGE_MODE` | `local` | No |
| `FLASK_DEBUG` | `false` | No |
| `SESSION_COOKIE_SECURE` | `true` behind HTTPS | No |
| `SECRET_KEY` | Independently generated high-entropy secret | Yes |
| `FIREBASE_PROJECT_ID` | Confirmed Firebase project ID | No |
| `GOOGLE_APPLICATION_CREDENTIALS` | Absolute path to a provider-mounted service-account secret file or ADC configuration | Path only; file is secret |
| `MAX_UPLOAD_BYTES` | `10485760` unless an approved limit is chosen | No |
| `CAMERA_REPORT_RETENTION_DAYS` | `30` unless an approved policy is chosen | No |
| `CAMERA_FRAME_INTERVAL_SECONDS` | `0.5` (about 2 uploads per second per session) | No |
| `CAMERA_FRAME_MAX_BYTES` | `1048576` | No |
| `CAMERA_FRAME_MAX_DIMENSION` | `1280` pixels | No |
| `CAMERA_MAX_CONCURRENT_INFERENCES` | `1`; increase only after capacity tests | No |
| `CAMERA_MAX_ACTIVE_SESSIONS` | `8`; increase only after capacity tests | No |
| `CAMERA_INFERENCE_SLOT_TIMEOUT_SECONDS` | `2` | No |
| `CAMERA_STOP_TIMEOUT_SECONDS` | `15` | No |
| `TRUSTED_PROXY_PROTO_HOPS` | `1` for one trusted TLS proxy; otherwise `0` | No |
| `SQLITE_DATABASE_PATH` | Durable-volume path, e.g. `/var/data/database/app.db` | No |
| `ANALYTICS_DATABASE_PATH` | Durable-volume path, e.g. `/var/data/analytics.db` | No |
| `CAMERA_PROOF_FOLDER` | Legacy proof-file source path for migration/retention | No |
| `UPLOAD_FOLDER` | Legacy upload-file source path for migration | No |
| `OUTPUT_FOLDER` | Legacy annotated-image source path for migration | No |
| `PORT` | Supplied by the hosting platform | No |

The local `.env.example` intentionally keeps `APP_ENV=development`,
`SESSION_COOKIE_SECURE=false`, and `STORAGE_MODE=local`. Never copy local
cookie settings into a public HTTPS service. Supabase variables should remain
unset for this local-storage deployment.

New uploaded originals, annotated image results, camera proof images, and
downloadable camera CSV/PDF reports are stored as BLOBs in the application
SQLite database. The analytics database remains separate. Supabase can still
store database metadata, but new file contents are kept in SQLite. Legacy
filesystem paths are only needed while retaining or importing old files; the
importer defaults to dry-run and never removes its sources. Include both
SQLite databases and any retained legacy media in backup/restore procedures.

## Recommended host topology

Use a Linux machine with compatible CPU-only PyTorch/Torchvision wheels and
verify it with a clean host-runtime build. Live Camera requests permission in
each visitor's browser, then sends bounded JPEG frames to Flask for YOLO11L
inference; the server does not need a webcam. Public browser camera access
requires HTTPS. Keep the application listener private behind a trusted TLS
proxy, and set `TRUSTED_PROXY_PROTO_HOPS` to the exact number of trusted
proxies that set `X-Forwarded-Proto`. Leave it at `0` for direct HTTPS.

Use durable storage for both SQLite databases. Preserve any legacy uploads,
outputs, and proofs until they have been backed up and the import/restore has
been verified on a separate volume. Do not point a first deployment at a live
workstation database without a separately verified backup and restore plan.

Run one Gunicorn worker; the model and active browser-session registry are
process-local, so multiple workers would split session state. The configured
active-session and inference limits are process-local as well. For a Linux host behind a local HTTPS
reverse proxy, the application command is:

```sh
gunicorn --bind 127.0.0.1:8000 --worker-class gthread --workers 1 --threads 4 --timeout 120 app:app
```

Run it under the host's service manager, not an interactive shell. Restrict
the service account's write access to the durable data directory and required
model/cache locations. Terminate TLS at a maintained reverse proxy, redirect
HTTP to HTTPS, and keep the application port private to that proxy. Set
`APP_ENV=production`, `FLASK_DEBUG=false`, `SESSION_COOKIE_SECURE=true`, and
`STORAGE_MODE=local` in the host environment/secret manager.

The repository's `runtime.txt` selects Python 3.11.9, while the recorded local
validation used Python 3.14.6. Build and run the complete test suite using the
selected host runtime and Linux wheels before treating this command as
validated. Do not silently change the declared runtime or dependency versions
to work around an installation failure.

## Credential rotation checklist

The repository history contains earlier `.env` and Firebase Admin service-account paths. Legacy security notes conflict about whether the old Firebase key was revoked and whether its replacement differs from the exposed key. The Phase 5 local consistency check found the configured Firebase project IDs match and the credential file exists, but this does not establish key validity or revocation. Treat provider rotation status as **unconfirmed**; do not rely on the legacy notes or print credential values.

- [ ] Inventory historical credential-bearing paths and affected secret types from Git metadata and the provider secret manager. Record repository refs and provider key IDs in a restricted incident/change record; never dump historical blobs or print secret values.
- [ ] In Google Cloud Console, open **IAM & Admin → Service Accounts → the Firebase Admin service account → Keys**. Confirm the exposed key is disabled/deleted, and record only its key ID and provider status. If it is still active, follow the credential incident process and revoke promptly.
- [ ] Confirm the configured key is a genuinely new key, or replace key-file use with workload identity/ADC. Grant only the roles Firebase Admin needs. Do not reuse a key merely because it initializes successfully.
- [ ] Compare the Firebase project ID in the host environment, service-account file metadata, and frontend `projectId`. Store the credential file in the hosting secret manager/mounted secret location; do not log its contents or path in public build output.
- [ ] In an isolated staging project/environment, initialize Firebase Admin and verify a dedicated disposable test user's token. In Firebase Console, confirm the staging hostname is authorized for Google sign-in. Do not use production user tokens for this check.
- [ ] Rotate any privileged Supabase service-role key, database password, and other private credentials that appeared in historical `.env` content, even though this deployment keeps cloud mode disabled. Do not rotate the public browser Firebase API key solely because it is visible in frontend configuration.
- [ ] Generate a new high-entropy Flask `SECRET_KEY`. This invalidates existing sessions; plan for users to authenticate again.
- [ ] Review Google Cloud/Firebase and other provider audit logs for use of exposed credentials. Record the review period and outcome without copying secret material.
- [ ] Decide separately whether to rewrite published Git history. History rewriting is destructive and coordination-sensitive; preserve a verified mirror/bundle, test on a disposable clone, coordinate collaborators, and obtain owner approval before any rewrite or force-push.
- [ ] Re-scan repository refs and published artifacts after the approved cleanup. A history rewrite does not replace credential revocation.

## Pre-deployment checklist

- [ ] Complete the credential rotation checklist above and record provider-confirmed key IDs/status without recording secret values.
- [ ] Store the replacement Firebase credential only as a provider secret file or use workload identity/ADC. Verify its project ID and least-privilege IAM role without printing its contents.
- [ ] Review provider audit logs after rotation. Coordinate Git-history cleanup separately; rewriting published history is destructive and was not done here.
- [ ] Set `APP_ENV=production`, `FLASK_DEBUG=false`, `SESSION_COOKIE_SECURE=true`, and `STORAGE_MODE=local`. Confirm HTTPS termination and redirect HTTP to HTTPS at the edge.
- [ ] Provision and test durable storage for both SQLite databases. Confirm backup/restore works; retain legacy image folders until their import and backup have been verified.
- [ ] Configure the platform secret file and `GOOGLE_APPLICATION_CREDENTIALS` path. Verify startup and Firebase project matching in a staging environment.
- [ ] Build/test on the declared deployment Python runtime (`runtime.txt`); the Phase 3 test environment used Python 3.14.6, not the declared Python 3.11.9. Resolve runtime and dependency compatibility before release.
- [ ] Choose a supported patched Python runtime and produce a repeatable dependency lock/build; several dependencies in `requirements.txt` are not pinned.
- [ ] Run the local test suite with isolated paths. Do not run `tests/test_supabase_integration.py` unless separately authorized against a dedicated test project.
- [ ] Run a staging smoke test for sign-in, protected routes, private media, image upload/result, report PDF/CSV, camera start/stop, and logout over HTTPS.
- [ ] Confirm backup snapshots include both SQLite databases and all local media. Test restoration into a separate staging volume.
- [ ] Review the startup cleanup behavior and retention counts before the first production start; see **Retention and data safety**.
- [ ] Set resource limits/alerts and verify actual CPU, memory, disk, request latency, and camera behavior on the selected hosting plan.
- [ ] Require an explicit release approval. The current manifest is not permission to deploy.

## Staging acceptance checklist

Run these checks only in an isolated staging environment with disposable test users, a disposable database/volume, `STORAGE_MODE=local`, and no production records. Record build revision, test account identifiers (not tokens), expected result, observed result, and timestamp. Stop on any cross-user access, unexpected deletion, or secret leakage.

- [ ] **Authentication:** Use a dedicated Google test account to complete Firebase popup login and `/verify_token`; verify the correct staging project/audience, dashboard identity, HTTP-only session cookie, logout via POST, and protected-route denial after logout. Verify expiry at the configured one-hour lifetime, or use a shorter test-only lifetime in the isolated staging configuration.
- [ ] **User isolation:** Create separate disposable users A and B. Verify B cannot list, view, download, or delete A's image results, private images, camera reports, proofs, or exported files by trying both normal UI flows and direct authenticated endpoints.
- [ ] **Image detection:** Upload known valid, unsupported, corrupt, and over-limit test images. Confirm the configured YOLO model runs, class-wise and total counts match the returned detections, the annotated result is private, and invalid uploads return a visible error without leaving partial records/files.
- [ ] **Live camera:** In supported mobile and laptop browsers over HTTPS, grant camera permission only after Start, test front/rear and device selection where supported, then start/stop at least twice. Confirm real YOLO boxes/counts, owner-scoped reports/proofs, clear denied/unavailable errors, and browser media-track cleanup. Verify the persistence worker exits after finalization and that server-side `cv2.VideoCapture` is not used by the browser flow.
- [ ] **Reports and analytics:** Verify dashboard/report totals against the underlying disposable detections; download PDF and CSV and compare their rows/counts/timestamps; verify only the owner can download/delete; confirm deletion updates the UI and does not affect another user's data.
- [ ] **UI and recovery:** Exercise dashboard/navigation controls at mobile and desktop widths; test loading, empty, network-error, and permission-denied states; restart the staging app and confirm expected local persistence from its staging volume.
- [ ] **Privacy/configuration:** Check browser network responses and logs for private credentials, confirm uploads/proofs are not served from public static URLs, verify `STORAGE_MODE=local`, and confirm no Supabase test, endpoint, or connection is used.
- [ ] Capture evidence for each case without including tokens, cookies, service-account data, or real user content. Any failure blocks release until fixed and rerun.

## Performance test protocol

Run on the intended staging CPU/RAM/storage tier with the same model, Python runtime, dependency lock, one-worker configuration, and inference settings proposed for release. Use only an approved test-image set and disposable browser-camera sessions. Agree on provider limits and application latency SLOs before calling results a pass; none are currently set.

- [ ] Measure cold startup/model-load time and warm inference latency for at least 30 representative labeled images over three rounds. Record per-image p50/p95/max latency, throughput, detection errors, CPU utilization, and process RSS before/peak/after.
- [ ] Repeat image requests at concurrency 1, 2, and 4 (the proposed Gunicorn thread count). Record queueing, response p95, timeouts, CPU saturation, and RSS; verify no partial or cross-user results. Do not increase workers horizontally with the current process-global camera/model state.
- [ ] Run multiple authorized browser sessions up to the configured active-session limit, then a sustained session for at least 30 minutes at the intended resolution/frame interval. Record CPU/RSS, inference p50/p95, effective FPS, request rejection, proof/image disk growth, and errors. Stop all sessions and verify tracks/workers are released and resource use stabilizes.
- [ ] Perform at least 10 browser-camera start/stop cycles before the sustained run. Fail on any unreleased persistence worker, unexplained monotonic memory growth, unbounded disk growth beyond the agreed retention/storage budget, or breach of the pre-approved host/SLO limits.
- [ ] Save sanitized results, environment versions, host tier, and test-set identifier. Phase 6 local measurements are recorded below; they do not establish that the proposed production host meets capacity or SLO requirements.

## Backup and restore verification

On 2026-12-14, read-only metadata checks confirmed the two database backup files named in `MIGRATION_REPORT.md` exist (1,036,288 bytes for the application DB backup and 24,576 bytes for the analytics backup). This verifies file presence only: their contents, integrity, media coverage, and restore behavior were not checked. No existing database or named backup was opened or modified, and there is no evidence here of a matching media-volume backup.

A separate disposable restore exercise used synthetic application/analytics
databases and temporary media. Both restored databases returned
`PRAGMA integrity_check=ok`, foreign-key checks reported zero errors, synthetic
report/count and analytics rows survived, and the restored media hash matched.
This validates only the test procedure on synthetic data; it does not validate
the named backups, existing user data, or production recovery.

- [ ] Before release, quiesce writers or use SQLite's online backup API to create a consistent backup of both databases; include the complete uploads, outputs, camera proofs, and other persistent media.
- [ ] Encrypt and access-restrict backups, record checksums and identifiers (not secret values), and define backup retention independently of application retention.
- [ ] Validate copies in a separate disposable location with SQLite `PRAGMA integrity_check` and `PRAGMA foreign_key_check`; do not run repair or restore commands against the existing source databases.
- [ ] Restore both databases and the media tree onto a separate staging volume. Verify application startup, representative reports/media, counts, and ownership isolation before documenting a recovery time and recovery point.
- [ ] Keep source and backup volumes unchanged until an owner-approved recovery test has been signed off. A successful backup command alone is not proof of a restorable backup.

## Phase 6 local execution evidence

The camera measurements below predate the browser-camera migration and tested
the former server-attached webcam flow. They are historical only and do not
validate browser permission, frame upload, multi-user sessions, or the current
browser-camera lifecycle. Rerun staging acceptance and capacity tests against
the current implementation before release.

These are local acceptance checks with `STORAGE_MODE=local`, disposable test users, and temporary paths. They are not hosted-staging or production certification.

### Passed

- Final local suite: **92 passed, 0 failed**; Python compilation: **26 files passed**; `pip check` and `git diff --check` passed.
- Ten real webcam application start/stop cycles passed. Inference latency over 80 samples was **424.2 ms min / 518.2 ms median / 948.6 ms p95 / 4,328.2 ms max**; process RSS peaked at **749.7 MiB**. Cycle duration median was **4.19 s**.
- Camera report CSV/PDF downloads returned **200**. A second test user received **404** for report download and deletion; the owner's delete removed only its disposable record.
- A new app process read a completed disposable report created by a prior process; CSV/PDF downloads both returned **200**.
- A 30-minute real-camera test completed in **2,357.6 s** with process affinity limited to one logical CPU and Torch/OpenCV thread counts set to one. It recorded 176 samples: inference **1,046.2 ms min / 1,172.4 ms median / 1,548.2 ms p95 / 2,769.9 ms max**, median FPS **0.85**, process CPU **80.5% mean / 90.5% max**, system CPU **33.9% mean / 76.0% max**, RSS **694.6 MiB initial / 715.7 MiB peak / 256.7 MiB final**, maximum dropped-frame metric **0**, and **0.000 MiB** temp-disk growth over 15 observations. Stop returned **200**, the report completed, CSV/PDF returned **200**, and all camera workers were released.
- The stream-finalizer request-context bug discovered in the first real-camera smoke test was fixed by capturing the authenticated owner ID before streaming. Its focused regression test passed, and the final suite passed.

### Failed or incomplete attempts

- An uncapped sustained-camera attempt was stopped after about two minutes when host CPU reached **98.8%** and the app process about **577%**. It did not pass the duration requirement.
- A thread-limited attempt without process affinity was safety-stopped after **15 s** at **99.1%** host CPU and about **565%** process CPU. Camera stop/release and report export passed, but the result formatter raised an `IndexError`, so no final metrics were recorded for that attempt.
- Synthetic image concurrency returned HTTP **200** at 1, 2, and 4 requests, but host system CPU reached **100%** at all three levels. Only one batch per level was run; this is a capacity warning, not a production pass.

| Concurrent requests | Request latency | Process CPU mean / max | Peak RSS | Upload/output disk growth |
|---:|---:|---:|---:|---:|
| 1 | 7.48 s | 268.8% / 572.9% | 891.3 MiB | 0.02 MiB |
| 2 | 3.35–6.40 s; median 4.88 s | 449.9% / 560.2% | 1,027.5 MiB | 0.03 MiB |
| 4 | 3.07–13.70 s; median 9.05 s | 424.7% / 558.9% | 1,036.8 MiB | 0.07 MiB |

The long-run one-CPU-affinity result is not representative of the current uncapped Gunicorn manifest. The uncapped checks show CPU saturation on this machine; production sizing and SLOs remain unresolved.

### Blocked and not tested

- Python 3.11.9 is not installed (`py -0p` found only Python 3.14.6). No dependency install or build was performed in the system environment; compatibility on the declared runtime remains unverified.
- No approved disposable manually labelled image set was available. Existing project images were not used. The required 30-image/three-round accuracy test and false-positive/false-negative/class-confusion measurements are blocked.
- Real Google OAuth, hosted HTTPS staging, provider-confirmed credential revocation, production Supabase/RLS, restore from backup, and production-tier CPU/RAM/concurrency were not tested.

## Current local revalidation

The browser-camera migration's isolated local suite recorded **93 passed,
0 failed** in **15.12 seconds** with Supabase integration excluded. The five
changed Python source/test files compiled, Pylance reported no syntax errors,
the changed JavaScript parsed in the integrated browser engine, and an isolated
Flask import/test-client smoke returned **200** for `/` and `/login`. The real
local YOLO11L model processed an encoded blank 640x360 frame through the
authenticated frame route, saved/finalized the session, and generated a valid
PDF (**200**); it returned zero detections. This confirms the backend
frame-to-report path, not object accuracy or physical-camera operation. These
checks do not validate a hosted build or the declared Python 3.11.9 runtime;
the installed runtime is Python 3.14.6.

The separate 2026-12-14 integration snapshot below is historical and its
92-test result predates the browser-camera migration.

`pip-audit --local --format=columns` exited **1**, reporting 94 advisory
entries across seven packages in that installed Python 3.14.6 environment:
certifi 2026.7.22, filelock 4.0.6, opentelemetry-api 1.45.0, Pillow 12.3.0,
pip 26.1.2, pyasn1 0.6.4, and setuptools 84.0.0. Some entries are duplicate or
alias identifiers. The audit skipped local Torch 2.14.1+cpu and Torchvision
0.29.1+cpu because those versions were not found on PyPI. No package was
installed or updated. Remediate and rescan in a clean environment matching
the selected deployment runtime; `pip check` is not a vulnerability scan.
Both `opencv-python-headless` and `opencv-python` were present and need
clean-build compatibility review.

Firebase project identifiers were consistent across frontend/runtime/
credential-file metadata without displaying values; provider-side key
revocation and real Google OAuth remain unverified. Browser permission prompts,
physical mobile/laptop cameras, production HTTPS, and public hosting were not
tested. Flask test-client checks for `/` and `/login` returned **200**. The
synthetic restore passed as described above; named backup contents remain
unverified.

No Supabase, production provider, or hosted staging service was contacted.
Credential history/revocation, Python 3.11.9 compatibility, dependency
vulnerabilities, skipped Torch/Torchvision audit, missing durable Render
storage, real HTTPS/OAuth, existing-backup restore, image retention, labelled
accuracy, and target-tier capacity remain release blockers.

## HTTPS and server configuration

`APP_ENV=production` now defaults the secure-cookie flag to true and fails
startup if `SESSION_COOKIE_SECURE=false` is explicitly supplied. The Render
manifest sets production mode, debug off, secure cookies, and local storage.
TLS certificates, HTTPS redirects, HSTS, and edge configuration must still be
verified at the host; none were exercised in this audit.

The `Procfile` and Render start command use one `gthread` worker with four
threads, bind to the platform port, and set a 120-second worker timeout. A
single process is intentional because camera/model state is process-global.
This is a starting configuration, not a capacity guarantee: one camera stream
uses the process-wide camera, and extra threads do not make multiple camera
sessions possible. Do not scale horizontally until camera state, SQLite, and
cleanup scheduling are redesigned and tested.

## Supabase schema/RLS review (static only)

The normalized application tables have owner predicates tied to
`auth.jwt()->>'sub'`, and storage policies scope object paths to the JWT
subject. The policies depend on the Firebase third-party auth provider being
configured correctly. Remote schema state, grants, bucket privacy, and
cross-user behavior were not queried in Phase 4.

Static review found the shared `public.camera_report_sequence` table was
covered by a broad authenticated-table grant but had no RLS. The canonical
schema and additive migration
`database/migrations/006_camera_report_sequence_hardening.sql` now enable RLS
and revoke direct access from `PUBLIC`, `anon`, and `authenticated`. This
migration has **not** been applied remotely. Review it with a database owner,
back up first, and test the report-ID trigger on a disposable project before
considering any production migration.

No Supabase connection or remote mutation was performed. Do not infer that the
live production schema matches repository SQL.

## Retention and data safety

- Current local policy: completed camera sessions and proof files expire after
  30 days. Cleanup runs at application startup and hourly.
- Current local gap: image analytics rows and uploaded/processed image files
  have no automatic expiry and can grow without bound.
- Proposed policy for approval: retain camera reports/proofs and image
  originals/annotations/analytics for 30 days, then delete the related rows and
  files as one auditable job. Define legal hold, export, backup, and recovery
  exceptions before implementation.
- Do not enable a new cleanup against existing data until a dry-run inventory,
  retention cutoff review, recoverable backup, and owner approval exist.
- SQLite backups and provider snapshots need their own retention/access policy;
  deleting application data must not silently delete the only backup.

## CPU, RAM, model, and storage assessment

- `yolo11l.pt` is approximately 51 MB on disk. The requirements use CPU-only
  PyTorch/Torchvision. Image inference defaults to 1280 pixels; camera inference
  defaults to 480 pixels with a 0.2-second minimum interval.
- Phase 6 local camera measurements showed **1,046–2,770 ms** inference samples
  and **0.85 median FPS** under one-CPU affinity; RSS peaked at **715.7 MiB**.
  Synthetic image concurrency saturated host CPU at 1, 2, and 4 requests.
  These host-specific, constrained measurements are not capacity evidence for
  the proposed deployment tier.
- Camera proofs default to one image per second. Combined with unbounded image
  uploads and analytics, disk consumption is unbounded until image retention is
  implemented. Measure average proof size and per-request storage before
  selecting volume size.
- The hosting plan/CPU/RAM/disk limits are unspecified. Run a representative
  labeled-image workload and a sustained camera test on the intended instance,
  record peak RSS/CPU/disk growth and latency, then set limits/alerts.

## Rollback plan

1. Before release, record the application revision, environment-variable names
   and version identifiers (never values), schema version, and backup snapshot
   identifiers. Take a consistent backup of both SQLite databases and the
   complete media volume; verify restore in a separate location.
2. If the application fails health checks, stop the rollout and route traffic
   back to the previous application revision. Keep the durable volume intact.
   Do not run a down migration or overwrite the live volume with an old backup
   merely to roll back application code.
3. Keep rotated credentials rotated. Update the previous code revision to use
   the new secret version if required; never restore a credential known or
   suspected to be exposed. A `SECRET_KEY` rotation invalidates existing
   sessions, so users may need to sign in again.
4. If data corruption is suspected, stop all writers, snapshot the current
   volume, and restore only the explicitly selected verified backup to a
   separate volume first. Compare integrity and record/file counts before an
   owner-approved cutover. Preserve the current volume for investigation.
5. No schema migration is authorized in this phase. If a future additive
   migration is applied, use a separately reviewed forward-fix plan; do not
   assume a destructive reverse migration is safe.
6. On restart, running camera sessions are marked interrupted and the
   application retention task runs. Review expected retention deletions before
   restart and preserve pre-release snapshots so a rollback cannot silently
   erase expired records or files.

## Current blockers

Production deployment remains blocked by unconfirmed historical credential
rotation/history cleanup, the current local dependency audit findings and
skipped Torch/Torchvision audit, unverified Python 3.11.9 compatibility and
OpenCV package overlap, unverified production HTTPS/Firebase behavior,
unverified existing-backup contents and restore behavior, the missing durable
Render volume/resource plan, missing image/analytics retention, no labelled-
image accuracy evidence, and no production-tier SLO/capacity proof. Hosted
staging acceptance has not been run; local Phase 6/7 evidence showed CPU
saturation under unconstrained image load. Supabase RLS/schema and migrations
006 and 007 remain static-only and must not be treated as live-verified.
