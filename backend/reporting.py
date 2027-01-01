"""Report-specific content builders and shared PDF/Excel renderers."""

import math
import re
import statistics
from pathlib import Path
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from html import escape
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

if __package__:
    from .financial import calculate_runway, normalize_description
else:
    from financial import calculate_runway, normalize_description

BRAND_ICON = Path(__file__).resolve().parents[1] / "frontend" / "assets" / "brand" / "app-icon-180.png"

REPORT_TITLES = {
    "statement_summary": "Statement Summary",
    "transaction_analysis": "Transaction Analysis",
    "income_expense": "Income & Expense Report",
    "liquidity": "Liquidity Analysis",
    "cash_flow": "90-Day Cash Flow Forecast",
    "cash_runway": "Cash Runway Report",
}

REPORT_DESCRIPTIONS = {
    "statement_summary": "Period, banks, balances, credits, debits and transaction count.",
    "transaction_analysis": "Category activity, largest transactions, recurring payments and unusual amounts.",
    "income_expense": "Monthly net results, income sources, expense categories and month-over-month change.",
    "liquidity": "Cash flow, expense coverage, observed low balance, obligations and risk reason.",
    "cash_flow": "30-, 60- and 90-day balance projections, ranges, low point and assumptions.",
    "cash_runway": "Net burn calculation and four expense-cut or income-drop scenarios.",
}


def _section(title: str, columns: Iterable[str], rows: Iterable[Iterable[Any]], note: str = "") -> Dict[str, Any]:
    return {"title": title, "columns": list(columns), "rows": [list(row) for row in rows], "note": note}


def _valid_transactions(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    result = []
    for tx in state.get("transactions", []):
        try:
            tx_date = date.fromisoformat(str(tx["transaction_date"])[:10])
            amount = abs(float(tx.get("amount") or 0))
        except (KeyError, TypeError, ValueError):
            continue
        tx_type = str(tx.get("transaction_type", "")).lower()
        if tx_type in {"income", "expense"} and math.isfinite(amount):
            result.append({**tx, "_date": tx_date, "_amount": amount})
    return result


def _period_rows(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return state.get("monthlyHistory") or state.get("monthlySeries") or []


def _category_totals(transactions: List[Dict[str, Any]], tx_type: str) -> List[Tuple[str, int, float]]:
    totals = defaultdict(lambda: [0, 0.0])
    for tx in transactions:
        if tx["transaction_type"] == tx_type:
            category = str(tx.get("category") or "Uncategorized").strip() or "Uncategorized"
            totals[category][0] += 1
            totals[category][1] += tx["_amount"]
    return [(name, values[0], round(values[1], 2)) for name, values in sorted(totals.items())]


def _recurring_expenses(transactions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped = defaultdict(list)
    for tx in transactions:
        if tx["transaction_type"] == "expense":
            key = normalize_description(tx.get("description"))
            if key:
                grouped[key].append(tx)
    recurring = []
    for key, items in grouped.items():
        items.sort(key=lambda tx: tx["_date"])
        months = {tx["_date"].strftime("%Y-%m") for tx in items}
        if len(items) >= 2 and len(months) >= 2:
            intervals = [(b["_date"] - a["_date"]).days for a, b in zip(items, items[1:])]
            recurring.append({
                "description": str(items[-1].get("description") or key),
                "frequencyDays": int(statistics.median(intervals)),
                "averageAmount": round(sum(tx["_amount"] for tx in items) / len(items), 2),
                "lastDate": items[-1]["_date"],
                "count": len(items),
            })
    return recurring


def _statement_summary(state: Dict[str, Any], forecast: Dict[str, Any], today: date) -> List[Dict[str, Any]]:
    txs = _valid_transactions(state)
    credits = sum(tx["_amount"] for tx in txs if tx["transaction_type"] == "income")
    debits = sum(tx["_amount"] for tx in txs if tx["transaction_type"] == "expense")
    dates = [tx["_date"] for tx in txs]
    rows = [
        ("Period covered", f"{min(dates).isoformat()} to {max(dates).isoformat()}" if dates else "Unavailable"),
        ("Banks", ", ".join(sorted({str(tx.get("bank") or "Unknown") for tx in txs})) or "Unavailable"),
        ("Opening balance (PKR)", state.get("openingBalance") if state.get("openingBalance") is not None else "Unavailable: no observed running balance"),
        ("Closing balance (PKR)", state.get("currentBalance") if state.get("currentBalance") is not None else "Unavailable: no observed running balance"),
        ("Total credits (PKR)", round(credits, 2)),
        ("Total debits (PKR)", round(debits, 2)),
        ("Transaction count", len(txs)),
    ]
    return [_section("Statement overview", ("Metric", "Value"), rows)]


def _transaction_analysis(state: Dict[str, Any], forecast: Dict[str, Any], today: date) -> List[Dict[str, Any]]:
    txs = _valid_transactions(state)
    categories = Counter()
    sums = defaultdict(float)
    for tx in txs:
        category = str(tx.get("category") or "Uncategorized")
        categories[category] += 1
        sums[category] += tx["_amount"]
    category_rows = [
        (category, count, round(sums[category], 2))
        for category, count in sorted(categories.items())
    ] or [("No categorized activity", None, None)]
    if categories:
        category_rows.append(("Total", sum(categories.values()), round(sum(sums.values()), 2)))
    largest = sorted(txs, key=lambda tx: tx["_amount"], reverse=True)[:5]
    largest_rows = [
        (tx["_date"].isoformat(), str(tx.get("description") or ""),
         tx["transaction_type"], tx["_amount"])
        for tx in largest
    ] or [("Insufficient data", None, None, None)]

    recurring = _recurring_expenses(txs)
    recurring_rows = [
        (item["description"], item["count"], item["averageAmount"],
         f"About every {item['frequencyDays']} days")
        for item in recurring
    ] or [("Insufficient history to identify recurring payments", None, None, None)]

    amounts = [tx["_amount"] for tx in txs]
    unusual_rows = []
    if len(amounts) >= 4:
        q1, q3 = statistics.quantiles(amounts, n=4, method="inclusive")[0], statistics.quantiles(amounts, n=4, method="inclusive")[2]
        threshold = q3 + 1.5 * (q3 - q1)
        unusual_rows = [
            (tx["_date"].isoformat(), str(tx.get("description") or ""),
             tx["_amount"], round(threshold, 2))
            for tx in txs if tx["_amount"] > threshold
        ]
        unusual_note = "Unusual means above Q3 + 1.5 x IQR for transaction amounts."
        if not unusual_rows:
            unusual_rows = [("None identified by the stated rule", None, None, None)]
    else:
        unusual_rows = [("Insufficient data: at least four transactions are required.", None, None, None)]
        unusual_note = "Outlier screening uses Q3 + 1.5 x IQR; no threshold is inferred from fewer than four transactions."

    return [
        _section("Category activity", ("Category", "Count", "Total (PKR)"), category_rows),
        _section("Largest transactions", ("Date", "Description", "Type", "Amount (PKR)"), largest_rows),
        _section("Recurring payment history", ("Description", "Occurrences", "Average (PKR)", "Observed cadence"), recurring_rows),
        _section("Unusual transaction screening", ("Date", "Description", "Amount (PKR)", "Screening threshold (PKR)"), unusual_rows, unusual_note),
    ]


def _income_expense(state: Dict[str, Any], forecast: Dict[str, Any], today: date) -> List[Dict[str, Any]]:
    txs = _valid_transactions(state)
    monthly_rows = [
        (row["month"], float(row["income"]), float(row["expense"]), float(row.get("net", row["income"] - row["expense"])))
        for row in _period_rows(state)
    ]
    if not monthly_rows:
        monthly_rows = [("Insufficient dated transactions", None, None, None)]

    income_sources = defaultdict(float)
    for tx in txs:
        if tx["transaction_type"] == "income":
            source = str(tx.get("description") or tx.get("category") or "Unspecified source").strip()
            income_sources[source] += tx["_amount"]
    source_rows = [(name, round(amount, 2)) for name, amount in sorted(income_sources.items(), key=lambda row: row[1], reverse=True)]
    if not source_rows:
        source_rows = [("No income transactions in this period", None)]

    expense_categories = _category_totals(txs, "expense")
    expense_rows = [(name, count, amount) for name, count, amount in expense_categories]
    if expense_categories:
        expense_rows.append((
            "Total",
            sum(row[1] for row in expense_categories),
            round(sum(row[2] for row in expense_categories), 2),
        ))
    if not expense_rows:
        expense_rows = [("No expense transactions in this period", None, None)]

    if len(monthly_rows) >= 2 and monthly_rows[-2][2] not in (0, None):
        previous, current = monthly_rows[-2], monthly_rows[-1]
        change = round((current[2] - previous[2]) / abs(previous[2]) * 100, 1)
        change_row = (previous[0], current[0], current[2] - previous[2], change)
        change_note = "Expense change is compared with the immediately preceding calendar month."
    else:
        change_row = ("Insufficient prior-month expense data", None, None, None)
        change_note = "A percentage change is shown only when the previous month has non-zero expenses."
    return [
        _section("Monthly income, expense and net", ("Month", "Income (PKR)", "Expense (PKR)", "Net (PKR)"), monthly_rows),
        _section("Income by source", ("Source / description", "Income (PKR)"), source_rows),
        _section("Expense by category", ("Category", "Transaction count", "Expense (PKR)"), expense_rows),
        _section("Change from previous month", ("Previous month", "Current month", "Expense change (PKR)", "Expense change (%)"), [change_row], change_note),
    ]


def _liquidity(state: Dict[str, Any], forecast: Dict[str, Any], today: date) -> List[Dict[str, Any]]:
    balance = state.get("currentBalance")
    income = float(state.get("monthlyIncome") or 0)
    expense = float(state.get("monthlyExpense") or 0)
    runway = calculate_runway(balance, income, expense, today)
    coverage = runway["expenseCoverageDays"]
    coverage_text = f"{coverage} days if income stopped" if coverage is not None else "Unavailable: no expense history"
    low = state.get("lowestBalance")
    txs = _valid_transactions(state)
    obligations = _recurring_expenses(txs)
    upcoming = []
    for item in obligations:
        days = max(1, item["frequencyDays"])
        due = item["lastDate"] + timedelta(days=days)
        while due <= today:
            due += timedelta(days=days)
        upcoming.append((due, item))
    upcoming_rows = [
        (due.isoformat(), item["description"], item["averageAmount"], item["frequencyDays"])
        for due, item in sorted(upcoming, key=lambda entry: (entry[0], entry[1]["description"]))
    ] or [("No upcoming items estimated", None, None, None)]
    return [
        _section("Liquidity position", ("Metric", "Value"), [
            ("Current balance (PKR)", balance if balance is not None else "Unavailable: no observed running balance"),
            ("Net monthly cash flow (PKR)", runway["netMonthlyCashFlow"]),
            ("Expense coverage", coverage_text),
            ("Lowest observed balance (PKR)", low if low is not None else "Insufficient balance history"),
            ("Risk level", runway["status"].replace("_", " ").title()),
            ("Risk reason", runway["riskReason"]),
        ]),
        _section(
            "Estimated upcoming recurring obligations",
            ("Estimated due date", "Observed description", "Average amount (PKR)", "Observed cadence (days)"),
            upcoming_rows,
            "Estimates use repeated expense descriptions observed in at least two different months; they are not confirmed future payments.",
        ),
    ]


def _cash_flow(state: Dict[str, Any], forecast: Dict[str, Any], today: date) -> List[Dict[str, Any]]:
    points = forecast.get("forecast") or []
    rows = []
    for day in (30, 60, 90):
        point = points[day - 1] if len(points) >= day else None
        rows.append(
            (day, point.get("date"), point.get("projectedBalance"),
             point.get("lowerBound"), point.get("upperBound"))
            if point else (day, "Insufficient forecast history", None, None, None)
        )
    lowest = min(points, key=lambda item: item["projectedBalance"]) if points else None
    low_rows = [
        (lowest.get("date"), lowest.get("day"), lowest.get("projectedBalance"))
    ] if lowest else [("Insufficient forecast data", None, None)]
    return [
        _section("Projected balance and forecast range", ("Horizon (days)", "Date", "Projected (PKR)", "Lower bound (PKR)", "Upper bound (PKR)"), rows),
        _section("Lowest projected point", ("Date", "Day", "Projected balance (PKR)"), low_rows),
        _section("Forecast assumptions", ("Assumption", "Value"), [
            ("Average monthly income (PKR)", float(state.get("monthlyIncome") or 0)),
            ("Average monthly expense (PKR)", float(state.get("monthlyExpense") or 0)),
            ("Forecast method", forecast.get("engine") or "Not available"),
            ("Model benchmark", "Not included; training holdout is not a user-specific accuracy measure."),
        ]),
    ]


def _cash_runway(state: Dict[str, Any], forecast: Dict[str, Any], today: date) -> List[Dict[str, Any]]:
    balance = state.get("currentBalance")
    income = float(state.get("monthlyIncome") or 0)
    expense = float(state.get("monthlyExpense") or 0)
    baseline = calculate_runway(balance, income, expense, today)
    if balance is None:
        calculation = "Runway is unavailable because the ledger has no observed running balance."
    elif baseline["netMonthlyBurn"] > 0:
        calculation = (
            f"PKR {expense:,.2f} spending - PKR {income:,.2f} income "
            f"= PKR {baseline['netMonthlyBurn']:,.2f} net monthly burn; "
            f"PKR {baseline['netDailyBurn']:,.2f} per day."
        )
    else:
        calculation = (
            f"PKR {income:,.2f} income - PKR {expense:,.2f} spending "
            f"= PKR {baseline['netMonthlyCashFlow']:,.2f} monthly net cash flow; "
            "there is no net burn."
        )
    rows = [
        ("Current balance (PKR)", balance if balance is not None else "Unavailable: no observed running balance"),
        ("Average monthly income (PKR)", income),
        ("Average monthly spending (PKR)", expense),
        ("Net monthly cash flow (PKR)", baseline["netMonthlyCashFlow"]),
        ("Net monthly burn (PKR)", baseline["netMonthlyBurn"]),
        ("Net daily burn (PKR)", baseline["netDailyBurn"]),
        ("Runway result", "Cash-flow positive" if baseline["status"] == "cash_flow_positive" else "Balance unavailable" if baseline["status"] == "unavailable" else f"{baseline['runwayDays']} days"),
        ("Zero-balance date", baseline["zeroDate"] or "Not projected while cash-flow positive"),
        ("Expense cover if income stopped", f"{baseline['expenseCoverageDays']} days" if baseline["expenseCoverageDays"] is not None else "Unavailable"),
        ("Calculation", calculation),
    ]
    scenarios = []
    for label, changed_income, changed_expense in (
        ("10% expense cut", income, expense * 0.90),
        ("20% expense cut", income, expense * 0.80),
        ("10% income drop", income * 0.90, expense),
        ("20% income drop", income * 0.80, expense),
    ):
        result = calculate_runway(balance, changed_income, changed_expense, today)
        scenarios.append((
            label, round(changed_income, 2), round(changed_expense, 2),
            round(result["netMonthlyCashFlow"], 2),
            "Cash-flow positive" if result["status"] == "cash_flow_positive" else "Balance unavailable" if result["status"] == "unavailable" else f"{result['runwayDays']} days",
            result["zeroDate"] or "Not projected",
        ))
    return [
        _section("Runway calculation", ("Step", "Value"), rows),
        _section("Expense and income scenarios", ("Scenario", "Monthly income (PKR)", "Monthly spending (PKR)", "Net cash flow (PKR)", "Runway result", "Zero-balance date"), scenarios),
    ]


REPORT_BUILDERS: Dict[str, Callable[[Dict[str, Any], Dict[str, Any], date], List[Dict[str, Any]]]] = {
    "statement_summary": _statement_summary,
    "transaction_analysis": _transaction_analysis,
    "income_expense": _income_expense,
    "liquidity": _liquidity,
    "cash_flow": _cash_flow,
    "cash_runway": _cash_runway,
}


def build_report_model(
    report_type: str,
    state: Dict[str, Any],
    forecast: Dict[str, Any],
    user: Dict[str, Any],
    today: Optional[date] = None,
) -> Dict[str, Any]:
    if report_type not in REPORT_BUILDERS:
        raise ValueError(f"Unknown report type: {report_type}")
    report_date = today or date.today()
    return {
        "type": report_type,
        "title": f"{REPORT_TITLES[report_type]} - {report_date.strftime('%b %Y')}",
        "preparedFor": str(user.get("name") or "Account holder"),
        "role": str(user.get("role") or "SME Owner"),
        "generatedOn": report_date.isoformat(),
        "sections": REPORT_BUILDERS[report_type](state, forecast, report_date),
    }


def _display(value: Any, column: str) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"PKR {value:,.2f}" if "PKR" in column else f"{value:,.2f}"
    if isinstance(value, int) and "PKR" in column:
        return f"PKR {value:,}"
    return str(value)


def render_pdf(model: Dict[str, Any], path: str) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    doc = SimpleDocTemplate(path, pagesize=A4, rightMargin=42, leftMargin=42, topMargin=42, bottomMargin=42)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("CashPulseTitle", parent=styles["Title"], textColor=colors.HexColor("#123c43"), alignment=TA_LEFT, spaceAfter=8)
    body_style = ParagraphStyle("CashPulseBody", parent=styles["BodyText"], fontSize=8, leading=10)
    section_style = ParagraphStyle("CashPulseSection", parent=styles["Heading2"], textColor=colors.HexColor("#123c43"), fontSize=12, spaceBefore=12, spaceAfter=6)
    elements = [
        Image(str(BRAND_ICON), width=28, height=28, hAlign="LEFT"),
        Paragraph("CashPulse | Financial report", styles["Heading3"]),
        Paragraph(escape(model["title"]), title_style),
        Paragraph(
            f"Prepared for: {escape(model['preparedFor'])} ({escape(model['role'])})"
            f" &nbsp;&nbsp; Generated: {escape(model['generatedOn'])}",
            body_style,
        ),
        Spacer(1, 12),
    ]
    available_width = A4[0] - 84
    for section in model["sections"]:
        elements.append(Paragraph(escape(section["title"]), section_style))
        data = [[Paragraph(escape(str(head)), body_style) for head in section["columns"]]]
        for row in section["rows"]:
            data.append([
                Paragraph(escape(_display(value, section["columns"][idx])), body_style)
                for idx, value in enumerate(row)
            ])
        table = LongTable(data, colWidths=[available_width / len(section["columns"])] * len(section["columns"]), repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#123c43")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d4dde0")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f7f7")]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        elements.append(table)
        if section["note"]:
            elements.extend([Spacer(1, 4), Paragraph(escape(section["note"]), body_style)])
    doc.build(elements)


def render_xlsx(model: Dict[str, Any], path: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.drawing.image import Image

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Financial Report"
    logo = Image(str(BRAND_ICON))
    logo.width = logo.height = 32
    sheet.add_image(logo, "G1")
    sheet.append(["CashPulse | Financial report", model["title"]])
    sheet.append(["Prepared for", model["preparedFor"], "Role", model["role"], "Generated", model["generatedOn"]])
    sheet.append([])
    teal_fill = PatternFill("solid", fgColor="123C43")
    white_bold = Font(color="FFFFFF", bold=True)
    divider = Side(style="hair", color="D4DDE0")
    row_num = 4
    for section in model["sections"]:
        sheet.cell(row_num, 1, section["title"]).font = Font(bold=True, color="123C43", size=12)
        row_num += 1
        for column_index, header in enumerate(section["columns"], 1):
            cell = sheet.cell(row_num, column_index, header)
            cell.fill = teal_fill
            cell.font = white_bold
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        row_num += 1
        for row in section["rows"]:
            for column_index, value in enumerate(row, 1):
                cell = sheet.cell(row_num, column_index, value)
                cell.border = Border(bottom=divider)
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if isinstance(value, (int, float)) and "PKR" in section["columns"][column_index - 1]:
                    cell.number_format = '"PKR" #,##0.00'
            row_num += 1
        if section["note"]:
            sheet.cell(row_num, 1, section["note"]).font = Font(italic=True, color="52656A")
            row_num += 1
        row_num += 1
    for column in sheet.columns:
        letter = column[0].column_letter
        longest = max((len(str(cell.value or "")) for cell in column), default=12)
        sheet.column_dimensions[letter].width = min(max(longest + 2, 14), 48)
    sheet.freeze_panes = "A4"
    sheet.sheet_view.showGridLines = False
    workbook.save(path)
