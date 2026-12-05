# 🚀 Naukri Daily Profile & Resdex Visibility Automation

[![Daily Naukri Profile Update](https://github.com/9mit/NaukriDailyUpdater/actions/workflows/daily_update.yml/badge.svg)](https://github.com/9mit/NaukriDailyUpdater/actions/workflows/daily_update.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Playwright](https://img.shields.io/badge/playwright-firefox-orange.svg)](https://playwright.dev/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

A modular, session-based **Naukri.com** visibility and career telemetry platform built with **Python 3.11+/3.12** and **Playwright (headless Firefox)**. It supports both **Ubuntu 24.04 VPS (`cron` + `storage_state.json`)** and **GitHub Actions (`NAUKRI_STORAGE_STATE`)**, refreshing multiple Resdex recency signals safely, logging daily visibility metrics, alerting on unread recruiter messages, and auditing keyword gaps offline against target Job Descriptions.

---

## 📌 Why This System Works

Naukri's recruiter search database (**Resdex**) ranks candidates using separate freshness and relevance signals:

1. **Last Updated (Profile & CV Freshness):** Decays over ~14 days unless profile sections or the uploaded resume are refreshed.
2. **Last Active (Session Activity):** Tracked separately from edits; recruiters actively filter by *"Active in last 1 / 3 / 7 days"*.
3. **4-Zone Keyword Alignment:** Recruiter Boolean queries weight keywords across **Resume Headline**, **Key Skills**, **Profile Summary**, and the **IT Skills Table** (with `Last Used` year and experience duration).

This project optimizes all three **without** storing plaintext passwords, **without** mass auto-applying, and **without** fabricating experience, CTC, notice period, or skills.

---

## 🏗️ System Architecture & Design

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                        1. ONE-TIME LOCAL SESSION EXPORT                    │
│  python export_session.py --vps --no-b64   (or default for secret_state.txt)│
│  • Headful Firefox (1366x768, en-IN, Asia/Kolkata, rv:132.0 fingerprint)   │
│  • Manual login + OTP -> saves storage_state.json (0o600) or Base64 secret │
└───────────────────────────────┬──────────────────────┬─────────────────────┘
                                │                      │
              ┌─────────────────▼──────────┐   ┌───────▼─────────────────────┐
              │   2A. UBUNTU VPS CRON      │   │  2B. GITHUB ACTIONS MODE    │
              │   run_vps.py               │   │  update_naukri.py           │
              │   • Pre-timeout cron jitter│   │  • In-memory Base64 decode  │
              │   • storage_state.json     │   │  • Optional GH_PAT rotation │
              └─────────────────┬──────────┘   └───────┬─────────────────────┘
                                │                      │
                                └──────────┬───────────┘
                                           ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                     3. SHARED AUTOMATION CORE (naukri_core.py)             │
│  • Akamai warm-up visit + HTTP 401/403/429 & JSON XHR interception         │
│  • Shimmer overlay detach (.profilePageLevelShimmer) + 1x reload recovery  │
│  • Progressive lazy-load discovery (IntersectionObserver scroll + hydration)│
│  • Strict Save scoping: visible ^\s*Save\s*$ inside active drawer only      │
│    (explicitly rejects hidden '.save-photo' Save photo button)             │
│  • Atomic state persistence (temp file + chmod 0o600 + fsync + os.replace) │
└───────┬────────────────────────────────┬───────────────────────────┬───────┘
        │                                │                           │
        ▼                                ▼                           ▼
┌───────────────────┐        ┌───────────────────────┐   ┌───────────────────┐
│ MODULE 1:         │        │ MODULE 2:             │   │ MODULE 3:         │
│ Multi-Signal      │        │ "Last Active"         │   │ Telemetry &       │
│ Freshness Engine  │        │ Engagement (Read-Only)│   │ Optional Alerts   │
│                   │        │                       │   │                   │
│ • Daily: Summary  │        │ • Scroll Recommended  │   │ • IST metrics ->  │
│   clean toggle    │        │   Jobs (0 applies!)   │   │   metrics_history │
│ • 2-3d: Headline  │        │ • Read Inbox/NVites   │   │   (.csv & .json)  │
│   (<=250 chars)   │        │   unread snippets     │   │ • Telegram/Discord│
│ • 7-10d: ATS PDF  │        │   (0 auto-replies!)   │   │   on Session Exp, │
│   re-upload       │        │                       │   │   Unread, Weekly  │
└───────────────────┘        └───────────────────────┘   └───────────────────┘

┌────────────────────────────────────────────────────────────────────────────┐
│               4. ON-DEMAND OFFLINE AUDITOR (audit_profile.py)              │
│  --scrape  -> read-only snapshot -> profile_snapshot.json (0o600)          │
│  --analyze -> profile_snapshot.json + target_jds/*.txt -> audit_report.md  │
│  • Zone 1: Missing high-frequency JD keywords across all 4 profile zones   │
│  • Zone 2: Soft-skill fluff wasting Key Skills slots                       │
│  • Zone 3: IT Skills missing experience or Last Used < 2026                │
│  • Zone 4: Concrete <=250 Headline & <=1000 Summary drafts (Markdown only) │
└────────────────────────────────────────────────────────────────────────────┘
```

---

## 📁 Repository Structure & Module Design

| File | Role | Key Responsibilities |
|---|---|---|
| `naukri_core.py` | Shared Core Engine | Browser launch (`headless=True`, aligned Windows Firefox `rv:132.0` fingerprint), Akamai warm-up, shimmer detach + reload recovery, `NetworkTelemetryCollector`, strict Save button scoping, safe text mutations, PDF validation, atomic `0o600` file writes. |
| `run_vps.py` | VPS Daily Runner | Orchestrates Modules 1, 2, 3 using `storage_state.json`, `automation_state.json`, `config.json`, and `.env`; supports `--dry-run`, `--jitter-max-sec`, `--force-headline`, `--force-resume`. |
| `audit_profile.py` | Offline JD Gap Auditor | On-demand `--scrape` (`profile_snapshot.json`) and `--analyze` (`target_jds/*.txt` -> 4-Zone `audit_report.md`). Never auto-edits Naukri. |
| `update_naukri.py` | GitHub Actions Runner | Backward-compatible entrypoint reading `NAUKRI_STORAGE_STATE` in memory and optionally rotating the secret via `GH_PAT` + `gh` CLI. |
| `export_session.py` | Local Auth Exporter | Launches headful Firefox for manual login + OTP; outputs `secret_state.txt` (Base64) and/or `storage_state.json` (`--vps`, `0o600`). |
| `test_updater.py` | Automated Test Suite | Unit, telemetry, alerting, offline 4-Zone audit, and simulated-DOM Playwright tests (including hidden `Save photo` rejection). |
| `config.example.json` | Config Template | Cadence intervals, file paths, feature toggles, and PDF size limits. |
| `.env.example` | Secrets/Env Template | `NAUKRI_RESUME_PATH`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DISCORD_WEBHOOK_URL`. |

---

## 🛡️ Safety & Anti-Detection Design Choices

1. **Zero Auto-Apply / Zero Auto-Reply:** Module 2 strictly reads job cards and unread message snippets. It never submits applications or replies to recruiters.
2. **Strict Save Button Scoping (`^\s*Save\s*$`):** Naukri's profile page contains a hidden `<button id="submit" class="btn-dark-ot save-photo">Save photo</button>` that broad `:has-text('Save')` selectors can accidentally hit. `find_strict_save_button()` searches inside the active editor/drawer ancestor for visible buttons matching exact `^\s*Save\s*$` while rejecting `.save-photo`, then awaits textarea closure.
3. **Non-Truncating 250-Char Headline Guard:** `toggle_headline_text()` never cuts off words or exceeds 250 characters. If a headline is already 250 characters without a trailing `.`, it toggles an existing separator (` | ` ↔ `|`, `, ` ↔ `,`, ` - ` ↔ `-`) or skips cleanly with a warning.
4. **Clean Summary Punctuation Toggle:** `toggle_trailing_period()` strips trailing spaces and collapses accidental double dots (`..`) before toggling `.` within the 1000-char limit.
5. **Graceful PDF Re-Upload Validation:** `validate_resume_pdf()` checks file existence, `.pdf` extension, `%PDF-` magic bytes, and `<= 2 MB` size limit. If `resume_path` is unset or missing on the VPS, the upload step logs a warning and skips cleanly without failing the run.
6. **Pre-Timeout Cron Jitter (`shuf` vs `timeout 240`):** Placing randomized jitter inside `cron` **before** `nice -n 19 ionice -c 3 timeout -k 10 240` ensures randomized daily execution times (`0–25 min`) while keeping browser execution bounded to 240 seconds. Uses `shuf -i 0-1500 -n 1` instead of `$RANDOM` or `%` for `/bin/sh` + `crontab` compatibility.
7. **Atomic `0o600` State Persistence:** `storage_state.json`, `automation_state.json`, and `profile_snapshot.json` are written to temp files with `chmod 0600`, `fsync`ed, and atomically swapped via `os.replace()`.

---

## ⚙️ Configuration Reference

### `.env` (copy from `.env.example`)
| Variable | Purpose | Default |
|---|---|---|
| `NAUKRI_RESUME_PATH` | Path to local ATS resume `.pdf` for 7–10 day re-upload | `""` (graceful skip) |
| `NAUKRI_STATE_FILE` | Override path to `storage_state.json` | `storage_state.json` |
| `TELEGRAM_BOT_TOKEN` | Optional Telegram Bot API token | `""` (disabled) |
| `TELEGRAM_CHAT_ID` | Optional Telegram chat/user ID | `""` (disabled) |
| `DISCORD_WEBHOOK_URL` | Optional Discord webhook URL | `""` (disabled) |

### `config.json` (copy from `config.example.json`)
| Key | Purpose | Default |
|---|---|---|
| `headline_interval_min_days` / `max_days` | Randomized cadence for Resume Headline refresh | `2` / `3` days |
| `resume_interval_min_days` / `max_days` | Randomized cadence for ATS Resume PDF re-upload | `7` / `10` days |
| `max_resume_size_mb` | Maximum allowed PDF file size | `2.0` MB |
| `weekly_summary_interval_days` | Interval for Telegram/Discord weekly visibility digest | `7` days |
| `enable_recommended_jobs_browse` | Enable Module 2 organic Recommended Jobs scroll | `true` |
| `enable_recruiter_inbox_check` | Enable Module 2 read-only Inbox/NVites check | `true` |

---

## 💻 Local Setup & Verification (Windows `cmd`)

```cmd
git clone https://github.com/9mit/NaukriDailyUpdater.git
cd NaukriDailyUpdater

:: Install dependencies & Firefox browser binary
pip install -r requirements.txt
playwright install firefox

:: Run the full test suite (unit, telemetry, offline audit, Playwright DOM)
python test_updater.py

:: Export session state as storage_state.json (for run_vps.py & audit_profile.py)
python export_session.py --vps --no-b64

:: Initialize local config files
copy config.example.json config.json
copy .env.example .env

:: Safe dry-run (verifies login, selectors, telemetry, and alerts without saving changes)
python run_vps.py --dry-run --force-headline --force-resume
```

### Running the Offline JD Keyword Gap Auditor (`audit_profile.py`)

```cmd
:: 1. Put target job description files into target_jds\*.txt
mkdir target_jds

:: 2. Scrape current profile read-only into profile_snapshot.json & generate audit_report.md
python audit_profile.py --scrape --analyze

:: 3. Re-run offline analysis anytime after editing target_jds\*.txt (no browser launch)
python audit_profile.py --analyze
```

---

## 🖥️ Ubuntu 24.04 VPS Deployment (`/path/to/NaukriDailyUpdater`)

Minimal footprint (`nice -n 19 ionice -c 3 timeout -k 10 240`), safe alongside co-hosted projects:

```bash
# 1. Back up existing session cookies if upgrading an existing install
cd /path/to/NaukriDailyUpdater
[ -f storage_state.json ] && cp -p storage_state.json ../storage_state.json.bak && chmod 600 ../storage_state.json.bak

# 2. Pull latest code & install dependencies in virtualenv
git fetch origin && git pull --ff-only origin main
/path/to/NaukriDailyUpdater/.venv/bin/pip install -r requirements.txt
/path/to/NaukriDailyUpdater/.venv/bin/playwright install firefox

# 3. Initialize config & env only if not already present
[ -f config.json ] || cp config.example.json config.json
[ -f .env ] || cp .env.example .env
chmod 600 .env storage_state.json

# 4. Verify tests & dry-run before enabling cron
/path/to/NaukriDailyUpdater/.venv/bin/python test_updater.py
/path/to/NaukriDailyUpdater/.venv/bin/python run_vps.py --dry-run --force-headline --force-resume
```

### Recommended `crontab -e` (~9:10 AM IST + 0–25 Min Jitter)

Pick the cron hour matching your server's local timezone (`timedatectl` -> `Time zone`):
- **UTC server:** `40 3 * * *` (3:40 AM UTC = 9:10 AM IST)
- **CET (`Europe/Berlin`, winter UTC+1):** `40 4 * * *` (4:40 AM CET = 9:10 AM IST)
- **IST (`Asia/Kolkata`):** `10 9 * * *`

```cron
40 3 * * * cd /path/to/NaukriDailyUpdater && sleep $(shuf -i 0-1500 -n 1) && nice -n 19 ionice -c 3 timeout -k 10 240 /path/to/NaukriDailyUpdater/.venv/bin/python run_vps.py >> /path/to/NaukriDailyUpdater/cron.log 2>&1
```

---

## ☁️ GitHub Actions Mode (`update_naukri.py`)

The cloud workflow in [.github/workflows/daily_update.yml](.github/workflows/daily_update.yml) remains fully supported:
1. Run `python export_session.py` locally to generate `secret_state.txt`.
2. Add its contents as repository secret `NAUKRI_STORAGE_STATE`, then delete `secret_state.txt`.
3. Optionally configure `GH_PAT` so `refresh_github_secret()` automatically rotates `NAUKRI_STORAGE_STATE` after each run.
4. Scheduled at `37 3 * * *` (9:07 AM IST), with `workflow_dispatch` / `repository_dispatch` support for instant webhook triggers (e.g., via `cron-job.org`).
5. **60-day inactivity rule:** On public repositories, trigger a manual run or commit every ~50 days so GitHub does not suspend scheduled runs.

---

## ❓ Troubleshooting & FAQs

- **`Session expired` or Akamai `403 / Access Denied`:** Re-run `python export_session.py --vps --no-b64` locally and copy `storage_state.json` (`chmod 600`) to your VPS (or update `NAUKRI_STORAGE_STATE` in GitHub Secrets). If Telegram/Discord alerts are configured in `.env`, you will be notified immediately.
- **Resume PDF skipped on VPS:** Verify `NAUKRI_RESUME_PATH` in `.env` (or `resume_path` in `config.json`) points to an existing `.pdf` under `2.0 MB`. Missing files skip gracefully without interrupting Profile Summary or telemetry.
- **Does `audit_profile.py` modify my profile?** No. `--scrape` only reads your profile into `profile_snapshot.json`, and `--analyze` generates `audit_report.md` completely offline for manual review.

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).
