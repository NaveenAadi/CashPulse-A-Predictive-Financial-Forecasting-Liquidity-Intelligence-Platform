# CashPulse v2.1.0 — Complete Integrated FYP Platform

## Included Modules
- `frontend/index.html` — SEO-friendly CashPulse UI with Dynamic Chart.js graphs, CashPulse Logo Workspace Menu (Account Settings, Password Change, Dark/Light Mode, Version & AI Info, Clear Account Data, Delete Account, Logout), and Floating Bilingual AI Chatbot Widget.
- `backend/main.py` — Unified FastAPI server (port `5000`) with SQLite database (`users`, `transactions`, `reports`, `chat_history`), Auth, Profile/Password/Account Deletion APIs, Multi-Bank Statement Parser (CSV/Excel/PDF/OCR), ML Categorizer, 90-Day Forecast, Cash Runway, What-If Simulator, PDF/Excel Report Generator, and Live AI Chatbot API.
- `chatbot/` — Trained 15-intent bilingual (English + Roman Urdu) AI Chatbot (`LinearSVC_Calibrated`, 88.33% unseen accuracy, 88.43% F1-score) + confusion matrix & model comparison plots.
- `ml/` — Trained NLP Transaction Categorizer (99.14% accuracy) + Prophet-compatible 90-Day Cash Flow Forecaster (97.26% accuracy, 2.74% MAPE) + evaluation plots.
- `data/` — Pakistani SME transaction dataset (`pakistani_sme_transactions.csv`) + 90-day HBL sample statement (`sample_hbl_statement.csv`).

## Quick Start
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Start the unified CashPulse server:
   ```bash
   python backend/main.py
   ```
3. Open in your browser:
   **http://localhost:5000**
