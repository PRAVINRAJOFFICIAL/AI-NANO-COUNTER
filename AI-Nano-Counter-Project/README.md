# AI Nano Counter

## Current readiness

**Production/staging release status: NOT READY.** The browser-camera migration
passed 93 isolated local tests; the remote Supabase integration tests were
excluded. A previous local package vulnerability audit reported findings and
skipped the installed CPU Torch/Torchvision builds. Python 3.11.9,
provider-side credential rotation, hosted HTTPS/OAuth, live Supabase,
physical browser-camera permission, existing-backup restoration, and
target-host capacity remain unverified. See
[INTEGRATION_STATUS_REPORT.md](./INTEGRATION_STATUS_REPORT.md) for the
evidence and [DEPLOYMENT.md](./DEPLOYMENT.md) for release gates and rollback.

## Storage mode

Local SQLite and filesystem storage are the configured mode. Keep
`STORAGE_MODE=local`; this validation does not enable cloud storage or apply
database migrations. Supabase schema and deployment notes are retained in
`database/schema.sql`, `database/migrations/`, and `MIGRATION_REPORT.md`, but
cloud operation requires a separately reviewed migration and live verification.

## Deployment preparation

Deployment is not authorized by this repository configuration. See
[DEPLOYMENT.md](./DEPLOYMENT.md) for the production environment checklist,
credential-rotation guidance, data-retention requirements, capacity checks, and
rollback procedure. Keep cloud mode disabled until the listed blockers are
cleared.

### Recommended hosting target

Use one Linux server with compatible CPU-only PyTorch/Torchvision wheels and
verify it with a clean host-runtime build. Live camera access is requested by
each visitor's browser after they click **Start camera**; JPEG frames are sent
to Flask for YOLO11L inference. The application host does not need a webcam.
Public camera access requires HTTPS.

Mount durable storage for both SQLite databases and any retained legacy media
files; new local image uploads and proofs are stored in the application
database as BLOBs. Run one Gunicorn worker because the model and active
browser-session registry are process-local. Put Gunicorn behind an HTTPS
reverse proxy; do not expose Flask's development server. Follow the
environment, capacity, and release gates in [DEPLOYMENT.md](./DEPLOYMENT.md).
This is a hosting recommendation, not evidence that a host has been
provisioned or production readiness blockers have been cleared.

## Run

Copy `.env.example` to `.env` and set `SECRET_KEY`,
`GOOGLE_APPLICATION_CREDENTIALS`, and `FIREBASE_PROJECT_ID`. Keep `.env` and the
Firebase Admin service-account JSON private and outside Git. The Firebase key
in `static/js/firebase.js` is public browser configuration, not an Admin
credential. If a service-account JSON or other credential was previously
committed, revoke and rotate it: removing a file does not remove it from Git
history.

Install the project dependencies and start Flask from the repository root.
The requirements pin a compatible CPU-only PyTorch/Torchvision pair because
object detection and live camera inference both require Torchvision's NMS
operator. Reinstall dependencies after pulling these changes so the pinned
native wheels replace any incompatible local installation:

```powershell
Copy-Item .env.example .env
pip install -r requirements.txt
python app.py
```

For localhost, leave `SESSION_COOKIE_SECURE=false`; set it to `true` when
serving the app over HTTPS. Optional `SQLITE_DATABASE_PATH`,
`ANALYTICS_DATABASE_PATH`, `CAMERA_PROOF_FOLDER`, `UPLOAD_FOLDER`, and
`OUTPUT_FOLDER` values select local data locations. New uploaded and processed
images are stored outside Flask's public static directory and served through
authenticated, per-session URLs. Use absolute paths when isolating tests. Keep
the YOLO11L weights at `yolo11l.pt`. Set `CAMERA_PROOF_INTERVAL_SECONDS` in
`.env` to change the
interval between annotated proof captures (defaults to 1 second).
`CAMERA_FRAME_INTERVAL_SECONDS` (default `0.5`) controls the minimum interval
between browser frame uploads. `CAMERA_FRAME_MAX_BYTES` and
`CAMERA_FRAME_MAX_DIMENSION` bound each frame; `CAMERA_MAX_CONCURRENT_INFERENCES`
and `CAMERA_MAX_ACTIVE_SESSIONS` bound server work. The default
`CAMERA_INFERENCE_IMAGE_SIZE=480` can be set to `640` or `960` for higher
inference resolution at a potentially lower frame rate. The live status shows
the latest detected counts, measured inference FPS, and inference latency.
These are runtime measurements, not a real-time guarantee.

Image detection uses the existing project-root `yolo11l.pt` weights, loaded
once, with class-aware YOLO non-maximum suppression. Defaults remain inference
size `1280`, NMS IoU `0.45`, and confidence cutoff `0.45`. The cutoff
reduces lower-confidence false positives; review detections for false
positives and do not treat confidence as measured accuracy. Set
`IMAGE_CONFIDENCE_THRESHOLD`,
`IMAGE_INFERENCE_SIZE` (`960`, `1280`, or `1536`), and `IMAGE_NMS_IOU`
(`0` to `1`, exclusive) in `.env` to compare/choose settings for your own
labelled validation set. Higher resolution can help small objects but costs
more memory and inference time. Each upload and annotated result receives a
unique filename so concurrent requests do not overwrite one another. The
result page shows the original and annotated images, class counts, and each
detection's YOLO confidence score; a confidence score is not a measured
precision or accuracy value.

## SQLite media storage

Uploaded originals, annotated image-detection results, camera proof images,
and generated camera CSV/PDF reports are stored as SQLite BLOBs in
`database/app.db`, regardless of the database metadata mode. Camera proof
BLOBs are reused by the PDF generator. Image metadata and saved reports are
owner-scoped; image history queries do not load BLOB data unless an image is
requested. Supabase may still store database metadata, but the application
does not upload new image or report contents to Supabase Storage. Legacy cloud
proofs and filesystem images remain readable/importable where configured.

The importer is non-destructive and defaults to validation-only. Run from the
repository root after setting local database/media paths:

```powershell
python tools\migrate_images_to_sqlite.py
python tools\migrate_images_to_sqlite.py --apply
```

The first command reports the files that can be imported without writing to
the database. The second writes BLOBs and verifies byte length and SHA-256;
it never deletes or overwrites source files or existing BLOB records. Keep
backups of both SQLite databases and any legacy media folders until the
import has been reviewed and the restored backups have been tested. Do not
run the local importer while Supabase storage or the Supabase database is
enabled. If legacy camera proofs may be past the configured retention period,
run the importer before the next application startup so the existing retention
task does not remove those source files first.

The pretrained COCO weights do not include a `tomato` class. Images with a
neutral light or dark background and tomato-like red/green color cues use a
specialized OpenCV fallback even if YOLO11L proposes an unrelated COCO class.
It handles red's wrapped HSV hue range, filters noise and unsuitable contours,
suppresses overlapping boxes, and labels valid regions as Tomato. This is a
color-segmentation heuristic, not a general-purpose detector; touching or
overlapping tomatoes may merge or be missed, and the result page explains this
limitation. Fallback regions have no model confidence score.

### Image validation and confidence-threshold comparison

No correctly labelled validation dataset is present in this workspace, so no
precision, recall, or mAP values—and no empirically selected threshold,
resolution, or NMS value—are claimed. Prepare an Ultralytics dataset YAML whose
`val` split contains representative images and correctly labeled YOLO-format
`.txt` files, including empty label files for images with no target objects.
Include small/distant, overlapping/occluded, crowded, and low-light scenes.
The YAML class names and IDs must match the pretrained model's labels (the
default weights use the COCO class order), then run the default configuration
matrix:

```powershell
python tools\evaluate_detection.py --data path\to\dataset.yaml
```

The default sweep compares confidence `0.20`, `0.25`, `0.35`, `0.45`, and
`0.60` at image sizes `960`, `1280`, and `1536`, with NMS IoU `0.40`, `0.45`,
and `0.50`. Reduce the matrix to fit available compute, for example:

```powershell
python tools\evaluate_detection.py --data path\to\dataset.yaml --imgsz 960 1280 --iou 0.45 --confidence-thresholds 0.20 0.25 0.35 0.45 0.60
```

The report prints precision, recall, and F1 at each configuration using
one-to-one class-aware box matching at IoU 0.50. It also prints standard mAP50
and mAP50-95 for each size/NMS configuration. It proposes the configuration
with the highest validation F1, breaking ties by precision, confidence cutoff,
then lower resolution. Review the results and confirm the validation data
represents deployment images before changing production settings. Keep the
validation dataset and chosen settings documented. COCO-pretrained weights
cannot detect categories absent from their labels; those require a correctly
labeled custom dataset and model fine-tuning.

## Architecture

- `templates/` and `static/` provide the Flask-rendered interface and browser
  scripts.
- `app.py` owns page/API routes, request validation, session checks, and
  local/cloud storage selection.
- `firebase_auth.py` verifies Firebase ID tokens; the browser Google sign-in
  flow is in `static/js/firebase.js`.
- `ai/detector.py` loads YOLO11L and runs image and browser-frame inference.
  `services/detection_service.py` adapts image detections for the result view.
- `models/` persists local profile, analytics, camera-session, detection, and
  proof data in SQLite. Image analytics use `analytics.db`; camera reports use
  `database/app.db`.
- Local uploaded/processed images use private files under `instance/`; report
  downloads are generated from saved camera-session data. New private image
  media and camera proofs are served by authenticated routes, not the public
  static-file URL.
- `STORAGE_MODE=local` is the current supported validation configuration.
  Supabase schema, RLS, and services exist but were not enabled or live-tested
  during this audit.

## Live camera reports

Start and stop sessions from **Live Camera**. After a user click, the browser
requests camera permission, previews the selected front/rear or available
device, and sends bounded JPEG frames sequentially to the authenticated Flask
session. YOLO11L returns real boxes, confidence values, and class-wise counts;
the browser draws those boxes over the preview. The server enforces frame-size,
dimension, request-rate, per-user session, inference-concurrency, and active
session limits. Stopping releases the browser media tracks and flushes the
session's bounded persistence queue. Persistent reports, object-category
counts, and available annotated proof images appear below the camera
interface. Session metadata, detection records, unique-object estimates,
tracker IDs, detection observations, and proof-image records are stored in
`database/app.db`. Public reports receive sequential IDs (for example,
`REPORT-001`) while internal UUIDs remain in database relationships and file
paths. Timestamps are stored in UTC and displayed/exported in Asia/Kolkata
time. Existing database files are migrated on startup; sessions left running
by a Flask restart are marked **Interrupted**. Annotated proof images are written to
the `stored_images` SQLite BLOB table and linked to their camera session;
legacy proof files remain readable until separately imported.

The same page provides session/date filtering, PDF and CSV downloads, proof
image viewing/download, and per-session deletion. Historical sessions with
ByteTrack IDs use those session-scoped IDs as the primary identity, so a stable
ID is counted once even when its box shifts or it temporarily disappears. A
new ID is spatially re-associated with a same-class box by IoU for up to five
seconds when possible. This remains an estimate, not reliable person
re-identification; occlusion, missed detections, and long gaps can still split
one person or merge nearby people. Browser camera frames use YOLO detection
rather than ByteTrack; their session-level object counts use approximate
spatial re-association. Report pages recalculate estimates from persisted
detection records. Historical tracker IDs remain preserved. The camera
confidence cutoff defaults to `0.55` and can be set with
`CAMERA_CONFIDENCE_THRESHOLD`.
`CAMERA_FRAME_INTERVAL_SECONDS`, `CAMERA_FRAME_MAX_BYTES`,
`CAMERA_FRAME_MAX_DIMENSION`, `CAMERA_MAX_CONCURRENT_INFERENCES`, and
`CAMERA_MAX_ACTIVE_SESSIONS` bound browser uploads and server work. A bounded
asynchronous persistence worker saves interval proof images; it reports an
error rather than silently dropping detections if persistence falls behind.
A server-side local cleanup task removes expired completed camera sessions and
proof images after 30 days. PDFs are generated in memory when downloaded; in a
separately enabled cloud deployment, saved report objects are retained in
private Supabase Storage for 30 days. The current local cleanup does not expire
image-detection analytics or uploaded/processed image files, so production
storage retention for those files must be defined before deployment. The PDF notice describes
30-day retention of report and proof data. Copies downloaded to a user's device
cannot be deleted by the application. PDFs include a page watermark, a clear session-level
estimate and confidence summary, and a closing message; internal tracker and
observation counters remain in the database and CSV export.
During a live session, the UI shows processed-frame counts, measured inference
FPS, and the latest YOLO inference duration.

## Tests

Run the local automated suite with isolated database and proof paths. The
Supabase integration module is intentionally excluded: it contacts cloud
services, switches test clients to Supabase mode, and creates/deletes temporary
remote records. Do not run it as part of local validation without explicit
approval and a dedicated test project.

```powershell
pip install -r requirements-dev.txt
$testRoot = Join-Path $env:TEMP ("ai-nano-counter-tests-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $testRoot | Out-Null
$env:SQLITE_DATABASE_PATH = Join-Path $testRoot "app.db"
$env:ANALYTICS_DATABASE_PATH = Join-Path $testRoot "analytics.db"
$env:CAMERA_PROOF_FOLDER = Join-Path $testRoot "camera_proofs"
$env:UPLOAD_FOLDER = Join-Path $testRoot "uploads"
$env:OUTPUT_FOLDER = Join-Path $testRoot "output"
python -m pytest tests --ignore=tests/test_supabase_integration.py
$testExitCode = $LASTEXITCODE
Remove-Item Env:STORAGE_MODE,Env:SQLITE_DATABASE_PATH,Env:ANALYTICS_DATABASE_PATH,Env:CAMERA_PROOF_FOLDER,Env:UPLOAD_FOLDER,Env:OUTPUT_FOLDER -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $testRoot -Recurse -Force
exit $testExitCode
```

Tests exercise mocked browser frames and Flask test-client routes; they do not
prove browser permission prompts, a physical mobile/laptop camera, Google OAuth
popup operation, production Supabase RLS, multi-process concurrency, or
production performance. Confirm all test limitations and current evidence in
`INTEGRATION_STATUS_REPORT.md`.

For an image smoke test, sign in, upload a JPG/PNG containing known supported
objects, and confirm the original and annotated images, total/class counts,
bounding-box labels, and confidence percentages. Repeat with a valid image
containing no model-supported objects, a corrupt image renamed `.jpg`, and an
unsupported file extension to confirm the respective empty state and clear
upload errors. Run the validation command above only after preparing a labeled
dataset; do not treat the per-detection confidence as validation accuracy.

For a hardware smoke test, sign in, start the camera, allow objects to be
detected, stop the stream, and verify the inline report, annotated proof
images, PDF/CSV downloads, a second independent session, and deletion of only
the first session. Restart Flask and confirm the remaining report and proof
images are still available.