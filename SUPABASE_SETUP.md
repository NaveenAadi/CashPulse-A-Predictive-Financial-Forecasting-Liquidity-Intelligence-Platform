# Connect CashPulse on Render to Supabase

CashPulse keeps its own registration and login system; it does not use Supabase Auth. Render hosts the FastAPI application, Supabase PostgreSQL stores accounts and financial records, and a private Supabase Storage bucket stores generated reports.

> Never put database passwords, Supabase secret keys, or `CASHPULSE_SECRET` in Git, frontend code, screenshots, or chat. Enter secrets only in Render's environment settings or the ignored local `.env` file.

## 1. Create the Supabase project and private bucket

1. Create a project at [supabase.com/dashboard](https://supabase.com/dashboard) and save its database password in a password manager.
2. In **Storage**, create a bucket named `cashpulse-reports`. Leave **Public bucket** turned off.
3. Copy the **Project URL** from **Project Settings → API Keys** or the **Connect** dialog. Do not add a trailing slash.
4. In **Project Settings → API Keys**, create a backend-only **Secret key** (`sb_secret_...`). Do not use the publishable or `anon` key. The legacy `service_role` key is also supported under the environment name `SUPABASE_SERVICE_ROLE_KEY`.

## 2. Get the database connection URI

1. In Supabase, open **Connect → Connection string**.
2. Select **Transaction pooler** and **URI**.
3. Copy the full PostgreSQL URI. Replace `[YOUR-DATABASE-PASSWORD]` with the database password saved when you created the project.
4. If the password contains reserved URI characters such as `@`, `#`, `?`, `/`, or spaces, percent-encode them.
5. Keep the complete URI private; this is the value for `DATABASE_URL`.

The backend disables psycopg's automatic prepared statements to remain compatible with the Transaction pooler. On startup, the application creates its PostgreSQL tables. The local SQLite database is not migrated automatically.

## 3. Configure the Render service

Connect the repository to Render and create a **Blueprint** from `render.yaml`, or create a Python **Web Service** with:

- **Build command:** `pip install -r requirements.txt`
- **Start command:** `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
- **Health-check path:** `/api/health`

Set these variables for the Render service under **Environment**. The Blueprint marks private values as `sync: false`; when updating an existing service, add or update those values in the Render dashboard.

| Variable | Value | Secret? |
| --- | --- | --- |
| `CASHPULSE_ENV` | `production` | No |
| `CASHPULSE_SECRET` | A new random signing secret; `render.yaml` can generate it | Yes |
| `DATABASE_URL` | Supabase Transaction pooler URI | Yes |
| `SUPABASE_URL` | Supabase Project URL | No |
| `SUPABASE_SECRET_KEY` | Supabase backend-only Secret key | Yes |
| `SUPABASE_REPORTS_BUCKET` | `cashpulse-reports` | No |

If using only a legacy Supabase `service_role` key, set `SUPABASE_SERVICE_ROLE_KEY` instead of `SUPABASE_SECRET_KEY`.

To generate a signing secret locally:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Paste its output directly into Render's `CASHPULSE_SECRET` field. Do not commit the value. Changing this secret invalidates existing login tokens.

## 4. Deploy and verify

Deploy the service from Render. After its status becomes **Live**, check:

- `https://<your-render-service>.onrender.com/api/health` returns `"success": true`, `"ml_loaded": true`, and `"chatbot_loaded": true`.
- `https://<your-render-service>.onrender.com/api/system/info` reports `Supabase PostgreSQL — Connected`.

Then create a test account, add a transaction, refresh and verify it persists, and generate/download a report to test the private bucket.

## Local development

Copy `.env.example` to `.env`, add local settings there, then run `python backend/main.py`. `.env` is ignored by Git. Without `DATABASE_URL`, local development uses SQLite. Without `CASHPULSE_SECRET`, a temporary random signing key is generated for that process; set one in `.env` if local sessions should survive restarts.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Service fails during startup | Confirm `CASHPULSE_ENV=production` and all required Render variables are set for the service. |
| Database authentication/connection error | Re-copy the Transaction pooler URI, replace the password placeholder, and URL-encode reserved characters. |
| System info reports SQLite | Confirm `DATABASE_URL` is set on the correct Render service, then redeploy. |
| Report upload/download fails | Confirm the `cashpulse-reports` bucket exists, is private, and the URL/key/bucket values match. |
| Existing local accounts are missing | SQLite data is not automatically migrated; import only the data you intend to move. |
| Scanned JPG/PNG statements cannot be parsed | OCR on hosted Render requires the Tesseract executable; use CSV, Excel, or text-based PDF if OCR is unavailable. |

## Official documentation

- [Supabase: Connect to your database](https://supabase.com/docs/guides/database/connecting-to-postgres)
- [Supabase: Create Storage buckets](https://supabase.com/docs/guides/storage/buckets/creating-buckets)
- [Supabase: API keys and secret-key handling](https://supabase.com/docs/guides/getting-started/api-keys)
- [Render: Blueprint specification](https://render.com/docs/blueprint-spec)
- [Render: Environment variables](https://render.com/docs/configure-environment-variables)
