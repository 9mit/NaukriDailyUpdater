#!/usr/bin/env python3
"""
Naukri VPS Daily Visibility & Telemetry Orchestrator (`run_vps.py`)
-------------------------------------------------------------------
Modules:
1. Multi-Signal Freshness Engine:
   - Daily: Clean Profile Summary punctuation toggle
   - Every 2-3 days: Safe Resume Headline refresh (<= 250 chars, zero truncation)
   - Every 7-10 days: ATS Resume PDF re-upload (validates PDF & size; skips cleanly if missing)
2. "Last Active" Organic Engagement Routine:
   - Human-paced browsing of Recommended Jobs (strictly zero auto-applying)
   - Read-only Recruiter Messages / NVites unread detection (strictly zero auto-reply)
3. Performance Telemetry & Alerting:
   - Appends IST metrics to metrics_history.csv & metrics_history.json
   - Optional Telegram / Discord alerts (Session Expired, Unread Recruiter Msg, Weekly Summary)
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
import hashlib
import json
import os
import random
import re
import sys
import time
from typing import Any, Optional
import urllib.error
import urllib.request

try:
    from dotenv import load_dotenv
except ImportError:  # Optional fallback if python-dotenv is absent
    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:
        return False

import naukri_core as core


CSV_COLUMNS = [
    "timestamp_ist",
    "date_ist",
    "search_appearances_90d",
    "recruiter_actions_90d",
    "profile_completeness_pct",
    "top_search_keywords",
    "unread_recruiter_messages",
    "actions_executed",
    "dry_run",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "storage_state_path": "storage_state.json",
    "automation_state_path": "automation_state.json",
    "metrics_csv_path": "metrics_history.csv",
    "metrics_json_path": "metrics_history.json",
    "resume_path": "",
    "max_resume_size_mb": 2.0,
    "headline_interval_min_days": 2,
    "headline_interval_max_days": 3,
    "resume_interval_min_days": 7,
    "resume_interval_max_days": 10,
    "weekly_summary_interval_days": 7,
    "enable_recommended_jobs_browse": True,
    "enable_recruiter_inbox_check": True,
}


def load_config(config_path: str = "config.json") -> dict[str, Any]:
    """Load config.json (if present) merged with defaults and .env overrides."""
    load_dotenv()
    cfg = dict(DEFAULT_CONFIG)

    if config_path and os.path.isfile(config_path):
        try:
            with open(config_path, "r", encoding="utf-8-sig") as fh:
                user_cfg = json.load(fh)
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except Exception as exc:
            core.log_err(f"Failed to parse config file '{config_path}': {exc}; using defaults.")

    env_overrides = {
        "storage_state_path": os.environ.get("NAUKRI_STATE_FILE", "").strip(),
        "resume_path": os.environ.get("NAUKRI_RESUME_PATH", "").strip(),
        "automation_state_path": os.environ.get("NAUKRI_AUTOMATION_STATE", "").strip(),
    }
    for key, val in env_overrides.items():
        if val:
            cfg[key] = val

    return cfg


def load_automation_state(path: str) -> dict[str, Any]:
    """Load automation_state.json safely, initializing defaults if missing or corrupt."""
    default_state: dict[str, Any] = {
        "last_run_at": None,
        "last_summary_refresh_at": None,
        "last_headline_refresh_at": None,
        "next_headline_refresh_at": None,
        "headline_pipe_collapsed": False,
        "last_resume_upload_at": None,
        "next_resume_upload_at": None,
        "last_weekly_summary_at": None,
        "alerted_message_keys": [],
        "last_unread_count": 0,
    }
    if not path or not os.path.isfile(path):
        return default_state
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            default_state.update(loaded)
    except Exception as exc:
        core.log_err(f"Could not read automation state '{path}' ({exc}); using fresh defaults.")
    return default_state


def save_automation_state(path: str, state: dict[str, Any]) -> None:
    """Persist automation_state.json atomically."""
    core.atomic_write_json(path, state, mode=0o600)


def _parse_iso_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=core.IST_TZ)
        return dt
    except Exception:
        return None


def is_task_due(next_due_iso: Optional[str], now_dt: datetime) -> bool:
    """Return True if task has never been scheduled or current IST time >= next_due."""
    if not next_due_iso:
        return True
    due_dt = _parse_iso_dt(next_due_iso)
    if due_dt is None:
        return True
    return now_dt >= due_dt


def _schedule_next(now_dt: datetime, min_days: int, max_days: int) -> str:
    days = random.randint(min(min_days, max_days), max(min_days, max_days))
    # Subtract a small buffer (1 hour) so daily cron at fixed time doesn't slip a full extra day
    target = now_dt + timedelta(days=days) - timedelta(hours=1)
    return target.isoformat()


def _walk_json_for_keys(obj: Any, target_keys: set[str], found: dict[str, Any]) -> None:
    """Recursively collect first non-empty matches for target_keys (case-insensitive)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in target_keys and kl not in found and v not in (None, "", []):
                found[kl] = v
            _walk_json_for_keys(v, target_keys, found)
    elif isinstance(obj, list):
        for item in obj:
            _walk_json_for_keys(item, target_keys, found)


def _parse_int_from_text(text: str) -> Optional[int]:
    if not text:
        return None
    m = re.search(r"(\d[\d,]*)", text)
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def extract_metrics_from_page_and_network(
    page: Any,
    collector: core.NetworkTelemetryCollector,
) -> dict[str, Any]:
    """
    Scrape 90-day Search Appearances, 90-day Recruiter Actions, Profile Completeness %,
    and Top Recruiter Search Keywords using intercepted JSON payloads first, with
    resilient DOM scraping fallbacks across /mnjuser/profile and /mnjuser/performance.
    """
    metrics: dict[str, Any] = {
        "search_appearances_90d": None,
        "recruiter_actions_90d": None,
        "profile_completeness_pct": None,
        "top_search_keywords": [],
    }

    def _scan_collector() -> None:
        key_hits: dict[str, Any] = {}
        wanted = {
            "searchappearances",
            "searchappearancecount",
            "appearancescount",
            "searchappearance",
            "recruiteractions",
            "recruiteractioncount",
            "actionscount",
            "profilecompleteness",
            "profilescore",
            "completeness",
            "topkeywords",
            "searchkeywords",
            "keywords",
        }
        for _url, payload in collector.json_payloads:
            _walk_json_for_keys(payload, wanted, key_hits)

        if metrics["search_appearances_90d"] is None:
            for k in ("searchappearances", "searchappearancecount", "appearancescount", "searchappearance"):
                val = key_hits.get(k)
                if isinstance(val, (int, float)):
                    metrics["search_appearances_90d"] = int(val)
                    break
                if isinstance(val, dict):
                    num = val.get("count") or val.get("total") or val.get("value")
                    if isinstance(num, (int, float)):
                        metrics["search_appearances_90d"] = int(num)
                        break

        if metrics["recruiter_actions_90d"] is None:
            for k in ("recruiteractions", "recruiteractioncount", "actionscount"):
                val = key_hits.get(k)
                if isinstance(val, (int, float)):
                    metrics["recruiter_actions_90d"] = int(val)
                    break
                if isinstance(val, dict):
                    num = val.get("count") or val.get("total") or val.get("value")
                    if isinstance(num, (int, float)):
                        metrics["recruiter_actions_90d"] = int(num)
                        break

        if metrics["profile_completeness_pct"] is None:
            for k in ("profilecompleteness", "profilescore", "completeness"):
                val = key_hits.get(k)
                if isinstance(val, (int, float)) and 0 <= int(val) <= 100:
                    metrics["profile_completeness_pct"] = int(val)
                    break

        if not metrics["top_search_keywords"]:
            for k in ("topkeywords", "searchkeywords", "keywords"):
                val = key_hits.get(k)
                if isinstance(val, list) and val:
                    kws = []
                    for item in val[:15]:
                        if isinstance(item, str) and item.strip():
                            kws.append(item.strip())
                        elif isinstance(item, dict):
                            kw = item.get("keyword") or item.get("name") or item.get("label") or item.get("text")
                            if isinstance(kw, str) and kw.strip():
                                kws.append(kw.strip())
                    if kws:
                        metrics["top_search_keywords"] = list(dict.fromkeys(kws))[:15]
                        break

    def _scrape_dom_metrics(target_page: Any) -> None:
        # 1. Profile completeness %
        if metrics["profile_completeness_pct"] is None:
            comp_selectors = [
                ".user-percentage",
                ".progress-percentage",
                "[class*='completeness' i]",
                "[class*='profileScore' i]",
                "[class*='progress' i] span",
            ]
            for sel in comp_selectors:
                try:
                    loc = target_page.locator(sel)
                    for idx in range(min(loc.count(), 5)):
                        txt = (loc.nth(idx).inner_text() or "").strip()
                        m = re.search(r"\b(\d{1,3})\s*%", txt)
                        if m:
                            pct = int(m.group(1))
                            if 0 <= pct <= 100:
                                metrics["profile_completeness_pct"] = pct
                                break
                    if metrics["profile_completeness_pct"] is not None:
                        break
                except Exception:
                    pass

        # 2. Search appearances & Recruiter actions via JS text proximity search
        try:
            dom_perf = target_page.evaluate(
                """
                () => {
                    const out = { appearances: null, actions: null, completeness: null, keywords: [] };
                    const bodyText = document.body ? document.body.innerText : '';

                    const extractNear = (regexList) => {
                        const candidates = Array.from(document.querySelectorAll('div, section, li, article, a'));
                        for (const el of candidates) {
                            const txt = (el.innerText || '').trim();
                            if (!txt || txt.length > 200) continue;
                            for (const rx of regexList) {
                                const m = txt.match(rx);
                                if (m && m[1]) {
                                    return parseInt(m[1].replace(/,/g, ''), 10);
                                }
                            }
                        }
                        return null;
                    };

                    out.appearances = extractNear([
                        /(\\d[\\d,]*)\\s*(?:\\n|\\s)+search\\s+appearances?/i,
                        /search\\s+appearances?[^\\d]{0,40}(\\d[\\d,]*)/i
                    ]);
                    out.actions = extractNear([
                        /(\\d[\\d,]*)\\s*(?:\\n|\\s)+recruiter\\s+actions?/i,
                        /recruiter\\s+actions?[^\\d]{0,40}(\\d[\\d,]*)/i
                    ]);

                    const compMatch = bodyText.match(/(?:profile\\s+(?:completeness|strength)|completed)[^\\d%]{0,20}(\\d{1,3})\\s*%/i)
                                   || bodyText.match(/(\\d{1,3})\\s*%\\s*(?:profile\\s+)?complet/i);
                    if (compMatch) {
                        const p = parseInt(compMatch[1], 10);
                        if (p >= 0 && p <= 100) out.completeness = p;
                    }

                    const kwSelectors = [
                        '[class*="keyword" i] span',
                        '[class*="keyword" i] li',
                        '[class*="search-term" i]',
                        '[data-testid*="keyword" i]'
                    ];
                    const seen = new Set();
                    for (const sel of kwSelectors) {
                        document.querySelectorAll(sel).forEach(el => {
                            const t = (el.textContent || '').trim();
                            if (t && t.length >= 2 && t.length <= 50 && !/^\\d+$/.test(t) && !seen.has(t.toLowerCase())) {
                                seen.add(t.toLowerCase());
                                out.keywords.push(t);
                            }
                        });
                    }
                    out.keywords = out.keywords.slice(0, 15);
                    return out;
                }
                """
            )
            if isinstance(dom_perf, dict):
                if metrics["search_appearances_90d"] is None and dom_perf.get("appearances") is not None:
                    metrics["search_appearances_90d"] = int(dom_perf["appearances"])
                if metrics["recruiter_actions_90d"] is None and dom_perf.get("actions") is not None:
                    metrics["recruiter_actions_90d"] = int(dom_perf["actions"])
                if metrics["profile_completeness_pct"] is None and dom_perf.get("completeness") is not None:
                    metrics["profile_completeness_pct"] = int(dom_perf["completeness"])
                if not metrics["top_search_keywords"] and dom_perf.get("keywords"):
                    metrics["top_search_keywords"] = list(dom_perf["keywords"])
        except Exception:
            pass

    _scan_collector()
    _scrape_dom_metrics(page)

    # If performance counters or keywords still missing, visit /mnjuser/performance and /mnjuser/homepage
    for perf_url in (core.PERFORMANCE_URL, core.HOMEPAGE_URL):
        if (
            metrics["search_appearances_90d"] is not None
            and metrics["recruiter_actions_90d"] is not None
            and metrics["top_search_keywords"]
        ):
            break
        try:
            core.log(f"Checking telemetry metrics at {perf_url}...")
            page.goto(perf_url, wait_until="domcontentloaded", timeout=core.PAGE_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            core.human_pause(page, 800, 1600)
            core.check_auth_or_block(page)
            core.dismiss_targeted_popups(page)
            _scan_collector()
            _scrape_dom_metrics(page)

            # Try expanding Search Appearances detail tab/card if keywords are still missing
            if not metrics["top_search_keywords"]:
                try:
                    sa_link = page.locator(
                        "a:has-text('Search appearances'), div:has-text('Search appearances'):not(:has(div:has-text('Search appearances')))"
                    ).first
                    if sa_link.count() > 0 and sa_link.is_visible():
                        sa_link.click(timeout=3000)
                        core.human_pause(page, 1000, 1800)
                        _scan_collector()
                        _scrape_dom_metrics(page)
                except Exception:
                    pass
        except (core.SessionExpiredError, core.AkamaiBlockedError):
            raise
        except Exception as exc:
            core.log(f"Telemetry check notice on {perf_url}: {exc}")

    return metrics


def browse_recommended_jobs(page: Any) -> dict[str, Any]:
    """
    Module 2 ("Last Active" Organic Engagement):
    Visit Recommended Jobs and scroll naturally through top matches.
    Strictly read-only: NEVER clicks Apply.
    """
    summary = {"visited": False, "jobs_seen": 0}
    try:
        core.log(f"Visiting Recommended Jobs ({core.RECOMMENDED_JOBS_URL}) for organic activity...")
        page.goto(core.RECOMMENDED_JOBS_URL, wait_until="domcontentloaded", timeout=core.PAGE_TIMEOUT_MS)
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        core.check_auth_or_block(page)
        core.dismiss_targeted_popups(page)
        core.human_pause(page, 1000, 2200)

        job_cards = page.locator(
            "article.jobTuple, div.jobTuple, div.srp-jobtuple-wrapper, div[data-job-id], div[class*='cust-job-tuple']"
        )
        summary["jobs_seen"] = job_cards.count()

        steps = random.randint(3, 5)
        for _ in range(steps):
            delta = random.randint(280, 560)
            page.evaluate(f"window.scrollBy({{ top: {delta}, behavior: 'smooth' }});")
            page.mouse.move(random.randint(180, 900), random.randint(160, 620))
            core.human_pause(page, 1100, 2400)

        summary["visited"] = True
        core.log(f"Organic browse complete ({summary['jobs_seen']} recommended job cards visible, zero applications sent).")
    except (core.SessionExpiredError, core.AkamaiBlockedError):
        raise
    except Exception as exc:
        core.log(f"Non-critical notice during Recommended Jobs browse: {exc}")
    return summary


def check_recruiter_messages_and_nvites(
    page: Any,
    collector: core.NetworkTelemetryCollector,
) -> dict[str, Any]:
    """
    Module 2 (Recruiter Messages / NVites Detection):
    Inspect inbox & NVites read-only. Never replies automatically.
    Returns `{"unread_count": int, "items": [{"sender": str, "subject": str, "snippet": str, "source": str}]}`.
    """
    result: dict[str, Any] = {"unread_count": 0, "items": []}
    seen_sigs: set[str] = set()

    def _add_item(sender: str, subject: str, snippet: str, source: str) -> None:
        s_clean = " ".join(sender.split())[:120] or "Recruiter"
        sub_clean = " ".join(subject.split())[:160] or "(No subject)"
        snip_clean = " ".join(snippet.split())[:200]
        sig = f"{s_clean.lower()}|{sub_clean.lower()}"
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            result["items"].append(
                {
                    "sender": s_clean,
                    "subject": sub_clean,
                    "snippet": snip_clean,
                    "source": source,
                }
            )

    def _extract_inbox_from_collector() -> None:
        for url, payload in collector.json_payloads:
            ul = url.lower()
            if not any(k in ul for k in ("inbox", "nvite", "communicator", "message", "unread")):
                continue
            hits: dict[str, Any] = {}
            _walk_json_for_keys(payload, {"unreadcount", "totalunread", "unread", "count"}, hits)
            for k in ("unreadcount", "totalunread"):
                val = hits.get(k)
                if isinstance(val, int) and val > result["unread_count"]:
                    result["unread_count"] = val

            # Inspect message lists in payload
            if isinstance(payload, dict):
                for list_key in ("messages", "conversations", "nvites", "invites", "data", "items", "threads"):
                    entries = payload.get(list_key)
                    if isinstance(entries, list):
                        for entry in entries[:25]:
                            if not isinstance(entry, dict):
                                continue
                            is_unread = bool(
                                entry.get("unread")
                                or entry.get("isUnread")
                                or entry.get("status") == "UNREAD"
                                or (isinstance(entry.get("unreadCount"), int) and entry["unreadCount"] > 0)
                            )
                            if is_unread:
                                sender = str(
                                    entry.get("senderName")
                                    or entry.get("recruiterName")
                                    or entry.get("companyName")
                                    or entry.get("from")
                                    or "Recruiter"
                                )
                                subject = str(
                                    entry.get("subject")
                                    or entry.get("title")
                                    or entry.get("jobTitle")
                                    or "(Recruiter message)"
                                )
                                snippet = str(
                                    entry.get("snippet")
                                    or entry.get("lastMessage")
                                    or entry.get("body")
                                    or ""
                                )
                                _add_item(sender, subject, snippet, "api")

    targets = [
        ("inbox", core.INBOX_URL),
        ("nvites", core.NVITES_URL),
    ]

    for source_name, url in targets:
        try:
            core.log(f"Checking Recruiter {source_name.upper()} ({url}) read-only...")
            page.goto(url, wait_until="domcontentloaded", timeout=core.PAGE_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=7000)
            except Exception:
                pass
            core.check_auth_or_block(page)
            core.dismiss_targeted_popups(page)
            core.human_pause(page, 900, 1700)

            _extract_inbox_from_collector()

            dom_inbox = page.evaluate(
                """
                () => {
                    const out = { badgeCount: 0, unreadItems: [] };
                    const badgeSelectors = [
                        '[class*="unread" i][class*="count" i]',
                        '[class*="badge" i]',
                        'a[href*="inbox"] span',
                        'a[href*="nvites"] span'
                    ];
                    for (const sel of badgeSelectors) {
                        document.querySelectorAll(sel).forEach(el => {
                            const m = (el.textContent || '').trim().match(/^(\\d{1,3})$/);
                            if (m) {
                                const n = parseInt(m[1], 10);
                                if (n > out.badgeCount) out.badgeCount = n;
                            }
                        });
                    }

                    const rowSelectors = [
                        '[class*="unread" i]',
                        'li[class*="inbox" i]',
                        'div[class*="tuple" i]',
                        'div[class*="message" i]',
                        'div[class*="nvite" i]',
                        'div[class*="chat-list" i] > div'
                    ];
                    const seenEl = new Set();
                    for (const sel of rowSelectors) {
                        document.querySelectorAll(sel).forEach(row => {
                            if (seenEl.has(row)) return;
                            const cls = (row.className || '').toString().toLowerCase();
                            const hasUnreadClass = cls.includes('unread') || !!row.querySelector('[class*="unread" i], [class*="dot" i]');
                            if (!hasUnreadClass) return;
                            seenEl.add(row);
                            const txt = (row.innerText || '').trim();
                            if (!txt || txt.length < 4) return;
                            const lines = txt.split(/\\n+/).map(l => l.trim()).filter(Boolean);
                            out.unreadItems.push({
                                sender: lines[0] || 'Recruiter',
                                subject: lines[1] || '(Recruiter message)',
                                snippet: lines.slice(2, 4).join(' ')
                            });
                        });
                    }
                    return out;
                }
                """
            )

            if isinstance(dom_inbox, dict):
                badge = int(dom_inbox.get("badgeCount") or 0)
                if badge > result["unread_count"]:
                    result["unread_count"] = badge
                for item in dom_inbox.get("unreadItems", [])[:15]:
                    _add_item(
                        item.get("sender", "Recruiter"),
                        item.get("subject", "(Recruiter message)"),
                        item.get("snippet", ""),
                        source_name,
                    )
        except (core.SessionExpiredError, core.AkamaiBlockedError):
            raise
        except Exception as exc:
            core.log(f"Notice checking {url}: {exc}")

    if len(result["items"]) > result["unread_count"]:
        result["unread_count"] = len(result["items"])

    core.log(
        f"Recruiter Inbox/NVites check complete: {result['unread_count']} unread item(s), "
        f"{len(result['items'])} snippet(s) captured."
    )
    return result


def record_metrics(
    csv_path: str,
    json_path: str,
    record: dict[str, Any],
) -> list[dict[str, Any]]:
    """Append telemetry record to both metrics_history.csv and metrics_history.json."""
    # 1. Update JSON history atomically
    history: list[dict[str, Any]] = []
    if json_path and os.path.isfile(json_path):
        try:
            with open(json_path, "r", encoding="utf-8-sig") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, list):
                history = loaded
        except Exception as exc:
            core.log_err(f"Could not read existing '{json_path}' ({exc}); starting fresh list.")

    history.append(record)
    if json_path:
        core.atomic_write_json(json_path, history, mode=None)

    # 2. Append CSV row cleanly
    if csv_path:
        abs_csv = os.path.abspath(csv_path)
        os.makedirs(os.path.dirname(abs_csv) or ".", exist_ok=True)
        write_header = not os.path.isfile(abs_csv) or os.path.getsize(abs_csv) == 0
        csv_row = {
            "timestamp_ist": record.get("timestamp_ist", ""),
            "date_ist": record.get("date_ist", ""),
            "search_appearances_90d": "" if record.get("search_appearances_90d") is None else record["search_appearances_90d"],
            "recruiter_actions_90d": "" if record.get("recruiter_actions_90d") is None else record["recruiter_actions_90d"],
            "profile_completeness_pct": "" if record.get("profile_completeness_pct") is None else record["profile_completeness_pct"],
            "top_search_keywords": "; ".join(record.get("top_search_keywords") or []),
            "unread_recruiter_messages": record.get("unread_recruiter_messages", 0),
            "actions_executed": "; ".join(record.get("actions_executed") or []),
            "dry_run": str(bool(record.get("dry_run", False))).lower(),
        }
        with open(abs_csv, "a", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
            if write_header:
                writer.writeheader()
            writer.writerow(csv_row)

    return history


def send_telegram_alert(bot_token: str, chat_id: str, message: str) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": message, "disable_web_page_preview": True}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        core.log_err(f"Telegram notification failed: {exc}")
        return False


def send_discord_alert(webhook_url: str, message: str) -> bool:
    payload = json.dumps({"content": message[:1990]}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "NaukriDailyUpdater/2.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        core.log_err(f"Discord webhook notification failed: {exc}")
        return False


def send_notifications(message: str, dry_run: bool = False) -> bool:
    """
    Send alert to configured Telegram and/or Discord channels via environment vars.
    Disabled silently if neither channel is configured.
    """
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    discord_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

    has_tg = bool(tg_token and tg_chat)
    has_discord = bool(discord_url)

    if not has_tg and not has_discord:
        return False

    if dry_run:
        core.log(f"[DRY-RUN] Notification preview (not sent):\n{message}")
        return True

    sent = False
    if has_tg:
        sent = send_telegram_alert(tg_token, tg_chat, message) or sent
    if has_discord:
        sent = send_discord_alert(discord_url, message) or sent
    return sent


def build_weekly_summary_message(
    history: list[dict[str, Any]],
    now_dt: datetime,
) -> Optional[str]:
    """
    Compare latest non-dry-run metrics against ~7 days prior and return a formatted
    weekly summary string, or None if insufficient history exists.
    """
    live_rows = [r for r in history if not r.get("dry_run")]
    if not live_rows:
        return None

    latest = live_rows[-1]
    target_prev_dt = now_dt - timedelta(days=7)

    baseline = None
    best_diff = None
    for row in live_rows[:-1]:
        row_dt = _parse_iso_dt(row.get("timestamp_ist"))
        if row_dt is None:
            continue
        diff = abs((row_dt - target_prev_dt).total_seconds())
        if best_diff is None or diff < best_diff:
            best_diff = diff
            baseline = row

    sa_now = latest.get("search_appearances_90d")
    ra_now = latest.get("recruiter_actions_90d")
    comp_now = latest.get("profile_completeness_pct")
    kws = latest.get("top_search_keywords") or []

    def _fmt_delta(cur: Optional[int], prev: Optional[int]) -> str:
        if cur is None:
            return "N/A"
        if prev is None:
            return f"{cur}"
        delta = cur - prev
        sign = "+" if delta >= 0 else ""
        return f"{cur} ({sign}{delta} vs last week)"

    sa_prev = baseline.get("search_appearances_90d") if baseline else None
    ra_prev = baseline.get("recruiter_actions_90d") if baseline else None

    lines = [
        f"Naukri Weekly Visibility Summary ({now_dt.strftime('%d %b %Y')} IST)",
        f"- 90d Search Appearances: {_fmt_delta(sa_now, sa_prev)}",
        f"- 90d Recruiter Actions: {_fmt_delta(ra_now, ra_prev)}",
        f"- Profile Completeness: {comp_now if comp_now is not None else 'N/A'}%",
    ]
    if kws:
        lines.append(f"- Top Keywords: {', '.join(kws[:8])}")
    return "\n".join(lines)


def _message_sig(item: dict[str, Any]) -> str:
    raw = f"{item.get('sender', '')}|{item.get('subject', '')}|{item.get('snippet', '')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def evaluate_and_send_alerts(
    state: dict[str, Any],
    inbox_data: dict[str, Any],
    history: list[dict[str, Any]],
    now_dt: datetime,
    weekly_interval_days: int = 7,
    dry_run: bool = False,
) -> None:
    """Trigger Unread Recruiter Message and Weekly Summary alerts when applicable."""
    unread_count = int(inbox_data.get("unread_count") or 0)
    items = inbox_data.get("items") or []
    seen_keys = set(state.get("alerted_message_keys") or [])

    new_items = []
    for item in items:
        sig = _message_sig(item)
        if sig not in seen_keys:
            new_items.append((sig, item))

    prev_unread = int(state.get("last_unread_count") or 0)
    if unread_count > 0 and (new_items or unread_count > prev_unread):
        msg_lines = [f"[Naukri] You have {unread_count} unread recruiter message(s)/NVite(s):"]
        for _sig, it in (new_items[:5] or [(None, x) for x in items[:5]]):
            msg_lines.append(f"- {it.get('sender')}: {it.get('subject')}")
            if it.get("snippet"):
                msg_lines.append(f"  \"{it['snippet'][:120]}\"")
        send_notifications("\n".join(msg_lines), dry_run=dry_run)
        if not dry_run:
            for sig, _ in new_items:
                seen_keys.add(sig)
            state["alerted_message_keys"] = list(seen_keys)[-100:]
            state["last_unread_count"] = unread_count
    elif not dry_run and unread_count == 0:
        state["last_unread_count"] = 0

    last_weekly_dt = _parse_iso_dt(state.get("last_weekly_summary_at"))
    weekly_due = last_weekly_dt is None or (now_dt - last_weekly_dt) >= timedelta(days=weekly_interval_days)
    if weekly_due:
        summary_msg = build_weekly_summary_message(history, now_dt)
        if summary_msg:
            send_notifications(summary_msg, dry_run=dry_run)
            if not dry_run:
                state["last_weekly_summary_at"] = now_dt.isoformat()


def run_automation(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    state_file = args.state_file or cfg["storage_state_path"]
    auto_state_path = cfg["automation_state_path"]

    if args.jitter_max_sec > 0 and not args.dry_run:
        sleep_sec = random.randint(0, args.jitter_max_sec)
        core.log(f"Startup jitter: sleeping {sleep_sec}s before launching browser...")
        time.sleep(sleep_sec)

    try:
        storage_state, source_label = core.load_storage_state_with_fallback(
            state_file=state_file,
            env_var="NAUKRI_STORAGE_STATE",
        )
        core.log(f"Loaded session state from {source_label}.")
    except Exception as exc:
        msg = f"Failed to load Naukri session state: {exc}"
        core.log_err(msg)
        send_notifications(f"[Naukri CRITICAL] {msg}", dry_run=args.dry_run)
        return 1

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        core.log_err("Playwright is not installed. Run: pip install -r requirements.txt && playwright install firefox")
        return 1

    auto_state = load_automation_state(auto_state_path)
    now_dt = core.now_ist()
    actions_executed: list[str] = []
    collector = core.NetworkTelemetryCollector()

    metrics: dict[str, Any] = {
        "search_appearances_90d": None,
        "recruiter_actions_90d": None,
        "profile_completeness_pct": None,
        "top_search_keywords": [],
    }
    inbox_data: dict[str, Any] = {"unread_count": 0, "items": []}

    with sync_playwright() as p:
        browser, context, page = core.launch_naukri_context(p, storage_state, headless=True)
        core.setup_response_monitoring(page, collector=collector)

        try:
            # 1. Akamai warm-up
            core.perform_akamai_warmup(page)

            # 2. Navigate to profile
            core.log(f"Navigating to {core.PROFILE_URL}...")
            page.goto(core.PROFILE_URL, wait_until="load", timeout=core.PAGE_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=10_000)
            except Exception:
                pass
            core.human_pause(page, 1400, 2400)
            core.log(f"Current URL: {page.url} | Title: {page.title()}")

            core.check_auth_or_block(page)
            core.handle_shimmer_screen(page, timeout_ms=core.SHIMMER_TIMEOUT_MS)
            core.dismiss_targeted_popups(page)

            try:
                page.wait_for_selector(
                    ".card, .widgetHead, div[class*='profile'], nav, .quickLink",
                    state="attached",
                    timeout=15_000,
                )
            except Exception:
                pass

            # --- MODULE 1: Multi-Signal Freshness Engine ---
            # 1A. Daily Profile Summary refresh
            summary_ok = core.update_profile_summary(page, dry_run=args.dry_run)
            if not summary_ok:
                raise RuntimeError("Failed to refresh Profile Summary.")
            actions_executed.append("summary_updated" if not args.dry_run else "summary_verified_dry_run")
            if not args.dry_run:
                auto_state["last_summary_refresh_at"] = now_dt.isoformat()

            core.human_pause(page, 1000, 2200)

            # 1B. Resume Headline refresh (every 2-3 days)
            headline_due = args.force_headline or is_task_due(auto_state.get("next_headline_refresh_at"), now_dt)
            if headline_due:
                hl_res = core.update_resume_headline(
                    page,
                    prefer_restore_pipe=bool(auto_state.get("headline_pipe_collapsed")),
                    dry_run=args.dry_run,
                )
                if hl_res["updated"]:
                    actions_executed.append("headline_refreshed" if not args.dry_run else "headline_verified_dry_run")
                    if not args.dry_run:
                        auto_state["last_headline_refresh_at"] = now_dt.isoformat()
                        auto_state["next_headline_refresh_at"] = _schedule_next(
                            now_dt,
                            int(cfg["headline_interval_min_days"]),
                            int(cfg["headline_interval_max_days"]),
                        )
                        if "headline_pipe_collapsed" in hl_res.get("meta", {}):
                            auto_state["headline_pipe_collapsed"] = hl_res["meta"]["headline_pipe_collapsed"]
                elif hl_res["skipped"]:
                    actions_executed.append("headline_skipped_limit")

                core.human_pause(page, 900, 1800)
            else:
                core.log(f"Resume Headline refresh not due until {auto_state.get('next_headline_refresh_at')}.")

            # 1C. ATS Resume PDF re-upload (every 7-10 days)
            resume_due = args.force_resume or is_task_due(auto_state.get("next_resume_upload_at"), now_dt)
            if resume_due:
                max_bytes = int(float(cfg.get("max_resume_size_mb", 2.0)) * 1024 * 1024)
                pdf_res = core.upload_resume_pdf(
                    page,
                    resume_path=cfg.get("resume_path"),
                    max_bytes=max_bytes,
                    dry_run=args.dry_run,
                )
                if pdf_res["uploaded"]:
                    actions_executed.append("resume_uploaded" if not args.dry_run else "resume_verified_dry_run")
                    if not args.dry_run:
                        auto_state["last_resume_upload_at"] = now_dt.isoformat()
                        auto_state["next_resume_upload_at"] = _schedule_next(
                            now_dt,
                            int(cfg["resume_interval_min_days"]),
                            int(cfg["resume_interval_max_days"]),
                        )
                elif pdf_res["skipped"]:
                    actions_executed.append("resume_upload_skipped")

                core.human_pause(page, 900, 1800)
            else:
                core.log(f"Resume PDF re-upload not due until {auto_state.get('next_resume_upload_at')}.")

            # --- MODULE 3 (Part 1): Scrape Performance Telemetry ---
            metrics = extract_metrics_from_page_and_network(page, collector)

            # --- MODULE 2: "Last Active" Organic Engagement Routine ---
            if cfg.get("enable_recommended_jobs_browse", True):
                browse_res = browse_recommended_jobs(page)
                if browse_res.get("visited"):
                    actions_executed.append("recommended_jobs_browsed")

            if cfg.get("enable_recruiter_inbox_check", True):
                inbox_data = check_recruiter_messages_and_nvites(page, collector)
                actions_executed.append("inbox_checked")
                if inbox_data["items"]:
                    for idx, item in enumerate(inbox_data["items"][:5], start=1):
                        core.log(
                            f"  Unread [{idx}] ({item['source']}): {item['sender']} | "
                            f"{item['subject']} — {item['snippet']}"
                        )

            # Persist refreshed session cookies atomically with 0o600 permissions
            if not args.dry_run and state_file:
                updated_state = context.storage_state()
                core.save_storage_state_file(state_file, updated_state)
                actions_executed.append("session_refreshed")
                core.log(f"Persisted fresh session cookies to '{state_file}' (0o600).")

        except (core.SessionExpiredError, core.AkamaiBlockedError) as auth_err:
            core.log_err(str(auth_err))
            _capture_debug_artifacts(page)
            send_notifications(
                f"[Naukri ALERT] Session Expired / Blocked!\n{auth_err}\n"
                f"Run export_session.py locally and update storage_state.json.",
                dry_run=args.dry_run,
            )
            return 2
        except Exception as exc:
            core.log_err(f"Run failed: {exc}")
            _capture_debug_artifacts(page)
            send_notifications(f"[Naukri ERROR] Automation run failed: {exc}", dry_run=args.dry_run)
            return 1
        finally:
            context.close()
            browser.close()

    # --- MODULE 3 (Part 2): Record Telemetry & Dispatch Alerts ---
    telemetry_record = {
        "timestamp_ist": now_dt.isoformat(timespec="seconds"),
        "date_ist": now_dt.strftime("%Y-%m-%d"),
        "search_appearances_90d": metrics.get("search_appearances_90d"),
        "recruiter_actions_90d": metrics.get("recruiter_actions_90d"),
        "profile_completeness_pct": metrics.get("profile_completeness_pct"),
        "top_search_keywords": metrics.get("top_search_keywords") or [],
        "unread_recruiter_messages": inbox_data.get("unread_count", 0),
        "actions_executed": actions_executed,
        "dry_run": bool(args.dry_run),
    }

    history = record_metrics(
        csv_path=cfg["metrics_csv_path"],
        json_path=cfg["metrics_json_path"],
        record=telemetry_record,
    )
    core.log(f"Telemetry recorded: {json.dumps(telemetry_record, ensure_ascii=False)}")

    evaluate_and_send_alerts(
        state=auto_state,
        inbox_data=inbox_data,
        history=history,
        now_dt=now_dt,
        weekly_interval_days=int(cfg.get("weekly_summary_interval_days", 7)),
        dry_run=args.dry_run,
    )

    if not args.dry_run:
        auto_state["last_run_at"] = now_dt.isoformat()
        save_automation_state(auto_state_path, auto_state)

    core.log("Run completed cleanly.")
    return 0


def _capture_debug_artifacts(page: Any) -> None:
    try:
        page.screenshot(path="error_screenshot.png", full_page=True)
        core.log("Captured error_screenshot.png")
    except Exception as sc_err:
        core.log_err(f"Failed to capture screenshot: {sc_err}")
    try:
        core.atomic_write_text("error_page.html", page.content())
        core.log("Captured error_page.html")
    except Exception as html_err:
        core.log_err(f"Failed to dump HTML: {html_err}")


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Naukri.com VPS Daily Visibility, Activity & Telemetry Runner"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify login, selectors, scraping, and telemetry without saving profile edits or uploading PDF.",
    )
    parser.add_argument(
        "--jitter-max-sec",
        type=int,
        default=0,
        help="Optional startup jitter in seconds (default 0; prefer cron pre-sleep before timeout 240).",
    )
    parser.add_argument(
        "--config",
        default="config.json",
        help="Path to JSON configuration file (default: config.json).",
    )
    parser.add_argument(
        "--state-file",
        default=None,
        help="Override path to Playwright storage_state.json.",
    )
    parser.add_argument(
        "--force-headline",
        action="store_true",
        help="Force Resume Headline refresh check regardless of 2-3 day schedule.",
    )
    parser.add_argument(
        "--force-resume",
        action="store_true",
        help="Force Resume PDF upload check regardless of 7-10 day schedule.",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(run_automation(parse_args()))
