# CMS operations

The public portfolio reads published content from PostgreSQL. Apply the schema and seed the current page from the repository root:

```powershell
$env:ENV = "production"
$env:DATABASE_URL = Read-Host "Render external database URL"
$env:IP_HASH_SECRET = Read-Host "Configured IP hash secret"
python -m alembic upgrade head
python -m app.cli seed-content
```

Run these commands from the owner's machine with the repository checkout containing the intended content. `seed-content` is idempotent and fills empty content tables; it does not overwrite existing entries. The Render database URL and IP hash key are read from the process environment and are not stored in the repository.

Set these Render environment variables before enabling the admin area:

- `ADMIN_USERNAME`
- `ADMIN_PASSWORD` (use a long unique password)
- `ADMIN_SESSION_SECRET` (at least 32 random bytes, encoded as text)
- `PUBLIC_BASE_URL` (canonical HTTPS site origin)
- `DATABASE_URL` and `IP_HASH_SECRET`

Generate a session secret locally with `python -c "import secrets; print(secrets.token_urlsafe(48))"` and enter it directly in the hosting dashboard. Do not save its output in this repository.

Analytics is optional. Set `ANALYTICS_SCRIPT_URL` and `ANALYTICS_WEBSITE_ID` together. `ANALYTICS_API_ORIGIN` is optional and contributes only to `connect-src`.
