# CashPulse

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

## Technology stack

| Area | Technologies |
| --- | --- |
| Web UI | HTML, CSS, vanilla JavaScript, Chart.js 4; Tabler Icons and Plus Jakarta Sans loaded from CDNs |
| API / server | Python, FastAPI, Pydantic, Uvicorn |
| Data storage | SQLite via Python's `sqlite3` for local development; Supabase PostgreSQL on Render |
| Data and numerical processing | pandas, NumPy |
| Machine learning | scikit-learn, TF-IDF text features, Logistic Regression / LinearSVC / Random Forest; joblib model files |
| Forecasting | Facebook Prophet when installed; otherwise a scikit-learn Ridge model with Fourier trend and weekly/monthly seasonality features |
| Statement processing | pandas, openpyxl, pdfplumber, Pillow, pytesseract (OCR support is optional) |
| Reports | ReportLab for PDF and openpyxl for Excel |
| Hosting configuration | Render web service (`render.yaml`) |
| File storage | Supabase Storage private bucket for durable generated reports |

## Repository layout

```text
backend/
  main.py                 FastAPI app, routes, database access, business logic
  cashpulse.db            Local SQLite database (created/used by the app; ignored by Git)
  generated_reports/      Generated report files
frontend/
  index.html              Single-page UI, styling, and browser-side JavaScript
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
requirements.txt          Python dependencies
requirements-training.txt Runtime dependencies plus model-training dependencies
Procfile                  Process start command for compatible hosts
.env.example              Safe template for local environment settings
CHANGELOG.md              Release history
render.yaml               Render build, start, health-check, and environment config
SUPABASE_SETUP.md         Step-by-step Supabase connection tutorial
.github/workflows/uptime.yml
                          Scheduled Render health check (GitHub Actions)
```

## Persistence and configuration

The backend initializes these tables when it starts. It uses SQLite locally unless `DATABASE_URL` is set; the Render production configuration requires Supabase PostgreSQL.

- `users`: account name, email, password hash, and role.
- `transactions`: per-user date, description, amount, type, category, bank, and balance.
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

The GitHub Actions workflow in `.github/workflows/uptime.yml` checks the Render `/api/health` endpoint every nine minutes and can also be started manually. It runs only after the workflow is pushed to the repository's default branch. GitHub scheduled runs are best-effort and may be delayed, so the check does not guarantee that a free Render service will always stay awake.
