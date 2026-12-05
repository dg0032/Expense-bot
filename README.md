# Personal Expense Tracker & Monthly Excel Bot

A self-hosted, mobile-first **PWA + Chatbot + Deterministic Accounting Engine** built with FastAPI, SQLite/PostgreSQL, and `openpyxl`.

## Features
- **Chat Bot + Complete 7-Section Report (A–G):** Every message (e.g., `"60 food yesterday"`, `"150 coffee, 240 instamart"`, `"50000 salary"`, `"45 cashback gpay"`, `"prepaid 4500 gym 3 months"`, `"actual balance 24500"`) updates the persistent ledger and immediately returns all 7 sections in exact order.
- **Full-Control UI:** Edit or delete transactions in place (with immutable audit log), set opening balances, configure recurring templates, add custom categories, and enable PIN lock.
- **Monthly Excel Export (`.xlsx`):** 5-sheet formatted workbook (`Summary & Cash Flow`, `Category Breakdown` with `SUMIFS` + chart, `Daily Breakdown` + trend chart, `Transactions`, `Prepaid & Adjustments`), plus automatic end-of-month archiving at `23:55 IST`.
- **24/7 Cloud Ready:** Automatically uses PostgreSQL when `DATABASE_URL` is set, or SQLite locally / on persistent Docker volumes.

## Local Quick Start
```powershell
.venv\Scripts\python.exe run.py
```
Open `http://127.0.0.1:8000` on your PC or the printed Mobile LAN URL on your phone's browser.

## Run 24/7 Without Your Laptop (Mobile Anywhere)

### Option A: Render Free + Neon Free PostgreSQL ($0/month)
1. Create a free PostgreSQL database at [neon.tech](https://neon.tech) (or Supabase) and copy its `DATABASE_URL`.
2. Push this folder to a private GitHub repository.
3. On [render.com](https://render.com), choose **New → Blueprint** and select your repo (`render.yaml` is included).
4. Set environment variables when prompted:
   - `DATABASE_URL`: your Neon Postgres connection string
   - `EXPENSE_BOT_PIN`: your private numeric PIN (strongly recommended for public URLs)
5. Open your Render `https://...onrender.com` URL on your phone and tap **Add to Home Screen**.

### Option B: Fly.io with Persistent Volume (Zero External DB)
1. Install `flyctl` and run `fly launch --no-deploy` (uses `fly.toml` in Mumbai `bom` region).
2. Set your PIN secret: `fly secrets set EXPENSE_BOT_PIN=1234`
3. Deploy: `fly deploy`

## Tests
```powershell
.venv\Scripts\python.exe -m pytest -v
```
