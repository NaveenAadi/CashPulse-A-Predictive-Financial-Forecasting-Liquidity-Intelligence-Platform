# Deploy CashPulse to Render

CashPulse runs as a Python/FastAPI web service on Render. For persistent production data, connect it to Supabase PostgreSQL and a private Supabase Storage bucket using [SUPABASE_SETUP.md](SUPABASE_SETUP.md).

## Deploy with a Render Blueprint

1. Push the `cashpulse_fyp` project directory to a Git provider connected to Render.
2. In Render, choose **New → Blueprint** and select that repository. Set the repository root directory to the folder containing `render.yaml` if the project is nested.
3. Review the Blueprint settings. `render.yaml` sets the Python version, build/start commands, health check, and prompts for private Supabase connection values.
4. Before the service is deployed, enter the Supabase variables listed in [SUPABASE_SETUP.md](SUPABASE_SETUP.md). Do not put their values in Git.
5. Apply the Blueprint and wait for the service to become **Live**.

## Manual Web Service

If creating a service without the Blueprint, use:

- **Runtime:** Python 3
- **Build command:** `python -m pip install -r requirements.txt && python scripts/verify_release.py && python -m unittest discover -s tests -p "test_*.py"`
- **Start command:** `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
- **Health-check path:** `/api/health`

The build verifies the committed models against the pinned scikit-learn version and known predictions. Model training remains a separate local task.

Set `CASHPULSE_ENV=production`, `CASHPULSE_SECRET`, `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, and `SUPABASE_REPORTS_BUCKET` in the Render service's **Environment** settings. See [SUPABASE_SETUP.md](SUPABASE_SETUP.md) for where each value comes from. Use `SUPABASE_SERVICE_ROLE_KEY` only when using a legacy key instead of `SUPABASE_SECRET_KEY`.

## Verify

Open the deployed service's `/api/health` endpoint and confirm `success`, `ml_loaded`, and `chatbot_loaded` are true. Then check `/api/system/info`; the database should report `Supabase PostgreSQL — Connected`. Test account registration, transaction persistence, and report upload/download.

Local SQLite data and reports are not automatically copied to Supabase. Scanned-image OCR also requires the Tesseract executable to be available on the host.
