# VTU Internship Alert Bot

Automated monitoring system that checks the **VTU InternYet** portal every 10 minutes for **Free** and **Remote** internships across all categories and sends HTML email alerts via Gmail SMTP whenever new listings appear.

Target URL: `https://vtu.internyet.in/internships?internshipType=Free&internshipMode=Remote`

## Features

- **JavaScript + API-Aware Scraping (`Playwright` + `BeautifulSoup`)**:
  - Uses headless Chromium via Playwright to render the React SPA and handle infinite-scroll pagination across all pages.
  - Intercepts structured JSON responses from the InternYet v2 listing API and falls back to BeautifulSoup DOM parsing if needed.
  - Respects site limits, handles network timeouts with exponential backoff retries, detects invalid/empty HTML, and never bypasses CAPTCHAs or login walls.
- **Accurate New-Listing Detection & Baseline Initialization**:
  - On the first run, records all existing matching internships without sending alert emails.
  - On subsequent runs, deduplicates by both unique internship ID and canonical URL so duplicate notifications are never sent.
  - Preserves previous records if a scrape fails.
- **Reliable Gmail SMTP Alerts**:
  - Sends combined HTML + plain-text emails with subject `🚨 VTU Internship Alert: X New Internships`.
  - Includes title, company, duration, deadline, internship type, work mode, description, and direct application link.
  - Retries temporary SMTP failures with exponential backoff and queues unsent alerts in `pending_notifications` so transient email errors never lose notifications.
  - Masks sensitive email details in logs and never logs passwords.
- **Persistent State on `bot-data` Branch**:
  - GitHub Actions runs on schedule (`cron: '3-59/10 * * * *'`) and supports manual `workflow_dispatch`.
  - Stores `internships.json` on an isolated `bot-data` branch, commits only when state changes, prevents overlapping runs via `concurrency`, and safely merges concurrent updates if needed.

## Project Structure

```text
Notifier-VTU/
├── .github/
│   └── workflows/
│       └── internship-monitor.yml
├── src/
│   ├── __init__.py
│   ├── config.py
│   ├── monitor.py
│   ├── notifier.py
│   ├── scraper.py
│   └── storage.py
├── tests/
│   ├── test_monitor.py
│   ├── test_scraper.py
│   └── test_storage.py
├── .env.example
├── .gitignore
├── main.py
├── README.md
└── requirements.txt
```

## Local Setup

1. **Create and activate a virtual environment** (Python 3.12+ recommended):

   ```bash
   python -m venv .venv
   # Windows PowerShell
   .\.venv\Scripts\Activate.ps1
   # Linux / macOS
   source .venv/bin/activate
   ```

2. **Install dependencies and Playwright Chromium**:

   ```bash
   pip install -r requirements.txt
   playwright install chromium
   ```

3. **Configure environment variables**:

   ```bash
   cp .env.example .env
   ```

   Edit `.env` with your Gmail account, a [Google App Password](https://myaccount.google.com/apppasswords), and the recipient address:

   - `EMAIL_USER`
   - `EMAIL_APP_PASSWORD`
   - `EMAIL_RECEIVER` (supports a single address or comma-separated addresses)

4. **Run the monitor**:

   ```bash
   python main.py
   ```

5. **Run unit tests**:

   ```bash
   pytest -v
   ```

## GitHub Actions & Secrets Setup

1. Push this repository to GitHub (the workflow lives at `.github/workflows/internship-monitor.yml`).
2. In your GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `EMAIL_USER`: Your Gmail address used to send alerts.
   - `EMAIL_APP_PASSWORD`: Your 16-character Gmail App Password.
   - `EMAIL_RECEIVER`: Destination email address(es) for notifications.
3. Open **Actions → VTU Internship Monitor** and click **Run workflow** to trigger the initial baseline run manually.
   - The first run initializes the `bot-data` branch with all currently listed internships without emailing them.
   - Subsequent scheduled runs (`3-59/10 * * * *`, best-effort on GitHub Actions) notify you whenever new Free Remote internships appear.

## Strict 10-Minute Execution (External Cron Trigger)

GitHub Actions `schedule` triggers are best-effort and may run only every few hours during high scheduler load. To run strictly every 10 minutes, use either external trigger below to call `workflow_dispatch`:

> **GitHub Minutes Note:** Running ~1 minute every 10 minutes uses ~4,320 Actions minutes/month. Free **private** repositories include 2,000 minutes/month (whereas **public** repositories have unlimited free Actions minutes, and repository secrets stay encrypted and private). If you keep the repository private, use a 25–30 minute interval or switch the repository to Public.

### Option A: `cron-job.org` (No Code Deployment Needed)

1. Create a fine-grained GitHub Personal Access Token (**GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens**) scoped only to this repository with **Actions: Read and write** permission.
2. On [cron-job.org](https://cron-job.org), create a cron job with schedule `*/10 * * * *` (every 10 minutes):
   - **URL:** `https://api.github.com/repos/varun99015/Notifier-VTU/actions/workflows/internship-monitor.yml/dispatches`
   - **Request Method:** `POST`
   - **Headers:**
     - `Authorization`: `Bearer <YOUR_FINE_GRAINED_PAT>`
     - `Accept`: `application/vnd.github+json`
     - `X-GitHub-Api-Version`: `2022-11-28`
     - `User-Agent`: `vtu-internship-cron`
     - `Content-Type`: `application/json`
   - **Body:** `{"ref":"main"}`

### Option B: Cloudflare Worker (`cloudflare-worker/`)

A ready-to-deploy Cloudflare Worker with `crons = ["*/10 * * * *"]` is included in `cloudflare-worker/`:

```bash
cd cloudflare-worker
npx wrangler login
npx wrangler secret put GITHUB_TOKEN   # paste fine-grained PAT (Actions: Read and write)
npx wrangler deploy
```
