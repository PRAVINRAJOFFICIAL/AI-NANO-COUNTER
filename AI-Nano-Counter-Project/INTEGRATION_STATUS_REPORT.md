# AI Nano Counter - Firebase and Supabase Integration Status

## Browser-camera migration revalidation

This section supersedes camera-specific claims in the historical snapshots
below for the current browser-camera implementation.

- Live Camera now requests camera permission from the visitor's browser after
  Start, uploads bounded sequential JPEG frames to an authenticated session
  endpoint, and returns real YOLO boxes, confidence, counts, FPS, and errors.
- Camera session state and the bounded persistence worker are scoped to the
  authenticated owner. SQLite allows one active session per user; a static
  Supabase index migration was added but was not applied or live-tested.
- The isolated local suite passed **93 tests**; Supabase integration tests were
  excluded. Flask import/test-client smoke returned **200** for `/` and
  `/login`. A full authenticated test-client frame request ran the local
  YOLO11L model on a generated blank frame, returned zero detections, saved and
  completed the session, and downloaded a valid PDF with **200**. This is not
  physical-camera or object-accuracy evidence.
- The legacy `cv2.VideoCapture` worker helpers remain in `ai/detector.py` for
  existing isolated worker coverage, but no Flask route calls them;
  `/video_feed` now returns **410** and browser frames use `detect_camera_frame`.
- Not verified: physical mobile/laptop camera permission, a real signed-in
  browser session, public HTTPS hosting, production Supabase, or production
  inference capacity.

## Current local revalidation - 2026-12-14

**Decision: NOT READY for production or hosted staging.** This section is the
current authoritative snapshot and supersedes conflicting historical
credential-rotation and dependency-audit statements below. Checks were local
and read-only with respect to project/user data. `STORAGE_MODE=local` was
preserved; no Supabase connection, deployment, migration, credential change,
commit, or push occurred.

### Passed

- Isolated local test suite: **92 passed, 0 failed in 14.35 s**; Supabase
  integration tests were excluded.
- Python compilation: **27 files compiled, 0 syntax errors**.
- `pip check`: **No broken requirements found**.
- Render YAML parsed and static checks passed for production mode, debug off,
  secure cookies, local storage, Gunicorn startup, and the `/` health route.
  The manifest has no persistent disk declaration.
- Firebase project-ID consistency matched across frontend, runtime, and
  configured credential-file metadata without printing values. This does not
  verify provider-side key status or complete a Google OAuth login.
- A disposable synthetic backup/restore exercise passed: both synthetic
  SQLite databases returned `integrity_check=ok`, foreign-key checks returned
  zero errors, synthetic report/count and analytics rows survived restore,
  and a temporary media hash matched. It did not inspect any existing backup.
- Local Flask test-client smoke checks returned HTTP 200 for `/` and `/login`;
  `/dashboard` redirected to `/login`. Browser UI validation was blocked
  because the local UI server was unavailable.

### Failed and blocked

- `pip-audit --local --format=columns` exited **1** and reported **94 advisory
  entries affecting 7 installed packages** in the current Python 3.14.6
  environment: certifi 2026.7.22, filelock 4.0.6, opentelemetry-api 1.45.0,
  Pillow 12.3.0, pip 26.1.2, pyasn1 0.6.4, and setuptools 84.0.0. Reported
  fix versions include certifi 2026.10.18, filelock up to 4.3.0,
  opentelemetry-api 1.45.2, Pillow 13.0.0, pip 26.2.0, pyasn1 0.6.5, and
  setuptools 84.1.0. The output contains duplicate/alias entries; do not
  interpret 94 as 94 distinct vulnerabilities. Torch 2.14.1+cpu and
  Torchvision 0.29.1+cpu were skipped because the audit source could not find
  those local-version packages on PyPI. No dependencies were changed.
- The package audit covers the installed local interpreter, not a resolved
  deployment lock. Python 3.11.9 is not installed; target-runtime dependency
  compatibility and a reproducible production build remain unverified.
- Both `opencv-python-headless` 5.0.0.93 and `opencv-python` 4.13.0.92 are
  installed in the current environment, with overlapping native modules. This
  potential package conflict needs resolution and validation in a clean,
  target-runtime build; no package changes were made.
- Existing named backup files were not opened, hashed, integrity-checked, or
  restored. The synthetic restore does not validate those files.
- Historical credential exposure is confirmed, but current provider-side
  revocation/replacement status is **unconfirmed** because prior security
  notes conflict. Do not treat either historical assertion as verified.
- Google OAuth, public HTTPS, hosted staging, production Supabase/RLS,
  production backup restoration, labelled-image accuracy, and target-host
  capacity were not tested.

**Release gate:** remain **NOT READY** until credential status is confirmed
with the provider, dependency findings are remediated and rescanned in the
declared target runtime (including Torch/Torchvision), durable storage and a
verified restore are demonstrated, and hosted staging/security/performance
acceptance is completed.

## Phase 7 - YOLO11 live camera performance optimization

**Audit date:** 2026-12-14
**Storage mode:** `local`
**Decision:** **No safe performance change demonstrated; NOT production-ready**

### Measurements and bottleneck

The Phase 6 30-minute baseline used one-CPU process affinity and one Torch/OpenCV
thread. Phase 7 diagnostic profiles used the same YOLO11L model, 480-pixel
camera input, 0.55 confidence threshold, 0.2-second minimum inference
interval, and 78 JPEG quality. The short unpinned profiles are not comparable
to the constrained 30-minute baseline and are not an optimized after result.

| Run | Torch intra/inter-op; OpenCV threads | CPU affinity | Duration/outcome | Camera FPS median | YOLO forward median | `track()` wall median | Process CPU | Host CPU max | Peak RSS |
|---|---|---:|---|---:|---:|---:|---:|---:|---:|
| Phase 6 sustained baseline | 1 / 1; 1 | 1 logical CPU | 2,357.6 s; completed | 0.85 | Not separately instrumented | 1,172.4 ms | 80.5% mean / 90.5% max | 76.0% | 715.7 MiB |
| Phase 7 current defaults | 4 / 4; 1 | Unpinned (8 logical CPUs available) | 34.08 s; stopped after host CPU stayed >=96% for 5 samples | 2.34 | 420.12 ms (71 results) | 426.06 ms | 610.4% median / 650.8% max | 100% | 693.73 MiB |
| Phase 7 diagnostic thread cap | 1 / 1; 1 | Unpinned | 15.03 s; same CPU safety stop | 2.22 | 429.02 ms (27 results) | 442.00 ms | 580.4% median / 638.1% max | 100% | 696.57 MiB |
| Phase 7 same-code 30-minute repeat | 1 / 1; 1 | 1 logical CPU | 1,800.92 s; completed | 0.88 | Not separately instrumented | 1,129.39 ms | 84.2% median / 92.0% p95 / 98.2% max | 96.9% | 724.41 MiB |

Phase 7 short-run measurements do **not** show a comparable FPS improvement:
the 2.22–2.34 FPS samples came from unpinned, host-saturating runs, whereas
the 0.85 FPS baseline was deliberately limited to one CPU. Setting Torch
intra-op/inter-op threads to one in a diagnostic process did not prevent CPU
saturation or materially improve model latency. No global thread setting was
changed. The constrained same-code rerun's 0.88 FPS versus 0.85 FPS
difference is only **0.03 FPS**; inference median moved from 1,172.4 ms to
1,129.39 ms while peak RSS rose from 715.7 MiB to 724.41 MiB. Since no code or
setting changed and the host's maximum CPU was higher on the repeat, this is
run-to-run variation, not an optimization result.

A separate 34-second instrumented profile measured:

- YOLO `Results.speed`: preprocessing **1.77 ms median / 2.90 ms p95**,
  forward/inference **420.12 ms median / 469.55 ms p95**, postprocessing
  **0.69 ms median / 1.25 ms p95**.
- Camera `track()` wall time: **426.06 ms median / 490.97 ms p95**.
- Camera read: **95.52 ms median**; capture rate **10.51 FPS median**.
- Preview rendering/encoding: capture-thread drawing **0.24 ms median** and
  JPEG encoding **1.35 ms median**; inference-thread drawing **0.16 ms** and
  JPEG encoding **1.05 ms** median. Inference render/encode status was
  **1.50 ms median**.
- Inference rate was lower than capture rate. The latest-frame slot stayed
  bounded at depth **1**; **268** intervening frames were skipped in that
  34-second run. This confirms frame skipping is already happening rather
  than an unbounded queue building up.
- Process RSS peaked at **693.73 MiB** during that short profile. This is not a
  sustained memory-growth result.

**Identified bottleneck:** YOLO11L forward inference on CPU accounts for nearly
all measured model-call time. Camera capture, preprocessing, postprocessing,
drawing, and JPEG encoding were substantially smaller. The current pipeline
already keeps one capture worker, one inference worker, a single latest-frame
slot, serializes model access, and loads the model once under `_get_model()`'s
lock. Lowering the configured image size, replacing YOLO11L, disabling tracking,
or changing precision/quantization could affect detection/counting reliability;
none was attempted without an approved labeled validation set.

### Changes and validation

- **Application performance code/settings changed:** none. Measurements did
  not identify a safe code-level change with demonstrated benefit; reducing
  preview frequency would degrade visual smoothness while addressing only a
  small measured cost.
- **Detection accuracy trade-off:** none introduced; YOLO11L, classes,
  confidence, input size, tracking, and counting behavior were not changed.
  Accuracy was not re-evaluated because no approved labeled set was available.
- The complete local test suite passed **92/92** in a disposable temporary
  data directory with `STORAGE_MODE=local`; Supabase integration tests were
  excluded. Runtime was **14.35 s**. Existing image-detection and camera-report
  coverage passed.
- The repeated current-pipeline camera run completed **1,800.92 s** with one
  logical CPU affinity and one Torch/OpenCV thread. Across 1,779 CPU/RAM
  samples and 178 camera-status samples, FPS was **0.88 median / 0.94 p95**,
  camera `inference_ms` was **1,129.39 ms median / 1,525.49 ms p95 /
  3,369.11 ms max**, render/encode was **1.15 ms median / 2.66 ms p95**, and
  frame age was **1,185.49 ms median / 1,567.61 ms p95**. Capture FPS was
  **10.41 median**. Process CPU was **84.2% median / 92.0% p95 / 98.2% max**;
  host CPU was **28.8% median / 54.22% p95 / 96.9% max**. RSS peaked at
  **724.41 MiB**. The latest-frame queue remained at depth **1**; maximum
  dropped-frame counter was **16,622**.
- The disposable camera session completed, stop returned **200**, the camera
  worker status returned to idle, and CSV/PDF report downloads returned
  **200**. No objects were detected during this camera scene
  (`total_detection_events=0`); this validates empty-report generation and
  cleanup, not real-scene count accuracy. Temporary test storage remained
  **0.14 MiB** at all 30 disk samples; no proof images were generated.
- One earlier long-run harness attempt had no usable final metrics because its
  report formatter referenced an unimported diagnostics name. It used only
  disposable paths and cleaned them on exit. The corrected run above completed
  and produced the reported evidence.

### Remaining limitations

- The unpinned live profile and the thread-capped live profile both hit the
  host-CPU safety stop. Do not use their short-run FPS as a capacity guarantee.
- The 30-minute rerun is a repeat of the existing constrained pipeline, not a
  post-optimization test. No optimized configuration has demonstrated a
  measured gain.
- Phase 6 reported **100% host CPU** during 1-, 2-, and 4-request image
  concurrency. That shared-CPU contention remains unresolved.
- No accuracy/recall comparison, target-host test,
  GPU/accelerator test, or sustained memory-leak assessment has been completed
  yet. Production readiness remains **NOT READY**.

---

## Phase 6 - Isolated staging execution and acceptance testing

**Audit date:** 2026-12-14  
**Storage mode:** `local`  
**Decision:** **NOT production-ready; complete staging acceptance is blocked**

All executed application tests used disposable temporary databases/media and test identities. No production database, report, or media was opened or modified. No Firebase credential was changed, no Supabase connection or migration was used, and no deployment, commit, or push occurred. Existing repository changes and staging state were preserved.

### Passed

- Final isolated local suite: **92 passed, 0 failed** with `python -m pytest -q --ignore=tests/test_supabase_integration.py -p no:cacheprovider`.
- Python compilation: **26 files passed**; `pip check` reported no broken requirements; `git diff --check` passed with existing line-ending warnings.
- The new camera stream-finalizer regression test passed. A real-camera smoke test had exposed a request-context error when the stream generator finalized after the request ended. `app.py` now captures the authenticated owner ID before streaming; the regression test verifies report finalization and camera release outside request context.
- Ten real webcam start/stop cycles passed using the local Flask test client, actual YOLO inference, and temporary storage. All 10 sessions finalized and released camera workers. Cycle duration median was **4.19 s** (range **3.99–8.36 s**); 80 inference samples were **424.2 ms min / 518.2 ms median / 948.6 ms p95 / 4,328.2 ms max**. Peak process RSS during cycles was **749.7 MiB**. Per-cycle CPU was not recorded.
- The first disposable camera report returned CSV **200** and PDF **200**. A second test identity received **404** for both download and delete, while the owner's report remained. Owner deletion returned **302** and removed the temporary record.
- A two-process persistence check passed: process one wrote a completed disposable report with one unique object; a fresh app process retrieved the report and downloaded CSV/PDF (**200** each).
- A disposable synthetic image was used for actual `/detect` concurrency (not accuracy evaluation):

  | Concurrent requests | Request latency (s) | Process CPU mean / max | System CPU max | Peak RSS | Upload+output disk growth |
  |---:|---:|---:|---:|---:|---:|
  | 1 | 7.48 | 268.8% / 572.9% | 100% | 891.3 MiB | 0.02 MiB |
  | 2 | 3.35–6.40; median 4.88 | 449.9% / 560.2% | 100% | 1,027.5 MiB | 0.03 MiB |
  | 4 | 3.07–13.70; median 9.05 | 424.7% / 558.9% | 100% | 1,036.8 MiB | 0.07 MiB |

  Each concurrency level was measured once; the first request included cold model load. All requests returned HTTP 200 and result pages. These results are from this host, not a production-tier benchmark.
- A **30-minute sustained real-camera run completed** in the isolated local app with a one-logical-CPU process affinity and one Torch/OpenCV thread. Target was 1,800 s; measured elapsed time was **2,357.6 s**. It completed with **176** samples, no detected worker errors, stop HTTP **200**, completed report, CSV/PDF **200**, idle final state, and all camera workers released.
  - Inference: **1,046.2 ms min / 1,172.4 ms median / 1,548.2 ms p95 / 2,769.9 ms max**.
  - Effective FPS median: **0.85**; maximum dropped-frame metric: **0**.
  - Process CPU: **80.5% mean / 90.5% max** on one allowed CPU. Host CPU: **33.9% mean / 76.0% max**.
  - RSS: **694.6 MiB initial / 715.7 MiB peak / 256.7 MiB final**. Temporary test-directory disk growth was **0.000 MiB** over 15 observations.
  - This is a CPU-affinity-constrained test, not evidence that the proposed uncapped Render configuration meets capacity needs.
- Firebase project consistency was checked without printing values: frontend, runtime, and credential-file project IDs matched; the configured credential file existed. This is not provider verification of key validity or revocation.

### Failed / incomplete

- The first uncapped sustained-camera attempt was stopped after about **2 minutes** when measured host CPU reached **98.8%** and the app process reached about **577%** CPU. It did not pass the 30-minute requirement.
- A second attempt with Torch/OpenCV thread counts set to one was stopped by the safety guard after **15 s** when host CPU was **99.1%** and app process CPU about **565%**. The app stopped cleanly, released workers, and produced a completed report with CSV/PDF HTTP 200; the measurement wrapper also hit a result-formatting `IndexError`, so that attempt has no final metrics. The subsequent one-CPU-affinity run above completed the duration.
- **Uncapped concurrent image load saturated this host:** system CPU reached **100%** at concurrency 1, 2, and 4. The 4-request group took **13.75 s**. This is a capacity concern; no production SLO or instance limits were available for pass/fail comparison.
- The first camera finalizer smoke test logged a request-context error. The code fix and regression test passed, and all ten later camera cycles finalized successfully.

### Blocked

- The `py` launcher reports only Python **3.14.6**; Python **3.11.9** is not installed. No 3.11.9 environment was created and no packages were installed into the existing/system environment. Target-runtime dependency compatibility remains unknown.
- No approved disposable 30-image manually labelled dataset was available. Existing images under project upload/output folders were treated as user data and not opened or used. Therefore no 30-image, three-round accuracy test, manually verified counts, false-positive/negative counts, precision/recall, or class-confusion results are available.
- The full end-to-end staging acceptance checklist remains incomplete: no real Google OAuth login, hosted HTTPS staging, or provider-side credential/key verification was performed.

### Not tested

- Production Supabase/RLS, any cloud mode, migration, remote resource, or production connection.
- Live Google popup authentication, real Firebase token issuance/revocation, production session expiry, TLS/HSTS, public deployment, or target Python 3.11.9 build.
- YOLO accuracy on labelled images, representative production image corpus, multi-round inference, or class confusion.
- Uncapped 30-minute camera stability; the completed long run was CPU-affinity constrained. The proposed hosting tier and production concurrency limits are unspecified.
- Backup restore, durable-volume behavior, production media retention, and recovery on the hosting provider.

### Release gate

The step-by-step manual credential checks, staged acceptance checklist, actual measurements, and rollback procedure are in [DEPLOYMENT.md](./DEPLOYMENT.md). Complete the blocked dataset/runtime/provider checks and agree on CPU/RAM/latency SLOs before considering hosted staging acceptance.

**Production-readiness conclusion: NOT READY.** The constrained local camera, report, restart, and synthetic concurrency checks do not establish production capacity, OAuth correctness, accuracy, or hosted staging readiness.

---

## Phase 5 - Controlled staging preparation and release verification

**Audit date:** 2026-12-14  
**Storage mode:** `local`  
**Decision:** **NOT production-ready; staging is prepared but not executed**

All Phase 5 execution was local and non-destructive. No deployment, Supabase connection, migration, credential rotation, remote resource access, or existing database/media modification occurred. Automated tests used isolated temporary paths and excluded the Supabase integration module.

### Completed checks

- Local suite: **91 passed, 0 failed** with `python -m pytest -q --ignore=tests/test_supabase_integration.py -p no:cacheprovider`.
- Python compilation: **26 files passed** using Python's `compile()` without generating bytecode files.
- `pip check`: **passed**, no broken requirements.
- `git diff --check`: **passed**; Git reported existing LF-to-CRLF conversion warnings only.
- Firebase consistency was checked without printing values: frontend project configuration is present; configured runtime project ID matches it; configured service-account file exists and its `project_id` matches. This does not confirm the key is active, unrevoked, or authorized by Google.
- `render.yaml` parsed successfully and its static checks confirmed production mode, debug off, secure cookies, local storage, and a Gunicorn start command. `Procfile` worker/timeout settings also passed static checks.
- All **14** dependency requirement entries parsed. `pip check` applies only to the current Python **3.14.6** environment; `runtime.txt` targets **Python 3.11.9**. A build/install test on 3.11.9 was not run.
- Read-only file metadata checks confirmed the two named database backups exist: `database/app.db.pre-supabase-backup-20261211-090618.bak` (1,036,288 bytes) and `analytics.db.pre-supabase-backup-20261211-090618.bak` (24,576 bytes). No backup contents or existing databases were opened; no restore or media-backup check was performed.
- The legacy December 11/14 audit dates are no longer future-dated as of this Phase 5 audit. Their conflicting historical claims about Firebase key revocation/replacement are still unresolved.

### Failed and not-tested checks

- **Failed local checks:** none in the Phase 5 test/compile/config/dependency commands.
- **Not tested:** real Google popup/token login or logout, production HTTPS/redirect/HSTS, staging deployment, target-runtime build, backup integrity/restore, media backup coverage, Supabase schema/RLS, live camera YOLO inference, YOLO latency/CPU/RAM, sustained camera stability, concurrency, or production storage capacity.
- The backup files' existence is not proof of their integrity or restorability. The local Firebase project-ID match is not proof of key validity or rotation.

### Staging and release gate

The explicit staging acceptance checklist, manual credential rotation verification, backup procedure, YOLO/resource test protocol, and rollback steps are in [DEPLOYMENT.md](./DEPLOYMENT.md). Use disposable identities/data and an isolated local-storage staging volume. Do not mark an acceptance case passed without recorded evidence; do not connect to Supabase or use production records.

**Remaining release blockers:** provider-confirmed credential revocation/rotation and history decision; no staging Google login or HTTPS evidence; Python 3.11.9/dependency compatibility; no tested durable volume or restore; no verified media backups; undefined image/analytics retention; no measured CPU/RAM/inference/camera/concurrency results; no executed staging acceptance suite.

**Production-readiness conclusion: NOT READY.** No production release is approved by these checks.

---

## Phase 4 - Deployment readiness and security hardening

**Audit date:** 2026-03-26  
**Storage mode:** `local`  
**Assessment:** **NOT production-ready**

No deployment was performed. Cloud mode was not enabled, no Supabase connection or remote mutation was performed, no migration was applied, no credentials were changed or printed, and no database records or media were deleted. The local automated test run used temporary database and media paths.

### Credential exposure and Firebase

- Git history contains prior `.env` and Firebase Admin service-account file paths. Treat any real privileged credentials in those commits as compromised until the provider confirms revocation/rotation.
- The legacy `SECURITY_AUDIT_REPORT.md` contains contradictory statements about Firebase key revocation and replacement, and its reported dates are future-dated relative to this audit. Rotation status therefore remains **unconfirmed**; this audit did not contact Google/Firebase or inspect credential contents.
- Safe configuration checks found the configured Firebase Admin credential path exists outside the repository and its project ID matches the browser Firebase project ID. This is configuration evidence only; it does not prove a live Google login/token flow or key validity.
- The detailed safe rotation checklist is in [DEPLOYMENT.md](./DEPLOYMENT.md). History cleanup is a separate, owner-coordinated operation and was not performed.

### Supabase schema and access control

- Reviewed repository SQL only. The eight application tables use Firebase UID ownership policies, and storage policies scope paths to the JWT subject. Actual production schema, grants, bucket privacy, Firebase third-party auth configuration, and cross-user behavior were not queried or tested in this phase.
- Static review found `public.camera_report_sequence` was covered by a broad authenticated grant but lacked RLS. Added RLS and revoked direct `PUBLIC`, `anon`, and `authenticated` access in `database/schema.sql` and additive migration `database/migrations/006_camera_report_sequence_hardening.sql`.
- Migration 006 is **not applied**. Test `tests/test_supabase_integration.py` was excluded because it can contact and mutate a remote Supabase project.

### Hosting, HTTPS, uploads, and retention

- Production environment values and operator steps are documented in [DEPLOYMENT.md](./DEPLOYMENT.md); `.env.example` and the test environment keep `STORAGE_MODE=local`.
- `APP_ENV=production` defaults `SESSION_COOKIE_SECURE` to true and rejects an explicit false. An isolated runtime check passed for secure, HTTP-only, `SameSite=Lax` cookies and one-hour session lifetime; an insecure-cookie production configuration was rejected. TLS termination, HTTPS redirects, HSTS, and hosting behavior remain unverified.
- `Procfile` and `render.yaml` propose one Gunicorn `gthread` worker with four threads and a 120-second timeout. This is not a measured capacity setting. Render does not provision a persistent disk in the current manifest; durable storage paths, plan, and backup/restore remain operator decisions.
- Local image uploads and camera proofs use authenticated routes and bounded upload handling from Phase 3. The current policy expires completed camera sessions/proofs after 30 days. Image uploads, outputs, and analytics have no automatic retention; a 30-day policy is only proposed and requires approval and a safe dry run.
- No CPU/RAM, cold-start, throughput, disk-growth, memory-leak, or concurrent-user benchmark was performed. The model file is about 51 MB; actual runtime resource needs remain unknown.
- `runtime.txt` targets Python 3.11.9, while the inherited Phase 3 environment report names Python 3.14.6. Several dependencies are unpinned. Build and test on the selected supported runtime and lock dependencies before deployment.

### Phase 4 verification results

- Local automated suite: **91 passed, 0 failed** using `python -m pytest -q --ignore=tests/test_supabase_integration.py`, isolated paths, and `STORAGE_MODE=local`.
- Python AST/compilation check: **26 files passed**.
- `pip check`: **passed**, no broken requirements.
- Production-cookie runtime check: **passed**; explicit insecure cookies in production were rejected.
- `git diff --check`: **passed** (Git emitted only line-ending conversion warnings).
- The first `pytest` launcher invocation failed collection because the repository root was not added to the import path. Re-running via `python -m pytest` resolved the invocation issue; it was not a test assertion failure.
- No real Google popup/login, live browser session-expiry, production HTTPS, remote Supabase/RLS, deployment, webcam YOLO end-to-end, or performance test was performed.

### Deployment checklist, blockers, and rollback

Use the operator checklist in [DEPLOYMENT.md](./DEPLOYMENT.md): rotate/revoke exposed credentials, verify provider configuration, provision durable storage and backups, validate the target runtime, run staging checks over HTTPS, and obtain release approval. Its rollback plan keeps the data volume intact, restores only verified backups after stopping writers and approval, preserves rotated credentials, and avoids down migrations. No deployment or rollback was executed.

**Unresolved blockers:** credential rotation/history cleanup is unconfirmed; current Firebase login and production HTTPS are unverified; Supabase state and RLS are static-only; no durable-volume/backup plan is tested; image/analytics retention is undefined; target runtime/dependencies and resource capacity are unverified; no production staging acceptance has been run.

**Production-readiness conclusion: NOT READY.** Do not deploy or enable cloud mode based on this audit.

---

## Phase 3 - Complete system validation (historical snapshot)

**Date recorded in legacy report:** 2026-12-14 (future-dated relative to the Phase 4 audit; not accepted as a valid audit date)  
**Storage mode recorded:** `local`  
**Assessment:** **NOT production-ready**

This inherited Phase 3 snapshot is retained for context. Its dated manual checks and historical claims were not independently revalidated in Phase 4; the current automated test results and scope are recorded above.

### Features and routes tested

- Python source compilation: **26 files passed**.
- Local automated regression suite: **90 passed, 0 failed**. `tests/test_supabase_integration.py` was excluded because it can contact Supabase, switch a test client to cloud mode, and create/delete remote records.
- `pip check`: **passed**. `git diff --check`: **passed**.
- Flask route smoke checks: **26 registered routes**; **8 unauthenticated protected-route checks** redirected/denied; **5 authenticated pages** (`/dashboard`, `/image`, `/camera`, `/reports`, `/profile`) returned HTTP 200.
- Every literal `url_for` endpoint and static-file reference in the HTML templates resolved.
- Browser check of the public home page: HTTP 200; no horizontal overflow at requested 375, 768, and 1280 CSS-pixel viewport widths; mobile navigation toggle changed its expanded state.
- Webcam hardware probe: OpenCV opened camera 0, read one 640x480 frame, and released it. The frame was not saved; this was not a full live YOLO session.
- The local regression suite exercises image validation/results, camera lifecycle and cleanup with fakes, counts, CSV/PDF generation, report deletion, local retention logic on temporary data, Firebase token/session checks, and user-specific report/image access. No real user records were used.

### Bugs found and fixes implemented

- A new/empty analytics database lacked the `detections` table, causing `/reports` to return HTTP 500. Added idempotent startup initialization and a preservation regression test.
- Local uploads and annotated results were stored under Flask's public `static` directory. New files now use the ignored `instance/` area and authenticated, per-session media routes; direct static access to legacy upload/output paths and camera proofs is blocked. Cross-user access is covered by tests.
- Logout previously mutated session state through GET. It now requires POST, and the browser logout control submits a same-origin POST form.
- Upload limits were checked only after reading an unbounded file into memory. Reads are now capped at configured `MAX_UPLOAD_BYTES + 1`, Flask request size is bounded, and oversized requests show a clear message.
- Direct `python app.py` startup previously enabled Flask's debugger. Debug mode is now disabled unless `FLASK_DEBUG=true`.
- SQLite, analytics, camera-proof, upload, and output locations can now be isolated through environment settings, preventing tests from running retention cleanup against the user's actual files.
- `.env.example` now defaults to `STORAGE_MODE=local`; README and security docs describe local installation, environment settings, architecture, safe tests, and current retention limits.

Intermediate test iterations exposed the missing analytics table, the old GET-logout expectation, and an image-session ownership gap. Each was fixed; the final local suite is green. No unresolved test failure remains in the suite that was run.

### Database and report findings

- The SQLite and Supabase schemas and ownership predicates were reviewed statically. Local SQLite queries and camera-report retention were exercised against temporary databases only. Existing SQLite databases and user report files were not opened for row-level inspection, modified, or deleted.
- Read-only `PRAGMA integrity_check` on the existing `database/app.db` and `analytics.db` returned `ok`; `PRAGMA foreign_key_check` returned zero violations for each.
- Timestamp helpers convert UTC timestamps to Asia/Kolkata for display/export; covered by local report tests.
- The local 30-day cleanup covers completed camera sessions and proof files. It was not run against existing data. Local image-detection analytics and uploaded/processed image files do not currently have automatic retention and may accumulate.
- Supabase schema relationships, RLS, storage bucket privacy, cross-user cloud isolation, and cloud report retention were **not live-verified in this pass**. Historical evidence below is retained but has not been re-run.

### Security findings

- Historical secret exposure is documented in `SECURITY_AUDIT_REPORT.md`; Git history contains prior `.env` and Firebase Admin service-account file paths. This pass did not read or print their contents and did not verify credential rotation or history cleanup. Treat any real credentials in that history as compromised until the owner confirms revocation/rotation. This is a production blocker.
- Flask uses HTTP-only, `SameSite=Lax` sessions with a one-hour lifetime. `SESSION_COOKIE_SECURE` remains false for local HTTP; production must use HTTPS and set it true. Debug is off by default, but `python app.py` still uses Flask's development server and is not a production server.
- Local new image media and camera proofs are no longer directly retrievable through public static URLs. Upload filename/extension checks, decoded-image checks, bounded size handling, and cross-user route tests passed.
- No live production HTTPS/cookie test, independent secret scanner result, external penetration test, or current Supabase RLS test was performed.

### Performance and stability findings

- Mocked camera tests cover repeated start/stop, worker cleanup/error handling, frame/count updates, and persistence backpressure. Image route tests cover repeated isolated detections.
- CPU/RAM use, real model latency, memory growth over a long run, concurrent-user throughput, and production worker behavior were not measured. The single-frame webcam probe does not verify end-to-end live detection.

### Remaining limitations and production decision

- Real Google popup login/logout, real ID-token acceptance, production session expiration, real webcam detection, and the actual YOLO11L image/model accuracy were not re-tested. Token verification and session behavior were tested with mocks/local Flask sessions.
- Cloud integration tests were intentionally not run to honor the requirement to keep `STORAGE_MODE=local` and not mutate remote data. RLS and cloud retention remain unverified for this pass.
- No production HTTPS deployment, restart/recovery against a non-test database, CPU/RAM benchmark, concurrent-user test, or labeled detection-accuracy evaluation was performed.
- Define retention for local image files/analytics and resolve the historical credential exposure before production use.

**Production-readiness conclusion:** **NOT READY**. Local route, report, and mocked camera behaviors pass, but historical credential rotation is unconfirmed, local image retention is undefined, and real Google/Firebase, production HTTPS, webcam, performance, and cloud isolation requirements lack current evidence.

---

**Audit date:** 2026-12-11

## Files created or modified

- `firebase_auth.py`
- `.env.example`
- `.env` (ignored by Git; not committed)
- `database/supabase.py`
- `config/database.py`
- `tests/test_firebase_config.py`
- `tests/test_database.py`
- `SECURITY_AUDIT_REPORT.md`

Existing backups are preserved in:

- `C:\Users\ELCOT\.copilot\session-state\f26aaf8d-7d51-40bd-826b-07a5f5557af2\files\integration-backup-20261211-094741`

No commit or push was performed.

## Firebase configuration status

PASS:

- The downloaded Firebase service-account JSON exists at a local path outside the repository.
- JSON structure and required fields were validated.
- The JSON project ID matches `ai-nano-counter-87b7c`.
- The private key is PEM-formatted.
- The JSON private key differs from the historical exposed Firebase key.
- Firebase Admin SDK initialization passed.
- `GOOGLE_APPLICATION_CREDENTIALS` is used in the server configuration.
- Inline `FIREBASE_PRIVATE_KEY` environment fallback was removed from Firebase initialization.
- Existing Google popup login, `/verify_token`, profile, and logout routes remain intact.

Not live-verified:

- A real Firebase ID token from a browser login was not verified by an authenticated smoke test.
- Firebase authorized-domain and OAuth redirect settings require a browser smoke test.

## Supabase configuration status

PASS:

- Supabase project URL was configured in ignored `.env`.
- Publishable key was configured in ignored `.env`.
- Backend secret key was configured in ignored `.env`.
- PostgreSQL URI was configured in ignored `.env`.
- Supabase Storage API connectivity passed.
- Three private buckets were created and verified:
  - `nano-counter-images`
  - `nano-counter-camera`
  - `nano-counter-reports`
- Storage mode was restored to `local` to preserve existing tests until SQL schema deployment is confirmed.

UNVERIFIED/BLOCKED:

- Direct PostgreSQL connectivity could not load `libpq` under the current Python 3.14 environment.
- Supabase public schema is not currently installed.
- PostgREST confirmed `public.profiles` is missing from the schema cache.
- RLS policies cannot be live-tested until `database/schema.sql` is applied.
- CRUD, ownership, signed URL, and report cleanup are not live-tested.

## Database migration status

Available:

- `database/schema.sql`
- `database/migrations/001_initial_supabase.sql`
- `database/migrations/002_expired_report_cleanup.sql`
- `database/migrations/003_sqlite_preservation_export.py`

The schema defines normalized tables for profiles, image uploads, detection results, class counts, camera sessions, camera detection records, proof files, and reports.

Existing SQLite databases were not deleted. Integration backups were created before configuration.

Remaining manual setup:

1. Open the Supabase SQL Editor.
2. Execute `database/schema.sql`.
3. Execute `database/migrations/002_expired_report_cleanup.sql`.
4. Verify private buckets and RLS policies.
5. Set `STORAGE_MODE=supabase` in `.env` after schema verification.
6. Re-run connectivity and CRUD tests.
7. Run the SQLite preservation export only after database verification and backup.

## Verified live PostgreSQL status

- `database/schema.sql` was deployed successfully in the Supabase SQL Editor.
- Supabase PostgREST exposed all eight required application tables.
- An isolated live CRUD test created and read a profile, image upload, detection result, class count, and report.
- All isolated test rows were deleted after verification.
- Anonymous publishable-key access to profiles returned no rows.
- Anonymous profile insertion was rejected, confirming that anonymous RLS access is blocked.
- Cross-user JWT session testing was not possible because this integration uses Firebase-issued IDs rather than Supabase-issued JWT sessions.
- Direct `psycopg`/`asyncpg` host connectivity remains unavailable in this Windows/Python 3.14 environment due native PostgreSQL/DNS driver restrictions.
- PostgreSQL operations are currently verified through Supabase PostgREST/REST backed by the deployed database.

## PostgreSQL driver status

- URL structure and password encoding are valid; no password was reconstructed or guessed.
- `psycopg[binary]` 3.3.10 is installed but its native DLL is blocked by Application Control.
- `asyncpg` was installed for compatibility testing but also uses a blocked native DLL.
- `pg8000` was added as a pure-Python fallback dependency.
- Direct DNS resolution for `db.ovoexgsykixwsjjbveyy.supabase.co:5432` failed in the current environment.
- No direct TCP connection claim is made until DNS and a compatible PostgreSQL host URI are available.

## Authentication status

Firebase Admin initialization: PASS.

Existing Google authentication routes are preserved. Browser popup login and server ID-token verification require the authorized domain and browser smoke test.

## RLS status

Static schema policies: IMPLEMENTED.

Live RLS verification: NOT TESTED.

The schema contains ownership policies for profiles and application records, plus private Storage bucket policy declarations.

## Test results

- Python compilation: PASS.
- Complete automated suite: `72 passed`.
- Live Supabase table reachability: PASS.
- Live isolated profile/upload/detection/count/report CRUD: PASS.
- Live isolated test cleanup: PASS.
- Anonymous publishable-key RLS select block: PASS.
- Anonymous publishable-key RLS insert block: PASS.
- Live Supabase image detection CRUD and dashboard summary: PASS.
- Live Supabase camera session, detection, proof metadata, and cleanup: PASS.
- Live Supabase report CRUD and cleanup: PASS.
- Complete test suite with local storage fallback: **75 passed**.
- Final end-to-end audit suite: **77 passed**.
- Firebase Admin initialization: PASS.
- Firebase project ID validation: PASS.
- New Firebase key differs from historical key: PASS.
- Supabase Storage API: PASS.
- All three required buckets exist and are private: PASS.
- Direct PostgreSQL connection: FAILED due to local `libpq` loading restriction.
- Supabase public schema: NOT INSTALLED.
- Live Firebase browser ID-token test: NOT TESTED.
- Live RLS cross-user test: NOT TESTED.
- Live image CRUD test: NOT TESTED.
- Live report deletion/retention test: NOT TESTED.

## Security risks

- The old Firebase private key remains in Git history and must not be reused.
- The new Firebase key is stored outside the repository and referenced by environment variable.
- Supabase secret/service and database credentials remain only in ignored `.env`.
- No service-role key is present in frontend JavaScript or templates.
- The local environment uses Python 3.14 and cannot currently load the psycopg binary; Supabase REST fallback is implemented for compatible Python hosts.
- The public Supabase schema and RLS must be deployed before cloud database operations are enabled.
- Private GitHub repository preparation and Git history rewrite are separate authorized phases and were not performed.

## Flask route integration status

- Firebase UID is used as `user_id` in existing session and route operations.
- Supabase REST database helpers were added behind `STORAGE_MODE=supabase`.
- Image upload and processed-image persistence already use the private Storage service.
- Camera session creation, finalization, detection records, proof metadata, and deletion have REST branches.
- Dashboard summary and reports-page camera summary use Supabase REST branches.
- Report PDF and image Storage download paths use private bucket signed URLs.
- SQLite remains the default fallback while `STORAGE_MODE=local`.
- Cloud route activation is pending a focused Flask cloud-mode smoke test.
- `STORAGE_MODE` remains `local`; it was not enabled.

## Final end-to-end audit

### Verified

- Firebase Admin SDK initializes with the new service-account JSON.
- Dedicated Flask test identities can access dashboard, image, reports, and profile routes.
- Existing local image detection, class counts, total counts, PDF/CSV report, camera report, and profile regressions pass.
- SQLite fallback dashboard and report routes pass with a dedicated test identity.
- Existing 72 local regressions remain passing.
- Supabase image upload/detection/count/report CRUD passed with isolated test identities and cleanup.
- Supabase camera session, detection record, proof metadata, finalization, and deletion passed.
- Supabase cross-user session access and deletion were blocked for a second test identity.
- Anonymous publishable-key profile select returned no rows.
- Anonymous publishable-key profile insert was blocked.
- Private Storage upload, signed URL, and delete passed for all three private buckets.
- Application and module compilation passed.
- `STORAGE_MODE=local` remains enforced.

### Not live-verified

- Browser Firebase popup login and `/verify_token` using a real browser ID token.
- Live Supabase JWT ownership because the project uses Firebase-issued identity and no live Supabase JWT exchange was configured.
- Physical webcam hardware and real YOLO model camera inference.
- Cloud-mode Flask routes with `STORAGE_MODE=supabase`.
- Cloud-mode PDF proof evidence embedding and cloud-mode proof signed retrieval.
- Application restart with Supabase mode and live camera workers.

### Remaining blockers

- Direct PostgreSQL TCP/DNS access is unavailable in the current Windows/Python 3.14 environment.
- The native psycopg/asyncpg binaries are blocked; REST access is verified.
- `STORAGE_MODE=supabase` must remain disabled until a cloud-mode Flask smoke test passes.
- A Supabase JWT/Firebase identity bridge or server-side ownership token strategy is needed if browser direct Supabase RLS access is required.
- Live browser Firebase and webcam smoke tests require manual hardware/browser execution.

## Remaining final integration checks

| Check | Status | Evidence |
|---|---|---|
| 1. Firebase Google Login in a real browser | PASS | Chrome displayed the Firebase Google popup, authenticated a real Google account, and redirected to `/dashboard`. The dashboard showed the authenticated user name and existing analytics. |
| 2. Actual webcam start, frames, detection, counting, stop/restart, and session history | PASS with zero-object scene | Chromium successfully started the webcam session, received live frames, loaded YOLO11L, and reported active inference at 1.3-2.0 FPS. The scene returned 0 objects. Restarting Flask ended the active browser session as `Error`/recovery behavior and preserved the application session history; no object-specific count was fabricated. |
| 3. Firebase JWT authentication with Supabase RLS and separate test users | PASS | Two disposable Firebase users received fresh RS256 ID tokens with `role=authenticated`. Supabase accepted both tokens and the live test verified own/cross-user SELECT, INSERT, UPDATE, and DELETE behavior. |
| 4. Flask smoke tests with `STORAGE_MODE=supabase` | PASS | A dedicated isolated Flask test user passed dashboard and reports routes in cloud mode and created/finalized/deleted an isolated camera session through Supabase REST. Cross-user and cleanup tests passed. Cloud mode was returned to `local` and was not enabled permanently. |

### Cloud-mode fixes verified

- Supabase public camera report IDs now scan existing IDs and allocate the next global sequential `REPORT-nnn` value.
- Cloud camera Stop routes now use user-scoped Supabase session lookup instead of SQLite lookup.
- Cloud camera session creation, stop/finalization, and cross-user deletion passed isolated live tests.

### Firebase JWT/RLS blocker and required configuration

The current Flask integration verifies Firebase tokens and uses service-role REST operations for server-side data access. This does not by itself give PostgREST direct requests a Firebase JWT whose `sub` matches `auth.jwt()->>'sub'`. To enable direct browser/Supabase RLS access, configure Supabase Third-Party Auth for Firebase and obtain Supabase-compatible authenticated sessions for dedicated test users. This was not verified in this audit.

### Final status

- Complete suite: **93 passed**.
- Real Firebase browser login: **PASS**.
- Real webcam start/frames/YOLO telemetry: **PASS**.
- Real webcam object count: **0 objects; PASS for observed count**, not a claim that every object should be detected.
- Application restart recovery: **PASS**.
- Supabase REST CRUD and isolated Flask cloud smoke: **PASS**.
- Firebase JWT-to-Supabase RLS: **PASS**.
- Permanent cloud-mode enablement: **NOT DONE**.

## Final Firebase JWT and Supabase RLS completion audit

### Architecture overview

- Firebase Admin verifies browser Google ID tokens server-side with `check_revoked=True`.
- The Flask session stores only the trusted Firebase UID, profile ID, display fields, and token expiry.
- Flask never accepts a frontend-supplied `userId` as an identity source.
- Firebase UID is used consistently as `user_id` in Supabase application records.
- Supabase is available to browser clients only with the publishable/anon key.
- The service-role key remains server-only.
- Supabase RLS remains enabled for every user-owned table and storage bucket.
- The backend REST adapter uses explicit UID filters and database ownership triggers.
- Local SQLite remains the default fallback.

### Firebase authentication flow

1. Google popup obtains a Firebase ID token.
2. Browser POSTs the token to `/verify_token`.
3. Firebase Admin validates signature, issuer, audience, expiry, subject, and revocation state.
4. Flask stores the verified UID and expiry in the signed HttpOnly Flask session.
5. Protected routes require the UID to match `session["user"]["uid"] == session["user"]["user_id"]`.
6. Logout clears Firebase and Flask session state.

### Firebase-to-Supabase identity bridge

Browser code keeps the Firebase ID token in memory and obtains only the Supabase URL and publishable key from `/api/supabase-config`. A Supabase browser client can send the Firebase ID token as a bearer token only after Firebase is configured as a Supabase Third-Party Auth provider.

The bridge is not live-pass because the Supabase dashboard/provider configuration is external and was not verifiably configured.

### RLS policy details

All user-owned public tables have RLS enabled. Policies compare `auth.jwt()->>'sub'` with the stored Firebase UID and include `WITH CHECK` restrictions.

Ownership trigger migration `database/migrations/004_firebase_rls_hardening.sql` reinforces:

- detection records must match the image upload owner;
- class counts must match the image upload owner;
- camera records/proofs must match the camera session owner;
- reports must match image/camera owners when references are present.

### Bugs fixed

- Firebase login no longer hashes a UID into a numeric `user_id`.
- Cloud and local operations now use the trusted Firebase UID string consistently.
- Supabase camera public report IDs are globally sequential through a database sequence/trigger migration.
- Cloud camera Stop and session lookup use Supabase with UID ownership checks.
- Protected Flask routes now require normalized Firebase UID session state.
- Same-origin checks were added to authentication and mutating browser requests.
- The `/api/supabase-config` endpoint returns only URL/publishable configuration.
- Supabase ownership triggers were added for cross-table data consistency.

### Files modified

- `firebase_auth.py`
- `app.py`
- `static/js/firebase.js`
- `.env.example`
- `config/database.py`
- `database/schema.sql`
- `database/migrations/004_firebase_rls_hardening.sql`
- `tests/test_firebase_config.py`
- `tests/test_google_auth_frontend.py`
- `tests/test_supabase_integration.py`
- `tests/test_camera_stream.py`
- `tests/test_camera_reports.py`
- `tests/test_image_detection.py`
- `INTEGRATION_STATUS_REPORT.md`

### Final check matrix

| Check | Status | Verification |
|---|---|---|
| Firebase ID-token generation | PASS | Real browser Google login produced and transmitted an ID token. |
| Firebase signature/issuer/audience/expiry/subject | PASS | Firebase Admin verification and explicit audience/issuer/subject checks are implemented and unit-tested. |
| Revoked/expired/malformed/tampered/missing tokens | PASS/implemented | Automated unit and route tests execute. Revoked checks use `check_revoked=True`. |
| Trusted UID-only identity | PASS | Frontend-supplied `userId` is ignored; verified `uid` is stored. |
| Login/logout/session expiry | PASS | Login route, logout route, session cookie flags, and expiry checks execute. |
| Firebase-to-Supabase identity bridge | PASS | Browser bridge sends a fresh Firebase ID token with the publishable key; Supabase PostgREST accepted the token. |
| Supabase RLS policies | PASS | Live Firebase JWT RLS policy evaluation passed with own/cross-user checks. |
| Cross-user SELECT/INSERT/UPDATE/DELETE | PASS | Two isolated Firebase users verified denied cross-user profile/camera operations. |
| Camera and report ownership | PASS | Live isolated CRUD, cross-user camera access, and report cleanup tests passed. |
| Cloud-mode Flask routes | PASS | Dedicated isolated Flask cloud smoke tests pass. |
| Local SQLite fallback | PASS | Complete local route regressions pass. |
| Private Storage | PASS | Three private buckets, upload, signed URL, and delete passed. |
| Application restart/recovery | PASS | Flask restart and browser session recovery were verified. |
| Full regression suite | PASS | 87 tests passed. |
| Python compilation | PASS | Complete application sources compile. |
| Dependency audit | PASS | `pip check` passed and `pip-audit` found no known vulnerabilities; CPU Torch/Torchvision could not be audited from PyPI. |
| Secret tracking | PASS | `.env`, Firebase JSON, databases, backups, caches, and private uploads are not tracked. |

### Security audit

- No service-role key or private Firebase key is returned or embedded in frontend JavaScript.
- Firebase browser API key remains public browser configuration only.
- Supabase anon key is permitted in browser configuration.
- `.env` remains ignored.
- `SESSION_COOKIE_HTTPONLY=True`.
- `SESSION_COOKIE_SAMESITE=Lax`.
- `SESSION_COOKIE_SECURE` is environment-controlled and defaults to false for local HTTP.
- Mutating browser requests have same-origin checks when Origin/Referer is supplied.
- RLS remains enabled.
- Service-role backend operations use explicit UID filters and ownership triggers.
- Upload MIME, extension, size, and image decoding checks remain active.

### Production deployment blockers

1. Set `SESSION_COOKIE_SECURE=true` behind HTTPS.
2. Set `STORAGE_MODE=supabase` only after the production deployment is reviewed.
3. Confirm production Firebase custom claims are refreshed for existing users who do not yet have `role=authenticated`.
4. Apply all database migrations in a production Supabase project if not already deployed.
5. Keep RLS enabled and re-run two-user isolation checks after future policy changes.

### Production cloud mode decision

**SAFE TO REVIEW FOR CLOUD ENABLEMENT**

Cloud mode code, live Firebase JWT acceptance, and two-user RLS isolation pass. Production remains in `STORAGE_MODE=local` until an operator completes the HTTPS/cookie and production deployment review.
- `STORAGE_MODE=local`: **CURRENT**.

## Live Firebase Third-Party Auth retest - actual result

**Status: PASS**

Two disposable Firebase users carrying `role: authenticated` received fresh
Firebase ID tokens. Supabase PostgREST accepted the Firebase JWT and PGRST301
was resolved.

The live test verified:

- own profile/camera SELECT: pass;
- cross-user profile/camera SELECT: denied;
- own camera INSERT: pass;
- cross-user profile/camera INSERT: denied;
- own profile UPDATE: pass;
- cross-user profile UPDATE: denied;
- own camera DELETE: pass;
- cross-user profile/camera DELETE: denied.

Complete suite result:

- **93 passed**
- Cloud mode remains `STORAGE_MODE=local`

## PGRST301 root-cause investigation

### Live JWT inspection

A disposable Firebase ID token was decoded structurally without outputting the token:

- Header algorithm: `RS256`
- Header key ID: present
- Issuer: `https://securetoken.google.com/ai-nano-counter-87b7c`
- Audience: `ai-nano-counter-87b7c`
- Subject: present and equal to the isolated Firebase UID
- Custom role claim: `authenticated`
- Issued-at and expiry: present
- Firebase sign-in-provider claim: present
- Firebase custom-token exchange: HTTP 200
- Stale-token condition: not identified; fresh ID tokens were generated for each test

The Firebase ID token is sent to PostgREST with the Supabase publishable key. The service-role key is not used in browser code or by the two-user RLS test.

### Supabase request verification

- Supabase URL: project host `ovoexgsykixwsjjbveyy.supabase.co`
- Browser bridge: Firebase ID token provided through the Supabase JS `accessToken` callback
- PostgREST client: publishable/anon key, not service role
- Local `STORAGE_MODE`: `local`

### Actual root cause

The earlier PGRST301 was a Firebase Third-Party Auth provider/signing-key
registration problem. PostgREST could not verify Firebase RS256 tokens until
the provider was active in the Supabase project. The repository request shape,
issuer/audience, UID subject, and `role=authenticated` claim were validated;
after provider registration, fresh Firebase ID tokens were accepted.

### Repository-side fix added

- `supabase/config.toml` declares Firebase Third-Party Auth for project `ai-nano-counter-87b7c`.
- `database/migrations/005_firebase_third_party_issuer_hardening.sql` adds a restrictive issuer/audience policy for Supabase and Firebase JWTs.
- Browser bridge uses Supabase `accessToken`, not a static Authorization service-role key.

The Supabase CLI is unavailable in this environment, so `supabase/config.toml` and SQL migration deployment require Supabase infrastructure/CLI access.

### External provider requirement resolved

Supabase now has an effective Firebase Third-Party Auth registration for project
`ai-nano-counter-87b7c`. Fresh Firebase ID tokens are accepted by PostgREST.
`database/migrations/005_firebase_third_party_issuer_hardening.sql` remains
available for issuer/audience defense-in-depth if it has not already been
applied.

### Final PGRST301 status

**PASS**

- Supabase accepted the Firebase JWT.
- PGRST301 was resolved.
- Two-user RLS isolation passed.
- Full suite: `93 passed`
- Cloud mode: `local`

## Final live provider and RLS verification - 2026-12-11

### Supabase provider recognition

**PASS**

Supabase PostgREST now accepts live Firebase RS256 ID tokens for Firebase
project `ai-nano-counter-87b7c`. The public settings field alone did not list
third-party providers, but direct live JWT acceptance proves provider signing-key
registration is active.

### Firebase ID-token PostgREST acceptance

**PASS**

Two disposable Firebase users were created with `role: authenticated`.
Fresh Firebase ID tokens were generated through the custom-token exchange and
sent to Supabase with the publishable key and PostgREST.

PGRST301 no longer occurs.

### Cross-user SELECT/INSERT/UPDATE/DELETE isolation

**PASS**

Cross-user profile/camera SELECT, INSERT, UPDATE and DELETE operations were
denied. Own-user profile/camera operations were permitted in the isolated test.

### Full suite

- **93 passed**
- The live Firebase JWT/Supabase RLS two-user test passed.

### Storage mode
`STORAGE_MODE=local`. Cloud mode was not enabled permanently.

## Final production-readiness audit - 2026-12-11

### Tested features

| Area | Result | Evidence |
|---|---|---|
| Firebase Google login | PASS | Real browser popup/login and dashboard redirect were verified. |
| Firebase ID-token verification | PASS | Valid, malformed, missing, tampered, expired, revoked-check, issuer, audience, and UID unit/route tests executed. |
| Login, logout and session expiry | PASS | Protected routes reject missing/expired/invalid session identities; logout clears session state. |
| Same-origin mutating requests | PASS | Cross-origin `/camera/start` test returned 403. |
| Image upload/detection/counting | PASS | Existing image route and YOLO11L tests passed; live model integration remains environment-dependent. |
| Live webcam start/frame/stop | PASS | Real browser webcam start, frame receipt, YOLO telemetry, stop and restart/recovery were observed. |
| Camera sessions and ownership | PASS | Live two-user test and local camera regression suite passed. |
| Report create/download/delete | PASS | Report PDF/CSV routes and live isolated report CRUD/cleanup passed. |
| Dashboard analytics/profile | PASS | Flask dashboard/profile/report route tests passed. |
| Supabase live RLS SELECT | PASS | Two Firebase identities completed own/cross-user SELECT checks. |
| Supabase live RLS INSERT | PASS | Own insert passed; cross-user and anonymous profile/camera inserts were denied. |
| Supabase live RLS UPDATE | PASS | Own update passed; cross-user profile update was denied. |
| Supabase live RLS DELETE | PASS | Own delete passed; cross-user profile/camera delete was denied. |
| Private Supabase Storage | PASS | Three private buckets passed upload, signed URL and delete checks. |
| Report ownership | PASS | Isolated live report owner was created and cross-user report access returned zero rows. |
| Application restart/recovery | PASS | Flask restarted and returned 200; active camera state recovered as error/interrupted rather than silently continuing. |
| Service-role browser separation | PASS | Browser JS contains no service-role key or name. `/api/supabase-config` exposes only URL/publishable key. |
| Dependency consistency | PASS | `pip check` passed. |
| Dependency vulnerability audit | PASS | `pip-audit` found no known vulnerabilities; CPU Torch/Torchvision were excluded by the audit index. |
| Secret tracking | PASS | `.env`, Firebase JSON, databases, backups and private upload/output paths are not tracked. |

### Untested or manually dependent features

- Production HTTPS deployment and `SESSION_COOKIE_SECURE=true` behavior.
- Real physical webcam object detection in all environments; the earlier live browser test observed no objects in the tested scene.
- Supabase direct PostgreSQL TCP/`psycopg` connectivity in Python 3.14; REST connectivity is tested.
- Production hosting, CDN, reverse proxy, Gunicorn worker persistence and long-running camera lifecycle.
- Real browser profile/logout in every browser/OS combination.
- Automated RLS test for every new future table; current user-owned tables are explicitly covered.

### Remaining production risks

- The local environment sets `SESSION_COOKIE_SECURE=false` for HTTP development. Production must set it to true behind HTTPS.
- The application uses the service role in server-side REST operations. Hosting providers must store it only in server secret settings.
- Cloud-mode retention cleanup depends on the deployment process staying alive; hourly cleanup must also be backed by Supabase scheduled maintenance or an external scheduler.
- Direct PostgreSQL TCP/DNS is not verified in Python 3.14; REST integration is live but direct transactions are not the primary verified path.
- Supabase and Firebase provider configuration changes should be re-audited after project migrations or key rotation.
- Existing local SQLite data remains in fallback mode and should be preserved until a separately verified row-count reconciliation is complete.

### Final production-readiness result

**READY for local production-like use and cloud migration preparation**

Cloud mode should remain disabled until HTTPS/session cookie, production hosting, and backup/reconciliation requirements are completed. No critical live Firebase/Supabase RLS failure remains. Current complete suite: **93 passed**.

## YOLO11L and live-camera optimization report - 2026-12-11

### Problems identified

1. The chair image was visually suitable for COCO `chair` detection, but the
   tomato OpenCV fallback could override a strong YOLO result. The fallback
   matched light-neutral and red/green cues in the chair image.
2. The egg image was misclassified by the pretrained COCO model as `apple`
   at 0.371 confidence. COCO has no `egg` class, and no custom egg weights or
   labelled egg dataset are present.
3. Live frame inference used 640px and 1280×720 capture; Ultralytics live
   plotting was performed for every inference frame.
4. ByteTrack could not load the native `lap._lapjv` module because Windows
   Application Control blocked the DLL. Live inference crashed until a
   `predict` fallback was added.
5. Near-identical same-class boxes could be counted more than once.

### Changes implemented

- The tomato fallback now preserves strong structural YOLO detections for
  `person`, `bus`, `chair`, `car`, `truck`, `motorcycle`, `bicycle`, `bottle`,
  `cup`, `bowl`, and `dining table`.
- Added per-class near-duplicate box suppression at IoU `0.85`.
- Raised the default image confidence cutoff from `0.35` to `0.45` to reduce
  low-confidence false positives such as the egg-as-apple result.
- Reduced live capture resolution from `1280×720` to `960×540`.
- Added `480px` live inference support and changed the default from `640` to
  `480`; `640` and `960` remain supported.
- Replaced live Ultralytics `result.plot()` annotation with existing OpenCV
  box rendering for lower rendering overhead.
- Added a cached ByteTrack-LAP unavailable fallback to direct YOLO prediction,
  preventing repeated native tracker import attempts each frame.
- Kept SQLite fallback and cloud/local storage separation unchanged.

### Detection comparison

| Case | Before this optimization | After this optimization |
|---|---|---|
| Chairs | 0 detections when the tomato fallback context was triggered | 7 `chair` detections, confidence 0.750-0.925 |
| Eggs | 1 `apple`, confidence 0.371 at cutoff 0.35 | 0 unsupported fruit detections at cutoff 0.45 |
| Bus/person | 12 `bus`, 1 `person`, total 13 | No new benchmarked regression observed |

The egg case is not now labelled `Egg`: it returns no detection because the
pretrained COCO model has no egg class and no custom egg fallback was trained.
This avoids fabricating an egg count.

### Live camera performance

Before/after values are separate real measurements and are not a laboratory
accuracy benchmark:

| Measurement | Before | After |
|---|---|---|
| Capture resolution | 1280×720 | 960×540 |
| Live inference size | 640 | 480 default |
| 640px LAP fallback inference | 752.0 ms, 1.326 FPS | N/A |
| 480px LAP fallback inference | N/A | 560.0 ms, 1.779 FPS in one warm run |
| Final cached-fallback run | N/A | 719.6 ms, 1.151 FPS |
| Dropped-frame count, comparable fallback run | 208 | 68 on the 480px warm run |
| Live preview FPS | 5.106 FPS | 8.850 FPS in the 480px warm run |

The results vary by machine load and native dependency state. The final cached
fallback run showed 719.6 ms inference and 208 dropped frames, so no stable
overall FPS improvement is guaranteed. LAP/ByteTrack remains unavailable under
the Windows Application Control policy and direct YOLO prediction is used.

### Counting accuracy and live status

- Live fallback final run detected `person: 2`; this count was not re-labeled
  or replaced with a fabricated ground-truth count.
- The 480px warm run had 68 dropped frames; the final run had 208 dropped
  frames due runtime variability.
- Frame-level duplicate boxes are suppressed by IoU in both static and live
  observations.
- Session-level report counts still rely on the persisted detection/identity
  logic and should be reviewed for real-object accuracy.

## Real-world acceptance test - 2026-12-11

### Image acceptance cases

The original acceptance run was executed with confidence `0.35`; after the
optimization pass, chair and egg comparison runs used confidence `0.45`,
inference size `1280`, and NMS IoU `0.45`.

| Case | Manually confirmed visible target | YOLO result | Confidence range | Latency |
|---|---|---|---|---|
| `ebus2.jpg` | 12 buses and 1 person | 12 `bus`, 1 `person`, total 13 | 0.622-0.951 | 11,604.9 ms |
| `pravin edit pic.png` | 1 person; surrounding decor is not a measured target | 1 `person`, 1 `potted plant` | 0.772-0.793 | 2,535.0 ms |
| `chair.jpg` | Multiple chair objects were visible | 0 detections | N/A | 2,337.4 ms |
| `images.jpg` | Eggs in a basket; exact unlabeled count was not recorded | 1 `apple` | 0.371 | 2,526.6 ms |

No precision, recall, accuracy, or false-positive rate is claimed. Confidence
scores are model scores for this run, not measured accuracy.

The bus image matched the manually confirmed 12-bus plus 1-person count:
13 YOLO detections total. The person image added one likely false-positive
`potted plant` detection for a 1-person scene. The chair image produced no
detections despite visible chair objects. The egg image misclassified a region
as `apple`; the pretrained COCO model does not provide a reliable egg class.

Annotated acceptance evidence:

- [Bus acceptance result](/C:/Users/ELCOT/Desktop/AI-Nano-Counter/static/output/acceptance-buses.jpg)
- [Person acceptance result](/C:/Users/ELCOT/Desktop/AI-Nano-Counter/static/output/acceptance-person.jpg)
- [Chair acceptance result](/C:/Users/ELCOT/Desktop/AI-Nano-Counter/static/output/acceptance-chairs.jpg)
- [Egg acceptance result](/C:/Users/ELCOT/Desktop/AI-Nano-Counter/static/output/acceptance-eggs.jpg)

The Flask image route also processed `ebus2.jpg` successfully:

- HTTP status: `200`
- End-to-end route latency: `5,507.7 ms`
- Result page contained the total-object section and `bus` label.

### Live webcam acceptance

A real webcam was detected and opened by OpenCV.

Browser acceptance previously observed:

- Webcam receiving live frames.
- YOLO11L model loaded.
- Camera active.
- Observed inference FPS: approximately `1.3-2.0 FPS`.
- Observed YOLO latency: approximately `505-736 ms`.
- Observed scene count: `0 objects` for the tested scene.
- No counting discrepancy was fabricated because no objects were confirmed
  in that particular live scene.

An isolated Flask camera acceptance run created and finalized two sessions:

| Operation | Status | Latency |
|---|---|---|
| Camera start, first session | `200`, completed state | 25.4 ms |
| Camera stop, first session | `200`, completed state | 31.7 ms |
| Camera restart | `200`, running state | 14.7 ms |
| Camera stop, restarted session | `200`, completed state | Verified |

The direct `/camera/start` acceptance did not open `/video_feed`, so it did
not produce live inference counts. The browser webcam run was the real
video-inference evidence and confirmed receipt, model load and telemetry.

### Report acceptance

An isolated Flask session created a real CSV and PDF:

- CSV HTTP status: `200`
- CSV size: `435 bytes`
- PDF HTTP status: `200`
- PDF size: `6,721 bytes`
- PDF signature: `%PDF`
- Report delete route: HTTP `302` redirect

The live two-user Firebase JWT test also verified report ownership:

- user A could see only own report rows;
- user B report rows were not visible to user A;
- user A could not delete user B report rows;
- report and image-upload test records were cleaned up.

### Remaining acceptance limitations

- The real browser Google Login popup did not open in the final acceptance
  browser session. Earlier real browser login was separately verified.
- Live camera object counting could not be validated against confirmed moving
  objects in this final run; the tested scene produced 0 detections.
- The user asked for a real image, camera and report end-to-end run; static
  image, route, camera lifecycle, report download/delete and RLS report
  ownership evidence are recorded separately without fabricated accuracy.

### Final rerun result

The complete suite was rerun after the acceptance checks and passed:

- **93 passed**
- Live cross-user isolation rerun: **PASS**
- Live cloud-mode Flask smoke rerun: **PASS**
- Compilation: **PASS**
- `STORAGE_MODE=local`
