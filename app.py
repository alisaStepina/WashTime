"""WashTime MVP — FastAPI + SQLite/PostgreSQL, with verified registration and transactional reservations.

Launch: uvicorn app:app --host 0.0.0.0 --port 8000
All dates and time slots are in Europe/Moscow, independent of browser timezone.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from database import PostgresConnection
from mailer import make_sender
from datetime import date, datetime, time, timedelta
from pathlib import Path
from dotenv import load_dotenv
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
MOSCOW = ZoneInfo("Europe/Moscow")
SLOT_MINUTES = 60
DAYS_AHEAD = 7
SESSION_SECONDS = 7 * 24 * 3600
SLOT_TIMES = tuple((datetime(2000, 1, 1, 8, 0) + timedelta(minutes=SLOT_MINUTES * i)).strftime("%H:%M") for i in range((23 - 8) * 60 // SLOT_MINUTES))
EMAIL_RE = re.compile(r"^[^\s@]{1,64}@[^\s@]{1,190}\.[^\s@]{2,}$")

DEFAULT_MACHINES = (
    ("A-01", "Общежитие №1", "Прачечная, 1 этаж", "Samsung EcoBubble", 7, "Работает"),
    ("A-02", "Общежитие №1", "Прачечная, 1 этаж", "LG Direct Drive", 8, "Работает"),
    ("A-03", "Общежитие №1", "Прачечная, 1 этаж", "Bosch Serie 6", 6, "Работает"),
    ("B-01", "Общежитие №2", "Бытовой блок, 2 этаж", "Haier I-Pro", 7, "Работает"),
    ("B-02", "Общежитие №2", "Бытовой блок, 2 этаж", "Beko SteamCure", 6, "Работает"),
)


class AuthPayload(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=200)


LEGAL_VERSION = "2026-11-28-v1"

class IssuePayload(BaseModel):
    reason: str = Field(pattern=r"^(start|fault|other)$")
    comment: str = Field(default="", max_length=1000)

class KeyPayload(BaseModel):
    building: str = Field(min_length=1, max_length=200)
    location: str = Field(pattern=r"^(concierge|laundry)$")

class DisputeStatusPayload(BaseModel):
    status: str = Field(pattern=r"^(pending|in_progress|resolved|rejected)$")

class MachineStatusPayload(BaseModel):
    status: str = Field(pattern=r"^(Работает|Не работает)$")

class RegisterPayload(AuthPayload):
    terms_accepted: bool = False
    privacy_accepted: bool = False
    legal_version: str = ""
    name: str = Field(min_length=2, max_length=70)


class VerifyPayload(BaseModel):
    token: str = Field(min_length=32, max_length=128)
    code: str = Field(min_length=6, max_length=6, pattern=r"^[0-9]{6}$")


class ResendPayload(BaseModel):
    token: str = Field(min_length=32, max_length=128)


class BookingPayload(BaseModel):
    machine_id: int
    start_at: str
    drying_requested: bool = False


def now_moscow() -> datetime:
    return datetime.now(MOSCOW)


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return f"pbkdf2_sha256$310000${salt.hex()}${digest.hex()}"


def password_verify(password: str, encoded: str) -> bool:
    try:
        algo, iterations, salt, expected = encoded.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(got, bytes.fromhex(expected))
    except (ValueError, TypeError):
        return False


def date_parse(raw: str) -> date:
    try:
        value = date.fromisoformat(raw)
    except (ValueError, TypeError):
        raise HTTPException(422, "Неверная дата.")
    today = now_moscow().date()
    if not today <= value < today + timedelta(days=DAYS_AHEAD):
        raise HTTPException(422, "Бронирование доступно только на ближайшие 7 дней.")
    return value


def slot_parse(raw: str) -> tuple[str, str]:
    try:
        start = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        raise HTTPException(422, "Неверное время бронирования.")
    if start.tzinfo is not None or start.strftime("%H:%M") not in SLOT_TIMES or start.second or start.microsecond:
        raise HTTPException(422, "Выберите слот из расписания.")
    date_parse(start.date().isoformat())
    if start.replace(tzinfo=MOSCOW) <= now_moscow():
        raise HTTPException(422, "Это время уже прошло. Выберите другой слот.")
    end = start + timedelta(minutes=SLOT_MINUTES)
    return start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")


def public_user(row: sqlite3.Row | None):
    return {"id": row["id"], "name": row["name"], "email": row["email"]} if row else None


class ManagedConnection(sqlite3.Connection):
    """Commit/rollback and close per-request connections deterministically."""
    def __exit__(self, exc_type, exc, traceback):
        try:
            return super().__exit__(exc_type, exc, traceback)
        finally:
            self.close()


def create_app(database_path: str | Path | None = None, *, email_sender=None, database_url=None) -> FastAPI:
    db_path = Path(database_path or os.getenv("WASHTIME_DB", ROOT / "data" / "washtime_v02.sqlite3"))
    pg_url = database_url or (os.getenv("DATABASE_URL") if database_path is None else None)
    if not pg_url:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    app = FastAPI(title="WashTime", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.database_path = db_path
    secure_cookies = os.getenv("WASHTIME_SECURE_COOKIES", "0") == "1"

    email_mode = os.getenv("WASHTIME_EMAIL_MODE", "disabled")
    if os.getenv("RENDER") and (not pg_url or not secure_cookies or email_mode not in ("brevo", "yandex")):
        raise RuntimeError("Production requires PostgreSQL, HTTPS cookies and configured email")
    send_email = email_sender or make_sender(email_mode, secure_cookies)
    otp_secret = os.getenv("WASHTIME_OTP_SECRET")
    if email_mode in ("brevo", "yandex") and (not otp_secret or len(otp_secret) < 32):
        raise RuntimeError("Set a strong WASHTIME_OTP_SECRET (32+ characters)")
    otp_key = otp_secret.encode() if otp_secret else secrets.token_bytes(32)

    admin_ids = {v.strip() for v in os.getenv("WASHTIME_ADMIN_IDS", "").split(",") if v.strip()}

    def is_admin(user):
        return bool(user and str(user["id"]) in admin_ids)

    def user_view(user):
        return {**public_user(user), "is_admin": is_admin(user)} if user else None

    def db_connect():
        if pg_url:
            return PostgresConnection(pg_url)
        db = sqlite3.connect(str(db_path), timeout=15, isolation_level=None, check_same_thread=False, factory=ManagedConnection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 15000")
        return db

    with db_connect() as db:
        if not pg_url:
            db.execute("PRAGMA journal_mode = WAL")
        else:
            db.execute("BEGIN IMMEDIATE")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS machines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                building TEXT NOT NULL,
                location TEXT NOT NULL,
                model TEXT NOT NULL,
                capacity_kg INTEGER NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                machine_id INTEGER NOT NULL REFERENCES machines(id),
                start_at TEXT NOT NULL,
                end_at TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('active', 'cancelled')),
                payment_status TEXT NOT NULL CHECK(payment_status IN ('test_paid')),
                created_at TEXT NOT NULL,
                cancelled_at TEXT,
                drying_requested INTEGER NOT NULL DEFAULT 0
            );
            CREATE UNIQUE INDEX IF NOT EXISTS bookings_one_active_slot
                ON bookings(machine_id, start_at) WHERE status = 'active';
            CREATE INDEX IF NOT EXISTS bookings_availability
                ON bookings(machine_id, status, start_at, end_at);
            CREATE INDEX IF NOT EXISTS bookings_by_user
                ON bookings(user_id, status, start_at);
            CREATE TABLE IF NOT EXISTS pending_registrations (
                email TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                password_hash TEXT NOT NULL, code_hash TEXT NOT NULL, expires_at TEXT NOT NULL,
                sent_at TEXT NOT NULL, attempts INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS email_sends (
                email TEXT NOT NULL, ip TEXT NOT NULL, sent_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS email_sends_email ON email_sends(email, sent_at);
            CREATE INDEX IF NOT EXISTS email_sends_ip ON email_sends(ip, sent_at);
            CREATE TABLE IF NOT EXISTS registration_consents (
                token_hash TEXT PRIMARY KEY, version TEXT NOT NULL, accepted_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_consents (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                version TEXT NOT NULL, accepted_at TEXT NOT NULL, PRIMARY KEY(user_id, version)
            );
            CREATE TABLE IF NOT EXISTS disputes (
                booking_id INTEGER PRIMARY KEY REFERENCES bookings(id), reason TEXT NOT NULL,
                comment TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
            );
            CREATE TABLE IF NOT EXISTS laundry_keys (
                building TEXT PRIMARY KEY,
                location TEXT NOT NULL CHECK(location IN ('unknown','concierge','laundry')),
                updated_at TEXT,
                updated_by INTEGER REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS login_attempts (
                email_key TEXT PRIMARY KEY,
                attempts INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)
        if pg_url:
            db.execute("ALTER TABLE bookings ADD COLUMN IF NOT EXISTS drying_requested INTEGER NOT NULL DEFAULT 0")
        elif not any(r['name'] == 'drying_requested' for r in db.execute('PRAGMA table_info(bookings)')):
            db.execute('ALTER TABLE bookings ADD COLUMN drying_requested INTEGER NOT NULL DEFAULT 0')
        db.executemany("INSERT INTO machines(code, building, location, model, capacity_kg, status) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(code) DO NOTHING", DEFAULT_MACHINES)
        db.executemany("INSERT INTO laundry_keys(building,location) VALUES (?, 'unknown') ON CONFLICT(building) DO NOTHING",
                       [(b,) for b in sorted({m[1] for m in DEFAULT_MACHINES})])
        if pg_url:
            db.execute("COMMIT")

    def auth_user(request: Request):
        token = request.cookies.get("wt_session")
        if not token:
            return None
        token_digest = hashlib.sha256(token.encode()).hexdigest()
        with db_connect() as db:
            return db.execute("""SELECT u.id,u.name,u.email FROM sessions s
                JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>?""",
                (token_digest, now_moscow().isoformat(timespec="seconds"))).fetchone()

    def must_user(request: Request):
        user = auth_user(request)
        if user is None:
            raise HTTPException(401, "Войдите в аккаунт, чтобы продолжить.")
        return user

    def must_admin(request: Request):
        user = must_user(request)
        if not is_admin(user):
            raise HTTPException(403, "Доступ только для администратора.")
        return user

    def check_csrf(request: Request):
        cookie = request.cookies.get("wt_csrf", "")
        header = request.headers.get("x-csrf-token", "")
        if not cookie or not header or not hmac.compare_digest(cookie, header):
            raise HTTPException(403, "Не удалось подтвердить запрос. Обновите страницу.")

    def set_session_cookie(response: JSONResponse, user_id: int):
        token = secrets.token_urlsafe(40)
        expiry = (now_moscow() + timedelta(seconds=SESSION_SECONDS)).isoformat(timespec="seconds")
        with db_connect() as db:
            db.execute("INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                       (hashlib.sha256(token.encode()).hexdigest(), user_id, expiry))
        response.set_cookie("wt_session", token, max_age=SESSION_SECONDS, httponly=True,
                            secure=secure_cookies, samesite="lax", path="/")
        return response

    def list_bookings(user_id: int):
        with db_connect() as db:
            rows = db.execute("""
                SELECT b.id, b.machine_id, b.start_at,b.end_at,b.status,b.payment_status,b.drying_requested,
                       m.code,m.model,m.building,m.location,d.status AS dispute_status
                FROM bookings b JOIN machines m ON m.id=b.machine_id LEFT JOIN disputes d ON d.booking_id=b.id
                WHERE b.user_id=? ORDER BY CASE WHEN b.status='active' AND b.end_at>? THEN 0 ELSE 1 END, b.start_at DESC LIMIT 60
            """, (user_id, now_moscow().replace(tzinfo=None).isoformat(timespec="seconds"))).fetchall()
        return [dict(row) for row in rows]

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; font-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)

    @app.get("/")
    def homepage():
        return FileResponse(ROOT / "static" / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/health")
    def health():
        with db_connect() as db:
            db.execute("SELECT 1").fetchone()
        return {"status": "ok", "service": "WashTime"}

    @app.get("/api/bootstrap")
    def bootstrap(request: Request):
        user = auth_user(request)
        now = now_moscow()
        with db_connect() as db:
            machines = [dict(m) for m in db.execute("SELECT * FROM machines ORDER BY code").fetchall()]
        csrf = request.cookies.get("wt_csrf") or secrets.token_urlsafe(32)
        response = JSONResponse({
            "user": user_view(user), "machines": machines,
            "bookings": list_bookings(user["id"]) if user else [],
            "today": now.date().isoformat(), "current_time": now.strftime("%H:%M"),
            "dates": [(now.date() + timedelta(days=i)).isoformat() for i in range(DAYS_AHEAD)],
            "slot_times": SLOT_TIMES, "slot_minutes": SLOT_MINUTES, "timezone": "Europe/Moscow",
            "laundry_keys": read_keys(), "csrf_token": csrf, "email_mode": email_mode, "legal_version": LEGAL_VERSION,
        })
        response.set_cookie("wt_csrf", csrf, httponly=True, secure=secure_cookies,
                            samesite="lax", max_age=SESSION_SECONDS, path="/")
        return response

    def digest_token(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def digest_code(token_hash, code):
        return hmac.new(otp_key, (token_hash + ':' + code).encode(), hashlib.sha256).hexdigest()

    def code_value():
        return f"{secrets.randbelow(1000000):06d}"

    def stamp(now):
        return now.isoformat(timespec="seconds")

    def check_send_limits(db, email, request, now, pending):
        ip = request.client.host if request.client else 'unknown'
        if pending and datetime.fromisoformat(pending['sent_at']) > now - timedelta(seconds=60):
            raise HTTPException(429, "Повторная отправка доступна через минуту.")
        cutoff = stamp(now - timedelta(hours=1))
        db.execute("DELETE FROM email_sends WHERE sent_at<=?", (cutoff,))
        if (db.execute("SELECT COUNT(*) AS n FROM email_sends WHERE email=?", (email,)).fetchone()['n'] >= 5 or
            db.execute("SELECT COUNT(*) AS n FROM email_sends WHERE ip=?", (ip,)).fetchone()['n'] >= 20):
            raise HTTPException(429, "Лимит писем исчерпан. Попробуйте позже.")
        db.execute("INSERT INTO email_sends(email,ip,sent_at) VALUES (?,?,?)", (email, ip, stamp(now)))

    def deliver(email, code):
        try:
            send_email(email, code)
        except Exception:
            # Never log the provider's response, keys or the verification code.
            raise HTTPException(503, "Не удалось отправить письмо. Попробуйте через минуту.")

    @app.post("/api/register")
    def register(request: Request, payload: RegisterPayload):
        check_csrf(request)
        if not (payload.terms_accepted and payload.privacy_accepted and payload.legal_version == LEGAL_VERSION):
            raise HTTPException(422, "Примите соглашение и отдельно подтвердите согласие на обработку данных.")
        email = payload.email.strip().lower()
        name = " ".join(payload.name.strip().split())
        if not EMAIL_RE.fullmatch(email):
            raise HTTPException(422, "Укажите корректную электронную почту.")
        if len(name) < 2:
            raise HTTPException(422, "Имя должно содержать минимум 2 символа.")
        if not 8 <= len(payload.password) <= 200:
            raise HTTPException(422, "Пароль должен содержать не менее 8 символов.")
        now = now_moscow()
        token = secrets.token_urlsafe(32)
        token_hash = digest_token(token)
        code = code_value()
        hashed = password_hash(payload.password)
        with db_connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
                    raise HTTPException(409, "Аккаунт с такой почтой уже существует.")
                pending = db.execute("SELECT * FROM pending_registrations WHERE email=?", (email,)).fetchone()
                check_send_limits(db, email, request, now, pending)
                db.execute("DELETE FROM pending_registrations WHERE expires_at<?", (stamp(now - timedelta(days=1)),))
                db.execute("""INSERT INTO pending_registrations(email,token_hash,name,password_hash,code_hash,expires_at,sent_at,attempts)
                    VALUES (?,?,?,?,?,?,?,0) ON CONFLICT(email) DO UPDATE SET token_hash=excluded.token_hash,
                    name=excluded.name,password_hash=excluded.password_hash,code_hash=excluded.code_hash,
                    expires_at=excluded.expires_at,sent_at=excluded.sent_at,attempts=0""",
                    (email,token_hash,name,hashed,digest_code(token_hash,code),stamp(now+timedelta(minutes=10)),stamp(now)))
                db.execute("DELETE FROM registration_consents WHERE token_hash NOT IN (SELECT token_hash FROM pending_registrations)")
                db.execute("INSERT INTO registration_consents VALUES (?,?,?)", (token_hash, LEGAL_VERSION, stamp(now)))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        deliver(email, code)
        return {"verification_required": True, "token": token, "resend_after": 60}

    @app.post("/api/register/resend")
    def resend_registration(request: Request, payload: ResendPayload):
        check_csrf(request)
        token_hash = digest_token(payload.token)
        now = now_moscow()
        code = code_value()
        with db_connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM pending_registrations WHERE token_hash=?", (token_hash,)).fetchone()
                if not row or datetime.fromisoformat(row['sent_at']) < now-timedelta(days=1):
                    raise HTTPException(404, "Начните регистрацию заново.")
                check_send_limits(db, row['email'], request, now, row)
                db.execute("UPDATE pending_registrations SET code_hash=?,expires_at=?,sent_at=?,attempts=0 WHERE token_hash=?",
                    (digest_code(token_hash,code),stamp(now+timedelta(minutes=10)),stamp(now),token_hash))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        deliver(row['email'], code)
        return {"ok": True, "resend_after": 60}

    @app.post("/api/register/verify")
    def verify_registration(request: Request, payload: VerifyPayload):
        check_csrf(request)
        token_hash = digest_token(payload.token)
        now = now_moscow()
        failure = None
        with db_connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM pending_registrations WHERE token_hash=?", (token_hash,)).fetchone()
                if not row:
                    failure = (404, "Начните регистрацию заново.")
                elif not db.execute('SELECT 1 FROM registration_consents WHERE token_hash=? AND version=?', (token_hash, LEGAL_VERSION)).fetchone():
                    failure = (409, 'Начните регистрацию заново и примите документы.')
                elif datetime.fromisoformat(row['expires_at']) <= now:
                    failure = (400, "Код просрочен. Запросите новый.")
                elif row['attempts'] >= 5:
                    failure = (429, "Слишком много попыток. Запросите новый код.")
                elif not hmac.compare_digest(row['code_hash'], digest_code(token_hash,payload.code)):
                    db.execute("UPDATE pending_registrations SET attempts=attempts+1 WHERE token_hash=?", (token_hash,))
                    failure = (400, "Неверный код.")
                else:
                    user_id = db.execute("INSERT INTO users(name,email,password_hash,created_at) VALUES (?,?,?,?) RETURNING id",
                        (row['name'],row['email'],row['password_hash'],stamp(now))).fetchone()['id']
                    db.execute("INSERT INTO user_consents SELECT ?,version,accepted_at FROM registration_consents WHERE token_hash=?", (user_id,token_hash))
                    db.execute("DELETE FROM registration_consents WHERE token_hash=?", (token_hash,))
                    db.execute("DELETE FROM pending_registrations WHERE token_hash=?", (token_hash,))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        if failure:
            raise HTTPException(*failure)
        return set_session_cookie(JSONResponse({"user":{"id":user_id,"name":row['name'],"email":row['email']}}), user_id)

    @app.post("/api/login")
    def login(request: Request, payload: AuthPayload):
        check_csrf(request)
        email = payload.email.strip().lower()
        if not EMAIL_RE.fullmatch(email):
            raise HTTPException(401, "Неверная почта или пароль.")
        key = hashlib.sha256(email.encode()).hexdigest()
        now = now_moscow()
        with db_connect() as db:
            attempt = db.execute("SELECT attempts, updated_at FROM login_attempts WHERE email_key=?", (key,)).fetchone()
            if attempt and datetime.fromisoformat(attempt["updated_at"]) > now - timedelta(minutes=10) and attempt["attempts"] >= 8:
                raise HTTPException(429, "Слишком много попыток. Попробуйте через 10 минут.")
            user = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            # Run the same hashing work if the account doesn't exist.
            valid = password_verify(payload.password, user["password_hash"] if user else DUMMY_HASH)
            if not user or not valid:
                number = attempt["attempts"] + 1 if attempt and datetime.fromisoformat(attempt["updated_at"]) > now - timedelta(minutes=10) else 1
                db.execute("INSERT INTO login_attempts(email_key, attempts, updated_at) VALUES (?, ?, ?) "
                           "ON CONFLICT(email_key) DO UPDATE SET attempts=excluded.attempts, updated_at=excluded.updated_at",
                           (key, number, now.isoformat(timespec="seconds")))
                raise HTTPException(401, "Неверная почта или пароль.")
            db.execute("DELETE FROM login_attempts WHERE email_key=?", (key,))
        return set_session_cookie(JSONResponse({"user": user_view(user)}), user["id"])

    @app.post("/api/logout")
    def logout(request: Request):
        check_csrf(request)
        token = request.cookies.get("wt_session", "")
        if token:
            with db_connect() as db:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
        response = JSONResponse({"ok": True})
        response.delete_cookie("wt_session", path="/")
        return response

    @app.get("/api/availability")
    def availability(request: Request, date: str):
        day = date_parse(date)
        user = auth_user(request)
        with db_connect() as db:
            machines = [dict(m) for m in db.execute("SELECT * FROM machines ORDER BY code")]
            rows = db.execute("""SELECT id,machine_id,start_at,end_at,user_id FROM bookings
                  WHERE status='active' AND start_at<? AND end_at>?""",
                  ((day + timedelta(days=1)).isoformat() + "T00:00:00", day.isoformat() + "T00:00:00")).fetchall()
        busy = {}
        for row in rows:
            busy.setdefault(row["machine_id"], []).append(row)
        current = now_moscow()
        answer = []
        for machine in machines:
            slots = []
            for hhmm in SLOT_TIMES:
                start = f"{day.isoformat()}T{hhmm}:00"
                end = (datetime.fromisoformat(start) + timedelta(minutes=SLOT_MINUTES)).isoformat(timespec="seconds")
                matching = next((r for r in busy.get(machine["id"], []) if r["start_at"] < end and r["end_at"] > start), None)
                past = datetime.fromisoformat(start).replace(tzinfo=MOSCOW) <= current
                status = "past" if past else ("unavailable" if machine["status"] != "Работает" else ("booked" if matching else "free"))
                slots.append({"start_at": start, "time": hhmm,
                              "status": status,
                              "mine": bool(matching and user and matching["user_id"] == user["id"])})
            answer.append({"machine_id": machine["id"], "slots": slots})
        return {"date": day.isoformat(), "availability": answer}

    @app.get("/api/reservations")
    def reservations(request: Request):
        user = must_user(request)
        return {"bookings": list_bookings(user["id"])}

    @app.post("/api/reservations", status_code=201)
    def reserve(request: Request, payload: BookingPayload):
        check_csrf(request)
        user = must_user(request)
        start, end = slot_parse(payload.start_at)
        with db_connect() as db:
            # Serializes competing writers *before* checking overlapping bookings.
            # A second request must wait for the first transaction to finish.
            try:
                db.execute("BEGIN IMMEDIATE")
                machine = db.execute("SELECT * FROM machines WHERE id=?", (payload.machine_id,)).fetchone()
                if not machine or machine["status"] != "Работает":
                    db.execute("ROLLBACK")
                    raise HTTPException(404, "Машина недоступна.")
                cutoff = now_moscow().replace(tzinfo=None).isoformat(timespec="seconds")
                active = db.execute("SELECT machine_id FROM bookings WHERE user_id=? AND status='active' AND end_at>?", (user['id'], cutoff)).fetchall()
                if len(active) >= 2:
                    db.execute("ROLLBACK")
                    raise HTTPException(409, "У вас уже две активные брони. Отмените одну или дождитесь окончания стирки.")
                if any(r['machine_id'] == payload.machine_id for r in active):
                    db.execute("ROLLBACK")
                    raise HTTPException(409, "У вас уже есть активная бронь этой машинки. Выберите другую.")
                occupied = db.execute("""
                    SELECT 1 FROM bookings
                    WHERE machine_id=? AND status='active' AND start_at<? AND end_at>? LIMIT 1
                """, (payload.machine_id, end, start)).fetchone()
                if occupied:
                    db.execute("ROLLBACK")
                    raise HTTPException(409, "Этот слот уже занят. Выберите другое время.")
                cursor = db.execute("""
                    INSERT INTO bookings(user_id,machine_id,start_at,end_at,status,payment_status,created_at,drying_requested)
                    VALUES (?, ?, ?, ?, 'active', 'test_paid', ?, ?) RETURNING id
                """, (user["id"], payload.machine_id, start, end, now_moscow().isoformat(timespec="seconds"), int(payload.drying_requested)))
                booking_id = cursor.fetchone()['id']
                db.execute("COMMIT")
            except sqlite3.IntegrityError:
                db.execute("ROLLBACK")
                raise HTTPException(409, "Этот слот только что заняли. Выберите другой.")
            except sqlite3.OperationalError:
                db.execute("ROLLBACK")
                raise HTTPException(503, "Сервис временно занят, повторите попытку.")
        return {"id": booking_id, "machine_id": payload.machine_id,
                "start_at": start, "end_at": end, "status": "active", "payment_status": "test_paid", "drying_requested": payload.drying_requested}

    @app.delete("/api/reservations/{booking_id}")
    def cancel(request: Request, booking_id: int):
        check_csrf(request)
        user = must_user(request)
        with db_connect() as db:
            db.execute("BEGIN IMMEDIATE")
            booking = db.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
            if not booking or booking["user_id"] != user["id"]:
                db.execute("ROLLBACK")
                raise HTTPException(404, "Бронирование не найдено.")
            if booking["status"] != "active":
                db.execute("ROLLBACK")
                raise HTTPException(409, "Бронирование уже отменено.")
            if datetime.fromisoformat(booking["start_at"]).replace(tzinfo=MOSCOW) <= now_moscow():
                db.execute("ROLLBACK")
                raise HTTPException(409, "Начавшуюся стирку нельзя отменить.")
            db.execute("UPDATE bookings SET status='cancelled', cancelled_at=? WHERE id=?",
                       (now_moscow().isoformat(timespec="seconds"), booking_id))
            db.execute("COMMIT")
        return {"ok": True, "id": booking_id}

    @app.post("/api/reservations/{booking_id}/dispute", status_code=201)
    def dispute(request: Request, booking_id: int, payload: IssuePayload):
        check_csrf(request)
        user = must_user(request)
        with db_connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                b = db.execute("SELECT * FROM bookings WHERE id=? AND user_id=?", (booking_id,user['id'])).fetchone()
                now = now_moscow().replace(tzinfo=None).isoformat(timespec="seconds")
                if not b:
                    raise HTTPException(404, "Бронь не найдена.")
                if b['status'] != 'active' or not b['start_at'] <= now < b['end_at']:
                    raise HTTPException(409, "Обращение доступно во время стирки.")
                if db.execute("SELECT 1 FROM disputes WHERE booking_id=?", (booking_id,)).fetchone():
                    raise HTTPException(409, "Обращение уже отправлено.")
                db.execute("INSERT INTO disputes(booking_id,reason,comment,created_at) VALUES (?,?,?,?)", (booking_id,payload.reason,payload.comment.strip(),now))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        return {"status":"pending", "payment":"test_only"}

    def read_keys():
        with db_connect() as db:
            return [dict(r) for r in db.execute("SELECT building,location,updated_at FROM laundry_keys ORDER BY building")]

    @app.get("/api/keys")
    def keys():
        return {"laundry_keys": read_keys()}

    @app.put("/api/admin/keys")
    def update_key(request: Request, payload: KeyPayload):
        check_csrf(request)
        user = must_admin(request)
        with db_connect() as db:
            row = db.execute("UPDATE laundry_keys SET location=?,updated_at=?,updated_by=? WHERE building=? RETURNING building",
                             (payload.location, now_moscow().isoformat(timespec="seconds"), user['id'], payload.building)).fetchone()
            if not row:
                raise HTTPException(404, "Постирочная не найдена.")
        return {"laundry_keys": read_keys()}

    @app.get("/api/admin/disputes")
    def admin_disputes(request: Request):
        must_admin(request)
        with db_connect() as db:
            rows = db.execute("""SELECT d.*, b.machine_id, b.start_at, b.user_id, m.code, m.building,
                u.name AS user_name FROM disputes d JOIN bookings b ON b.id=d.booking_id
                JOIN machines m ON m.id=b.machine_id JOIN users u ON u.id=b.user_id
                ORDER BY CASE d.status WHEN 'pending' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END,
                d.created_at DESC""").fetchall()
        return {"disputes": [dict(r) for r in rows]}

    @app.patch("/api/admin/disputes/{booking_id}")
    def update_dispute(request: Request, booking_id: int, payload: DisputeStatusPayload):
        check_csrf(request)
        must_admin(request)
        with db_connect() as db:
            row = db.execute("UPDATE disputes SET status=? WHERE booking_id=? RETURNING booking_id",
                             (payload.status, booking_id)).fetchone()
            if not row:
                raise HTTPException(404, "Обращение не найдено.")
        return {"status": payload.status}

    @app.patch("/api/admin/machines/{machine_id}")
    def update_machine(request: Request, machine_id: int, payload: MachineStatusPayload):
        check_csrf(request)
        must_admin(request)
        with db_connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("UPDATE machines SET status=? WHERE id=? RETURNING id", (payload.status, machine_id)).fetchone()
                if not row:
                    raise HTTPException(404, "Машина не найдена.")
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        return {"status": payload.status}

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app


# Precompute a dummy hash to avoid skipping password hashing for unknown users.
DUMMY_HASH = password_hash("not-a-real-registered-password")
app = create_app()
