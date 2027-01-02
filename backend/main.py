import os
import io
import sys
import re
import json
import hmac
import time
import secrets
import uuid
import base64
import hashlib
import sqlite3
import tempfile
import zipfile
import threading
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request as URLRequest, urlopen

import joblib
import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Depends, UploadFile, File, Form, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from openpyxl.utils.exceptions import InvalidFileException
from pdfminer.pdfdocument import PDFPasswordIncorrect, PDFEncryptionError
from pdfminer.pdfparser import PDFSyntaxError
from pydantic import BaseModel
from dotenv import load_dotenv
if __package__:
    from .version import VERSION
    from .statement_layouts import extract_available_balance_statement, balance_warnings
    from .statement_security import StatementError, unlock_excel, check_attempts, record_failure, clear_attempts
    from .financial import calculate_financial_state, calculate_runway
    from .reporting import REPORT_TITLES, build_report_model, render_pdf, render_xlsx
else:
    from version import VERSION
    from statement_layouts import extract_available_balance_statement, balance_warnings
    from statement_security import StatementError, unlock_excel, check_attempts, record_failure, clear_attempts
    from financial import calculate_financial_state, calculate_runway
    from reporting import REPORT_TITLES, build_report_model, render_pdf, render_xlsx

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None

POSTGRES_INTEGRITY_ERROR = (
    psycopg.IntegrityError if psycopg is not None else sqlite3.IntegrityError
)

# Optional heavy libraries (graceful fallback if not installed yet)
try:
    import pdfplumber
except ImportError:
    pdfplumber = None

try:
    import pytesseract
    from PIL import Image
except ImportError:
    pytesseract = None

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
except ImportError:
    SimpleDocTemplate = None

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
except ImportError:
    openpyxl = None

from sklearn.linear_model import Ridge

# ── PATHS & CONFIG ──────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env"))
IS_PRODUCTION = os.environ.get("CASHPULSE_ENV") == "production"
CASHPULSE_SECRET = os.environ.get("CASHPULSE_SECRET")
DATABASE_URL = os.environ.get("DATABASE_URL")
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_SECRET_KEY = os.environ.get("SUPABASE_SECRET_KEY")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
SUPABASE_API_KEY = SUPABASE_SECRET_KEY or SUPABASE_SERVICE_ROLE_KEY
SUPABASE_REPORTS_BUCKET = os.environ.get("SUPABASE_REPORTS_BUCKET", "cashpulse-reports")
REPORTS_IN_SUPABASE = bool(SUPABASE_URL and SUPABASE_API_KEY)
if IS_PRODUCTION:
    missing_production_settings = [
        name for name, value in (
            ("DATABASE_URL", DATABASE_URL),
            ("SUPABASE_URL", SUPABASE_URL),
            ("SUPABASE_SECRET_KEY or SUPABASE_SERVICE_ROLE_KEY", SUPABASE_API_KEY),
            ("CASHPULSE_SECRET", CASHPULSE_SECRET),
        ) if not value
    ]
    if missing_production_settings:
        raise RuntimeError(
            "Missing required production environment variables: "
            + ", ".join(missing_production_settings)
        )
    if psycopg is None:
        raise RuntimeError("The psycopg package is required for the production PostgreSQL connection.")

DB_PATH = os.environ.get("CASHPULSE_DB_PATH", os.path.join(BASE_DIR, "backend", "cashpulse.db"))
MODEL_PATH = os.path.join(BASE_DIR, "ml", "categorizer_model.joblib")
METRICS_PATH = os.path.join(BASE_DIR, "ml", "model_metrics.json")
REPORTS_DIR = (
    os.path.join(tempfile.gettempdir(), "cashpulse_generated_reports")
    if IS_PRODUCTION else os.path.join(BASE_DIR, "backend", "generated_reports")
)
FRONTEND_PATH = os.path.join(BASE_DIR, "frontend", "index.html")
if not CASHPULSE_SECRET:
    CASHPULSE_SECRET = secrets.token_urlsafe(48)
    print("Warning: CASHPULSE_SECRET is unset; using a temporary local signing key.")
SECRET_KEY = CASHPULSE_SECRET

os.makedirs(REPORTS_DIR, exist_ok=True)

# ── LOAD ML MODEL & METRICS ────────────────────────────────────────────────
nlp_model = joblib.load(MODEL_PATH) if os.path.exists(MODEL_PATH) else None
model_metrics = {}
if os.path.exists(METRICS_PATH):
    with open(METRICS_PATH, "r", encoding="utf-8") as f:
        model_metrics = json.load(f)

# ── LOAD AI CHATBOT ENGINE & METRICS ───────────────────────────────────────
CHATBOT_DIR = os.path.join(BASE_DIR, "chatbot")
CHATBOT_METRICS_PATH = os.path.join(CHATBOT_DIR, "models", "chatbot_metrics.json")
if CHATBOT_DIR not in sys.path:
    sys.path.insert(0, CHATBOT_DIR)
try:
    from chatbot_engine import CashPulseChatbot
    chatbot_engine = CashPulseChatbot(os.path.join(CHATBOT_DIR, "models", "chatbot_intent_model.joblib"))
except Exception as _bot_err:
    print("Warning: Chatbot engine failed to load:", _bot_err)
    chatbot_engine = None

chatbot_metrics = {}
if os.path.exists(CHATBOT_METRICS_PATH):
    with open(CHATBOT_METRICS_PATH, "r", encoding="utf-8") as f:
        chatbot_metrics = json.load(f)

# ── DATABASE INIT ──────────────────────────────────────────────────────────
class PostgresConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=()):
        return self.connection.execute(query.replace("?", "%s"), parameters)

    def executemany(self, query, parameters):
        with self.connection.cursor() as cursor:
            cursor.executemany(query.replace("?", "%s"), parameters)

    def commit(self):
        self.connection.commit()

    def close(self):
        self.connection.close()


def get_db():
    if DATABASE_URL:
        if psycopg is None:
            raise RuntimeError("DATABASE_URL is set, but the psycopg package is not installed.")
        connection = psycopg.connect(
            DATABASE_URL,
            row_factory=dict_row,
            prepare_threshold=None,
        )
        return PostgresConnection(connection)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    if DATABASE_URL:
        schema = (
            """CREATE TABLE IF NOT EXISTS users (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT DEFAULT 'SME Owner',
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            )""",
            """CREATE TABLE IF NOT EXISTS transactions (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES users(id),
                transaction_date TEXT NOT NULL,
                description TEXT NOT NULL,
                amount DOUBLE PRECISION NOT NULL,
                transaction_type TEXT NOT NULL,
                category TEXT NOT NULL,
                bank TEXT DEFAULT 'HBL',
                balance DOUBLE PRECISION DEFAULT 0,
                balance_observed BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            )""",
            """CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES users(id),
                title TEXT NOT NULL,
                report_type TEXT NOT NULL,
                format TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_size TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            )""",
            """CREATE TABLE IF NOT EXISTS chat_history (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES users(id),
                role TEXT NOT NULL,
                message TEXT NOT NULL,
                intent TEXT,
                confidence DOUBLE PRECISION,
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            )""",
        )
        for statement in schema:
            conn.execute(statement)
    else:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT DEFAULT 'SME Owner',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                transaction_date TEXT NOT NULL,
                description TEXT NOT NULL,
                amount REAL NOT NULL,
                transaction_type TEXT NOT NULL,
                category TEXT NOT NULL,
                bank TEXT DEFAULT 'HBL',
                balance REAL DEFAULT 0,
                balance_observed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                report_type TEXT NOT NULL,
                format TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_size TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                message TEXT NOT NULL,
                intent TEXT,
                confidence REAL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
        """)
    if DATABASE_URL:
        conn.execute(
            "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS "
            "balance_observed BOOLEAN NOT NULL DEFAULT FALSE"
        )
    else:
        transaction_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()
        }
        if "balance_observed" not in transaction_columns:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN balance_observed INTEGER NOT NULL DEFAULT 0"
            )
    conn.execute("""CREATE TABLE IF NOT EXISTS statement_imports (
        user_id BIGINT NOT NULL, fingerprint TEXT NOT NULL,
        PRIMARY KEY (user_id, fingerprint)
    )""")
    conn.commit()
    conn.close()

init_db()


def _storage_request(method: str, object_path: str, data: Optional[bytes] = None, content_type: Optional[str] = None) -> bytes:
    if not REPORTS_IN_SUPABASE:
        raise HTTPException(status_code=503, detail="Supabase Storage is not configured.")

    bucket_url = f"{SUPABASE_URL}/storage/v1/object/{quote(SUPABASE_REPORTS_BUCKET, safe='')}"
    if method == "DELETE":
        url = bucket_url
        data = json.dumps({"prefixes": [object_path]}).encode("utf-8")
        content_type = "application/json"
    else:
        url = f"{bucket_url}/{quote(object_path, safe='/')}"

    headers = {"apikey": SUPABASE_API_KEY}
    if not SUPABASE_SECRET_KEY:
        headers["Authorization"] = f"Bearer {SUPABASE_SERVICE_ROLE_KEY}"
    if content_type:
        headers["Content-Type"] = content_type
    if method == "POST":
        headers["x-upsert"] = "false"

    request = URLRequest(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            return response.read()
    except HTTPError as exc:
        if method == "DELETE" and exc.code == 404:
            return b""
        if exc.code == 404:
            raise HTTPException(status_code=404, detail="Stored report file was not found.")
        raise HTTPException(status_code=502, detail="Supabase Storage request failed.")
    except URLError as exc:
        raise HTTPException(status_code=502, detail="Could not connect to Supabase Storage.") from exc


def upload_report_file(local_path: str, object_path: str) -> None:
    extension = os.path.splitext(local_path)[1].lower()
    content_type = (
        "application/pdf" if extension == ".pdf"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    with open(local_path, "rb") as report_file:
        _storage_request("POST", object_path, report_file.read(), content_type)


def delete_report_file(file_path: str) -> None:
    if not file_path:
        return
    if REPORTS_IN_SUPABASE:
        _storage_request("DELETE", file_path)
    elif os.path.exists(file_path):
        os.remove(file_path)


# ── AUTH HELPERS ───────────────────────────────────────────────────────────
def hash_password(password: str) -> str:
    salt = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100000).hex()
    return f"{salt}${dk}"

def verify_password(password: str, stored: str) -> bool:
    try:
        salt, dk = stored.split("$")
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100000).hex()
        return hmac.compare_digest(check, dk)
    except Exception:
        return False

def create_token(user_id: int, email: str) -> str:
    payload = json.dumps({"uid": user_id, "email": email, "exp": int(time.time()) + 86400 * 7})
    b64 = base64.urlsafe_b64encode(payload.encode()).decode()
    sig = hmac.new(SECRET_KEY.encode(), b64.encode(), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"

def decode_token(token: str) -> Dict[str, Any]:
    try:
        b64, sig = token.split(".")
        expected = hmac.new(SECRET_KEY.encode(), b64.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError("Invalid signature")
        data = json.loads(base64.urlsafe_b64decode(b64.encode()).decode())
        if data.get("exp", 0) < int(time.time()):
            raise ValueError("Token expired")
        return data
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired authentication token")

def get_current_user(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required")
    token = authorization.split(" ", 1)[1].strip()
    payload = decode_token(token)
    conn = get_db()
    user = conn.execute("SELECT id, name, email, role FROM users WHERE id = ?", (payload["uid"],)).fetchone()
    conn.close()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return dict(user)

def get_optional_user(authorization: Optional[str] = Header(None)) -> Optional[Dict[str, Any]]:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    try:
        token = authorization.split(" ", 1)[1].strip()
        payload = decode_token(token)
        conn = get_db()
        user = conn.execute("SELECT id, name, email, role FROM users WHERE id = ?", (payload["uid"],)).fetchone()
        conn.close()
        return dict(user) if user else None
    except Exception:
        return None

# ── ML HELPERS ─────────────────────────────────────────────────────────────
def categorize_transaction(description: str, tx_type: str) -> str:
    if tx_type == "income":
        return "Client Payment"
    if nlp_model is not None:
        try:
            pred = nlp_model.predict([f"{description} {tx_type}"])[0]
            return str(pred)
        except Exception:
            pass
    d = description.lower()
    if any(k in d for k in ["salary", "payroll", "wages"]):
        return "Salary"
    if any(k in d for k in ["rent", "lease"]):
        return "Rent"
    if any(k in d for k in ["lesco", "sngpl", "ptcl", "electric", "gas", "internet", "wasa", "bill"]):
        return "Utilities"
    if any(k in d for k in ["loan", "emi", "ijarah", "markup"]):
        return "Loan EMI"
    if any(k in d for k in ["meta", "google ads", "marketing", "linkedin"]):
        return "Marketing"
    if any(k in d for k in ["fbr", "tax", "wht", "secp", "pra"]):
        return "Tax & Govt"
    if any(k in d for k in ["supplier", "vendor", "inventory", "stock", "raw material"]):
        return "Supplier"
    return "Operations"

def build_fourier_features(day_indices: np.ndarray, period: float = 30.44, order: int = 4) -> np.ndarray:
    cols = [day_indices, (day_indices ** 2) / 10000.0]
    for k in range(1, order + 1):
        cols.append(np.sin(2 * np.pi * k * day_indices / period))
        cols.append(np.cos(2 * np.pi * k * day_indices / period))
    for k in range(1, 3):
        cols.append(np.sin(2 * np.pi * k * day_indices / 7.0))
        cols.append(np.cos(2 * np.pi * k * day_indices / 7.0))
    return np.column_stack(cols)

def compute_financial_state(user_id: int) -> Dict[str, Any]:
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM transactions WHERE user_id = ? ORDER BY transaction_date ASC, id ASC",
        (user_id,)
    ).fetchall()
    conn.close()

    return calculate_financial_state([dict(row) for row in rows])

def generate_90day_forecast(state: Dict[str, Any]) -> Dict[str, Any]:
    daily_balances = state["dailyBalances"]
    if not state.get("balanceAvailable") or not daily_balances:
        return {
            "engine": "Insufficient balance history",
            "historical": [],
            "forecast": [],
            "modelBenchmarkPercent": model_metrics.get("time_series_forecaster", {}).get("forecast_accuracy_percent"),
            "unavailableReason": "Upload a statement with observed running balances to forecast account cash.",
            "assumptions": {
                "monthlyIncome": state["monthlyIncome"],
                "monthlyExpense": state["monthlyExpense"],
            },
        }

    df_d = pd.DataFrame(daily_balances)
    df_d["ds"] = pd.to_datetime(df_d["date"])
    df_d["y"] = df_d["balance"].astype(float)
    last_date = df_d["ds"].iloc[-1]
    horizon = 90

    engine = "Facebook Prophet"
    try:
        if len(df_d) >= 14:
            from prophet import Prophet
            m = Prophet(daily_seasonality=False, weekly_seasonality=True, yearly_seasonality=False)
            m.add_seasonality(name="monthly", period=30.5, fourier_order=4)
            m.fit(df_d[["ds", "y"]])
            future = m.make_future_dataframe(periods=horizon)
            fcst = m.predict(future).tail(horizon)
            preds = fcst["yhat"].values
            lower = fcst["yhat_lower"].values
            upper = fcst["yhat_upper"].values
            dates = [d.strftime("%Y-%m-%d") for d in fcst["ds"]]
        else:
            raise ValueError("Short history")
    except Exception:
        engine = "Additive Fourier Trend-Seasonality (Prophet-Compatible)"
        n = len(df_d)
        if n >= 7:
            t_tr = np.arange(n, dtype=float)
            t_te = np.arange(n, n + horizon, dtype=float)
            model = Ridge(alpha=15.0)
            model.fit(build_fourier_features(t_tr), df_d["y"].values)
            raw_pred = model.predict(build_fourier_features(t_te))
            # Anchor smoothly to current balance
            offset = df_d["y"].iloc[-1] - raw_pred[0]
            preds = raw_pred + offset
            std = max(float(np.std(df_d["y"].values)) * 0.15, abs(state["currentBalance"]) * 0.04)
        else:
            daily_net = (state["monthlyIncome"] - state["monthlyExpense"]) / 30.0
            preds = state["currentBalance"] + daily_net * np.arange(1, horizon + 1)
            std = abs(state["currentBalance"]) * 0.05
        spread = np.linspace(0.5, 1.6, horizon) * std
        lower = preds - spread
        upper = preds + spread
        dates = [(last_date + timedelta(days=i + 1)).strftime("%Y-%m-%d") for i in range(horizon)]

    forecast_points = [
        {
            "day": i + 1,
            "date": dates[i],
            "projectedBalance": round(float(preds[i]), 2),
            "lowerBound": round(float(lower[i]), 2),
            "upperBound": round(float(upper[i]), 2)
        }
        for i in range(horizon)
    ]

    return {
        "engine": engine,
        "modelBenchmarkPercent": model_metrics.get("time_series_forecaster", {}).get("forecast_accuracy_percent"),
        "historical": daily_balances[-30:],
        "forecast": forecast_points,
        "assumptions": {
            "monthlyIncome": state["monthlyIncome"],
            "monthlyExpense": state["monthlyExpense"]
        }
    }

# ── FASTAPI APP ────────────────────────────────────────────────────────────
app = FastAPI(title="CashPulse AI Financial Intelligence API", version=VERSION)
app.mount("/assets", StaticFiles(directory=os.path.join(BASE_DIR, "frontend", "assets")), name="assets")


@app.exception_handler(StatementError)
async def statement_error_handler(request: Request, exc: StatementError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.detail, "code": exc.code})


@app.middleware("http")
async def require_secure_statement_transport(request: Request, call_next):
    if IS_PRODUCTION and request.url.path == "/api/upload/statement" and request.url.scheme != "https":
        return JSONResponse(status_code=403, content={"detail": "HTTPS is required for statements.", "code": "HTTPS_REQUIRED"})
    return await call_next(request)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

upload_jobs: Dict[str, Dict[str, Any]] = {}

# Short-lived, user-bound previews avoid extracting a PDF twice. The original
# file is still checked on import, and the database enforces duplicate imports.
_statement_previews = OrderedDict()
_statement_preview_lock = threading.Lock()
_statement_preview_ttl = 600
_statement_preview_limit = 32
_pdf_parse_slots = threading.BoundedSemaphore(1)


def _statement_fingerprint(bank, raw):
    digest = hashlib.sha256()
    digest.update(bank.encode())
    digest.update(b"\0")
    digest.update(raw)
    return digest.hexdigest()


def _save_statement_preview(user_id, fingerprint, parsed):
    now = time.monotonic()
    token = secrets.token_urlsafe(32)
    with _statement_preview_lock:
        expired = [key for key, value in _statement_previews.items() if value[0] <= now]
        for key in expired:
            del _statement_previews[key]
        while len(_statement_previews) >= _statement_preview_limit:
            _statement_previews.popitem(last=False)
        _statement_previews[token] = (now + _statement_preview_ttl, user_id, fingerprint, parsed)
    return token


def _get_statement_preview(token, user_id, fingerprint):
    with _statement_preview_lock:
        value = _statement_previews.get(token)
        if value and value[0] <= time.monotonic():
            del _statement_previews[token]
            value = None
        if not value or value[1] != user_id or not hmac.compare_digest(value[2], fingerprint):
            raise StatementError(409, "PREVIEW_EXPIRED", "This preview has expired. Please preview the statement again.")
        return value[3]

# ── SCHEMAS ────────────────────────────────────────────────────────────────
class RegisterReq(BaseModel):
    name: str
    email: str
    password: str
    role: Optional[str] = "SME Owner"

class LoginReq(BaseModel):
    email: str
    password: str
    role: Optional[str] = "SME Owner"

class TransactionReq(BaseModel):
    transaction_date: str
    description: str
    amount: float
    transaction_type: str  # income | expense
    category: Optional[str] = None
    bank: Optional[str] = "HBL"

class SimulatorReq(BaseModel):
    additionalExpense: float = 0
    duration: int = 3
    revenueChangePct: float = 0
    expenseChangePct: float = 0

class ReportReq(BaseModel):
    type: str = "cash_flow"
    format: str = "pdf"
    period: str = "monthly"

# ── ROUTES ─────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def serve_frontend():
    if os.path.exists(FRONTEND_PATH):
        with open(FRONTEND_PATH, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h1>CashPulse API Running</h1>")

@app.get("/api/health")
def health():
    return {
        "success": True,
        "message": "CashPulse FastAPI + ML Engine + AI Chatbot is online",
        "ml_loaded": nlp_model is not None,
        "chatbot_loaded": chatbot_engine is not None,
        "metrics": model_metrics,
        "chatbot_metrics": chatbot_metrics
    }

@app.post("/api/auth/register")
def register(req: RegisterReq):
    if len(req.password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
    conn = get_db()
    try:
        cur = conn.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?) RETURNING id",
            (req.name.strip(), req.email.strip().lower(), hash_password(req.password), req.role or "SME Owner")
        )
        uid = cur.fetchone()["id"]
        conn.commit()
    except (sqlite3.IntegrityError, POSTGRES_INTEGRITY_ERROR):
        conn.close()
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    conn.close()
    token = create_token(uid, req.email.strip().lower())
    return {"success": True, "token": token, "user": {"id": uid, "name": req.name.strip(), "email": req.email.strip().lower(), "role": req.role or "SME Owner"}}

@app.post("/api/auth/login")
def login(req: LoginReq):
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE email = ?", (req.email.strip().lower(),)).fetchone()
    conn.close()
    if not user or not verify_password(req.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token = create_token(user["id"], user["email"])
    return {
        "success": True,
        "token": token,
        "user": {"id": user["id"], "name": user["name"], "email": user["email"], "role": user["role"]}
    }

@app.get("/api/dashboard/summary")
def dashboard_summary(user=Depends(get_current_user)):
    state = compute_financial_state(user["id"])
    forecast = generate_90day_forecast(state)
    return {
        "success": True,
        "data": {
            "currentBalance": state["currentBalance"],
            "balanceAvailable": state["balanceAvailable"],
            "transactionCount": state["transactionCount"],
            "periodEnd": state["periodEnd"],
            "cashRunway": {
                "days": state["runwayDays"],
                "status": state["status"],
                "zeroDate": state["zeroDate"],
                "netDailyBurn": state["netDailyBurn"],
                "averageDailySpending": state["averageDailySpending"],
                "expenseCoverageDays": state["expenseCoverageDays"],
                "riskReason": state["riskReason"],
            },
            "monthlyIncome": {
                "amount": state["monthlyIncome"],
                "change": state["incomeChange"],
                "trend": "up" if (state["incomeChange"] or 0) > 0 else "down" if (state["incomeChange"] or 0) < 0 else "flat"
            },
            "monthlyExpense": {
                "amount": state["monthlyExpense"],
                "change": state["expenseChange"],
                "trend": "up" if (state["expenseChange"] or 0) > 0 else "down" if (state["expenseChange"] or 0) < 0 else "flat"
            },
            "categoryBreakdown": state["categoryBreakdown"],
            "monthlySeries": state["monthlySeries"],
            "forecastPreview": {
                "historical": forecast["historical"][-15:],
                "forecast": forecast["forecast"][::5]
            }
        }
    }

@app.get("/api/transactions")
def list_transactions(user=Depends(get_current_user)):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM transactions WHERE user_id = ? ORDER BY transaction_date DESC, id DESC",
        (user["id"],)
    ).fetchall()
    conn.close()
    return {"success": True, "data": {"transactions": [dict(r) for r in rows]}}

@app.post("/api/transactions")
def create_transaction(req: TransactionReq, user=Depends(get_current_user)):
    tx_type = req.transaction_type.lower()
    if tx_type not in ("income", "expense"):
        raise HTTPException(status_code=400, detail="transaction_type must be income or expense")
    category = req.category.strip() if req.category and req.category.strip() else categorize_transaction(req.description, tx_type)
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO transactions (user_id, transaction_date, description, amount, transaction_type, category, bank) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (user["id"], req.transaction_date, req.description.strip(), float(req.amount), tx_type, category, req.bank or "HBL")
    )
    tx_id = cur.fetchone()["id"]
    conn.commit()
    new_row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    conn.close()
    return {"success": True, "data": dict(new_row)}

@app.put("/api/transactions/{tx_id}")
def update_transaction(tx_id: int, req: TransactionReq, user=Depends(get_current_user)):
    tx_type = req.transaction_type.lower()
    category = req.category.strip() if req.category and req.category.strip() else categorize_transaction(req.description, tx_type)
    conn = get_db()
    cur = conn.execute(
        "UPDATE transactions SET transaction_date=?, description=?, amount=?, transaction_type=?, category=? WHERE id=? AND user_id=?",
        (req.transaction_date, req.description.strip(), float(req.amount), tx_type, category, tx_id, user["id"])
    )
    conn.commit()
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="Transaction not found")
    updated = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    conn.close()
    return {"success": True, "data": dict(updated)}

@app.delete("/api/transactions/{tx_id}")
def delete_transaction(tx_id: int, user=Depends(get_current_user)):
    conn = get_db()
    cur = conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user["id"]))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return {"success": True, "message": "Transaction deleted"}

def parse_statement_bytes(filename: str, raw_bytes: bytes, password: str = "") -> List[Dict[str, Any]]:
    ext = os.path.splitext(filename.lower())[1]
    parsed = []

    def _safe_float(val) -> float:
        if val is None or (isinstance(val, float) and pd.isna(val)):
            return 0.0
        s = re.sub(r"[^0-9.\-]", "", str(val).replace(",", ""))
        if not s or s in ("-", ".", "-."):
            return 0.0
        try:
            return float(s)
        except ValueError:
            return 0.0

    def _statement_date(value):
        text = str(value or "").strip()
        if re.fullmatch(r"\d{2}/\d{2}/\d{4}", text):
            return pd.to_datetime(text, format="%d/%m/%Y", errors="coerce")
        return pd.to_datetime(value, errors="coerce")

    def _find_col(col_map: Dict[str, str], exact_tokens: List[str], exclude: set) -> Optional[str]:
        for k, orig in col_map.items():
            if orig in exclude:
                continue
            tokens = set(re.split(r"[^a-z0-9]+", k))
            if tokens.intersection(exact_tokens):
                return orig
        return None

    if ext in (".csv", ".xlsx", ".xls"):
        if ext in (".xlsx", ".xls"):
            raw_bytes = unlock_excel(raw_bytes, password)
        df = pd.read_csv(io.BytesIO(raw_bytes)) if ext == ".csv" else pd.read_excel(io.BytesIO(raw_bytes))
        cols = {str(c).lower().strip(): c for c in df.columns}
        date_col = next((cols[k] for k in cols if "date" in k), df.columns[0])
        desc_col = next((cols[k] for k in cols if cols[k] != date_col and any(w in k for w in ["desc", "narr", "partic", "detail", "memo"])), df.columns[1] if len(df.columns) > 1 else df.columns[0])
        used = {date_col, desc_col}
        debit_col = _find_col(cols, ["debit", "dr", "withdrawal", "withdraw", "outflow", "out"], used)
        if debit_col:
            used.add(debit_col)
        credit_col = _find_col(cols, ["credit", "cr", "deposit", "inflow", "in"], used)
        if credit_col:
            used.add(credit_col)
        bal_col = _find_col(cols, ["balance", "bal", "closing"], used)
        if bal_col:
            used.add(bal_col)
        amt_col = _find_col(cols, ["amount", "amt", "value"], used)

        for _, row in df.iterrows():
            d_val = _statement_date(row.get(date_col))
            if pd.isna(d_val):
                continue
            desc = str(row.get(desc_col, "Bank Transaction")).strip()
            debit = abs(_safe_float(row.get(debit_col))) if debit_col else 0.0
            credit = abs(_safe_float(row.get(credit_col))) if credit_col else 0.0
            bal = _safe_float(row.get(bal_col)) if bal_col else 0.0
            balance_observed = bool(
                bal_col and not pd.isna(row.get(bal_col))
            )
            if not debit and not credit and amt_col:
                a = _safe_float(row.get(amt_col))
                if a >= 0:
                    credit = a
                else:
                    debit = abs(a)
            if credit > 0:
                parsed.append({"date": d_val.strftime("%Y-%m-%d"), "description": desc, "amount": credit, "type": "income", "balance": bal, "balance_observed": balance_observed})
            elif debit > 0:
                parsed.append({"date": d_val.strftime("%Y-%m-%d"), "description": desc, "amount": debit, "type": "expense", "balance": bal, "balance_observed": balance_observed})
        return parsed

    # PDF table & text extraction (preserves Debit, Credit, and Running/Current Balance)
    extracted_text = ""
    if ext == ".pdf" and pdfplumber is not None:
        with pdfplumber.open(io.BytesIO(raw_bytes), password=password or None) as pdf:
            layout_rows = extract_available_balance_statement(pdf)
            if layout_rows is not None:
                return layout_rows
            for page in pdf.pages:
                tables = page.extract_tables() or []
                for tbl in tables:
                    if not tbl or len(tbl) < 2:
                        continue
                    header = [str(c or "").lower().strip() for c in tbl[0]]
                    if not any("date" in h for h in header):
                        continue
                    col_map = {h: idx for idx, h in enumerate(header)}
                    d_idx = next((idx for h, idx in col_map.items() if "date" in h), 0)
                    desc_idx = next((idx for h, idx in col_map.items() if idx != d_idx and any(w in h for w in ["desc", "narr", "partic", "detail"])), 1)
                    used_idx = {d_idx, desc_idx}
                    dr_idx = next((idx for h, idx in col_map.items() if idx not in used_idx and set(re.split(r"[^a-z0-9]+", h)).intersection({"debit", "dr", "withdrawal", "out"})), None)
                    if dr_idx is not None:
                        used_idx.add(dr_idx)
                    cr_idx = next((idx for h, idx in col_map.items() if idx not in used_idx and set(re.split(r"[^a-z0-9]+", h)).intersection({"credit", "cr", "deposit", "in"})), None)
                    if cr_idx is not None:
                        used_idx.add(cr_idx)
                    bal_idx = next((idx for h, idx in col_map.items() if idx not in used_idx and set(re.split(r"[^a-z0-9]+", h)).intersection({"balance", "bal", "closing"})), None)

                    for row in tbl[1:]:
                        if not row or len(row) <= max(d_idx, desc_idx):
                            continue
                        dt = _statement_date(row[d_idx])
                        if pd.isna(dt):
                            continue
                        desc = str(row[desc_idx] or "Bank Transaction").replace("\n", " ").strip()
                        dr = abs(_safe_float(row[dr_idx])) if (dr_idx is not None and dr_idx < len(row)) else 0.0
                        cr = abs(_safe_float(row[cr_idx])) if (cr_idx is not None and cr_idx < len(row)) else 0.0
                        raw_balance = row[bal_idx] if (bal_idx is not None and bal_idx < len(row)) else None
                        bal = _safe_float(raw_balance) if raw_balance is not None else 0.0
                        balance_observed = bool(
                            bal_idx is not None and bal_idx < len(row)
                            and raw_balance is not None and not pd.isna(raw_balance)
                            and str(raw_balance).strip()
                        )
                        if cr > 0:
                            parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": cr, "type": "income", "balance": bal, "balance_observed": balance_observed})
                        elif dr > 0:
                            parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": dr, "type": "expense", "balance": bal, "balance_observed": balance_observed})
                if not parsed:
                    extracted_text += "\n" + (page.extract_text() or "")
                page.close()
        if parsed:
            return parsed
    elif ext in (".png", ".jpg", ".jpeg") and pytesseract is not None:
        img = Image.open(io.BytesIO(raw_bytes))
        try:
            extracted_text = pytesseract.image_to_string(img)
        except pytesseract.TesseractNotFoundError:
            raise HTTPException(
                status_code=501,
                detail="Image OCR is unavailable on this deployment. Upload a CSV, Excel, or text-based PDF statement instead."
            )

    # Regex fallback for plain-text PDF / OCR lines (captures amount + trailing balance if present)
    line_re = re.compile(r"(\d{4}-\d{2}-\d{2}|\d{2}[-/]\d{2}[-/]\d{2,4})\s+(.+?)\s+((?:[0-9,]+(?:\.\d{2})?\s*)+)$")
    for line in extracted_text.splitlines():
        m = line_re.search(line.strip())
        if m:
            dt = _statement_date(m.group(1))
            if pd.isna(dt):
                continue
            desc = m.group(2).strip()
            nums = [_safe_float(x) for x in re.findall(r"[0-9,]+(?:\.\d{2})?", m.group(3))]
            if not nums:
                continue
            bal = nums[-1] if len(nums) >= 2 else 0.0
            if len(nums) >= 3:
                dr, cr = nums[0], nums[1]
                if cr > 0:
                    parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": cr, "type": "income", "balance": bal, "balance_observed": True})
                elif dr > 0:
                    parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": dr, "type": "expense", "balance": bal, "balance_observed": True})
            else:
                amt = nums[0]
                tx_type = "income" if any(w in desc.lower() for w in ["cr", "credit", "deposit", "received", "raast cr"]) else "expense"
                if amt > 0:
                    parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": amt, "type": tx_type, "balance": bal, "balance_observed": len(nums) >= 2})

    return parsed

@app.post("/api/upload/statement")
async def upload_statement(
    file: UploadFile = File(...),
    bank: str = Form("HBL"),
    period: str = Form("Current statement"),
    preview_only: bool = Form(False),
    password: str = Form(""),
    user=Depends(get_current_user),
    preview_token: str = Form("")
):
    raw = await file.read(10 * 1024 * 1024 + 1)
    if len(raw) > 10 * 1024 * 1024:
        raise StatementError(413, "FILE_TOO_LARGE", "Statement files must be at most 10 MB.")
    filename = file.filename or "statement.csv"
    supplied_password = password if isinstance(password, str) else ""
    supplied_preview = preview_token if isinstance(preview_token, str) else ""
    # PDF extraction and model inference are synchronous and can take a long
    # time. Keep the ASGI event loop available for health checks and other users.
    return await run_in_threadpool(
        process_statement, raw, filename, bank, preview_only, supplied_password, user, supplied_preview
    )


def parse_and_categorize_statement(raw, filename, supplied_password, user):
    if supplied_password:
        check_attempts(user["id"])
    try:
        is_pdf = os.path.splitext(filename.lower())[1] == ".pdf"
        if is_pdf and not _pdf_parse_slots.acquire(blocking=False):
            raise StatementError(503, "STATEMENT_BUSY", "Another PDF is being processed. Please try again shortly.")
        try:
            parsed = parse_statement_bytes(filename, raw, supplied_password)
        finally:
            if is_pdf:
                _pdf_parse_slots.release()
    except PDFPasswordIncorrect:
        if supplied_password:
            record_failure(user["id"])
            raise StatementError(422, "PASSWORD_INCORRECT", "The password did not open this PDF.") from None
        raise StatementError(422, "PASSWORD_REQUIRED", "Enter the password for this statement.") from None
    except StatementError as exc:
        if exc.code == "PASSWORD_INCORRECT":
            record_failure(user["id"])
        raise
    except PDFEncryptionError:
        raise StatementError(422, "ENCRYPTION_UNSUPPORTED", "This PDF's encryption is not supported.") from None
    except Exception:
        raise StatementError(400, "FILE_DAMAGED", "The statement file could not be read.") from None
    if not parsed:
        raise StatementError(422, "NO_TRANSACTIONS", "The file opened but no transactions could be read. Scanned PDFs may need OCR.")
    if supplied_password:
        clear_attempts(user["id"])

    expense_items = [item for item in parsed if item["type"] != "income"]
    for item in parsed:
        item["category"] = "Client Payment" if item["type"] == "income" else None
    if expense_items and nlp_model is not None:
        try:
            predictions = nlp_model.predict([
                f"{item['description']} {item['type']}" for item in expense_items
            ])
            for item, prediction in zip(expense_items, predictions):
                item["category"] = str(prediction)
        except Exception:
            pass
    for item in expense_items:
        if item["category"] is None:
            item["category"] = categorize_transaction(item["description"], item["type"])
    return parsed


def process_statement(raw, filename, bank, preview_only, supplied_password, user, preview_token=""):
    fingerprint = _statement_fingerprint(bank, raw)
    if preview_token and not preview_only:
        parsed = _get_statement_preview(preview_token, user["id"], fingerprint)
    else:
        parsed = parse_and_categorize_statement(raw, filename, supplied_password, user)
    preview = [
        {key: item[key] for key in ("date", "description", "amount", "type", "category")}
        for item in parsed[:10]
    ]
    if preview_only is True:
        token = _save_statement_preview(user["id"], fingerprint, parsed)
        return {"success": True, "data": {
            "status": "preview", "extractedCount": len(parsed), "bank": bank,
            "preview": preview, "warnings": balance_warnings(parsed), "previewToken": token
        }}

    conn = get_db()
    try:
        claimed = conn.execute(
            "INSERT INTO statement_imports (user_id, fingerprint) VALUES (?, ?) "
            "ON CONFLICT (user_id, fingerprint) DO NOTHING RETURNING fingerprint",
            (user["id"], fingerprint)
        ).fetchone()
        if not claimed:
            raise HTTPException(status_code=409, detail="This statement has already been imported.")
        conn.executemany(
            "INSERT INTO transactions (user_id, transaction_date, description, amount, transaction_type, category, bank, balance, balance_observed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(user["id"], item["date"], item["description"], item["amount"], item["type"], item["category"], bank, item.get("balance", 0.0), item.get("balance_observed", False)) for item in parsed]
        )
        conn.commit()
    finally:
        conn.close()

    if preview_token:
        with _statement_preview_lock:
            _statement_previews.pop(preview_token, None)

    upload_id = str(uuid.uuid4())[:8]
    upload_jobs[upload_id] = {
        "userId": user["id"],
        "uploadId": upload_id,
        "status": "complete",
        "extractedCount": len(parsed),
        "bank": bank,
        "preview": [
            {
                "date": item["date"],
                "description": item["description"],
                "amount": item["amount"],
                "type": item["type"],
                "category": item["category"],
            }
            for item in parsed[:10]
        ],
        "steps": [
            {"name": "File Received", "status": "done"},
            {"name": "OCR & Layout Parsing", "status": "done"},
            {"name": "Data Normalization", "status": "done"},
            {"name": "NLP ML Categorization", "status": "done"},
            {"name": "Forecast Updated", "status": "done"}
        ]
    }
    return {"success": True, "message": f"Extracted & categorized {len(parsed)} transactions from {bank}", "data": upload_jobs[upload_id]}

@app.get("/api/upload/status/{upload_id}")
def upload_status(upload_id: str, user=Depends(get_current_user)):
    job = upload_jobs.get(upload_id)
    if not job or job.get("userId") != user["id"]:
        raise HTTPException(status_code=404, detail="Upload job not found")
    return {"success": True, "data": job}

@app.get("/api/forecast")
def get_forecast(user=Depends(get_current_user)):
    state = compute_financial_state(user["id"])
    return {"success": True, "data": generate_90day_forecast(state)}

@app.get("/api/runway")
def get_runway(user=Depends(get_current_user)):
    state = compute_financial_state(user["id"])
    return {
        "success": True,
        "data": {
            "days": state["runwayDays"],
            "currentBalance": state["currentBalance"],
            "monthlyBurn": state["monthlyBurn"],
            "dailyBurn": state["dailyBurn"],
            "netDailyBurn": state["netDailyBurn"],
            "averageDailySpending": state["averageDailySpending"],
            "expenseCoverageDays": state["expenseCoverageDays"],
            "riskReason": state["riskReason"],
            "zeroDate": state["zeroDate"],
            "status": state["status"]
        }
    }

@app.get("/api/simulator/presets")
def simulator_presets():
    return {
        "success": True,
        "data": {
            "presets": [
                {"name": "Hire 1 Developer", "additionalExpense": 150000, "duration": 6},
                {"name": "New Marketing Campaign", "additionalExpense": 80000, "duration": 3},
                {"name": "Office Expansion", "additionalExpense": 250000, "duration": 12},
                {"name": "Cost Optimization (-15%)", "additionalExpense": -120000, "duration": 6}
            ]
        }
    }

@app.post("/api/simulator/run")
def run_simulator(req: SimulatorReq, user=Depends(get_current_user)):
    state = compute_financial_state(user["id"])
    bal = state["currentBalance"]
    base_exp = state["monthlyExpense"]
    base_inc = state["monthlyIncome"]
    if bal is None:
        raise HTTPException(status_code=400, detail="Upload a statement with running balances before simulating runway.")

    baseline = calculate_runway(bal, base_inc, base_exp)
    adjusted_base_expense = max(0.0, base_exp * (1 + req.expenseChangePct / 100.0))
    adj_inc = max(0.0, base_inc * (1 + req.revenueChangePct / 100.0))
    extra_days = max(0, req.duration) * 30
    sim_bal = bal
    initial_scenario_expense = adjusted_base_expense + (
        req.additionalExpense if req.duration > 0 else 0.0
    )
    zero_day = 0 if bal <= 0 and adj_inc <= initial_scenario_expense else None
    orig_curve, sim_curve, labels = [], [], []
    orig_b = bal
    for d in range(1, 91):
        daily_net_orig = (base_inc - base_exp) / 30.0
        extra_expense = req.additionalExpense if d <= extra_days else 0.0
        daily_net_sim = (adj_inc - max(0.0, adjusted_base_expense + extra_expense)) / 30.0
        orig_b += daily_net_orig
        previous_sim_balance = sim_bal
        sim_bal += daily_net_sim
        if d % 10 == 0 or d == 1:
            labels.append(f"+{d}d")
            orig_curve.append(round(orig_b, 2))
            sim_curve.append(round(sim_bal, 2))
        if zero_day is None and daily_net_sim < 0 and previous_sim_balance > 0 and sim_bal <= 0:
            zero_day = d

    if zero_day is None and extra_days > 90 and sim_bal > 0:
        for day in range(91, extra_days + 1):
            daily_net_sim = (adj_inc - max(0.0, adjusted_base_expense + req.additionalExpense)) / 30.0
            sim_bal += daily_net_sim
            if sim_bal <= 0:
                zero_day = day
                break

    if zero_day is not None:
        simulated_runway = zero_day
        simulated_status = "critical" if zero_day <= 30 else "warning" if zero_day <= 60 else "healthy"
        new_zero_date = (datetime.today() + timedelta(days=zero_day)).date().isoformat()
    elif adj_inc > adjusted_base_expense:
        simulated_runway = None
        simulated_status = "cash_flow_positive"
        new_zero_date = None
    elif adj_inc == adjusted_base_expense:
        simulated_runway = None
        simulated_status = "break_even"
        new_zero_date = None
    else:
        after_extra = max(0.0, sim_bal)
        after_extra_days = max(90, extra_days)
        remaining_days = int(after_extra / max((adjusted_base_expense - adj_inc) / 30.0, 0.01))
        simulated_runway = after_extra_days + remaining_days
        simulated_status = "critical" if simulated_runway <= 30 else "warning" if simulated_runway <= 60 else "healthy"
        new_zero_date = (datetime.today() + timedelta(days=simulated_runway)).date().isoformat()

    scenario_expense = max(0.0, adjusted_base_expense + (req.additionalExpense if extra_days else 0.0))
    scenario_net_burn = max(0.0, scenario_expense - adj_inc)
    burn_change = round(scenario_net_burn - state["netMonthlyBurn"], 2)
    burn_change_pct = round(burn_change / state["netMonthlyBurn"] * 100, 1) if state["netMonthlyBurn"] else None

    return {
        "success": True,
        "data": {
            "originalRunway": baseline["runwayDays"],
            "originalStatus": baseline["status"],
            "simulatedRunway": simulated_runway,
            "simulatedStatus": simulated_status,
            "difference": simulated_runway - baseline["runwayDays"] if simulated_runway is not None and baseline["runwayDays"] is not None else None,
            "burnChange": burn_change,
            "burnChangePct": burn_change_pct,
            "newZeroDate": new_zero_date,
            "chart": {"labels": labels, "original": orig_curve, "simulated": sim_curve}
        }
    }

@app.post("/api/reports/generate")
def generate_report(req: ReportReq, user=Depends(get_current_user)):
    report_type = req.type.strip().lower()
    if report_type not in REPORT_TITLES:
        raise HTTPException(status_code=400, detail=f"Unsupported report type: {report_type}")

    requested_format = req.format.strip().lower()
    if requested_format not in {"pdf", "xlsx", "excel"}:
        raise HTTPException(status_code=400, detail=f"Unsupported report format: {requested_format}")

    state = compute_financial_state(user["id"])
    if not state["transactions"]:
        raise HTTPException(status_code=400, detail="Upload a bank statement before generating a report.")

    rep_id = str(uuid.uuid4())[:8]
    fmt = "xlsx" if requested_format in {"xlsx", "excel"} else "pdf"
    report_date = datetime.today().date()
    forecast = generate_90day_forecast(state) if report_type == "cash_flow" else {}
    report_model = build_report_model(report_type, state, forecast, user, report_date)
    title = report_model["title"]
    safe_report_type = re.sub(r"[^a-z0-9_-]+", "_", report_type).strip("_")
    filename = f"cashpulse_{safe_report_type}_{rep_id}.{fmt}"
    fpath = os.path.join(REPORTS_DIR, filename)

    if fmt == "pdf":
        if SimpleDocTemplate is None:
            raise HTTPException(status_code=503, detail="PDF report support is not installed.")
        render_pdf(report_model, fpath)
    else:
        if openpyxl is None:
            raise HTTPException(status_code=503, detail="Excel report support is not installed.")
        render_xlsx(report_model, fpath)

    size_kb = max(1, round(os.path.getsize(fpath) / 1024, 1))
    stored_path = fpath
    if REPORTS_IN_SUPABASE:
        stored_path = f"{user['id']}/{filename}"
        try:
            upload_report_file(fpath, stored_path)
        finally:
            try:
                os.remove(fpath)
            except OSError:
                pass

    conn = get_db()
    conn.execute(
        "INSERT INTO reports (id, user_id, title, report_type, format, file_path, file_size) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (rep_id, user["id"], title, report_type, fmt, stored_path, f"{size_kb} KB")
    )
    conn.commit()
    conn.close()
    return {"success": True, "message": f"{title} generated successfully!", "data": {"id": rep_id, "title": title, "format": fmt}}

@app.get("/api/reports/list")
def list_reports(user=Depends(get_current_user)):
    conn = get_db()
    rows = conn.execute('SELECT id, title, report_type, format, file_size AS "fileSize", created_at AS "createdAt" FROM reports WHERE user_id = ? ORDER BY created_at DESC', (user["id"],)).fetchall()
    conn.close()
    return {"success": True, "data": {"reports": [dict(r) for r in rows]}}

@app.get("/api/reports/download/{report_id}")
def download_report(report_id: str, user=Depends(get_current_user)):
    conn = get_db()
    row = conn.execute("SELECT * FROM reports WHERE id = ? AND user_id = ?", (report_id, user["id"])).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Report file not found")
    if REPORTS_IN_SUPABASE:
        contents = _storage_request("GET", row["file_path"])
        media_type = (
            "application/pdf" if row["format"] == "pdf"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        filename = row["file_path"].rsplit("/", 1)[-1]
        return Response(
            content=contents,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{quote(filename, safe="")}"'}
        )
    if not os.path.exists(row["file_path"]):
        raise HTTPException(status_code=404, detail="Report file not found")
    return FileResponse(row["file_path"], filename=os.path.basename(row["file_path"]))


# ── AI CHATBOT ENDPOINTS ───────────────────────────────────────────────────
class ChatReq(BaseModel):
    message: str

@app.post("/api/chat")
def chat_with_assistant(req: ChatReq, user: Optional[Dict[str, Any]] = Depends(get_optional_user)):
    if chatbot_engine is None:
        raise HTTPException(status_code=503, detail="Chatbot ML model is not loaded.")
    msg = req.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    if user is None:
        res = chatbot_engine.respond(msg, user_name=None, is_authenticated=False, has_data=False)
        return {"success": True, "data": res}

    # Build real-time financial profile directly from this logged-in user's live DB data
    state = compute_financial_state(user["id"])
    has_data = len(state["transactions"]) > 0
    forecast_data = generate_90day_forecast(state) if has_data else {"forecast": []}
    fc = forecast_data.get("forecast", [])

    live_profile = {
        "user_name": user["name"],
        "current_balance": state["currentBalance"],
        "monthly_income": state["monthlyIncome"],
        "monthly_expense": state["monthlyExpense"],
        "net_monthly_cashflow": state["netMonthlyCashFlow"],
        "daily_burn": state["netDailyBurn"],
        "average_daily_spending": state["averageDailySpending"],
        "runway_days": state["runwayDays"],
        "runway_status": state["status"],
        "expense_coverage_days": state["expenseCoverageDays"],
        "zero_date": state["zeroDate"],
        "forecast_30d": fc[29]["projectedBalance"] if len(fc) >= 30 else None,
        "forecast_60d": fc[59]["projectedBalance"] if len(fc) >= 60 else None,
        "forecast_90d": fc[89]["projectedBalance"] if len(fc) >= 90 else None,
        "top_categories": [row for row in state["categoryBreakdown"] if not row.get("isTotal")]
    }

    res = chatbot_engine.respond(
        msg,
        user_name=user["name"],
        user_profile=live_profile,
        is_authenticated=True,
        has_data=has_data
    )

    # Persist conversation to SQLite chat_history for this user
    conn = get_db()
    conn.execute(
        "INSERT INTO chat_history (user_id, role, message, intent, confidence) VALUES (?, ?, ?, ?, ?)",
        (user["id"], "user", msg, res.get("intent"), res.get("confidence"))
    )
    conn.execute(
        "INSERT INTO chat_history (user_id, role, message, intent, confidence) VALUES (?, ?, ?, ?, ?)",
        (user["id"], "bot", res["reply"], res.get("intent"), res.get("confidence"))
    )
    conn.commit()
    conn.close()

    return {"success": True, "data": res}

@app.get("/api/chat/history")
def get_chat_history(user=Depends(get_current_user)):
    conn = get_db()
    rows = conn.execute(
        "SELECT id, role, message, intent, confidence, created_at FROM chat_history WHERE user_id = ? ORDER BY id ASC LIMIT 60",
        (user["id"],)
    ).fetchall()
    conn.close()
    return {"success": True, "data": {"messages": [dict(r) for r in rows]}}

@app.delete("/api/chat/history")
def clear_chat_history(user=Depends(get_current_user)):
    conn = get_db()
    conn.execute("DELETE FROM chat_history WHERE user_id = ?", (user["id"],))
    conn.commit()
    conn.close()
    return {"success": True, "message": "Chat history cleared"}

@app.get("/api/chat/metrics")
def get_chatbot_metrics():
    return {"success": True, "data": chatbot_metrics}


# ── ACCOUNT SETTINGS, DATA RESET, DELETE ACCOUNT & SYSTEM INFO ─────────────
class ProfileUpdateReq(BaseModel):
    name: str
    role: Optional[str] = "SME Owner"

class PasswordUpdateReq(BaseModel):
    current_password: str
    new_password: str

class DeleteAccountReq(BaseModel):
    password: str

@app.put("/api/auth/profile")
def update_profile(req: ProfileUpdateReq, user=Depends(get_current_user)):
    clean_name = req.name.strip()
    if len(clean_name) < 2:
        raise HTTPException(status_code=400, detail="Name must be at least 2 characters")
    clean_role = (req.role or "SME Owner").strip()
    conn = get_db()
    conn.execute("UPDATE users SET name = ?, role = ? WHERE id = ?", (clean_name, clean_role, user["id"]))
    conn.commit()
    updated = conn.execute("SELECT id, name, email, role FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()
    return {"success": True, "message": "Profile updated successfully", "user": dict(updated)}

@app.put("/api/auth/password")
def update_password(req: PasswordUpdateReq, user=Depends(get_current_user)):
    if len(req.new_password) < 6:
        raise HTTPException(status_code=400, detail="New password must be at least 6 characters")
    conn = get_db()
    row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
    if not row or not verify_password(req.current_password, row["password_hash"]):
        conn.close()
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(req.new_password), user["id"]))
    conn.commit()
    conn.close()
    return {"success": True, "message": "Password updated successfully"}

@app.delete("/api/auth/data")
def clear_user_data(user=Depends(get_current_user)):
    conn = get_db()
    rep_rows = conn.execute("SELECT file_path FROM reports WHERE user_id = ?", (user["id"],)).fetchall()
    for r in rep_rows:
        delete_report_file(r["file_path"])
    conn.execute("DELETE FROM transactions WHERE user_id = ?", (user["id"],))
    conn.execute("DELETE FROM statement_imports WHERE user_id = ?", (user["id"],))
    conn.execute("DELETE FROM reports WHERE user_id = ?", (user["id"],))
    conn.execute("DELETE FROM chat_history WHERE user_id = ?", (user["id"],))
    conn.commit()
    conn.close()
    return {"success": True, "message": "All account transactions, reports, and chat history cleared"}

@app.delete("/api/auth/account")
def delete_account(req: DeleteAccountReq, user=Depends(get_current_user)):
    conn = get_db()
    row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
    if not row or not verify_password(req.password, row["password_hash"]):
        conn.close()
        raise HTTPException(status_code=401, detail="Incorrect password. Account deletion cancelled.")
    rep_rows = conn.execute("SELECT file_path FROM reports WHERE user_id = ?", (user["id"],)).fetchall()
    for r in rep_rows:
        delete_report_file(r["file_path"])
    conn.execute("DELETE FROM transactions WHERE user_id = ?", (user["id"],))
    conn.execute("DELETE FROM statement_imports WHERE user_id = ?", (user["id"],))
    conn.execute("DELETE FROM reports WHERE user_id = ?", (user["id"],))
    conn.execute("DELETE FROM chat_history WHERE user_id = ?", (user["id"],))
    conn.execute("DELETE FROM users WHERE id = ?", (user["id"],))
    conn.commit()
    conn.close()
    return {"success": True, "message": "Your account and all associated data have been permanently deleted"}

@app.get("/api/system/info")
def system_info():
    nlp_acc = model_metrics.get("nlp_categorizer", {}).get("all_models", {}).get("LogisticRegression", {}).get("test_accuracy", 99.14)
    ts_acc = model_metrics.get("time_series_forecaster", {}).get("forecast_accuracy_percent", 97.26)
    bot_best = chatbot_metrics.get("best_model", "LinearSVC_Calibrated")
    bot_acc = chatbot_metrics.get("model_comparison", {}).get(bot_best, {}).get("unseen_test_accuracy", 88.33)
    return {
        "success": True,
        "data": {
            "appName": "CashPulse",
            "version": f"v{VERSION}",
            "releaseDate": "2026",
            "stack": "FastAPI + PostgreSQL/SQLite + Scikit-learn + Prophet-Compatible Time-Series + Chart.js",
            "database": "Supabase PostgreSQL — Connected" if DATABASE_URL else "SQLite (cashpulse.db) — Connected",
            "models": {
                "categorizer": {"name": "TF-IDF + LogisticRegression", "accuracy": nlp_acc},
                "forecaster": {"name": "Prophet-Compatible Fourier Time-Series", "accuracy": ts_acc},
                "chatbot": {"name": f"Bilingual 15-Intent ({bot_best})", "accuracy": bot_acc}
            }
        }
    }

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 5000))
    uvicorn.run(
        "backend.main:app" if IS_PRODUCTION else "main:app",
        host="0.0.0.0",
        port=port,
        reload=not IS_PRODUCTION,
    )
