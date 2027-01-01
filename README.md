# CashPulse

Current release **2.3.0**.

CashPulse is a financial intelligence web application for Pakistani SMEs, freelancers, and finance professionals. It turns uploaded bank statements into categorized transactions, cash-flow summaries, a 90-day forecast, runway estimates, what-if simulations, and downloadable reports.

## Architecture

```mermaid
flowchart TD
    Browser["Browser UI<br/>HTML, CSS, vanilla JavaScript, Chart.js"]
    API["FastAPI application<br/>backend/main.py"]
    Auth["Authentication<br/>password hashing + signed bearer tokens"]
    DB[("SQLite locally / Supabase PostgreSQL on Render<br/>users, transactions, reports, chat_history")]
    Parser["Statement ingestion<br/>CSV / Excel / PDF / image OCR"]
    Categorizer["Transaction categorizer<br/>scikit-learn model"]
    Forecast["Cash-flow forecast<br/>Prophet when installed;<br/>Fourier features + Ridge fallback"]
    Chatbot["Bilingual intent chatbot<br/>English + Roman Urdu"]
    Export["PDF / Excel report generation"]
    Files["Local files / Supabase Storage"]

    Browser <-->|"JSON / multipart HTTP requests"| API
    API --> Auth
    API <--> DB
    API --> Parser
    Parser --> Categorizer
    Categorizer --> DB
    API --> Forecast
    Forecast --> DB
    API --> Chatbot
    Chatbot <--> DB
    API --> Export
    Export --> Files
    API --> Files
```

### Request and data flow

1. The browser loads `frontend/index.html` from the FastAPI root route. Its JavaScript calls the `/api` endpoints and renders dashboard data and charts with Chart.js.
2. Registration and login are handled by the API. Passwords are stored as salted PBKDF2-HMAC-SHA256 hashes; authenticated requests send a signed bearer token.
3. A statement upload is parsed and normalized into transaction records. CSV and Excel use pandas; PDFs use pdfplumber for table/text extraction; JPG/PNG image OCR uses pytesseract when it and the Tesseract OCR executable are available.
4. The categorization model labels transactions before they are stored. Dashboard, forecast, runway, and simulation endpoints compute financial results from the user's saved transactions.
5. The chatbot classifies an English or Roman Urdu message, can use the current user's financial profile, and saves authenticated chat history.
6. Report endpoints create PDF or Excel files and keep report metadata in the configured database.

### Financial definitions and reports

- An account balance is available only when a statement contains an observed running balance. The database tracks this separately from a default `0`, so an actual zero balance is not treated as missing.
- Cash-flow-positive accounts are labeled **Cash-flow positive** and do not receive a projected zero-balance date. Expense cover is shown separately as the number of days the balance could fund expenses if income stopped.
- **Net daily burn** is used only for net outflow. Gross expenses divided by 30 are labeled **average daily spending**.
- Expense categories show the six largest categories, an **Other** row, and a reconciled total.
- The six report types are statement summary, transaction analysis, income and expense, liquidity analysis, cash flow forecast, and cash runway. PDF and Excel are generated from the same report figures; unsupported types and formats return HTTP 400.
- Model holdout percentages shown in system information are benchmarks, not the forecast accuracy for an individual account.

### Interface design

The redesigned workspace remains vanilla HTML, CSS, and JavaScript. IBM Plex Sans is used for typography, Tabler Icons Webfont for icons, and Chart.js for financial charts. The visual hierarchy and states are custom implementations of the product brief; no code or assets were copied from the named inspiration sites.

## Technology stack

| Area | Technologies |
| --- | --- |
| Web UI | HTML, CSS, vanilla JavaScript, Chart.js 4; Tabler Icons Webfont 3.3.0 and IBM Plex Sans loaded from CDNs |
| API / server | Python, FastAPI, Pydantic, Uvicorn |
| Data storage | SQLite via Python's `sqlite3` for local development; Supabase PostgreSQL on Render |
| Data and numerical processing | pandas, NumPy |
| Machine learning | scikit-learn 1.4.0 (matches the saved joblib models), TF-IDF text features, Logistic Regression / LinearSVC / Random Forest |
| Forecasting | Facebook Prophet when installed; otherwise a scikit-learn Ridge model with Fourier trend and weekly/monthly seasonality features |
| Statement processing | pandas, openpyxl, pdfplumber, Pillow, pytesseract (OCR support is optional) |
| Reports | ReportLab for PDF and openpyxl for Excel |
| Hosting configuration | Render web service (`render.yaml`) |
| File storage | Supabase Storage private bucket for durable generated reports |

## Repository layout

```text
backend/
  main.py                 FastAPI app, routes, and database access
  version.py              API release version
  financial.py            Financial calculations
  reporting.py            Shared PDF and Excel report generation
  statement_layouts.py    Coordinate-based PDF extraction and balance checks
  statement_security.py   Encrypted Excel handling and password attempt limits
  cashpulse.db            Local SQLite database (created/used by the app; ignored by Git)
  generated_reports/      Generated report files
frontend/
  index.html              Single-page UI, styling, and browser-side JavaScript
  assets/brand/           Logo variants and application icons
ml/
  train_models.py         Train/evaluate the transaction categorizer
  categorizer_model.joblib
  model_metrics.json
  generate_dataset.py
chatbot/
  chatbot_engine.py       Intent prediction and financial-context helpers
  train_chatbot.py        Train/evaluate chatbot intent models
  data/                   Chatbot training and unseen-test datasets
  models/                 Trained chatbot model and metrics
  plots/                  Chatbot evaluation plots
data/
  pakistani_sme_transactions.csv
  sample_hbl_statement.csv
sample_reports/
  sample_statement_summary.pdf
  sample_statement_summary.xlsx
  sample_transaction_analysis.pdf
  sample_transaction_analysis.xlsx
  sample_income_expense.pdf
  sample_income_expense.xlsx
  sample_liquidity.pdf
  sample_liquidity.xlsx
  sample_cash_flow.pdf
  sample_cash_flow.xlsx
  sample_cash_runway.pdf
  sample_cash_runway.xlsx
requirements.txt          Python dependencies
requirements-training.txt Runtime dependencies plus model-training dependencies
Procfile                  Process start command for compatible hosts
.env.example              Safe template for local environment settings
CHANGELOG.md              Release history
render.yaml               Render build, start, health-check, and environment config
SUPABASE_SETUP.md         Step-by-step Supabase connection tutorial
.github/workflows/uptime.yml
                          CI verification and scheduled Render health checks
scripts/verify_release.py
                          Verify release versions, imports and saved model predictions
```

## Persistence and configuration

The backend initializes these tables when it starts. It uses SQLite locally unless `DATABASE_URL` is set; the Render production configuration requires Supabase PostgreSQL.

- `users`: account name, email, password hash, and role.
- `transactions`: per-user date, description, amount, type, category, bank, and balance.
- `transactions.balance_observed`: whether the statement provided an actual running balance; this distinguishes a real zero balance from a missing balance.
- `reports`: report metadata and path to the generated file.
- `chat_history`: per-user messages and chatbot intent/confidence.

Configuration is read from environment variables:

- `CASHPULSE_ENV`: set to `production` by `render.yaml`; production startup requires the database, Supabase Storage, and signing-secret settings.
- `CASHPULSE_SECRET`: signing secret for authentication tokens. Render generates this value. Locally, if omitted, a temporary random key is generated for that process. Set a value in `.env` to keep sessions valid across restarts. Never commit secrets.
- `CASHPULSE_DB_PATH`: optional override for the SQLite database file. By default, the database is `backend/cashpulse.db`.
- `DATABASE_URL`: optional PostgreSQL connection string for local development; required on Render. Without it, local development uses SQLite.
- `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `SUPABASE_REPORTS_BUCKET`: configure Supabase Storage for durable generated reports. The legacy `SUPABASE_SERVICE_ROLE_KEY` is also supported. Keep either elevated key server-side.
- `PORT`: optional HTTP port. Defaults to `5000` when running `backend/main.py`; hosting platforms provide their own port.

## Run locally

Use Python 3.11 or 3.12 for the pinned dependencies.

```bash
python -m venv .venv
# Activate the virtual environment:
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux:        source .venv/bin/activate
python -m pip install -r requirements.txt
```

Create a local environment file from the safe template:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and add a local `CASHPULSE_SECRET` if you want sessions to survive server restarts. Keep real credentials only in `.env`; `.env` is ignored by Git. Then start the server:

```bash
python backend/main.py
```

Open [http://localhost:5000](http://localhost:5000). FastAPI's interactive API documentation is available at [http://localhost:5000/docs](http://localhost:5000/docs), and the service health endpoint is [http://localhost:5000/api/health](http://localhost:5000/api/health).

To train or regenerate the models from the project root:

```bash
python -m pip install -r requirements-training.txt
python ml/train_models.py
python chatbot/train_chatbot.py
```

OCR for scanned/image statements requires the Tesseract executable in addition to the Python package. If Prophet is not installed, the forecasting endpoint uses the built-in Prophet-compatible Ridge/Fourier fallback.

The `sample_reports/` directory contains matching synthetic-data PDF and Excel examples for all six report types. These samples are illustrative and do not contain customer data.

## Protected statements

Upload a PDF, XLSX, or XLS statement from the workspace. When encryption is detected, the interface asks for the statement password and retries the upload. An incorrect password can be retried. The password and decrypted statement are not saved by the application. Use HTTPS in production to protect the upload and password in transit. Password attempt limits are held in memory per server process and reset on restart.

Review the parsed rows before importing. When chronological running balances disagree with adjacent transactions, the preview displays a warning and preserves the statement's reported values.

## Verification and branding

Install the test dependencies and run the automated checks from the repository root.

```bash
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -p "test_*.py"
python tests/browser_review.py
```

The browser review requires Chrome at the path configured in the script. It uses synthetic files and writes light and dark desktop and mobile screenshots to `screenshots/verification/`. The six paired sample reports use synthetic data. See [BRAND_GUIDE.md](BRAND_GUIDE.md) for logo variants and usage.

Keep real statements, passwords, database files, and screenshots containing account information outside Git. Local environment files and the older `screenshots/after/` directory are ignored.

## Main API areas

- `/api/auth/*`: register, login, profile and password updates, account-data clearing, and account deletion.
- `/api/dashboard/summary`: dashboard metrics and cash-flow overview.
- `/api/transactions`: list, create, update, and delete transactions.
- `/api/upload/statement`: upload and parse a bank statement.
- `/api/forecast` and `/api/runway`: 90-day forecast and cash runway.
- `/api/simulator/*`: simulator presets and what-if calculations.
- `/api/reports/*`: generate, list, and download reports.
- `/api/chat*`: chatbot interaction, history, and metrics.
- `/api/health`: service and model availability status.

## Deployment

Deploy with Render using [DEPLOY_RENDER_GUIDE.md](DEPLOY_RENDER_GUIDE.md), then configure Supabase using [SUPABASE_SETUP.md](SUPABASE_SETUP.md). Render production uses Supabase PostgreSQL and a private Storage bucket for persistent data and reports.

The GitHub Actions workflow in `.github/workflows/uptime.yml` verifies the release and runs API and report tests on pull requests and pushes to `main`. Scheduled and manual runs check the Render health endpoint and both model availability flags. GitHub scheduled runs are best-effort and may be delayed, so the check does not guarantee that a free Render service will always stay awake.
