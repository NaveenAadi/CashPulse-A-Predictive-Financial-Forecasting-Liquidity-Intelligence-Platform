"""Shared financial calculations for CashPulse."""

import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, Optional


def _date(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _signed(tx: Dict[str, Any]) -> float:
    amount = abs(float(tx.get("amount") or 0))
    return amount if str(tx.get("transaction_type", "")).lower() == "income" else -amount


def calculate_runway(
    balance: Optional[float],
    monthly_income: float,
    monthly_expense: float,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Use net outflow for runway and gross expenses only for income-stop cover."""
    now = today or date.today()
    income = max(0.0, float(monthly_income))
    expense = max(0.0, float(monthly_expense))
    net = income - expense
    average_daily_spending = expense / 30.0
    net_daily_burn = max(0.0, -net / 30.0)
    coverage = (
        max(0, int(float(balance) / average_daily_spending))
        if balance is not None and balance > 0 and average_daily_spending > 0
        else 0 if balance is not None and balance <= 0
        else None
    )

    if net > 0:
        days, zero_date, status = coverage, None, "cash_flow_positive"
        reason = (
            "Monthly income exceeds expenses; coverage assumes income stops."
            if coverage is not None
            else "Monthly income exceeds expenses; balance or expense history is unavailable for coverage."
        )
    elif balance is None:
        days, zero_date, status = None, None, "unavailable"
        reason = "A current balance is unavailable because the ledger has no observed bank balance."
    elif balance <= 0:
        days, zero_date, status = 0, now.isoformat(), "critical"
        reason = "Current balance is at or below zero."
    elif net < 0:
        days = max(0, int(balance / net_daily_burn))
        zero_date = (now + timedelta(days=days)).isoformat()
        status = "critical" if days <= 30 else "warning" if days <= 60 else "healthy"
        reason = f"Net outflow is PKR {-net:,.0f} per month."
    else:
        days, zero_date, status = coverage, None, "healthy"
        reason = "Income equals expenses; coverage assumes income stops."

    return {
        "netMonthlyCashFlow": round(net, 2),
        "netMonthlyBurn": round(max(0.0, -net), 2),
        "netDailyBurn": round(net_daily_burn, 2),
        "averageDailySpending": round(average_daily_spending, 2),
        "expenseCoverageDays": coverage,
        "runwayDays": days,
        "zeroDate": zero_date,
        "status": status,
        "riskReason": reason,
    }


def _change(current: float, previous: float) -> Optional[float]:
    return round((current - previous) / abs(previous) * 100.0, 1) if previous else None


def calculate_financial_state(
    transactions: Iterable[Dict[str, Any]],
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Calculate dashboard metrics from dated, valid ledger transactions."""
    txs = [dict(tx) for tx in transactions]
    normalized = []
    for tx in txs:
        tx_date = _date(tx.get("transaction_date"))
        tx_type = str(tx.get("transaction_type", "")).lower()
        try:
            amount = abs(float(tx.get("amount") or 0))
        except (TypeError, ValueError):
            continue
        if tx_date is None or tx_type not in {"income", "expense"} or not math.isfinite(amount):
            continue
        normalized.append({
            "source": tx,
            "date": tx_date,
            "type": tx_type,
            "amount": amount,
            "signed": amount if tx_type == "income" else -amount,
            "bank": str(tx.get("bank") or "Unknown"),
        })
    normalized.sort(key=lambda item: (item["date"], item["source"].get("id", 0)))

    if not normalized:
        return {
            "transactions": txs, "currentBalance": None, "openingBalance": None,
            "balanceAvailable": False,
            "monthlyIncome": 0.0, "monthlyExpense": 0.0,
            "incomeChange": None, "expenseChange": None, "dailyBurn": 0.0,
            "netDailyBurn": 0.0, "averageDailySpending": 0.0,
            "monthlyBurn": 0.0, "netMonthlyBurn": 0.0, "netMonthlyCashFlow": 0.0,
            "expenseCoverageDays": 0, "runwayDays": 0, "zeroDate": None,
            "status": "empty", "riskReason": "No transactions are available.",
            "categoryBreakdown": [], "categoryTotal": 0.0, "monthlySeries": [],
            "monthlyHistory": [], "dailyBalances": [], "periodStart": None,
            "periodEnd": None, "transactionCount": 0, "banks": [], "lowestBalance": None,
        }

    by_bank = defaultdict(list)
    for item in normalized:
        try:
            balance = float(item["source"].get("balance") or 0)
        except (TypeError, ValueError):
            balance = 0.0
        item["balance"] = balance if math.isfinite(balance) else 0.0
        item["has_balance"] = bool(item["source"].get("balance_observed")) or item["balance"] != 0
        by_bank[item["bank"]].append(item)

    opening_by_bank, closing_by_bank = {}, {}
    for bank, items in by_bank.items():
        observed_indices = [index for index, item in enumerate(items) if item["has_balance"]]
        if observed_indices:
            first_index, last_index = observed_indices[0], observed_indices[-1]
            first, last = items[first_index], items[last_index]
            opening_by_bank[bank] = first["balance"] - sum(
                item["signed"] for item in items[:first_index + 1]
            )
            last_key = (last["date"], last["source"].get("id", 0))
            closing_by_bank[bank] = last["balance"] + sum(
                item["signed"] for item in items
                if (item["date"], item["source"].get("id", 0)) > last_key
            )
        else:
            opening_by_bank[bank] = None
            closing_by_bank[bank] = None
    balance_available = all(value is not None for value in closing_by_bank.values())
    opening_balance = sum(opening_by_bank.values()) if balance_available else None
    current_balance = sum(closing_by_bank.values()) if balance_available else None

    running_by_bank = dict(opening_by_bank) if balance_available else {}
    daily_totals = {}
    if balance_available:
        for item in normalized:
            if item["has_balance"]:
                running_by_bank[item["bank"]] = item["balance"]
            else:
                running_by_bank[item["bank"]] += item["signed"]
            daily_totals[item["date"]] = sum(running_by_bank.values())
    daily_balances = [
        {"date": dt.isoformat(), "balance": round(balance, 2)}
        for dt, balance in sorted(daily_totals.items())
    ]

    monthly = defaultdict(lambda: {"income": 0.0, "expense": 0.0})
    for item in normalized:
        month = item["date"].replace(day=1)
        monthly[month][item["type"]] += item["amount"]
    first_month, last_month = min(monthly), max(monthly)
    month = first_month
    while month <= last_month:
        monthly[month]
        month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    history = [
        {
            "month": month.strftime("%Y-%m"),
            "income": round(values["income"], 2),
            "expense": round(values["expense"], 2),
            "net": round(values["income"] - values["expense"], 2),
        }
        for month, values in sorted(monthly.items())
    ]
    recent = history[-3:]
    monthly_income = sum(row["income"] for row in recent) / len(recent)
    monthly_expense = sum(row["expense"] for row in recent) / len(recent)
    previous = history[-2] if len(history) > 1 else None
    income_change = _change(history[-1]["income"], previous["income"]) if previous else None
    expense_change = _change(history[-1]["expense"], previous["expense"]) if previous else None

    expense_categories = defaultdict(float)
    for item in normalized:
        if item["type"] == "expense":
            category = str(item["source"].get("category") or "Uncategorized").strip() or "Uncategorized"
            expense_categories[category] += item["amount"]
    category_total = sum(expense_categories.values())
    ordered_categories = sorted(expense_categories.items(), key=lambda row: row[1], reverse=True)
    category_breakdown = [{
        "category": category,
        "amount": round(amount, 2),
        "percent": round(amount / category_total * 100, 1) if category_total else 0.0,
        "isTotal": False,
    } for category, amount in ordered_categories[:6]]
    other = sum(amount for _, amount in ordered_categories[6:])
    category_breakdown.append({
        "category": "Other", "amount": round(other, 2),
        "percent": round(other / category_total * 100, 1) if category_total else 0.0,
        "isTotal": False,
    })
    if category_total:
        for item in category_breakdown[:-1]:
            item["percent"] = round(item["amount"] / category_total * 100, 1)
        category_breakdown[-1]["percent"] = round(
            100.0 - sum(item["percent"] for item in category_breakdown[:-1]), 1
        )
        category_breakdown.append({
            "category": "Total expenses", "amount": round(category_total, 2),
            "percent": 100.0, "isTotal": True,
        })

    runway = calculate_runway(current_balance, monthly_income, monthly_expense, today)
    return {
        "transactions": txs,
        "currentBalance": round(current_balance, 2) if current_balance is not None else None,
        "openingBalance": round(opening_balance, 2) if opening_balance is not None else None,
        "balanceAvailable": balance_available,
        "monthlyIncome": round(monthly_income, 2),
        "monthlyExpense": round(monthly_expense, 2),
        "incomeChange": income_change,
        "expenseChange": expense_change,
        "dailyBurn": runway["netDailyBurn"],
        "netDailyBurn": runway["netDailyBurn"],
        "averageDailySpending": runway["averageDailySpending"],
        "monthlyBurn": runway["netMonthlyBurn"],
        "netMonthlyBurn": runway["netMonthlyBurn"],
        "netMonthlyCashFlow": runway["netMonthlyCashFlow"],
        "expenseCoverageDays": runway["expenseCoverageDays"],
        "runwayDays": runway["runwayDays"],
        "zeroDate": runway["zeroDate"],
        "status": runway["status"],
        "riskReason": runway["riskReason"],
        "categoryBreakdown": category_breakdown,
        "categoryTotal": round(category_total, 2),
        "monthlySeries": history[-6:],
        "monthlyHistory": history,
        "dailyBalances": daily_balances[-365:],
        "periodStart": normalized[0]["date"].isoformat(),
        "periodEnd": normalized[-1]["date"].isoformat(),
        "transactionCount": len(normalized),
        "banks": sorted({item["bank"] for item in normalized}),
        "lowestBalance": min(row["balance"] for row in daily_balances) if daily_balances else None,
    }


def normalize_description(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
