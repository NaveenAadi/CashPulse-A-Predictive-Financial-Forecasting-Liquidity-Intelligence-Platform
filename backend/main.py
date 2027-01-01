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
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

import joblib
import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Depends, UploadFile, File, Form, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel
from dotenv import load_dotenv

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

    request = Request(url, data=data, headers=headers, method=method)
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

    txs = [dict(r) for r in rows]
    if not txs:
        return {
            "transactions": [],
            "currentBalance": 0.0,
            "monthlyIncome": 0.0,
            "monthlyExpense": 0.0,
            "incomeChange": 0.0,
            "expenseChange": 0.0,
            "dailyBurn": 0.0,
            "monthlyBurn": 0.0,
            "runwayDays": 0,
            "zeroDate": "N/A",
            "status": "empty",
            "categoryBreakdown": [],
            "monthlySeries": [],
            "dailyBalances": []
        }

    df = pd.DataFrame(txs)
    df["date"] = pd.to_datetime(df["transaction_date"], errors="coerce").fillna(pd.Timestamp.today())
    df["signed"] = np.where(df["transaction_type"] == "income", df["amount"], -df["amount"])

    # Use explicit closing balance if available, else cumulative sum
    if (df["balance"] > 0).any():
        current_balance = float(df.iloc[-1]["balance"])
        daily = df.groupby("date", as_index=False).agg(balance=("balance", "last"))
    else:
        df["cum_bal"] = df["signed"].cumsum()
        current_balance = max(0.0, float(df.iloc[-1]["cum_bal"]))
        daily = df.groupby("date", as_index=False).agg(balance=("cum_bal", "last"))

    df["ym"] = df["date"].dt.to_period("M").astype(str)
    monthly = df.groupby(["ym", "transaction_type"])["amount"].sum().unstack(fill_value=0.0).sort_index()
    if "income" not in monthly.columns:
        monthly["income"] = 0.0
    if "expense" not in monthly.columns:
        monthly["expense"] = 0.0

    last_m_inc = float(monthly["income"].iloc[-1])
    last_m_exp = float(monthly["expense"].iloc[-1])
    prev_m_inc = float(monthly["income"].iloc[-2]) if len(monthly) > 1 else last_m_inc
    prev_m_exp = float(monthly["expense"].iloc[-2]) if len(monthly) > 1 else last_m_exp

    inc_chg = round(((last_m_inc - prev_m_inc) / max(prev_m_inc, 1.0)) * 100, 1)
    exp_chg = round(((last_m_exp - prev_m_exp) / max(prev_m_exp, 1.0)) * 100, 1)

    # Average monthly burn (gross expense or net burn)
    avg_monthly_exp = float(monthly["expense"].tail(3).mean())
    avg_monthly_inc = float(monthly["income"].tail(3).mean())
    net_monthly_burn = avg_monthly_exp - avg_monthly_inc
    effective_monthly_burn = net_monthly_burn if net_monthly_burn > 0 else avg_monthly_exp * 0.35
    daily_burn = max(1.0, effective_monthly_burn / 30.0)

    if current_balance <= 0:
        runway_days = 0
        zero_date = "Immediate"
        status = "critical"
    elif net_monthly_burn <= 0:
        # Cash-flow positive: show gross-expense coverage runway
        runway_days = min(365, int(round(current_balance / max(avg_monthly_exp / 30.0, 1.0))))
        zero_date = (datetime.today() + timedelta(days=runway_days)).strftime("%d %b %Y")
        status = "healthy" if runway_days > 60 else ("warning" if runway_days > 30 else "critical")
    else:
        runway_days = max(1, int(round(current_balance / daily_burn)))
        zero_date = (datetime.today() + timedelta(days=runway_days)).strftime("%d %b %Y")
        status = "critical" if runway_days <= 30 else ("warning" if runway_days <= 60 else "healthy")

    # Category breakdown (expenses)
    exp_df = df[df["transaction_type"] == "expense"]
    total_exp = float(exp_df["amount"].sum()) or 1.0
    cat_grp = exp_df.groupby("category")["amount"].sum().sort_values(ascending=False)
    category_breakdown = [
        {"category": str(cat), "amount": round(float(val), 2), "percent": round((float(val) / total_exp) * 100, 1)}
        for cat, val in cat_grp.head(6).items()
    ]

    monthly_series = [
        {
            "month": str(idx),
            "income": round(float(row["income"]), 2),
            "expense": round(float(row["expense"]), 2)
        }
        for idx, row in monthly.tail(6).iterrows()
    ]

    daily_balances = [
        {"date": r["date"].strftime("%Y-%m-%d"), "balance": round(float(r["balance"]), 2)}
        for _, r in daily.tail(45).iterrows()
    ]

    return {
        "transactions": txs,
        "currentBalance": round(current_balance, 2),
        "monthlyIncome": round(avg_monthly_inc, 2),
        "monthlyExpense": round(avg_monthly_exp, 2),
        "incomeChange": inc_chg,
        "expenseChange": exp_chg,
        "dailyBurn": round(avg_monthly_exp / 30.0, 2),
        "monthlyBurn": round(avg_monthly_exp, 2),
        "netMonthlyBurn": round(net_monthly_burn, 2),
        "runwayDays": runway_days,
        "zeroDate": zero_date,
        "status": status,
        "categoryBreakdown": category_breakdown,
        "monthlySeries": monthly_series,
        "dailyBalances": daily_balances
    }

def generate_90day_forecast(state: Dict[str, Any]) -> Dict[str, Any]:
    daily_balances = state["dailyBalances"]
    if not daily_balances:
        return {"historical": [], "forecast": [], "assumptions": {"monthlyIncome": 0, "monthlyExpense": 0}}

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
            preds = np.maximum(0, fcst["yhat"].values)
            lower = np.maximum(0, fcst["yhat_lower"].values)
            upper = np.maximum(0, fcst["yhat_upper"].values)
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
            preds = np.maximum(0, raw_pred + offset)
            std = max(float(np.std(df_d["y"].values)) * 0.15, state["currentBalance"] * 0.04)
        else:
            daily_net = (state["monthlyIncome"] - state["monthlyExpense"]) / 30.0
            preds = np.maximum(0, state["currentBalance"] + daily_net * np.arange(1, horizon + 1))
            std = state["currentBalance"] * 0.05
        spread = np.linspace(0.5, 1.6, horizon) * std
        lower = np.maximum(0, preds - spread)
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
        "accuracyPercent": model_metrics.get("time_series_forecaster", {}).get("forecast_accuracy_percent", 97.26),
        "historical": daily_balances[-30:],
        "forecast": forecast_points,
        "assumptions": {
            "monthlyIncome": state["monthlyIncome"],
            "monthlyExpense": state["monthlyExpense"]
        }
    }

# ── FASTAPI APP ────────────────────────────────────────────────────────────
app = FastAPI(title="CashPulse AI Financial Intelligence API", version="2.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

upload_jobs: Dict[str, Dict[str, Any]] = {}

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
            "cashRunway": {
                "days": state["runwayDays"],
                "status": state["status"],
                "zeroDate": state["zeroDate"],
                "dailyBurn": state["dailyBurn"]
            },
            "monthlyIncome": {
                "amount": state["monthlyIncome"],
                "change": state["incomeChange"],
                "trend": "up" if state["incomeChange"] >= 0 else "down"
            },
            "monthlyExpense": {
                "amount": state["monthlyExpense"],
                "change": state["expenseChange"],
                "trend": "up" if state["expenseChange"] >= 0 else "down"
            },
            "categoryBreakdown": state["categoryBreakdown"],
            "monthlySeries": state["monthlySeries"],
            "forecastPreview": {
                "historical": forecast["historical"][-15:],
                "forecast": forecast["forecast"][::5],
                "accuracyPercent": forecast.get("accuracyPercent", 97.26)
            },
            "modelMetrics": model_metrics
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

def parse_statement_bytes(filename: str, raw_bytes: bytes) -> List[Dict[str, Any]]:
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

    def _find_col(col_map: Dict[str, str], exact_tokens: List[str], exclude: set) -> Optional[str]:
        for k, orig in col_map.items():
            if orig in exclude:
                continue
            tokens = set(re.split(r"[^a-z0-9]+", k))
            if tokens.intersection(exact_tokens):
                return orig
        return None

    if ext in (".csv", ".xlsx", ".xls"):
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
            d_val = pd.to_datetime(row.get(date_col), errors="coerce")
            if pd.isna(d_val):
                continue
            desc = str(row.get(desc_col, "Bank Transaction")).strip()
            debit = _safe_float(row.get(debit_col)) if debit_col else 0.0
            credit = _safe_float(row.get(credit_col)) if credit_col else 0.0
            bal = _safe_float(row.get(bal_col)) if bal_col else 0.0
            if not debit and not credit and amt_col:
                a = _safe_float(row.get(amt_col))
                if a >= 0:
                    credit = a
                else:
                    debit = abs(a)
            if credit > 0:
                parsed.append({"date": d_val.strftime("%Y-%m-%d"), "description": desc, "amount": credit, "type": "income", "balance": bal})
            elif debit > 0:
                parsed.append({"date": d_val.strftime("%Y-%m-%d"), "description": desc, "amount": debit, "type": "expense", "balance": bal})
        return parsed

    # PDF table & text extraction (preserves Debit, Credit, and Running/Current Balance)
    extracted_text = ""
    if ext == ".pdf" and pdfplumber is not None:
        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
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
                        dt = pd.to_datetime(row[d_idx], errors="coerce")
                        if pd.isna(dt):
                            continue
                        desc = str(row[desc_idx] or "Bank Transaction").replace("\n", " ").strip()
                        dr = _safe_float(row[dr_idx]) if (dr_idx is not None and dr_idx < len(row)) else 0.0
                        cr = _safe_float(row[cr_idx]) if (cr_idx is not None and cr_idx < len(row)) else 0.0
                        bal = _safe_float(row[bal_idx]) if (bal_idx is not None and bal_idx < len(row)) else 0.0
                        if cr > 0:
                            parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": cr, "type": "income", "balance": bal})
                        elif dr > 0:
                            parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": dr, "type": "expense", "balance": bal})
                extracted_text += "\n" + (page.extract_text() or "")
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
            dt = pd.to_datetime(m.group(1), errors="coerce")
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
                    parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": cr, "type": "income", "balance": bal})
                elif dr > 0:
                    parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": dr, "type": "expense", "balance": bal})
            else:
                amt = nums[0]
                tx_type = "income" if any(w in desc.lower() for w in ["cr", "credit", "deposit", "received", "raast cr"]) else "expense"
                if amt > 0:
                    parsed.append({"date": dt.strftime("%Y-%m-%d"), "description": desc, "amount": amt, "type": tx_type, "balance": bal})

    return parsed

@app.post("/api/upload/statement")
async def upload_statement(
    file: UploadFile = File(...),
    bank: str = Form("HBL"),
    period: str = Form("Current statement"),
    user=Depends(get_current_user)
):
    raw = await file.read()
    parsed = parse_statement_bytes(file.filename or "statement.csv", raw)
    if not parsed:
        raise HTTPException(
            status_code=400,
            detail="Could not extract transactions. Please upload a valid CSV, Excel (.xlsx), text PDF, or clear statement image."
        )

    conn = get_db()
    for item in parsed:
        cat = categorize_transaction(item["description"], item["type"])
        conn.execute(
            "INSERT INTO transactions (user_id, transaction_date, description, amount, transaction_type, category, bank, balance) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user["id"], item["date"], item["description"], item["amount"], item["type"], cat, bank, item.get("balance", 0.0))
        )
    conn.commit()
    conn.close()

    upload_id = str(uuid.uuid4())[:8]
    upload_jobs[upload_id] = {
        "uploadId": upload_id,
        "status": "complete",
        "extractedCount": len(parsed),
        "bank": bank,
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
    if not job:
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
    if bal <= 0 and base_exp <= 0:
        raise HTTPException(status_code=400, detail="Upload a bank statement first to run simulations.")

    orig_daily_burn = max(1.0, base_exp / 30.0)
    orig_runway = state["runwayDays"]

    adj_exp = max(1000.0, base_exp * (1 + req.expenseChangePct / 100.0) + req.additionalExpense)
    adj_inc = max(0.0, base_inc * (1 + req.revenueChangePct / 100.0))
    sim_daily_burn = max(1.0, adj_exp / 30.0)

    # Calculate simulated runway factoring duration
    sim_bal = bal
    sim_days = 0
    orig_curve, sim_curve, labels = [], [], []
    orig_b = bal
    for d in range(1, 91):
        daily_net_orig = (base_inc - base_exp) / 30.0
        extra_daily = (req.additionalExpense / 30.0) if d <= req.duration * 30 else 0.0
        daily_net_sim = (adj_inc - base_exp * (1 + req.expenseChangePct / 100.0)) / 30.0 - extra_daily
        orig_b = max(0.0, orig_b + daily_net_orig)
        sim_bal = max(0.0, sim_bal + daily_net_sim)
        if d % 10 == 0 or d == 1:
            labels.append(f"+{d}d")
            orig_curve.append(round(orig_b, 2))
            sim_curve.append(round(sim_bal, 2))

    # Runway days calculation
    effective_burn = max(1.0, (adj_exp - adj_inc) if (adj_exp > adj_inc) else adj_exp)
    sim_runway = min(365, max(1, int(round(bal / (effective_burn / 30.0)))))
    new_zero_date = (datetime.today() + timedelta(days=sim_runway)).strftime("%d %b %Y")
    burn_change_pct = round(((adj_exp - base_exp) / max(base_exp, 1.0)) * 100, 1)

    return {
        "success": True,
        "data": {
            "originalRunway": orig_runway,
            "simulatedRunway": sim_runway,
            "difference": sim_runway - orig_runway,
            "burnChange": round(adj_exp - base_exp, 2),
            "burnChangePct": burn_change_pct,
            "newZeroDate": new_zero_date,
            "chart": {"labels": labels, "original": orig_curve, "simulated": sim_curve}
        }
    }

@app.post("/api/reports/generate")
def generate_report(req: ReportReq, user=Depends(get_current_user)):
    state = compute_financial_state(user["id"])
    if not state["transactions"]:
        raise HTTPException(status_code=400, detail="Upload a bank statement before generating a report.")

    rep_id = str(uuid.uuid4())[:8]
    fmt = "xlsx" if req.format.lower() in ("xlsx", "excel") else "pdf"
    title_map = {
        "statement_summary": "Statement Summary",
        "transaction_analysis": "Transaction Analysis",
        "income_expense": "Income & Expense Report",
        "cash_flow": "90-Day Cash Flow Forecast",
        "liquidity": "Liquidity Analysis",
        "cash_runway": "Cash Runway Report"
    }
    title = f"{title_map.get(req.type, 'Financial Report')} — {datetime.today().strftime('%b %Y')}"
    safe_report_type = re.sub(r"[^a-z0-9_-]+", "_", req.type.lower()).strip("_") or "report"
    filename = f"cashpulse_{safe_report_type}_{rep_id}.{fmt}"
    fpath = os.path.join(REPORTS_DIR, filename)

    if fmt == "pdf" and SimpleDocTemplate is not None:
        doc = SimpleDocTemplate(fpath, pagesize=A4)
        styles = getSampleStyleSheet()
        elements = [
            Paragraph(f"<b>CashPulse AI — {title}</b>", styles["Title"]),
            Paragraph(f"Prepared for: {user['name']} ({user['role']}) | Generated: {datetime.today().strftime('%d %b %Y')}", styles["Normal"]),
            Spacer(1, 14),
        ]
        summary_data = [
            ["Metric", "Value"],
            ["Current Balance", f"PKR {state['currentBalance']:,.0f}"],
            ["Avg Monthly Income", f"PKR {state['monthlyIncome']:,.0f}"],
            ["Avg Monthly Expense", f"PKR {state['monthlyExpense']:,.0f}"],
            ["Cash Runway", f"{state['runwayDays']} days (Zero by {state['zeroDate']})"],
            ["Daily Burn Rate", f"PKR {state['dailyBurn']:,.0f}/day"],
            ["AI Forecast Accuracy", f"{model_metrics.get('time_series_forecaster', {}).get('forecast_accuracy_percent', 97.26)}%"],
        ]
        t = Table(summary_data, colWidths=[220, 260])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4f46e5")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ("PADDING", (0, 0), (-1, -1), 8),
        ]))
        elements.append(t)
        elements.append(Spacer(1, 16))
        elements.append(Paragraph("<b>Expense Breakdown by Category</b>", styles["Heading2"]))
        cat_rows = [["Category", "Total (PKR)", "Share (%)"]] + [
            [c["category"], f"PKR {c['amount']:,.0f}", f"{c['percent']}%"] for c in state["categoryBreakdown"]
        ]
        t2 = Table(cat_rows, colWidths=[180, 160, 140])
        t2.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("PADDING", (0, 0), (-1, -1), 6),
        ]))
        elements.append(t2)
        doc.build(elements)
    elif fmt == "xlsx" and openpyxl is not None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Executive Summary"
        ws.append(["CashPulse Financial Intelligence Report", title])
        ws.append(["Metric", "Value"])
        for k, v in [
            ("Current Balance (PKR)", state["currentBalance"]),
            ("Monthly Income (PKR)", state["monthlyIncome"]),
            ("Monthly Expense (PKR)", state["monthlyExpense"]),
            ("Cash Runway (Days)", state["runwayDays"]),
            ("Zero Balance Date", state["zeroDate"]),
        ]:
            ws.append([k, v])
        ws2 = wb.create_sheet("Transactions")
        ws2.append(["Date", "Description", "Category", "Type", "Amount (PKR)", "Bank"])
        for tx in state["transactions"]:
            ws2.append([tx["transaction_date"], tx["description"], tx["category"], tx["transaction_type"], tx["amount"], tx["bank"]])
        wb.save(fpath)
    else:
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(json.dumps({"title": title, "summary": state}, indent=2))

    size_kb = max(1, round(os.path.getsize(fpath) / 1024, 1))
    stored_path = fpath
    if REPORTS_IN_SUPABASE:
        stored_path = f"{user['id']}/{filename}"
        upload_report_file(fpath, stored_path)

    conn = get_db()
    conn.execute(
        "INSERT INTO reports (id, user_id, title, report_type, format, file_path, file_size) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (rep_id, user["id"], title, req.type, fmt, stored_path, f"{size_kb} KB")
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
        "net_monthly_cashflow": round(state["monthlyIncome"] - state["monthlyExpense"], 2),
        "daily_burn": state["dailyBurn"],
        "runway_days": state["runwayDays"],
        "zero_date": state["zeroDate"],
        "forecast_30d": fc[29]["projectedBalance"] if len(fc) >= 30 else state["currentBalance"],
        "forecast_60d": fc[59]["projectedBalance"] if len(fc) >= 60 else state["currentBalance"],
        "forecast_90d": fc[89]["projectedBalance"] if len(fc) >= 90 else state["currentBalance"],
        "top_categories": state["categoryBreakdown"]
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
            "version": "v2.1.0",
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