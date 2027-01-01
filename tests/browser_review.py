"""Local browser verification. Requires Playwright and installed Chrome."""
import io
import msoffcrypto
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request

from openpyxl import Workbook
from playwright.sync_api import sync_playwright
from reportlab.pdfgen import canvas
from reportlab.lib.pdfencrypt import StandardEncryption
from legacy_xls_fixture import encrypted_xls

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "screenshots" / "verification"
BASE = "http://127.0.0.1:58123"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env.update(CASHPULSE_ENV="test", CASHPULSE_SECRET="local-browser-test",
                   CASHPULSE_DB_PATH=str(Path(tmp) / "test.db"), DATABASE_URL="",
                   SUPABASE_URL="", SUPABASE_SECRET_KEY="", SUPABASE_SERVICE_ROLE_KEY="")
        log_path = Path(tmp) / "server.log"
        log_stream = log_path.open("w", encoding="utf-8")
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "58123"],
            cwd=ROOT, env=env, stdout=log_stream, stderr=log_stream,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            for _ in range(90):
                try:
                    urllib.request.urlopen(BASE + "/api/health", timeout=2).close()
                    break
                except OSError:
                    if server.poll() is not None:
                        raise RuntimeError("Server exited during startup")
                    time.sleep(1)
            else:
                raise RuntimeError("Server did not start")

            csv = b"Date,Description,Debit,Credit,Balance\n2026-01-02,Client payment,0,1000,11000\n2026-01-03,Office rent,200,0,10800\n"
            wb = Workbook()
            ws = wb.active
            ws.append(["Date", "Description", "Debit", "Credit", "Balance"])
            ws.append(["2026-02-02", "Supplier payment", 300, 0, 10500])
            buf = io.BytesIO()
            wb.save(buf)
            pdf = io.BytesIO()
            doc = canvas.Canvas(pdf)
            doc.drawString(50, 780, "2026-03-02 Office rent 100.00 0.00 10400.00")
            doc.save()
            files = [("fake.csv", csv), ("fake.xlsx", buf.getvalue()), ("fake.pdf", pdf.getvalue())]

            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    headless=True, args=["--disable-gpu"])
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.goto(BASE, wait_until="domcontentloaded")
                page.locator("#registerForm").wait_for(state="attached")
                for size, viewport in [("desktop", {"width": 1440, "height": 900}), ("mobile", {"width": 390, "height": 844})]:
                    page.set_viewport_size(viewport)
                    for theme in ["light", "dark"]:
                        page.evaluate("""dark => { localStorage.setItem('cp_theme', dark ? 'dark' : 'light'); applySavedTheme(); }""", theme == "dark")
                        page.screenshot(path=str(OUT / f"signin-{size}-{theme}.png"), full_page=True)
                page.set_viewport_size({"width": 1440, "height": 900})
                page.evaluate("localStorage.setItem('cp_theme', 'light'); applySavedTheme()")
                page.get_by_role("button", name="Create account").click()
                page.locator("#registerName").fill("Browser Tester")
                page.locator("#registerEmail").fill("browser@example.test")
                page.locator("#registerPassword").fill("test-password-123")
                page.locator("#registerBtn").click()
                page.locator("#appShell").wait_for(state="visible")
                page.locator('.nav-item[data-view="upload"]').click()
                for index, (name, data) in enumerate(files):
                    if index == 1:
                        transfer = page.evaluate_handle("""([name, bytes]) => {
                            const dt = new DataTransfer();
                            dt.items.add(new File([new Uint8Array(bytes)], name));
                            return dt;
                        }""", [name, list(data)])
                        page.locator("#bankDropZone").dispatch_event("drop", {"dataTransfer": transfer})
                    else:
                        page.locator("#fileInput").set_input_files({"name": name, "mimeType": "application/octet-stream", "buffer": data})
                    page.locator("#uploadProcessBtn").click()
                    page.locator("#uploadPreview").wait_for(state="visible")
                    before = page.evaluate("transactions.length")
                    assert page.evaluate("""async () => (await (await fetch('/api/transactions', {
                        headers: {Authorization: 'Bearer ' + authToken}
                    })).json()).data.transactions.length""") == before
                    page.locator("#uploadProcessBtn").dblclick()
                    page.get_by_text("Statement imported", exact=False).first.wait_for(state="visible")
                    page.wait_for_function("!statementBusy")
                    after = page.evaluate("transactions.length")
                    print(name, "preview/import", before, "->", after)
                    assert after == before + (2 if index == 0 else 1)
                    dashboard = page.evaluate("""async () => (await (await fetch('/api/dashboard/summary', {
                        headers: {Authorization: 'Bearer ' + authToken}
                    })).json()).data.transactionCount""")
                    assert dashboard == after
                page.locator("#fileInput").set_input_files({"name": "bad.pdf", "mimeType": "application/pdf", "buffer": b"invalid PDF"})
                page.locator("#uploadProcessBtn").click()
                page.locator("#uploadStatus.error").wait_for(state="visible")
                print("Bad PDF rejected", page.locator("#uploadStatus").inner_text())
                protected = io.BytesIO()
                doc = canvas.Canvas(protected, encrypt=StandardEncryption("statement-test"))
                doc.drawString(50, 780, "2026-04-02 Office rent 100.00 0.00 10300.00")
                doc.save()
                page.locator("#fileInput").set_input_files({
                    "name": "protected.pdf", "mimeType": "application/pdf", "buffer": protected.getvalue()
                })
                page.locator("#uploadProcessBtn").click()
                page.locator("#statementPasswordDialog").wait_for(state="visible")
                page.locator("#statementPasswordInput").fill("wrong")
                page.locator("#statementPasswordForm button[type=submit]").click()
                page.locator("#statementPasswordError").get_by_text("The password did not open this PDF.").wait_for()
                page.locator("#statementPasswordInput").fill("statement-test")
                page.locator("#statementPasswordForm button[type=submit]").click()
                page.locator("#statementPasswordDialog").wait_for(state="hidden")
                page.locator("#uploadPreview").wait_for(state="visible")
                assert page.evaluate("transactions.length") == 4
                page.locator("#uploadProcessBtn").click()
                page.wait_for_function("!statementBusy")
                assert page.evaluate("transactions.length") == 5
                print("Protected PDF password retry and import passed")
                wb = Workbook()
                ws = wb.active
                ws.append(["Date", "Description", "Debit", "Credit", "Balance"])
                ws.append(["2026-05-01", "Client payment", 0, 500, 10800])
                plain, encrypted = io.BytesIO(), io.BytesIO()
                wb.save(plain)
                plain.seek(0)
                msoffcrypto.OfficeFile(plain).encrypt("excel-test", encrypted)
                page.locator("#fileInput").set_input_files({
                    "name": "protected.xlsx", "mimeType": "application/octet-stream", "buffer": encrypted.getvalue()
                })
                page.locator("#uploadProcessBtn").click()
                page.locator("#statementPasswordDialog").wait_for(state="visible")
                page.locator("#statementPasswordInput").fill("wrong")
                page.locator("#statementPasswordForm button[type=submit]").click()
                page.locator("#statementPasswordError").get_by_text("The password did not open this statement.").wait_for()
                page.locator("#statementPasswordInput").fill("excel-test")
                page.locator("#statementPasswordForm button[type=submit]").click()
                page.locator("#statementPasswordDialog").wait_for(state="hidden")
                page.locator("#uploadPreview").wait_for(state="visible")
                assert page.evaluate("transactions.length") == 5
                page.locator("#uploadProcessBtn").click()
                page.wait_for_function("!statementBusy")
                assert page.evaluate("transactions.length") == 6
                print("Protected XLSX password retry and import passed")
                legacy = encrypted_xls()
                page.locator("#fileInput").set_input_files({
                    "name": "protected.xls", "mimeType": "application/vnd.ms-excel", "buffer": legacy
                })
                page.locator("#uploadProcessBtn").click()
                page.locator("#statementPasswordDialog").wait_for(state="visible")
                page.locator("#toggleStatementPassword").click()
                assert page.locator("#statementPasswordInput").get_attribute("type") == "text"
                page.locator("#toggleStatementPassword").click()
                page.locator("#statementPasswordInput").fill("legacy-test")
                page.locator("#statementPasswordInput").press("Enter")
                page.locator("#statementPasswordDialog").wait_for(state="hidden")
                page.locator("#uploadPreview").wait_for(state="visible")
                assert page.evaluate("transactions.length") == 6
                page.locator("#uploadProcessBtn").click()
                page.wait_for_function("!statementBusy")
                assert page.evaluate("transactions.length") == 7
                print("Protected XLS import passed")
                token = page.evaluate("authToken")
                def attempt(name, contents, password=None):
                    fields = {"file": {"name": name, "mimeType": "application/octet-stream", "buffer": contents}, "bank": "HBL"}
                    if password is not None:
                        fields["password"] = password
                    return page.request.post(BASE + "/api/upload/statement",
                                             headers={"Authorization": "Bearer " + token}, multipart=fields)
                for name, contents, password, status, code in [
                    ("broken.pdf", b"not a pdf", None, 400, "FILE_DAMAGED"),
                    ("empty.csv", b"Date,Description,Debit,Credit\n", None, 422, "NO_TRANSACTIONS"),
                    ("large.csv", b"x" * (10 * 1024 * 1024 + 1), None, 413, "FILE_TOO_LARGE"),
                    ("protected.xlsx", encrypted.getvalue(), None, 422, "PASSWORD_REQUIRED"),
                ]:
                    response = attempt(name, contents, password)
                    assert response.status == status and response.json()["code"] == code, (response.status, response.text())
                for _ in range(5):
                    response = attempt("protected.xlsx", encrypted.getvalue(), "wrong")
                    assert response.status == 422 and response.json()["code"] == "PASSWORD_INCORRECT"
                    assert "wrong" not in response.text()
                response = attempt("protected.xlsx", encrypted.getvalue(), "wrong")
                assert response.status == 429 and response.json()["code"] == "TOO_MANY_ATTEMPTS"
                response = attempt("fake.csv", csv)
                assert response.status == 409
                assert page.evaluate("""async () => (await (await fetch('/api/transactions', {
                    headers: {Authorization: 'Bearer ' + authToken}
                })).json()).data.transactions.length""") == 7
                print("Contract errors, rate limit and duplicate protection passed")
                page.locator('.nav-item[data-view="reports"]').click()
                page.locator("#genRepBtn").click()
                page.locator("#reportsList .rep-row").first.wait_for(state="visible")
                print("Report generated")
                page.wait_for_function("!document.querySelector('#toast').classList.contains('show')")
                page.wait_for_timeout(300)
                views = ["dashboard", "upload", "transactions", "forecast", "runway", "simulator", "reports"]
                for size, viewport in [("desktop", {"width": 1440, "height": 900}), ("mobile", {"width": 390, "height": 844})]:
                    page.set_viewport_size(viewport)
                    for theme in ["light", "dark"]:
                        page.evaluate("""dark => { localStorage.setItem('cp_theme', dark ? 'dark' : 'light'); applySavedTheme(); }""", theme == "dark")
                        for view in views:
                            page.evaluate("view => switchView(view)", view)
                            page.wait_for_timeout(250)
                            page.screenshot(path=str(OUT / f"{view}-{size}-{theme}.png"), full_page=True)
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=15)
            log_stream.close()
        logs = log_path.read_text(encoding="utf-8", errors="replace")
        for secret in ("statement-test", "excel-test", "legacy-test", "test-password-123"):
            assert secret not in logs, "A test password appeared in server logs"
        print("Server logs contain no test passwords")


if __name__ == "__main__":
    main()
