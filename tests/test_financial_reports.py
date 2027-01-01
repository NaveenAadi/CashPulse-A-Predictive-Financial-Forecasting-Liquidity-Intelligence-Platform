import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.financial import calculate_financial_state, calculate_runway
from backend.reporting import REPORT_BUILDERS, build_report_model, render_pdf, render_xlsx
from chatbot.chatbot_engine import CashPulseChatbot


class FinancialReportTests(unittest.TestCase):
    def setUp(self):
        self.transactions = [
            {"id": 1, "transaction_date": "2026-01-03", "description": "Client A", "amount": 1000, "transaction_type": "income", "category": "Sales", "bank": "HBL", "balance": 11000},
            {"id": 2, "transaction_date": "2026-01-08", "description": "Office rent", "amount": 200, "transaction_type": "expense", "category": "Rent", "bank": "HBL", "balance": 10800},
            {"id": 3, "transaction_date": "2026-02-02", "description": "Client A", "amount": 1500, "transaction_type": "income", "category": "Sales", "bank": "HBL", "balance": 12300},
            {"id": 4, "transaction_date": "2026-02-09", "description": "Office rent", "amount": 300, "transaction_type": "expense", "category": "Rent", "bank": "HBL", "balance": 12000},
        ]
        self.state = calculate_financial_state(self.transactions, date(2026, 2, 28))
        self.forecast = {
            "engine": "Fixture forecast",
            "forecast": [
                {"day": day, "date": f"2026-03-{(day - 1) % 28 + 1:02d}", "projectedBalance": 12000 + day * 2, "lowerBound": 11900 + day * 2, "upperBound": 12100 + day * 2}
                for day in range(1, 91)
            ],
        }
        self.user = {"name": "Sample user", "role": "Accountant"}

    def test_six_report_types_have_distinct_section_headings(self):
        headings = {
            report_type: tuple(section["title"] for section in builder(self.state, self.forecast, date(2026, 2, 28)))
            for report_type, builder in REPORT_BUILDERS.items()
        }
        self.assertEqual(len(headings), 6)
        self.assertEqual(len(set(headings.values())), 6)
        self.assertIn("Monthly income, expense and net", headings["income_expense"])
        self.assertIn("Liquidity position", headings["liquidity"])

    def test_statement_totals_match_actual_transactions(self):
        model = build_report_model("statement_summary", self.state, self.forecast, self.user, date(2026, 2, 28))
        metrics = dict(model["sections"][0]["rows"])
        self.assertEqual(metrics["Total credits (PKR)"], 2500)
        self.assertEqual(metrics["Total debits (PKR)"], 500)
        self.assertEqual(metrics["Transaction count"], len(self.transactions))
        self.assertEqual(metrics["Opening balance (PKR)"], 10000)
        self.assertEqual(metrics["Closing balance (PKR)"], 12000)

    def test_liquidity_handles_multiple_obligations_due_on_same_day(self):
        transactions = [
            {"transaction_date": day, "description": name, "amount": 100,
             "transaction_type": "expense", "bank": "HBL"}
            for day in ("2026-01-05", "2026-02-05")
            for name in ("Office rent", "Internet bill")
        ]
        state = calculate_financial_state(transactions, date(2026, 2, 28))
        model = build_report_model("liquidity", state, {}, self.user, date(2026, 2, 28))
        self.assertEqual(len(model["sections"][1]["rows"]), 2)

    def test_report_types_reject_unknown_values(self):
        with self.assertRaises(ValueError):
            build_report_model("unknown", self.state, self.forecast, self.user)

    def test_cash_flow_and_runway_use_same_source_values(self):
        state = self.state
        self.assertEqual(state["monthlyIncome"], 1250)
        self.assertEqual(state["monthlyExpense"], 250)
        self.assertEqual(state["netMonthlyCashFlow"], 1000)
        self.assertEqual(state["averageDailySpending"], 8.33)
        self.assertEqual(state["netDailyBurn"], 0)
        runway = calculate_runway(12000, 1250, 250, date(2026, 2, 28))
        self.assertEqual(runway["status"], "cash_flow_positive")
        self.assertIsNone(runway["zeroDate"])
        self.assertEqual(runway["expenseCoverageDays"], 1440)

    def test_runway_handles_positive_negative_and_zero_balances(self):
        positive = calculate_runway(10000, 1200, 1000, date(2026, 2, 28))
        self.assertEqual(positive["status"], "cash_flow_positive")
        self.assertIsNone(positive["zeroDate"])
        self.assertEqual(positive["expenseCoverageDays"], 300)

        negative = calculate_runway(-100, 0, 300, date(2026, 2, 28))
        self.assertEqual(negative["status"], "critical")
        self.assertEqual(negative["zeroDate"], "2026-02-28")
        self.assertEqual(negative["netDailyBurn"], 10)

        zero_but_profitable = calculate_runway(0, 200, 100, date(2026, 2, 28))
        self.assertEqual(zero_but_profitable["status"], "cash_flow_positive")
        self.assertIsNone(zero_but_profitable["zeroDate"])
        self.assertEqual(zero_but_profitable["expenseCoverageDays"], 0)

    def test_explicit_zero_balance_is_distinct_from_missing_balance(self):
        zero_balance_tx = {
            "transaction_date": "2026-02-01",
            "amount": 10,
            "transaction_type": "expense",
            "category": "Supplies",
            "bank": "HBL",
            "balance": 0,
            "balance_observed": True,
        }
        state = calculate_financial_state([zero_balance_tx], date(2026, 2, 28))
        self.assertTrue(state["balanceAvailable"])
        self.assertEqual(state["currentBalance"], 0)
        self.assertEqual(state["status"], "critical")

        no_balance_tx = dict(zero_balance_tx, balance_observed=False)
        state = calculate_financial_state([no_balance_tx], date(2026, 2, 28))
        self.assertFalse(state["balanceAvailable"])
        self.assertIsNone(state["currentBalance"])
        self.assertEqual(state["status"], "unavailable")

    def test_category_breakdown_includes_other_and_reconciles_to_total(self):
        transactions = [
            {
                "transaction_date": "2026-02-01",
                "amount": amount,
                "transaction_type": "expense",
                "category": "Category " + str(amount),
            }
            for amount in range(10, 80, 10)
        ]
        state = calculate_financial_state(transactions, date(2026, 2, 28))
        rows = state["categoryBreakdown"]
        details = [row for row in rows if not row["isTotal"]]
        self.assertEqual(details[-1]["category"], "Other")
        self.assertEqual(sum(row["amount"] for row in details), state["categoryTotal"])
        self.assertAlmostEqual(sum(row["percent"] for row in details), 100)
        self.assertEqual(rows[-1]["amount"], state["categoryTotal"])
        self.assertEqual(rows[-1]["percent"], 100)

    def test_chatbot_describes_positive_cash_flow_without_a_zero_date(self):
        chatbot = CashPulseChatbot.__new__(CashPulseChatbot)
        profile = {
            "current_balance": 15000,
            "monthly_income": 1200,
            "monthly_expense": 1000,
            "net_monthly_cashflow": 200,
            "daily_burn": 0,
            "average_daily_spending": 33.33,
            "runway_days": 450,
            "runway_status": "cash_flow_positive",
            "expense_coverage_days": 450,
            "zero_date": None,
        }
        reply = chatbot._generate_response("check_cash_runway", "", {}, profile, False)
        self.assertIn("cash flow is **positive**", reply)
        self.assertIn("no zero-balance date is projected", reply)
        self.assertIn("450 days if income stopped", reply)

    def test_pdf_and_excel_render_the_same_figures_for_each_type(self):
        import openpyxl
        import pdfplumber

        with TemporaryDirectory() as output_dir:
            for report_type in REPORT_BUILDERS:
                with self.subTest(report_type=report_type):
                    model = build_report_model(
                        report_type, self.state, self.forecast, self.user, date(2026, 2, 28)
                    )
                    pdf_path = Path(output_dir) / f"{report_type}.pdf"
                    xlsx_path = Path(output_dir) / f"{report_type}.xlsx"
                    render_pdf(model, str(pdf_path))
                    render_xlsx(model, str(xlsx_path))

                    with pdfplumber.open(pdf_path) as pdf:
                        pdf_text = "\n".join(page.extract_text() or "" for page in pdf.pages)
                    workbook = openpyxl.load_workbook(xlsx_path, data_only=True)
                    excel_values = [
                        cell.value
                        for row in workbook.active.iter_rows()
                        for cell in row
                        if cell.value is not None
                    ]
                    self.assertIn(model["title"], pdf_text)
                    for section in model["sections"]:
                        self.assertIn(section["title"], pdf_text)
                        self.assertIn(section["title"], excel_values)
                        for row in section["rows"]:
                            for index, value in enumerate(row):
                                if isinstance(value, float) and "PKR" in section["columns"][index]:
                                    self.assertIn(f"PKR {value:,.2f}", pdf_text)
                                if isinstance(value, (int, float)):
                                    self.assertIn(value, excel_values)


if __name__ == "__main__":
    unittest.main()
