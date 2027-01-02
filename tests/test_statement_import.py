import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_bootstrap = tempfile.TemporaryDirectory(prefix="cashpulse-import-test-")
os.environ.update({
    "CASHPULSE_ENV": "test",
    "CASHPULSE_SECRET": "test-only-signing-secret",
    "CASHPULSE_DB_PATH": str(Path(_bootstrap.name) / "bootstrap.sqlite"),
    "DATABASE_URL": "",
    "SUPABASE_URL": "",
    "SUPABASE_SECRET_KEY": "",
    "SUPABASE_SERVICE_ROLE_KEY": "",
})
from backend import main
from backend.statement_security import StatementError


class StatementImportTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="cashpulse-import-")
        self.addCleanup(self.directory.cleanup)
        self.db_patch = patch.object(main, "DB_PATH", str(Path(self.directory.name) / "test.sqlite"))
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.url_patch = patch.object(main, "DATABASE_URL", "")
        self.url_patch.start()
        self.addCleanup(self.url_patch.stop)
        main.init_db()
        main._statement_previews.clear()
        self.addCleanup(main._statement_previews.clear)
        self.user = {"id": 1}
        self.raw = b"Date,Description,Debit,Credit,Balance\n2026-04-03,Rent,100,,900\n2026-04-04,Payment,,200,1100\n"

    def preview(self):
        return main.process_statement(self.raw, "test.csv", "Meezan", True, "", self.user)["data"]["previewToken"]

    def count(self):
        conn = main.get_db()
        try:
            return conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        finally:
            conn.close()

    def test_import_uses_preview_without_parsing_again(self):
        token = self.preview()
        self.assertEqual(self.count(), 0)
        with patch.object(main, "parse_and_categorize_statement", side_effect=AssertionError("parsed twice")):
            result = main.process_statement(self.raw, "test.csv", "Meezan", False, "", self.user, token)
        self.assertEqual(result["data"]["extractedCount"], 2)
        self.assertEqual(self.count(), 2)
        with self.assertRaises(StatementError) as error:
            main.process_statement(self.raw, "test.csv", "Meezan", False, "", self.user, token)
        self.assertEqual(error.exception.code, "PREVIEW_EXPIRED")

    def test_preview_is_bound_to_user_bank_and_file(self):
        token = self.preview()
        for raw, bank, user in [(self.raw + b"x", "Meezan", self.user),
                                (self.raw, "Other", self.user),
                                (self.raw, "Meezan", {"id": 2})]:
            with self.subTest(bank=bank, user=user), self.assertRaises(StatementError):
                main.process_statement(raw, "test.csv", bank, False, "", user, token)
        self.assertEqual(self.count(), 0)

    def test_duplicate_import_is_rejected(self):
        first, second = self.preview(), self.preview()
        main.process_statement(self.raw, "test.csv", "Meezan", False, "", self.user, first)
        with self.assertRaises(main.HTTPException) as error:
            main.process_statement(self.raw, "test.csv", "Meezan", False, "", self.user, second)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.count(), 2)

    def test_expired_preview_does_not_import(self):
        token = self.preview()
        with patch.object(main.time, "monotonic", return_value=float("inf")):
            with self.assertRaises(StatementError) as error:
                main.process_statement(self.raw, "test.csv", "Meezan", False, "", self.user, token)
        self.assertEqual(error.exception.code, "PREVIEW_EXPIRED")
        self.assertEqual(self.count(), 0)

    def test_pdf_busy_and_failed_parse_release_slot(self):
        main._pdf_parse_slots.acquire()
        try:
            with self.assertRaises(StatementError) as error:
                main.process_statement(b"pdf", "test.pdf", "HBL", True, "", self.user)
            self.assertEqual(error.exception.code, "STATEMENT_BUSY")
        finally:
            main._pdf_parse_slots.release()
        with patch.object(main, "parse_statement_bytes", side_effect=ValueError("bad PDF")):
            with self.assertRaises(StatementError):
                main.process_statement(b"pdf", "test.pdf", "HBL", True, "", self.user)
        self.assertTrue(main._pdf_parse_slots.acquire(blocking=False))
        main._pdf_parse_slots.release()

    def test_http_preview_and_import(self):
        account = main.register(main.RegisterReq(name="Test User", email="test@example.test", password="test-password"))
        auth = (b"authorization", ("Bearer " + account["token"]).encode())

        async def request(path, method, body=b"", content_type=b""):
            messages = []
            sent = False
            async def receive():
                nonlocal sent
                if sent:
                    return {"type": "http.disconnect"}
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                messages.append(message)
            headers = [(b"host", b"testserver"), auth, (b"content-type", content_type),
                       (b"content-length", str(len(body)).encode())]
            await main.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                            "method": method, "scheme": "http", "path": path, "raw_path": path.encode(),
                            "query_string": b"", "headers": headers, "server": ("testserver", 80),
                            "client": ("127.0.0.1", 1234)}, receive, send)
            status = next(m["status"] for m in messages if m["type"] == "http.response.start")
            data = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
            return status, json.loads(data)

        def multipart(fields):
            boundary = b"cashpulse-test-boundary"
            parts = [b'--' + boundary + b'\r\nContent-Disposition: form-data; name="file"; filename="statement.csv"\r\nContent-Type: text/csv\r\n\r\n' + self.raw + b'\r\n']
            for key, value in fields.items():
                parts.append(b'--' + boundary + b'\r\nContent-Disposition: form-data; name="' + key.encode() + b'"\r\n\r\n' + value.encode() + b'\r\n')
            return b''.join(parts) + b'--' + boundary + b'--\r\n'

        content_type = b"multipart/form-data; boundary=cashpulse-test-boundary"
        status, preview = asyncio.run(request("/api/upload/statement", "POST", multipart({"bank": "Meezan", "preview_only": "true"}), content_type))
        self.assertEqual(status, 200)
        self.assertEqual(self.count(), 0)
        with patch.object(main, "parse_and_categorize_statement", side_effect=AssertionError("parsed twice")):
            status, _ = asyncio.run(request("/api/upload/statement", "POST", multipart({"bank": "Meezan", "preview_only": "false", "preview_token": preview["data"]["previewToken"]}), content_type))
        self.assertEqual(status, 200)
        self.assertEqual(self.count(), 2)
        status, dashboard = asyncio.run(request("/api/dashboard/summary", "GET"))
        self.assertEqual(status, 200)
        self.assertEqual(dashboard["data"]["transactionCount"], 2)
