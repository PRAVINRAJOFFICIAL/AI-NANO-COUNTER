# AI Nano Counter - Final Production Audit

**Audit date:** 2026-12-15  
**Overall release status:** **BLOCKED**

## Scope and safety

Reviewed Flask startup and authentication, image detection, browser-camera
inference and lifecycle, SQLite/Supabase persistence, reports and PDF
generation, analytics/profile paths, deployment configuration, dependencies,
and security documentation. The submitted snapshot was treated as read-only.

All automated tests used fresh temporary SQLite and media paths with
`STORAGE_MODE=local`. No existing database or backup was opened or changed. No
Supabase migration, live service, deployment, credential, or Git history was
changed. Secret values were not read or printed. The pre-existing dirty
worktree, including staged deletions, was preserved.

## Audit matrix

| Area | Status | Evidence |
|---|---|---|
| Local Flask import and startup path | **PASS** | Full test suite imported the app successfully; the existing loopback `/login` endpoint returned HTTP 200. This was not a fresh server restart. |
| Authentication and user isolation | **PASS** | Local tests cover invalid/expired Firebase tokens, server-derived user identity, protected routes, same-origin rejection, logout, and owner-scoped camera/report operations. |
| Real Google sign-in | **NOT TESTED** | No real Firebase/Google OAuth session was performed. |
| Image detection and validation | **PASS** | Automated image-flow tests cover validation, inference handling, output, and class/count behavior. The tomato fallback is a documented OpenCV heuristic, not general-purpose YOLO inference. |
| Labelled detection accuracy | **NOT TESTED** | No approved labelled image set or accuracy benchmark was available. |
| Browser-camera frame processing | **PASS** | Automated tests cover bounded JPEG uploads, inference results/errors, lifecycle, persistence, and user isolation. |
| Physical mobile/laptop camera | **NOT TESTED** | No browser permission prompt or physical camera was exercised during this audit. |
| Local camera persistence, reports, CSV/PDF | **PASS** | Isolated local regression tests cover session records, reports, PDF/CSV downloads, and ownership checks. |
| Supabase storage configuration guard | **PASS** | Server-side storage now requires a valid URL and service-role key; anon-only configuration is rejected instead of being treated as an authenticated server client. |
| Supabase camera count and PDF proof paths | **PASS** | Offline regression tests cover recent-box re-association, distinct tracker counts, private proof retrieval into PDFs, and report-to-session linkage. |
| Live Supabase, RLS, storage and migration | **NOT TESTED** | No live credentials or dedicated test project was used; migration 007 remains unapplied. |
| Supabase camera-session/proof retention | **FAIL** | The camera retention worker operates on SQLite. The cloud cleanup job purges expired `reports` rows/files but does not purge expired camera sessions, detection records, proof metadata, or proof objects. |
| Supabase report filters | **FAIL** | The camera listing route does not pass its search/date/session filters to the Supabase listing method; its session-filter options are read from SQLite. |
| Python syntax and workspace imports | **PASS** | `compileall`, Pylance syntax checks, and import analysis passed; no unresolved imports or errors were reported. Pylance did report existing unused-variable warnings. |
| Dependency consistency | **PASS** | `.venv-2` `pip check`: no broken requirements. |
| Current dependency vulnerability scan | **BLOCKED** | Two audit attempts did not produce results and were stopped. The latest recorded scan in `INTEGRATION_STATUS_REPORT.md` (2026-12-14) reported 94 advisory entries across seven packages; entries may be duplicates/aliases, and Torch/Torchvision were skipped. This is not a current clean scan. |
| Declared deployment Python runtime | **BLOCKED** | `runtime.txt` specifies Python 3.11.9, but only Python 3.14.6 is installed locally. |
| Durable hosting, restore and target capacity | **BLOCKED** | No hosting target or durable volume is selected. Existing-backup contents and a restore from those backups were not verified. Prior local performance evidence records CPU saturation and predates the browser-camera migration. |
| Credential exposure remediation | **BLOCKED** | Existing security documentation reports historical `.env` and Firebase Admin credential paths in Git history. Provider-side revocation/replacement and any history cleanup remain unconfirmed. |

## Confirmed fixes made during this audit

1. **Cloud session counts:** Supabase camera records now re-associate recent
   detections by bounding-box overlap instead of marking every untracked
   per-frame observation as a new unique object. Tracker totals now count
   distinct class/tracker-ID pairs. Offline regression coverage was added.
2. **Cloud PDF proofs:** Supabase proof objects are downloaded through the
   server-side storage client and embedded in the PDF. A missing/unavailable
   proof produces an explicit service error instead of failing on a missing
   local `image_path`. Camera PDF metadata is linked to its camera session.
3. **Supabase storage credentials:** Supabase storage mode now requires the
   server-only service-role key. The server does not attempt private-bucket
   operations using only an anonymous key, and incomplete Supabase storage
   configuration fails during application initialization.

These are local code and mocked/offline verification results only; they do not
establish that a live Supabase project is configured correctly.

## Verification run

- Baseline local suite before audit fixes: **93 passed**.
- Focused camera/report/database/storage suite after the first fixes:
  **41 passed**.
- Final local suite after all audit fixes:
  `python -m pytest tests --ignore=tests\test_supabase_integration.py -q --disable-warnings`
  using `.venv-2` and temporary databases: **97 passed, 0 failed**.
- `python -m compileall -q app.py ai models config services tests database\migrations tools firebase_auth.py test.py`: **PASS**, with bytecode directed to a temporary directory.
- `git diff --check`: **PASS**. Git emitted existing line-ending conversion warnings only.
- `.venv-2` runtime: Python **3.14.6**; `pip check`: **No broken requirements found**.
- `py -0p`: only Python **3.14** is installed.
- `pip-audit -r requirements.txt` and a `.venv-2` package-path scan did not
  complete within the available run; no new vulnerability result is claimed.
- Existing local `/login` loopback check: HTTP **200**. No new server process
  was started for that probe.
- Supabase integration tests were excluded because they contact a remote
  service and may create/delete records. No dedicated remote test project was
  authorized or configured.

## Required before release

1. Confirm and rotate any historically exposed Firebase/Admin, database,
   Supabase, and Flask session credentials with their providers. Review
   provider audit logs. Decide separately whether Git history cleanup is
   required; rewriting history is not performed here.
2. Build and test a clean environment on the selected, supported Python
   runtime. Produce a repeatable dependency lock and complete a current
   vulnerability scan, including a supported Torch/Torchvision audit source.
3. Select a host and provision durable storage for both SQLite databases and
   all upload, output, and camera-proof files. Verify a consistent backup and
   restoration on a separate volume before relying on existing user data.
4. Resolve the cloud camera retention and Supabase listing-filter gaps before
   enabling those cloud workflows. Review and apply migrations only through an
   owner-approved, backed-up staging process.
5. In isolated hosted staging, verify HTTPS/proxy trust, real Google sign-in,
   camera permissions and repeated start/stop on supported devices, real
   detection quality, two-user isolation, Supabase RLS/private storage, report
   retention, PDF proofs, and resource limits using the intended host tier.

## Local startup command

From the repository root in PowerShell, after setting the required private
environment values in `.env`:

```powershell
.\.venv-2\Scripts\python.exe app.py
```

This command is for local validation only. It is not a production deployment
command or proof that the declared Python 3.11.9 runtime is compatible.
