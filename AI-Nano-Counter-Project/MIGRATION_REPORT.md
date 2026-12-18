# AI Nano Counter - Supabase Migration Report

## Migration status

- This report names backup files with a `2026-12-11` timestamp. On 2026-12-14, read-only metadata checks confirmed both named files exist: `database/app.db.pre-supabase-backup-20261211-090618.bak` (1,036,288 bytes) and `analytics.db.pre-supabase-backup-20261211-090618.bak` (24,576 bytes). Their contents, integrity, media coverage, and restorability were not tested. No database or backup file was opened or modified for this check; Phase 4 itself did not create or restore backups.
- A separate disposable restore exercise used synthetic app/analytics SQLite databases and temporary media. Restored DB integrity checks returned `ok`, foreign-key checks returned zero errors, synthetic report/count and analytics rows survived, and the media hash matched. This did not open, validate, or restore either named backup, and it does not establish recovery readiness for existing data.
- Existing routes, Firebase Google authentication, YOLO11L inference, live camera, dashboard, profile, report download, and deletion behavior are preserved.
- Current configuration remains `STORAGE_MODE=local`. Supabase is intentionally not enabled or contacted in the Phase 4 audit.
- Prior live integration results are historical evidence only; live schema/RLS state was not re-queried for this phase. Do not treat repository SQL as proof of the current remote schema.
- This report is preparation only. Do not apply migrations or use cloud settings without a separate approved deployment and backup plan.

## Changed migration files

- `.env.example`
- `config/database.py`
- `config/storage.py`
- `database/schema.sql`
- `database/migrations/001_initial_supabase.sql`
- `database/migrations/002_expired_report_cleanup.sql`
- `database/migrations/003_sqlite_preservation_export.py`
- `database/migrations/004_firebase_rls_hardening.sql`
- `database/migrations/005_firebase_third_party_issuer_hardening.sql`
- `database/migrations/006_camera_report_sequence_hardening.sql`
- `services/storage_service.py`
- `services/detection_service.py`
- `services/report_service.py`
- `tests/test_database.py`
- `tests/test_storage.py`
- `app.py`
- `requirements.txt`
- `README.md`

## Database schema

The normalized schema includes `profiles`, `image_uploads`, `detection_results`, `image_detection_counts`, `camera_sessions`, `camera_detection_records`, `camera_proof_files`, `reports`, and the internal `camera_report_sequence`. Foreign keys preserve ownership relationships and cascade user/session deletion. User-owned rows use JWT-subject ownership policies; storage policies scope object paths to the authenticated subject. Static review found that the internal report counter was included in a broad authenticated table grant but had no RLS. The canonical schema and additive migration `006_camera_report_sequence_hardening.sql` now enable RLS and revoke direct access. This migration was not applied remotely.

## Security audit

- Application code is designed to load `SUPABASE_SERVICE_ROLE_KEY`, `DATABASE_URL`, Firebase private-key material, and the Flask secret from server-side environment/configuration, not frontend assets. However, Git history contains prior `.env` and Firebase Admin credential paths; any real values in those commits must be treated as exposed and rotated.
- The service-role key is never rendered into templates or JavaScript.
- Storage uploads are MIME, extension, decoded-image, and size validated.
- Upload limit: configurable through `MAX_UPLOAD_BYTES`, default 10 MB.
- Signed URLs expire after `SIGNED_URL_SECONDS`, default 900 seconds.
- Private storage buckets are created by the schema and set to `public=false`.
- Cloud uploads are cleaned if database or follow-on upload operations fail.
- Backend routes verify the Firebase session owner before report/session deletion or signed URL generation.
- The SQL migration uses parameterized application SQL and PostgreSQL foreign-key constraints.
- `.env` and service-account files must remain ignored. Credentials that were committed historically require provider-confirmed revocation/rotation, regardless of current ignore rules.

## Historical test results

The previous report recorded:

```text
69 passed in 12.19s
```

This is a historical result, not a Phase 5 test run. The result was not repeated for Phase 5; current validation results are recorded in `INTEGRATION_STATUS_REPORT.md`.

## Future migration procedure (not executed)

No steps below are authorized by this audit. Before any future migration, obtain owner approval, snapshot and verify a restorable backup, apply the schema to a disposable project first, inspect actual remote policies/grants/buckets, and run cross-user tests. Apply the canonical schema and numbered migrations only under a reviewed change plan. Do not set `STORAGE_MODE=supabase` until a separate cloud migration is approved and verified.

## Repository handling

No commit, push, deployment, secret rotation, or remote schema change was performed. Keep `.env`, service-account files, and secret values in the provider secret manager only.
