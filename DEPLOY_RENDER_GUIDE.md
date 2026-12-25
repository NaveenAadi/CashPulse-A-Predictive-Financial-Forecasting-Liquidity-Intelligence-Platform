# CashPulse — Render.com Live Deployment Guide

## Step 1: GitHub Repository Banayein
1. `cashpulse_fyp_render_ready.zip` ko extract karein.
2. GitHub.com par naya repository banayein (e.g. `cashpulse-fyp`).
3. Extract kiye hue `cashpulse_fyp` folder ke andar ki saari files (`backend/`, `frontend/`, `ml/`, `chatbot/`, `data/`, `requirements.txt`, `render.yaml`, `Procfile`, `runtime.txt`) GitHub par push/upload kar dein.

## Step 2: Render.com Par Deploy Karein (2 Tariqay)

### Tariqa A — Blueprint (1-Click, Sab Se Aasaan)
1. [Render.com](https://render.com) par GitHub se login karein.
2. Upar **New +** -> **Blueprint** par click karein.
3. Apna `cashpulse-fyp` GitHub repository select karein.
4. Render khud `render.yaml` read kar ke Build Command, Start Command, Python 3.11.9, aur Secret Key configure kar dega.
5. **Apply** par click karein aur 3–5 minutes wait karein.

### Tariqa B — Manual Web Service
Agar Blueprint ki jagah manual setup karna ho:
1. **New +** -> **Web Service** -> apna GitHub repo connect karein.
2. Settings yeh rakhein:
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt && python ml/train_models.py && python chatbot/train_chatbot.py`
   - **Start Command:** `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
   - **Instance Type:** Free
3. **Create Web Service** par click karein.

## Step 3: Live Test Karein
Deploy complete hone par aap ko live URL mil jayega (maslan `https://cashpulse-fyp.onrender.com`):
1. URL kholein -> **Create Account** par click kar ke apna account banayein.
2. **Upload Statement** mein `data/sample_hbl_statement.csv` upload karein.
3. Bottom-right **AI Chatbot** kholein — ab har logged-in member ko sirf usi ke apne account ka real-time balance, burn rate, cash runway, aur profit/loss milega!

## Important Note (Render Free Tier)
- Render Free tier par 15 minutes inactivity ke baad server sleep ho jata hai; naye visit par wake up hone mein 30–50 seconds lagte hain.
- Free tier par har redeploy/restart ke baad SQLite file reset hoti hai (demo/Viva ke liye bilkul theek hai; permanent cloud storage ke liye Render Persistent Disk ya PostgreSQL attach kiya ja sakta hai).
