import httpx
import logging
import os
import json
import secrets
import asyncio
import hashlib
import time
from urllib.parse import urlsplit
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.exceptions import RequestValidationError
from dotenv import load_dotenv
from pwdlib import PasswordHash
from starlette.middleware.sessions import SessionMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from fastapi import Request
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from fastapi.responses import FileResponse
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, EmailStr, Field, ConfigDict
from typing import Literal
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from contextlib import asynccontextmanager, suppress
from uuid import uuid4
import sqlite3
import re

load_dotenv(Path(__file__).parent / ".env")

ADMIN_USERNAME = os.environ["ADMIN_USERNAME"]
ADMIN_PASSWORD_HASH = os.environ["ADMIN_PASSWORD_HASH"]
SESSION_SECRET = os.environ["SESSION_SECRET"]

IS_PRODUCTION = os.getenv("APP_ENV") == "production"
N8N_WEBHOOK_URL = os.getenv("N8N_WEBHOOK_URL", "")
N8N_WEBHOOK_SECRET = os.getenv("N8N_WEBHOOK_SECRET", "")

PUBLIC_ORIGIN = os.getenv("PUBLIC_ORIGIN", "").rstrip("/")
ALLOWED_ORIGINS = {"http://127.0.0.1:8000", "http://localhost:8000"}
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
if IS_PRODUCTION:
    origin = urlsplit(PUBLIC_ORIGIN)
    if (origin.scheme != "https" or not origin.hostname or origin.username
            or origin.password or origin.path or origin.query or origin.fragment
            or len(SESSION_SECRET) < 32):
        raise RuntimeError("Production requires a valid HTTPS PUBLIC_ORIGIN and a strong SESSION_SECRET")
    ALLOWED_ORIGINS = {PUBLIC_ORIGIN}
    ALLOWED_HOSTS = [origin.hostname]

# Public lead capture stays off in production until abuse protection is configured.
PUBLIC_LEADS_ENABLED = not IS_PRODUCTION
SESSION_MAX_AGE = 3600
SESSION_IDLE_AGE = 1800

logger = logging.getLogger("aaranya.automation")

password_hasher = PasswordHash.recommended()
@asynccontextmanager
async def lifespan(app: FastAPI):
    worker = asyncio.create_task(automation_worker())

    try:
        yield
    finally:
        worker.cancel()

        with suppress(asyncio.CancelledError):
            await worker


app = FastAPI(
    title="Aaranya Estates API",
    description="Developed by EstateFlow",
    version="1.3.0",
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
    lifespan=lifespan
)
limiter = Limiter(key_func=get_remote_address)

app.state.limiter = limiter

app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie="aaranya_admin",
    max_age=SESSION_MAX_AGE,
    same_site="strict",
    https_only=IS_PRODUCTION
)

app.add_exception_handler(
    RateLimitExceeded,
    _rate_limit_exceeded_handler
)

DB_PATH = Path(__file__).parent / "leads.db"

PROPERTY_IDS = {
    "AE-1001", "AE-1002", "AE-1003", "AE-1004",
    "AE-2001", "AE-2002", "AE-3001", "AE-3002"
}


def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS leads (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT NOT NULL,
                message TEXT,
                enquiry_type TEXT NOT NULL,
                property_id TEXT,
                viewing_date TEXT,
                consent INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT DEFAULT 'new'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS automation_queue (
                lead_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                next_attempt_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (lead_id) REFERENCES leads(id)
            )
        """)


        conn.execute("""
            CREATE TABLE IF NOT EXISTS admin_sessions (
                sid_hash TEXT PRIMARY KEY,
                csrf_token TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                last_seen INTEGER NOT NULL
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS automation_queue_due
            ON automation_queue (status, next_attempt_at)
        """)


init_db()


class Lead(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True
    )

    name: str = Field(min_length=2, max_length=80)
    email: EmailStr = Field(max_length=120)
    phone: str = Field(min_length=10, max_length=16)
    message: str = Field(default="", max_length=600)
    enquiry_type: Literal["general", "property", "viewing"]
    property_id: str | None = Field(default=None, max_length=20)
    viewing_date: date | None = None
    consent: Literal[True]
    website: str = Field(default="", max_length=200)


@app.get("/")
def root():
    return {
        "project": "Aaranya Estates",
        "developer": "EstateFlow",
        "status": "online"
    }


@app.get("/api/health")
def health_check():
    return {"status": "healthy"}

MAX_AUTOMATION_ATTEMPTS = 5
RETRY_DELAYS = [15, 30, 60, 120]


def claim_automation_job():
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    lease = (now + timedelta(seconds=180)).isoformat()
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            UPDATE automation_queue
            SET status='failed', last_error='Attempt limit reached',
                next_attempt_at=NULL, updated_at=?
            WHERE attempts >= ?
            AND status IN ('pending','retry','processing')
            AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
        """, (now_iso, MAX_AUTOMATION_ATTEMPTS, now_iso))
        job = conn.execute("""
            SELECT * FROM automation_queue
            WHERE status IN ('pending','retry','processing')
              AND attempts < ?
              AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
            ORDER BY created_at ASC LIMIT 1
        """, (MAX_AUTOMATION_ATTEMPTS, now_iso)).fetchone()
        if job is None:
            return None
        conn.execute("""
            UPDATE automation_queue SET status='processing', attempts=attempts+1,
                next_attempt_at=?, updated_at=? WHERE lead_id=?
        """, (lease, now_iso, job["lead_id"]))
        return dict(job)


async def process_automation_queue():
    if not N8N_WEBHOOK_URL or not N8N_WEBHOOK_SECRET:
        return
    job = await asyncio.to_thread(claim_automation_job)
    if job is None:
        return
    lead_id = job["lead_id"]
    attempts = job["attempts"] + 1
    try:
        async with httpx.AsyncClient(timeout=90.0, follow_redirects=False,
                                     trust_env=False) as client:
            response = await asyncio.wait_for(client.post(
                N8N_WEBHOOK_URL,
                json=json.loads(job["payload"]),
                headers={"X-Webhook-Secret": N8N_WEBHOOK_SECRET}
            ), timeout=100)
            response.raise_for_status()
        status, last_error, next_attempt = "delivered", None, None
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        last_error = type(exc).__name__
        if attempts >= MAX_AUTOMATION_ATTEMPTS:
            status, next_attempt = "failed", None
        else:
            status = "retry"
            next_attempt = (
                datetime.now(timezone.utc)
                + timedelta(seconds=RETRY_DELAYS[attempts - 1])
            ).isoformat()

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            UPDATE automation_queue
            SET status=?, last_error=?, next_attempt_at=?, updated_at=?
            WHERE lead_id=? AND status='processing' AND attempts=?
        """, (status, last_error, next_attempt,
              datetime.now(timezone.utc).isoformat(), lead_id, attempts))
    logger.info("Automation job %s: %s (attempt %s)", lead_id, status, attempts)


async def automation_worker():
    while True:
        try:
            await process_automation_queue()
        except Exception as exc:
            logger.error(
                "Automation worker error: %s",
                type(exc).__name__
            )

        await asyncio.sleep(5)

@app.post("/api/leads", status_code=201)
@limiter.limit("5/minute")
def create_lead(
    request: Request,
    lead: Lead
):

    if not PUBLIC_LEADS_ENABLED:
        raise HTTPException(503, "Public enquiries are disabled in this deployment")
    if lead.website:
        raise HTTPException(
            status_code=400,
            detail="Invalid submission"
        )

    phone = re.sub(r"[\s-]", "", lead.phone)

    if not re.fullmatch(r"(?:\+91)?[6-9]\d{9}", phone):
        raise HTTPException(422, "Invalid Indian mobile number")

    if lead.enquiry_type in ("property", "viewing"):
        if lead.property_id not in PROPERTY_IDS:
            raise HTTPException(422, "Invalid property ID")

    if lead.enquiry_type == "general" and lead.property_id:
        raise HTTPException(422, "Unexpected property ID")

    if lead.enquiry_type == "viewing":
        if not lead.viewing_date:
            raise HTTPException(422, "Viewing date is required")

        if lead.viewing_date < date.today():
            raise HTTPException(422, "Viewing date cannot be in the past")

    elif lead.viewing_date is not None:
        raise HTTPException(422, "Unexpected viewing date")

    lead_id = "AE-L-" + uuid4().hex.upper()
    created_at = datetime.now(timezone.utc).isoformat()

    payload = {
        "lead_id": lead_id,
        "created_at": created_at,
        "name": lead.name,
        "email": str(lead.email),
        "phone": phone,
        "enquiry_type": lead.enquiry_type,
        "property_id": lead.property_id,
        "viewing_date": (
            str(lead.viewing_date)
            if lead.viewing_date else None
        ),
        "message": lead.message,
        "status": "new"
    }

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            INSERT INTO leads (
                id, name, email, phone, message,
                enquiry_type, property_id, viewing_date,
                consent, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            lead_id,
            lead.name,
            lead.email,
            phone,
            lead.message,
            lead.enquiry_type,
            lead.property_id,
            payload["viewing_date"],
            int(lead.consent),
            created_at
        ))

        conn.execute("""
            INSERT INTO automation_queue (
                lead_id, payload, status, attempts,
                next_attempt_at, created_at, updated_at
            )
            VALUES (?, ?, 'pending', 0, ?, ?, ?)
        """, (
            lead_id,
            json.dumps(payload),
            created_at,
            created_at,
            created_at
        ))

    return {
        "success": True,
        "lead_id": lead_id,
        "message": "Your enquiry has been received."
    }
SITE_DIR = Path(__file__).parent.parent / "site-v6"

app.mount(
    "/site-v6",
    StaticFiles(directory=SITE_DIR),
    name="site-v6"
)

@app.get("/website", include_in_schema=False)
def website():
    return FileResponse(
        SITE_DIR / "index.html",
        media_type="text/html"
    )
class RequestGuard:
    """Bound API request bodies and reject cross-origin browser writes."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]
        if not path.startswith("/api/") or method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)

        async def reject(status, detail):
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)

        origin = headers.get("origin")
        if origin is not None and origin not in ALLOWED_ORIGINS:
            return await reject(403, "Origin not allowed")
        if headers.get("sec-fetch-site") == "cross-site":
            return await reject(403, "Cross-site request rejected")
        if headers.get("content-encoding", "identity").lower() != "identity":
            return await reject(415, "Unsupported content encoding")
        length = headers.get("content-length")
        if length is not None:
            if not length.isascii() or not length.isdigit() or len(length) > 12:
                return await reject(400, "Invalid content length")
            if int(length) > 16384:
                return await reject(413, "Request body too large")

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > 16384:
                return await reject(413, "Request body too large")
            if not message.get("more_body", False):
                break
        if body and headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return await reject(415, "JSON content required")
        consumed = False

        async def replay():
            nonlocal consumed
            if not consumed:
                consumed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        async def protected_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
                headers["X-Robots-Tag"] = "noindex, nofollow"
                headers["Content-Security-Policy"] = (
                    "default-src 'self'; script-src 'self'; "
                    "style-src 'self' https://fonts.googleapis.com; "
                    "font-src 'self' https://fonts.gstatic.com; "
                    "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
                    "base-uri 'self'; frame-ancestors 'none'; form-action 'self';"
                )
                if scope["path"].startswith("/api/") or scope["path"] in {"/admin", "/admin/"}:
                    headers["Cache-Control"] = "no-store"
                if IS_PRODUCTION:
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)
        return await self.app(scope, receive, protected_send)


app.add_middleware(RequestGuard)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
app.add_middleware(SecurityHeaders)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # Never echo submitted values (including credentials) in validation errors.
    return JSONResponse({"detail": "Invalid or missing request fields"}, status_code=422)


class AdminLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


def session_hash(request: Request):
    sid = request.session.get("sid")
    if not isinstance(sid, str) or len(sid) != 64:
        return None
    return hashlib.sha256(sid.encode()).hexdigest()


def require_admin(request: Request):
    key = session_hash(request)
    now = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("""
            SELECT * FROM admin_sessions WHERE sid_hash=?
            AND expires_at>? AND last_seen>?
        """, (key, now, now - SESSION_IDLE_AGE)).fetchone()
        if row is not None:
            conn.execute("UPDATE admin_sessions SET last_seen=? WHERE sid_hash=?", (now, key))
    if row is None:
        request.session.clear()
        raise HTTPException(401, "Authentication required")
    return row["csrf_token"]


def require_csrf(request: Request, expected: str):
    received = request.headers.get("X-CSRF-Token", "")
    if not secrets.compare_digest(expected.encode(), received.encode()):
        raise HTTPException(403, "Invalid CSRF token")


@app.post("/api/admin/login")
@limiter.limit("5/minute")
def admin_login(request: Request, credentials: AdminLogin):

    try:
        password_valid = password_hasher.verify(credentials.password, ADMIN_PASSWORD_HASH)
    except Exception:
        logger.error("Admin password verification failed")
        raise HTTPException(503, "Authentication temporarily unavailable")

    username_valid = secrets.compare_digest(
        credentials.username.encode(),
        ADMIN_USERNAME.encode()
    )

    if not username_valid or not password_valid:
        raise HTTPException(401, "Invalid credentials")

    old_key = session_hash(request)
    sid = secrets.token_hex(32)
    csrf = secrets.token_hex(32)
    key = hashlib.sha256(sid.encode()).hexdigest()
    now = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM admin_sessions WHERE expires_at<=? OR last_seen<=?",
                     (now, now - SESSION_IDLE_AGE))
        conn.execute("DELETE FROM admin_sessions WHERE sid_hash=?", (old_key,))
        conn.execute("INSERT INTO admin_sessions VALUES (?, ?, ?, ?)",
                     (key, csrf, now + SESSION_MAX_AGE, now))
    request.session.clear()
    request.session["sid"] = sid
    return {"success": True, "csrf_token": csrf}


@app.get("/api/admin/session")
def admin_session(request: Request):
    csrf = require_admin(request)
    return {"authenticated": True, "username": ADMIN_USERNAME, "csrf_token": csrf}


@app.post("/api/admin/logout")
def admin_logout(request: Request):
    csrf = require_admin(request)
    require_csrf(request, csrf)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM admin_sessions WHERE sid_hash=?", (session_hash(request),))
    request.session.clear()
    return {"success": True}


@app.get("/api/admin/leads")
def admin_leads(request: Request):
    require_admin(request)

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT * FROM leads
            ORDER BY created_at DESC
            LIMIT 500
        """).fetchall()

    return {
        "leads": [dict(row) for row in rows]
    }


class LeadStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "new",
        "contacted",
        "qualified",
        "converted",
        "closed"
    ]


@app.patch("/api/admin/leads/{lead_id}")
def update_lead_status(
    request: Request,
    lead_id: str,
    update: LeadStatusUpdate
):
    csrf = require_admin(request)
    require_csrf(request, csrf)

    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            "UPDATE leads SET status = ? WHERE id = ?",
            (update.status, lead_id)
        )

        if cursor.rowcount == 0:
            raise HTTPException(404, "Lead not found")

    return {"success": True}

ADMIN_DIR = Path(__file__).parent / "admin"

app.mount(
    "/admin-assets",
    StaticFiles(directory=ADMIN_DIR),
    name="admin-assets"
)


@app.get("/admin", include_in_schema=False)
def admin_dashboard():
    return FileResponse(
        ADMIN_DIR / "index.html",
        media_type="text/html",
        headers={"Cache-Control": "no-store"}
    )