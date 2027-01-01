import os
import re
import sqlite3
from typing import Dict, Any, Optional, Tuple
import joblib
import numpy as np
try:
    from backend.financial import calculate_financial_state, calculate_runway
except ImportError:
    from financial import calculate_financial_state, calculate_runway

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MODEL_PATH = os.path.join(BASE_DIR, "models", "chatbot_intent_model.joblib")

ROMAN_URDU_MARKERS = {
    "mera", "meri", "mere", "kitna", "kitne", "kitny", "kaise", "kesy", "kya", "kiya",
    "karun", "karna", "krna", "krny", "kroo", "kro", "karo", "batao", "btao", "btaoo",
    "bata", "dikhao", "kharcha", "kharchay", "mahine", "mahina", "din", "paise", "paisa",
    "agar", "agr", "rakhun", "rakhna", "hoga", "hogi", "nahi", "nhi", "bhai", "shukriya",
    "salam", "assalam", "alaikum", "assalamualaikum", "aoa", "nuksan", "faida", "bachat",
    "banda", "bande", "tankhwa", "aamdani", "kahan", "kyun", "behtar", "bachane", "barhega",
    "nikal", "hata", "kam", "zyada", "aik", "ek", "mjy", "mujhe", "apna", "apny", "wala",
    "wali", "wale", "toh", "mein", "haan", "hun", "hain", "rha", "rhi", "raha", "rahi"
}

REMOVE_WORDS = {"remove", "rmove", "remov", "fire", "firing", "layoff", "lay", "nikal", "hata", "dismiss", "terminate", "downsize", "let go"}
HIRE_WORDS = {"hire", "hiring", "add", "recruit", "rakh", "rakhun", "rakhna", "new", "naya", "naye"}
STAFF_WORDS = {"employee", "employe", "employees", "staff", "worker", "workers", "developer", "developers", "engineer", "accountant", "manager", "banda", "bande", "log", "team", "payroll"}
CUT_WORDS = {"cut", "reduce", "decrease", "lower", "trim", "kam", "ghata", "save", "bacha"}
REVENUE_WORDS = {"revenue", "sales", "income", "aamdani", "earning", "earnings"}

def preprocess_text(text: str) -> str:
    text = str(text).lower().strip()
    text = re.sub(r"\b\d+(?:,\d+)*(?:\.\d+)?\s*(?:k|lakh|lac|m|million)?\b", " <AMOUNT> ", text)
    text = re.sub(r"[^a-z0-9<>\s\-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text

def is_roman_urdu(text: str) -> bool:
    words = set(re.findall(r"[a-z]+", text.lower()))
    return len(words.intersection(ROMAN_URDU_MARKERS)) >= 1

def extract_entities(text: str) -> Dict[str, Any]:
    """Extracts PKR amount, employee count, duration (months), and percentage."""
    t = text.lower().replace(",", "")
    entities = {"amount": None, "count": 1, "months": 3, "percent": None}

    pct_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent)", t)
    if pct_m:
        entities["percent"] = float(pct_m.group(1))

    dur_m = re.search(r"(\d+)\s*(?:month|months|mahine|mahina|mo)\b", t)
    if dur_m:
        entities["months"] = max(1, int(dur_m.group(1)))

    cnt_m = re.search(
        r"\b(\d+)\s*(?:new\s+)?(?:employee|employe|employees|staff|developer|developers|worker|workers|engineer|engineers|sales|people|log|bande|banda|accountant|manager)\b",
        t
    )
    if cnt_m:
        entities["count"] = max(1, int(cnt_m.group(1)))

    lakh_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:lakh|lac|lacs|lakhs)\b", t)
    k_m = re.search(r"(\d+(?:\.\d+)?)\s*k\b", t)
    mill_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:m|million)\b", t)
    plain_m = re.findall(r"\b(\d{4,9}(?:\.\d+)?)\b", t)

    if lakh_m:
        entities["amount"] = float(lakh_m.group(1)) * 100000.0
    elif mill_m:
        entities["amount"] = float(mill_m.group(1)) * 1000000.0
    elif k_m:
        entities["amount"] = float(k_m.group(1)) * 1000.0
    elif plain_m:
        entities["amount"] = float(plain_m[0])

    return entities

def fmt_pkr(amount: Optional[float]) -> str:
    if amount is None:
        return "Unavailable"
    return f"PKR {round(float(amount)):,}"


def _runway_label(profile: Dict[str, Any], days: Optional[int] = None) -> str:
    status = profile.get("runway_status")
    if status == "cash_flow_positive":
        coverage = profile.get("expense_coverage_days")
        return f"Cash-flow positive; {coverage} days expense cover if income stopped" if coverage is not None else "Cash-flow positive; expense cover unavailable"
    if status == "unavailable":
        return "Runway unavailable: no observed current balance"
    value = profile.get("runway_days") if days is None else days
    return f"{value} days" if value is not None else "Runway unavailable"


def _scenario_runway(balance: Optional[float], income: float, expense: float) -> Dict[str, Any]:
    result = calculate_runway(balance, income, expense)
    return {
        "runway_status": result["status"],
        "runway_days": result["runwayDays"],
        "expense_coverage_days": result["expenseCoverageDays"],
    }

def load_user_financial_profile(
    db_path: Optional[str] = None,
    user_id: Optional[int] = None,
    user_name: Optional[str] = None,
    fallback_profile: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Loads the logged-in user's real name & real-time financial metrics from SQLite DB.
    Never hardcodes a specific person's name.
    """
    resolved_name = (user_name or "").strip()

    if db_path and user_id is not None and os.path.exists(db_path):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        if not resolved_name:
            u_row = conn.execute("SELECT name FROM users WHERE id = ?", (user_id,)).fetchone()
            if u_row and u_row["name"]:
                resolved_name = str(u_row["name"]).strip()
        rows = conn.execute(
            "SELECT * FROM transactions WHERE user_id = ? ORDER BY transaction_date ASC, id ASC",
            (user_id,)
        ).fetchall()
        conn.close()

        if rows:
            state = calculate_financial_state([dict(row) for row in rows])
            top_cats = [
                item for item in state["categoryBreakdown"]
                if not item.get("isTotal")
            ]
            return {
                "user_name": resolved_name,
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
                "forecast_30d": None,
                "forecast_60d": None,
                "forecast_90d": None,
                "top_categories": top_cats
            }

    if fallback_profile:
        prof = dict(fallback_profile)
        if resolved_name:
            prof["user_name"] = resolved_name
        elif "user_name" not in prof:
            prof["user_name"] = ""
        return prof

    return {
        "user_name": resolved_name,  # Empty string if guest -> no hardcoded student name!
        "current_balance": None,
        "monthly_income": 0.0,
        "monthly_expense": 0.0,
        "net_monthly_cashflow": 0.0,
        "daily_burn": 0.0,
        "average_daily_spending": 0.0,
        "runway_days": None,
        "runway_status": "unavailable",
        "expense_coverage_days": None,
        "zero_date": None,
        "forecast_30d": None,
        "forecast_60d": None,
        "forecast_90d": None,
        "top_categories": [],
    }


class CashPulseChatbot:
    def __init__(self, model_path: str = DEFAULT_MODEL_PATH):
        if not os.path.exists(model_path):
            raise FileNotFoundError(f"Trained chatbot model not found at {model_path}. Run train_chatbot.py first.")
        self.model = joblib.load(model_path)

    def predict_intent(self, message: str) -> Tuple[str, float]:
        cleaned = preprocess_text(message)
        probs = self.model.predict_proba([cleaned])[0]
        idx = int(np.argmax(probs))
        intent = str(self.model.classes_[idx])
        conf = round(float(probs[idx]), 4)

        # Semantic action disambiguation guardrail (prevents opposite-action confusion on heavy typos)
        words = set(re.findall(r"[a-z]+", message.lower()))
        has_staff = bool(words.intersection(STAFF_WORDS))
        has_remove = bool(words.intersection(REMOVE_WORDS)) or ("kam" in words and has_staff)
        has_hire = bool(words.intersection(HIRE_WORDS))

        if has_staff and has_remove and not has_hire:
            return "remove_employee_simulation", max(conf, 0.90)
        if has_staff and has_hire and not has_remove:
            return "hire_employee_simulation", max(conf, 0.90)

        return intent, conf

    PERSONAL_DATA_INTENTS = {
        "check_balance_summary", "check_cash_runway", "check_forecast",
        "expense_breakdown", "hire_employee_simulation",
        "remove_employee_simulation", "what_if_expense_simulation", "financial_advice"
    }

    def respond(
        self,
        message: str,
        user_name: Optional[str] = None,
        user_profile: Optional[Dict[str, Any]] = None,
        db_path: Optional[str] = None,
        user_id: Optional[int] = None,
        is_authenticated: bool = True,
        has_data: bool = True
    ) -> Dict[str, Any]:
        intent, confidence = self.predict_intent(message)
        entities = extract_entities(message)
        urdu = is_roman_urdu(message)
        p = load_user_financial_profile(
            db_path=db_path, user_id=user_id, user_name=user_name, fallback_profile=user_profile
        )

        # Guard 1: Guest asking about private account metrics -> ask to log in
        if not is_authenticated and intent in self.PERSONAL_DATA_INTENTS:
            reply = (
                "Aap ke personal balance, cash runway, ya profit/loss calculations dekhne ke liye pehle **Sign In** ya **Create Account** karein. "
                "Login ke baad main aap ke live bank statement data par exact guidance dunga!"
                if urdu else
                "Please **Sign In** or **Create an Account** first so I can analyze your live balance, Cash Runway, and profit/loss scenarios securely."
            )
            return {
                "intent": intent,
                "confidence": confidence,
                "language": "Roman Urdu" if urdu else "English",
                "entities": entities,
                "reply": reply
            }

        # Guard 2: Logged-in user with no uploaded statement/transactions yet -> guide to upload first
        if is_authenticated and not has_data and intent in self.PERSONAL_DATA_INTENTS:
            name_part = f" {p['user_name']}" if p.get("user_name") else ""
            reply = (
                f"{'Assalam-o-Alaikum' + name_part + '! ' if name_part else ''}Aap ke account mein abhi koi bank statement ya transaction maujood nahi hai. "
                "Pehle sidebar se **Upload Statement** par jayein (CSV, Excel, PDF, ya scanned image upload karein) — us ke foran baad main aap ke real data par exact balance, runway, aur profit/loss bata dunga!"
                if urdu else
                f"{'Hi' + name_part + '! ' if name_part else ''}Your account doesn't have any transactions yet. "
                "Please upload a bank statement via **Upload Statement** in the sidebar (or add a transaction manually), and I'll instantly calculate your live Cash Runway, forecast, and hiring profit/loss!"
            )
            return {
                "intent": intent,
                "confidence": confidence,
                "language": "Roman Urdu" if urdu else "English",
                "entities": entities,
                "reply": reply
            }

        # Higher confidence threshold prevents forcing unrelated questions into wrong templates
        if confidence < 0.45 or intent == "out_of_scope":
            reply = (
                "Main **CashPulse** aur aap ke account ke cash-flow data mein madad kar sakta hun. "
                "Aap mujh se yeh pooch sakte hain:\n"
                "• Bank statement upload, transactions edit, ya PDF/Excel report download guide\n"
                "• Mera current balance, profit/loss, burn rate, ya Cash Runway\n"
                "• 90-day cash forecast aur top expenses\n"
                "• Employee hire ya remove karne ka profit/loss impact (e.g., '80k salary wala employee remove karun to kitna faida hoga?')"
                if urdu else
                "I can help with **CashPulse** and your account's cash-flow data. You can ask me about:\n"
                "• Uploading bank statements, managing transactions, or downloading PDF/Excel reports\n"
                "• Your live balance, monthly profit/loss, burn rate, or Cash Runway\n"
                "• Your 90-day cash forecast and top expense categories\n"
                "• Hiring or removing employees, cutting costs, or What-If scenarios (e.g., 'What if I remove 1 employee at 80k?')"
            )
            return {
                "intent": "out_of_scope" if intent == "out_of_scope" else "low_confidence_fallback",
                "confidence": confidence,
                "language": "Roman Urdu" if urdu else "English",
                "entities": entities,
                "reply": reply
            }

        reply = self._generate_response(intent, message, entities, p, urdu)
        return {
            "intent": intent,
            "confidence": confidence,
            "language": "Roman Urdu" if urdu else "English",
            "entities": entities,
            "reply": reply
        }

    def _generate_response(self, intent: str, raw_msg: str, ent: Dict[str, Any], p: Dict[str, Any], urdu: bool) -> str:
        bal = p["current_balance"]
        inc = p["monthly_income"]
        exp = p["monthly_expense"]
        net = p.get("net_monthly_cashflow", inc - exp)
        runway_label = _runway_label(p)
        name_part = f" {p['user_name']}" if p.get("user_name") else ""

        if intent == "greeting":
            return (
                f"Assalam-o-Alaikum{name_part}! Main CashPulse assistant hun. "
                "Aap mujh se web app guide, bank statement upload, cash runway, 90-day forecast, ya employee hire/remove karne ka profit/loss pooch sakte hain."
                if urdu else
                f"Hello{name_part}! I'm your CashPulse financial assistant. "
                "Ask me about using the platform, uploading statements, your Cash Runway, 90-day forecast, or simulating hiring/removing staff."
            )

        if intent == "goodbye":
            return (
                f"Allah Hafiz{name_part}! Jab bhi financial guidance ya CashPulse help chahiye ho, zaroor poochiye ga."
                if urdu else
                f"Goodbye{name_part}! Reach out anytime you need liquidity insights or help with CashPulse."
            )

        if intent == "app_upload_help":
            return (
                "Bank statement upload karne ka tarika:\n"
                "1. Left sidebar mein **Upload Statement** kholein.\n"
                "2. Apna bank select karein (**HBL, Meezan Bank, Bank Alfalah, ya UBL**).\n"
                "3. File drop karein: **CSV, Excel (.xlsx), Text PDF, ya clear Scanned Image (JPG/PNG)**.\n"
                "4. **Upload and parse statement** par click karein.\n"
                "*Tip:* Agar scan dhundla ho aur OCR fail ho to bank app se CSV/Excel export kar ke upload karein."
                if urdu else
                "How to upload your bank statement:\n"
                "1. Open **Upload Statement** from the left sidebar.\n"
                "2. Choose your bank (**HBL, Meezan Bank, Bank Alfalah, or UBL**).\n"
                "3. Drop your file (**CSV, Excel .xlsx, Text PDF, or clear JPG/PNG**).\n"
                "4. Click **Upload and parse statement**.\n"
                "*Tip:* If a blurry photo fails OCR, upload the bank's native CSV/Excel export."
            )

        if intent == "transaction_management_help":
            return (
                "Transactions manage karne ka tarika:\n"
                "• **View / Search:** Sidebar mein **Transactions** tab kholein aur search bar, date, type (Income/Expense), ya category filter use karein.\n"
                "• **Add Manual Entry:** Upar **Add Transaction** button click karein (category khali chhor dein to description se category assign hogi).\n"
                "• **Edit / Delete:** Har row ke right side par **Pencil (Edit)** aur **Trash (Delete)** buttons maujood hain.\n"
                "• **Export:** **Export CSV** button se poora ledger Excel mein save kar lein."
                if urdu else
                "How to manage your transactions in CashPulse:\n"
                "• **Search & Filter:** Go to **Transactions** in the sidebar and filter by keyword, date, type, or category.\n"
                "• **Add Entry:** Click **Add Transaction** (leave category blank to assign one from the description).\n"
                "• **Edit or Delete:** Use the **Pencil** or **Trash** icons on the right side of any row.\n"
                "• **Export:** Click **Export CSV** to download your full ledger."
            )

        if intent == "report_export_help":
            return (
                "CA-style PDF ya Excel report download karne ka tarika:\n"
                "1. Sidebar mein **Reports & Export** tab par jayein.\n"
                "2. **Report Type** select karein (Statement Summary, Transaction Analysis, Income & Expense, 90-Day Forecast, Liquidity, ya Cash Runway).\n"
                "3. **Export Format** mein **PDF (.pdf)** ya **Excel (.xlsx)** choose karein.\n"
                "4. **Generate & Save Report** par click karein — neeche history list mein **Download** button aa jayega."
                if urdu else
                "How to generate and download CA-style reports:\n"
                "1. Open **Reports & Export** from the sidebar.\n"
                "2. Pick a **Report Type** (Statement Summary, Transaction Analysis, Income & Expense, 90-Day Forecast, Liquidity, or Cash Runway).\n"
                "3. Select **PDF (.pdf)** or **Excel (.xlsx)**.\n"
                "4. Click **Generate & Save Report**, then hit **Download** from your report history."
            )

        if intent == "app_navigation_help":
            return (
                "CashPulse Web App ka quick guide:\n"
                "• **Dashboard:** Live balance, Cash Runway clock, aur monthly charts.\n"
                "• **Upload Statement:** Apni bank statement upload karein (pehle upload karne par hi dashboard populate hoga).\n"
                "• **Transactions:** Manual entries add/edit/delete aur filter karein.\n"
                "• **90-Day Forecast & Cash Runway:** Agle 90 din ke cash projections aur runway estimate.\n"
                "• **What-If Simulator:** Hiring, expense cuts, ya revenue changes test karein.\n"
                "• **Reports & Export:** PDF aur Excel reports download karein."
                if urdu else
                "Quick guide to CashPulse:\n"
                "• **Dashboard:** Live balance, Cash Runway clock, and monthly analytics.\n"
                "• **Upload Statement:** Import your bank statement first to populate all charts.\n"
                "• **Transactions:** Search, add, edit, or delete entries.\n"
                "• **90-Day Forecast & Cash Runway:** Cash projections and runway estimate.\n"
                "• **What-If Simulator:** Test hiring, cost cuts, or revenue changes.\n"
                "• **Reports & Export:** Download CA-style PDF and Excel reports."
            )

        if intent == "check_balance_summary":
            status_word = "PROFIT" if net >= 0 else "LOSS"
            return (
                f"Aap ke account ka live summary:\n"
                f"• **Current Balance:** {fmt_pkr(bal)}\n"
                f"• **Avg Monthly Income:** {fmt_pkr(inc)}\n"
                f"• **Avg Monthly Expense:** {fmt_pkr(exp)}\n"
                f"• **Monthly Net {status_word}:** {'+' if net >= 0 else '-'}{fmt_pkr(abs(net))}/month"
                if urdu else
                f"Your live financial summary:\n"
                f"• **Current Balance:** {fmt_pkr(bal)}\n"
                f"• **Avg Monthly Income:** {fmt_pkr(inc)}\n"
                f"• **Avg Monthly Expense:** {fmt_pkr(exp)}\n"
                f"• **Monthly Net {status_word}:** {'+' if net >= 0 else '-'}{fmt_pkr(abs(net))}/month"
            )

        if intent == "check_cash_runway":
            if p.get("runway_status") == "cash_flow_positive":
                coverage = p.get("expense_coverage_days")
                coverage_en = f"{coverage} days if income stopped" if coverage is not None else "unavailable"
                coverage_ur = f"aamdani rukne par {coverage} din" if coverage is not None else "dastyab nahin"
                return (
                    f"Aap ka monthly cash flow **positive** hai. Zero-balance date project nahin ki ja rahi.\n"
                    f"• **Expense cover:** {coverage_ur}\n"
                    f"• **Average daily spending:** {fmt_pkr(p.get('average_daily_spending'))}/day"
                    if urdu else
                    f"Your monthly cash flow is **positive**; no zero-balance date is projected.\n"
                    f"• **Expense cover:** {coverage_en}\n"
                    f"• **Average daily spending:** {fmt_pkr(p.get('average_daily_spending'))}/day"
                )
            if p.get("runway_status") == "unavailable":
                return (
                    "Current bank balance dastyab nahin, is liye cash runway calculate nahin ho sakta."
                    if urdu else
                    "Cash Runway is unavailable because the ledger has no observed bank balance."
                )
            risk = {
                "critical": "High risk",
                "warning": "Needs attention",
                "healthy": "Stable",
                "unavailable": "Unavailable",
            }.get(p.get("runway_status"), "Not calculated")
            return (
                f"Aap ka **Cash runway**:\n"
                f"• **Remaining Runway:** {runway_label}\n"
                f"• **Net daily burn:** {fmt_pkr(p['daily_burn'])}/day\n"
                f"• **Average daily spending:** {fmt_pkr(p.get('average_daily_spending'))}/day\n"
                f"• **Estimated zero-balance date:** {p['zero_date'] or 'Not projected'}\n"
                f"• **Risk status:** {risk}"
                if urdu else
                f"Your **Cash runway**:\n"
                f"• **Remaining Runway:** {runway_label}\n"
                f"• **Net daily burn:** {fmt_pkr(p['daily_burn'])}/day\n"
                f"• **Average daily spending:** {fmt_pkr(p.get('average_daily_spending'))}/day\n"
                f"• **Estimated zero-balance date:** {p['zero_date'] or 'Not projected'}\n"
                f"• **Risk status:** {risk}"
            )

        if intent == "check_forecast":
            if any(p.get(f"forecast_{day}d") is None for day in (30, 60, 90)):
                return (
                    "90-day forecast ke liye observed running balance wali statement darkar hai."
                    if urdu else
                    "A 90-day forecast needs statement history with observed running balances."
                )
            trend = "behtar (upward)" if p["forecast_90d"] >= bal else "kam (downward)"
            return (
                f"Aap ka **90-Day Cash Flow Forecast**:\n"
                f"• **Aaj:** {fmt_pkr(bal)}\n"
                f"• **30 Din Baad:** {fmt_pkr(p['forecast_30d'])}\n"
                f"• **60 Din Baad:** {fmt_pkr(p['forecast_60d'])}\n"
                f"• **90 Din Baad:** {fmt_pkr(p['forecast_90d'])}\n"
                f"Overall cash flow trend **{trend}** hai."
                if urdu else
                f"Your **90-Day Cash Flow Forecast**:\n"
                f"• **Today:** {fmt_pkr(bal)}\n"
                f"• **After 30 Days:** {fmt_pkr(p['forecast_30d'])}\n"
                f"• **After 60 Days:** {fmt_pkr(p['forecast_60d'])}\n"
                f"• **After 90 Days:** {fmt_pkr(p['forecast_90d'])}"
            )

        if intent == "expense_breakdown":
            cats = p.get("top_categories", [])
            lines = "\n".join([f"• **{c['category']}:** {fmt_pkr(c['amount'])} ({c['percent']}%)" for c in cats])
            return (
                f"Observed expense totals by category:\n{lines}"
                if urdu else
                f"Observed expense totals by category:\n{lines}"
            )

        if intent == "remove_employee_simulation":
            if ent["amount"] is None or ent["amount"] <= 0:
                return "Employee ki monthly salary batayein taa-ke sahi calculation ho." if urdu else "Please provide the employee's monthly salary so I can calculate this accurately."
            if bal is None:
                return "Current bank balance dastyab nahin; runway impact calculate nahin ho sakta." if urdu else "Runway impact is unavailable because no current bank balance was observed."
            per_emp = ent["amount"]
            cnt = ent["count"]
            months = ent["months"]
            saved_monthly = per_emp * cnt
            new_exp = max(0.0, exp - saved_monthly)
            new_net = inc - new_exp
            total_saved = saved_monthly * months
            new_runway = _scenario_runway(bal, inc, new_exp)
            return (
                f"**Employee Removal / Cost Saving Analysis** ({cnt} employee @ {fmt_pkr(per_emp)}/month, {months} months):\n"
                f"• **Monthly Payroll Saving:** +{fmt_pkr(saved_monthly)}/month ({months}-month total saving: **{fmt_pkr(total_saved)}**)\n"
                f"• **Monthly Expense:** {fmt_pkr(exp)} → **{fmt_pkr(new_exp)}**\n"
                f"• **Monthly Net Profit/Loss:** {'+' if net>=0 else '-'}{fmt_pkr(abs(net))} → **{'+' if new_net>=0 else '-'}{fmt_pkr(abs(new_net))}**\n"
                f"• **Cash Runway:** {runway_label} → **{_runway_label(new_runway)}**\n"
                f"• **Verdict:** Is change se monthly cash flow **{fmt_pkr(saved_monthly)}** improve hota hai."
                if urdu else
                f"**Employee Removal / Cost Saving Analysis** ({cnt} employee(s) @ {fmt_pkr(per_emp)}/month for {months} months):\n"
                f"• **Monthly Payroll Saving:** +{fmt_pkr(saved_monthly)}/month ({months}-month total saving: **{fmt_pkr(total_saved)}**)\n"
                f"• **Monthly Expense:** {fmt_pkr(exp)} → **{fmt_pkr(new_exp)}**\n"
                f"• **Monthly Net Profit/Loss:** {'+' if net>=0 else '-'}{fmt_pkr(abs(net))} → **{'+' if new_net>=0 else '-'}{fmt_pkr(abs(new_net))}**\n"
                f"• **Cash Runway:** {runway_label} → **{_runway_label(new_runway)}**\n"
                f"• **Recommendation:** Removing this payroll cost improves monthly cash flow by **{fmt_pkr(saved_monthly)}**."
            )

        if intent == "hire_employee_simulation":
            if ent["amount"] is None or ent["amount"] <= 0:
                return "Employee ki monthly salary batayein taa-ke sahi calculation ho." if urdu else "Please provide the employee's monthly salary so I can calculate this accurately."
            if bal is None:
                return "Current bank balance dastyab nahin; runway impact calculate nahin ho sakta." if urdu else "Runway impact is unavailable because no current bank balance was observed."
            per_emp = ent["amount"]
            cnt = ent["count"]
            months = ent["months"]
            added_monthly = per_emp * cnt
            new_exp = exp + added_monthly
            new_net = inc - new_exp
            total_cost = added_monthly * months
            new_runway = _scenario_runway(bal, inc, new_exp)
            verdict_ur = (
                f"Aap **monthly PROFIT ({fmt_pkr(new_net)}/month)** mein rahenge — aap yeh hiring afford kar sakte hain."
                if new_net >= 0 else
                f"Aap **monthly LOSS ({fmt_pkr(abs(new_net))}/month)** mein chale jayenge — pehle revenue barhana ya kharcha kam karna behtar hoga."
            )
            verdict_en = (
                f"You remain **profitable ({fmt_pkr(new_net)}/month)** — this hire is affordable."
                if new_net >= 0 else
                f"This puts you into a **monthly LOSS of {fmt_pkr(abs(new_net))}/month** — consider boosting revenue or trimming costs first."
            )
            return (
                f"**Employee Hiring Impact Analysis** ({cnt} employee @ {fmt_pkr(per_emp)}/month, {months} months):\n"
                f"• **Additional Payroll Cost:** +{fmt_pkr(added_monthly)}/month ({months}-month total: {fmt_pkr(total_cost)})\n"
                f"• **Monthly Net Profit/Loss:** {'+' if net>=0 else '-'}{fmt_pkr(abs(net))} → **{'+' if new_net>=0 else '-'}{fmt_pkr(abs(new_net))}**\n"
                f"• **Cash Runway:** {runway_label} → **{_runway_label(new_runway)}**\n"
                f"• **Verdict:** {verdict_ur}"
                if urdu else
                f"**Employee Hiring Impact Analysis** ({cnt} employee(s) @ {fmt_pkr(per_emp)}/month for {months} months):\n"
                f"• **Additional Payroll Cost:** +{fmt_pkr(added_monthly)}/month ({months}-month total: {fmt_pkr(total_cost)})\n"
                f"• **Monthly Net Profit/Loss:** {'+' if net>=0 else '-'}{fmt_pkr(abs(net))} → **{'+' if new_net>=0 else '-'}{fmt_pkr(abs(new_net))}**\n"
                f"• **Cash Runway:** {runway_label} → **{_runway_label(new_runway)}**\n"
                f"• **Recommendation:** {verdict_en}"
            )

        if intent == "what_if_expense_simulation":
            words = set(re.findall(r"[a-z]+", raw_msg.lower()))
            is_cut = bool(words.intersection(CUT_WORDS))
            is_rev = bool(words.intersection(REVENUE_WORDS))
            months = ent["months"]

            if is_rev:
                if ent["percent"] is None and ent["amount"] is None:
                    return "Income mein kitni PKR ya percent tabdeeli hogi?" if urdu else "Specify the income change as a PKR amount or percentage."
                delta = (inc * ent["percent"] / 100.0) if ent["percent"] is not None else ent["amount"]
                is_drop = any(w in words for w in {"drop", "drops", "fall", "falls", "decrease", "kam", "down", "less"})
                new_inc = max(0.0, inc - delta) if is_drop else (inc + delta)
                new_net = new_inc - exp
                scenario = _runway_label(_scenario_runway(bal, new_inc, exp))
                return (
                    f"**Revenue What-If Result** ({'-' if is_drop else '+'}{fmt_pkr(delta)}/month):\n"
                    f"• **New Monthly Income:** {fmt_pkr(new_inc)}\n"
                    f"• **New Monthly Profit/Loss:** {'+' if new_net>=0 else '-'}{fmt_pkr(abs(new_net))}\n"
                    f"• **Cash Runway:** {scenario}"
                    if urdu else
                    f"**Revenue Scenario Result** ({'-' if is_drop else '+'}{fmt_pkr(delta)}/month):\n"
                    f"• **Projected Monthly Income:** {fmt_pkr(new_inc)}\n"
                    f"• **Projected Monthly Profit/Loss:** {'+' if new_net>=0 else '-'}{fmt_pkr(abs(new_net))}\n"
                    f"• **Cash Runway:** {scenario}"
                )

            if ent["percent"] is None and ent["amount"] is None:
                return "Kharchon mein kitni PKR ya percent tabdeeli hogi?" if urdu else "Specify the expense change as a PKR amount or percentage."
            delta = (exp * ent["percent"] / 100.0) if ent["percent"] is not None else ent["amount"]
            new_exp = max(0.0, exp - delta) if is_cut else (exp + delta)
            new_net = inc - new_exp
            new_runway = _runway_label(_scenario_runway(bal, inc, new_exp))
            sign = "-" if is_cut else "+"
            return (
                f"**What-If Expense Result** ({sign}{fmt_pkr(delta)}/month, {months} months):\n"
                f"• **New Monthly Expense:** {fmt_pkr(new_exp)}\n"
                f"• **New Monthly Profit/Loss:** {'+' if new_net>=0 else '-'}{fmt_pkr(abs(new_net))}\n"
                f"• **Cash Runway:** {runway_label} → **{new_runway}**"
                if urdu else
                f"**What-If Expense Result** ({sign}{fmt_pkr(delta)}/month for {months} months):\n"
                f"• **Projected Monthly Expense:** {fmt_pkr(new_exp)}\n"
                f"• **Projected Monthly Profit/Loss:** {'+' if new_net>=0 else '-'}{fmt_pkr(abs(new_net))}\n"
                f"• **Cash Runway:** {runway_label} → **{new_runway}**"
            )

        if intent == "financial_advice":
            top = p.get("top_categories", [])
            cost_advice_ur = (
                f"1. **Top Cost Control:** Sab se bara kharcha **{top[0]['category']}** "
                f"({fmt_pkr(top[0]['amount'])} observed total) hai; 15% reduction is period mein "
                f"**{fmt_pkr(top[0]['amount'] * 0.15)}** bacha sakti hai.\n"
                if top else
                "1. **Top Cost Control:** Categorized expense data dastyab nahin.\n"
            )
            cost_advice_en = (
                f"1. **Optimize Top Cost:** Largest observed expense is **{top[0]['category']}** "
                f"({fmt_pkr(top[0]['amount'])} across the observed period); a 15% reduction would save "
                f"**{fmt_pkr(top[0]['amount'] * 0.15)}** over that period.\n"
                if top else
                "1. **Optimize Top Cost:** No categorized expense data is available.\n"
            )
            return (
                f"Aap ke live data ke mutabiq **CashPulse Action Plan**:\n"
                f"{cost_advice_ur}"
                f"2. **Cash Runway:** {runway_label}.\n"
                f"3. **Simulate First:** Koi bhi hiring ya bara kharcha karne se pehle mujh se profit/loss calculate karwa lein."
                if urdu else
                f"**Personalized Liquidity Advice** based on your data:\n"
                f"{cost_advice_en}"
                f"2. **Cash Runway:** {runway_label}.\n"
                f"3. **Test Before Committing:** Simulate any hiring or big purchase here before committing."
            )

        return "How can I assist you with CashPulse today?"
