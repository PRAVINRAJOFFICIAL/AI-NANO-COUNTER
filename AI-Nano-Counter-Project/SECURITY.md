# Security Policy

## Reporting

Do not publish Supabase service-role keys, PostgreSQL passwords, Firebase private keys, OAuth client secrets, or session tokens in issues or pull requests. Report suspected credential exposure privately to the repository owner.

## Secret handling

- Copy `.env.example` to `.env` and populate production secrets locally or in a hosting-provider secret manager.
- Never expose `SUPABASE_SERVICE_ROLE_KEY`, `DATABASE_URL`, Firebase Admin private-key material, or `SECRET_KEY` to frontend JavaScript.
- Supabase public configuration may be used only for the publishable/anon key and project URL.
- Keep `FLASK_DEBUG=false` and set `SESSION_COOKIE_SECURE=true` behind HTTPS in production; the example's `false` cookie setting is for local HTTP only.
- Rotate any credential that has been committed to Git, shared in logs, or used in an exposed client.
- Git history contains historical `.env` and Firebase Admin credential paths. Provider-side revocation/replacement status is currently unconfirmed because historical audit notes conflict; verify key IDs and status directly with the provider before any release. Do not include credential values in audit records.
- A local `pip-audit --local` run on 2026-12-14 reported 94 advisory entries across seven packages and could not audit the installed CPU Torch/Torchvision versions. Treat this as a dependency release blocker, not proof about a production lock; see `INTEGRATION_STATUS_REPORT.md` for exact versions and scope.
- Private uploads, database backups, virtual environments, cache directories, and service-account JSON files must remain out of Git.
- Serve local image files and camera proofs only through authenticated routes; do not expose their storage directories as public static content.

## Incident response

1. Revoke and rotate the affected credential.
2. Remove the secret from code and configuration.
3. Purge the secret from Git history when confirmed exposed.
4. Review Supabase, Firebase, database, and provider audit logs.
5. Preserve existing user data and backups during remediation.
