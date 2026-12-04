# Build log

## Phase 5 CMS

- Started on `phase-5-cms` from synchronized `main` at `5a6307b` (includes the phase-4a merge).
- Baseline review: the app has a public static page and FastAPI routes, but no CMS/admin implementation. Existing PostgreSQL migrations cover leads and email logs.
- CMS work will be delivered in small slices with focused tests. The original public page is retained as the fallback during the template/data migration.
- Added content/media/audit models and an Alembic migration, plus validation, in-memory render/prompt caching, dynamic SEO routes, admin CRUD/auth/CSRF, upload processing and the seed CLI.
- Moved the original homepage into the fallback location and added an autoescaped Jinja2 public template that preserves the original body text and CSS class set when seeded.
- Added CMS operations guidance. Testing and external CI review remain in progress.
- Slice 1 committed as `2516969`: versioned content tables, media storage schema, admin audit log, CMS environment names and dependency pins.
- Slice 2 adds the server-rendered public view, dynamic sitemap/robots and media endpoints, signed admin session/CSRF protections, CRUD/upload handling, vendored htmx, and the seed command.
- Local verification: 44 tests passed and 1 PostgreSQL-only migration test skipped on Python 3.13; `pip-audit -r requirements.txt` found no known vulnerabilities. The full PostgreSQL migration check and full-history gitleaks check run in GitHub Actions.
- CI follow-up: fixed the original migration's duplicate PostgreSQL ENUM creation (manual type creation now disables SQLAlchemy's implicit duplicate DDL); schema and tests remain unchanged.
- CI follow-up: isolated the production-settings test from the temporary PostgreSQL environment variables injected by the CI service; its assertions are unchanged.
- Synced the CMS branch with the newly updated main branch, retaining the curated knowledge file and file-backed AI prompt while keeping CMS published-content prompting.
