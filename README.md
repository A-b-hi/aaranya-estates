# Aaranya Estates | EstateFlow

A fictional real-estate agency portfolio project demonstrating a responsive property website, a lead-management backend, and business workflow automation.

**Public demo:** [aaranya-estates.abhyudit001.workers.dev](https://aaranya-estates.abhyudit001.workers.dev)

The public demo is a static Cloudflare Workers deployment with simulated enquiries. It does not collect or forward visitor information. The separate local prototype implements actual test lead storage, administration and automation. All listings, agents and property imagery are fictional or AI-generated.

## What it demonstrates

- Responsive property listing, browsing, filtering and detail pages.
- Eight fictional properties with local imagery, four fictional agent profiles, and contact and viewing forms.
- FastAPI JSON API with Pydantic validation and SQLite lead storage.
- Private admin dashboard with password-based authentication, server-side sessions, CSRF checks and lead status updates.
- Persistent automation queue with bounded retries and a webhook secret.
- Local n8n workflow integrated with Google Sheets and Gmail for test notifications.

## Architecture

```text
Local website -> FastAPI -> SQLite (leads + automation queue)
                    |                  |
              Admin dashboard      Retry worker
                                       |
                                       v
                                      n8n
                                       |
                               Sheets + test emails

Public website -> Cloudflare Workers Static Assets
                  (form validation only, no lead submission)
```

## Local development (Windows PowerShell)

Run from the project root. Use the project's existing Python virtual environment and dependency lock/list if present.

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

For a fresh environment, create a virtual environment with `python -m venv .venv`, activate it, and install the project's verified `requirements.txt`. If a dependency file has not yet been generated, generate one from the known-working environment with `python -m pip freeze > requirements.txt` before sharing the repository.

Open:

- Website: http://127.0.0.1:8000/website
- Dashboard: http://127.0.0.1:8000/admin
- API health: http://127.0.0.1:8000/api/health
- n8n (local Docker container): http://localhost:5678

### Private configuration

Supply a local `backend/.env` with the following variable names and your own values, using the existing development setup:

- `APP_ENV=development`
- `ADMIN_USERNAME`
- `ADMIN_PASSWORD_HASH` (generated with the existing password hashing setup)
- `SESSION_SECRET` (new, cryptographically random value)
- `N8N_WEBHOOK_URL` (local workflow production webhook)
- `N8N_WEBHOOK_SECRET`

Never commit actual values, passwords, OAuth credentials, private workflow exports, or database files. Use a new local database with synthetic information only. Configure your own n8n credentials and workflow independently; the public demo has no integration credentials.

## Security and limitations

The local implementation includes input validation, parameterized database queries, a request size limit, per-process rate limiting, signed session cookies backed by stored sessions, CSRF checks, same-origin restrictions for browser writes, security headers, and a honeypot. These are targeted controls, not a comprehensive independent security audit. Automation retries may result in repeated notifications if a workflow partially succeeds.

The developer reported successful local functional tests and checks for unauthorized access, invalid input, oversized requests, cross-origin requests, CSRF and logged-out sessions. Public demo form validation was also verified by the developer. Full production hosting of the FastAPI backend, persistent database, spam prevention, credential rotation and privacy/retention policies are not part of the current deployment.

## Deployment

The public demo is hosted on Cloudflare as a static asset Worker. It uses a separate deployment package with local image assets and simulated forms. Never deploy the local backend's `.env`, SQLite database, admin interface or backup files in this public package.

## About

Aaranya Estates is a fictional demonstration by EstateFlow. It is not a real agency, and no real customer outcomes, transactions, listings or testimonials are claimed.
