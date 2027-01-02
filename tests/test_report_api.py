import asyncio
import json
from io import BytesIO
import os
import tempfile
import unittest
import time
from unittest.mock import patch
from pathlib import Path

_test_dir = tempfile.TemporaryDirectory(prefix="cashpulse-report-api-")
os.environ.update({
    "CASHPULSE_ENV": "test",
    "CASHPULSE_SECRET": "test-only-signing-secret",
    "CASHPULSE_DB_PATH": str(Path(_test_dir.name) / "test.sqlite"),
    "DATABASE_URL": "",
    "SUPABASE_URL": "",
    "SUPABASE_SECRET_KEY": "",
    "SUPABASE_SERVICE_ROLE_KEY": "",
})

from fastapi import HTTPException

from backend import main
from backend.main import ReportReq, SimulatorReq
from backend.statement_security import StatementError

main.REPORTS_DIR = _test_dir.name


class ReportApiTests(unittest.TestCase):
    def test_private_storage_report_round_trip(self):
        files = {}

        def storage(request, timeout):
            self.assertEqual(timeout, 30)
            self.assertEqual(dict((k.lower(), v) for k, v in request.header_items())["apikey"], "test-key")
            method = request.get_method()
            if method == "DELETE":
                for key in json.loads(request.data)["prefixes"]:
                    files.pop("https://storage.example.test/storage/v1/object/reports/" + key, None)
                return BytesIO(b"{}")
            if method == "POST":
                files[request.full_url] = request.data
                return BytesIO(b"{}")
            return BytesIO(files[request.full_url])

        conn = main.get_db()
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash) VALUES (?, ?, ?, ?)",
            (13, "Storage Test", "storage@example.test", "not-used"),
        )
        conn.execute(
            "INSERT INTO transactions (user_id, transaction_date, description, amount, transaction_type, category, bank) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (13, "2026-01-03", "Office rent", 200, "expense", "Rent", "HBL"),
        )
        conn.commit()
        conn.close()
        user = {"id": 13, "name": "Storage Test", "role": "Accountant"}
        with patch.multiple(main, REPORTS_IN_SUPABASE=True, SUPABASE_URL="https://storage.example.test",
                            SUPABASE_REPORTS_BUCKET="reports", SUPABASE_API_KEY="test-key",
                            SUPABASE_SECRET_KEY="test-key"), patch.object(main, "urlopen", side_effect=storage):
            for fmt, signature in (("xlsx", b"PK"), ("pdf", b"%PDF")):
                result = main.generate_report(ReportReq(type="transaction_analysis", format=fmt), user)
                report_id = result["data"]["id"]
                response = main.download_report(report_id, user)
                self.assertTrue(response.body.startswith(signature))
            for key in list(files):
                main.delete_report_file(key.split("/object/reports/", 1)[1])
            self.assertFalse(files)

    def test_statement_processing_does_not_block_event_loop(self):
        def slow_processing(*args):
            time.sleep(0.3)
            return {"success": True}

        async def exercise():
            upload = main.UploadFile(filename="sample.csv", file=BytesIO(b"test"))
            task = asyncio.create_task(main.upload_statement(
                upload, bank="Meezan Bank", preview_only=True, password="",
                user={"id": 1},
            ))
            await asyncio.sleep(0.05)
            self.assertFalse(task.done())
            self.assertTrue((await task)["success"])

        with patch.object(main, "process_statement", side_effect=slow_processing):
            asyncio.run(exercise())

    def test_balance_warning_preserves_source_values(self):
        from backend.statement_layouts import balance_warnings

        rows = [
            {"date": "2026-01-01", "type": "income", "amount": 100, "balance": 100, "balance_observed": True},
            {"date": "2026-01-02", "type": "expense", "amount": 20, "balance": 80, "balance_observed": True},
            {"date": "2026-01-03", "type": "expense", "amount": 10, "balance": 75, "balance_observed": True},
        ]
        self.assertEqual(len(balance_warnings(rows)), 1)
        self.assertEqual(rows[-1]["balance"], 75)
        self.assertEqual(balance_warnings(rows[:2]), [])

    def test_available_balance_layout_preserves_multiline_rows(self):
        from reportlab.pdfgen import canvas

        output = BytesIO()
        doc = canvas.Canvas(output, pagesize=(600, 800))
        doc.setFont("Helvetica", 8)
        edges = [30, 125, 310, 405, 495, 575]
        for x in edges:
            doc.line(x, 550, x, 740)
        for y in [550, 610, 675, 715, 740]:
            doc.line(30, y, 575, y)
        for x, label in zip(edges, ["Txn Date", "Description", "Credit", "Debit", "Available Balance"]):
            doc.drawString(x + 3, 725, label)
        for y, values in [
            (690, ["03 Apr 2026", "Office rent", "", "-100.00", "900.00"]),
            (625, ["04 Apr 2026", "Client payment", "+200.00", "", "1100.00"]),
        ]:
            for x, value in zip(edges, values):
                doc.drawString(x + 3, y, value)
            doc.drawString(128, y - 12, "Additional details")
        doc.save()
        rows = main.parse_statement_bytes("sample.pdf", output.getvalue())
        self.assertEqual([(r["date"], r["type"], r["amount"], r["balance"]) for r in rows], [
            ("2026-04-03", "expense", 100, 900),
            ("2026-04-04", "income", 200, 1100),
        ])

    def test_negative_debits_and_day_first_pdf_dates(self):
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

        output = BytesIO()
        table = Table([
            ["Transaction Date", "Description", "Debit", "Credit", "Available Balance"],
            ["03/04/2026", "Office rent", "-100.00", "", "900.00"],
            ["04/04/2026", "Client payment", "", "200.00", "1100.00"],
        ])
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, "black")]))
        SimpleDocTemplate(output).build([table])
        rows = main.parse_statement_bytes("sample.pdf", output.getvalue())
        self.assertEqual([(r["date"], r["type"], r["amount"]) for r in rows], [
            ("2026-04-03", "expense", 100),
            ("2026-04-04", "income", 200),
        ])

    def test_statement_upload_returns_a_safe_parsed_row_preview(self):
        conn = main.get_db()
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash) VALUES (?, ?, ?, ?)",
            (10, "Upload Sample", "upload@example.test", "not-used"),
        )
        conn.commit()
        conn.close()
        user = {"id": 10, "name": "Upload Sample", "role": "SME Owner"}
        statement = BytesIO(
            b"Date,Description,Debit,Credit,Balance\n2026-03-01,Client payment,0,500,0\n"
        )
        response = asyncio.run(
            main.upload_statement(
                main.UploadFile(filename="statement.csv", file=statement),
                bank="HBL",
                period="Current statement",
                user=user,
            )
        )
        preview = response["data"]["preview"][0]
        self.assertEqual(preview["date"], "2026-03-01")
        self.assertEqual(preview["amount"], 500)
        self.assertTrue(preview["category"])
        self.assertEqual(response["data"]["extractedCount"], 1)

    def test_malformed_pdf_and_excel_uploads_return_client_errors(self):
        user = {"id": 12, "name": "Upload Sample", "role": "SME Owner"}
        malformed_files = (
            ("broken.pdf", b"This is not a PDF"),
            ("broken.xlsx", b"This is not an Excel workbook"),
        )
        for filename, contents in malformed_files:
            with self.subTest(filename=filename), self.assertRaises(StatementError) as error:
                asyncio.run(
                    main.upload_statement(
                        main.UploadFile(filename=filename, file=BytesIO(contents)),
                        bank="HBL",
                        period="Current statement",
                        user=user,
                    )
                )
            self.assertEqual(error.exception.status, 400)
            self.assertEqual(error.exception.code, "FILE_DAMAGED")

    def test_statement_parser_marks_explicit_zero_balance(self):
        explicit_zero = main.parse_statement_bytes(
            "statement.csv",
            b"Date,Description,Debit,Credit,Balance\n2026-03-01,Closing payment,10,,0\n",
        )
        self.assertEqual(explicit_zero[0]["balance"], 0)
        self.assertTrue(explicit_zero[0]["balance_observed"])

        no_balance_column = main.parse_statement_bytes(
            "statement.csv",
            b"Date,Description,Debit,Credit\n2026-03-01,Closing payment,10,\n",
        )
        self.assertFalse(no_balance_column[0]["balance_observed"])

    def test_unknown_type_and_format_return_400(self):
        user = {"id": 8, "name": "Sample", "role": "Accountant"}
        with self.assertRaises(HTTPException) as type_error:
            main.generate_report(ReportReq(type="not_a_report"), user)
        self.assertEqual(type_error.exception.status_code, 400)

        with self.assertRaises(HTTPException) as format_error:
            main.generate_report(ReportReq(type="liquidity", format="csv"), user)
        self.assertEqual(format_error.exception.status_code, 400)

    def test_api_generates_a_distinct_document_per_type(self):
        conn = main.get_db()
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash) VALUES (?, ?, ?, ?)",
            (8, "Sample", "sample@example.test", "not-used"),
        )
        conn.execute(
            "INSERT INTO transactions (user_id, transaction_date, description, amount, transaction_type, category, bank, balance) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (8, "2026-01-03", "Client invoice", 1000, "income", "Sales", "HBL", 11000),
        )
        conn.execute(
            "INSERT INTO transactions (user_id, transaction_date, description, amount, transaction_type, category, bank, balance) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (8, "2026-01-04", "Office rent", 200, "expense", "Rent", "HBL", 10800),
        )
        conn.commit()
        conn.close()
        user = {"id": 8, "name": "Sample", "role": "Accountant"}

        titles = set()
        for report_type in main.REPORT_TITLES:
            result = main.generate_report(ReportReq(type=report_type, format="pdf"), user)
            self.assertTrue(result["success"])
            titles.add(result["data"]["title"])
            self.assertTrue((Path(main.REPORTS_DIR) / f"cashpulse_{report_type}_{result['data']['id']}.pdf").is_file())
        self.assertEqual(len(titles), 6)

    def test_simulator_preserves_positive_cash_flow_without_a_zero_date(self):
        conn = main.get_db()
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash) VALUES (?, ?, ?, ?)",
            (9, "Positive", "positive@example.test", "not-used"),
        )
        conn.execute(
            "INSERT INTO transactions "
            "(user_id, transaction_date, description, amount, transaction_type, category, bank, balance, balance_observed) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (9, "2026-02-01", "Client invoice", 1000, "income", "Sales", "HBL", 0, 1),
        )
        conn.commit()
        conn.close()
        user = {"id": 9, "name": "Positive", "role": "SME Owner"}

        positive = main.run_simulator(SimulatorReq(), user)["data"]
        self.assertEqual(positive["originalStatus"], "cash_flow_positive")
        self.assertEqual(positive["simulatedStatus"], "cash_flow_positive")
        self.assertIsNone(positive["newZeroDate"])

        outflow_scenario = main.run_simulator(
            SimulatorReq(additionalExpense=100, revenueChangePct=-100), user
        )["data"]
        self.assertEqual(outflow_scenario["simulatedStatus"], "critical")
        self.assertIsNotNone(outflow_scenario["newZeroDate"])


if __name__ == "__main__":
    unittest.main()
