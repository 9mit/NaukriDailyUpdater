#!/usr/bin/env python3
"""
Naukri Core Automation Engine
-----------------------------
Shared browser lifecycle, session persistence, Akamai warm-up, shimmer recovery,
resilient multi-selector discovery, strict Save button resolution, and text
mutation helpers used by update_naukri.py, run_vps.py, and audit_profile.py.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import os
import random
import re
import sys
import tempfile
import time
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

HOME_URL = "https://www.naukri.com/"
PROFILE_URL = "https://www.naukri.com/mnjuser/profile"
HOMEPAGE_URL = "https://www.naukri.com/mnjuser/homepage"
RECOMMENDED_JOBS_URL = "https://www.naukri.com/mnjuser/recommendedjobs"
INBOX_URL = "https://www.naukri.com/mnjuser/inbox"
NVITES_URL = "https://www.naukri.com/mnjuser/nvites"
COMMUNICATOR_URL = "https://www.naukri.com/mnjuser/communicator"
PERFORMANCE_URL = "https://www.naukri.com/mnjuser/performance"

PAGE_TIMEOUT_MS = 60_000
ACTION_TIMEOUT_MS = 25_000
SHIMMER_TIMEOUT_MS = 20_000
DEFAULT_MAX_RESUME_BYTES = 2 * 1024 * 1024  # 2 MB Naukri standard limit

try:
    IST_TZ = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    IST_TZ = timezone(timedelta(hours=5, minutes=30), name="IST")


class SessionExpiredError(RuntimeError):
    """Raised when Naukri session cookies are expired or redirected to login."""


class AkamaiBlockedError(RuntimeError):
    """Raised when Akamai Bot Manager blocks access (HTTP 403 / Access Denied)."""


def now_ist() -> datetime:
    """Return current timezone-aware datetime in IST (Asia/Kolkata)."""
    return datetime.now(IST_TZ)


def log(msg: str) -> None:
    timestamp = now_ist().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {msg}", flush=True)


def log_err(msg: str) -> None:
    timestamp = now_ist().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] ERROR: {msg}", file=sys.stderr, flush=True)


def human_pause(page: Any, min_ms: int = 500, max_ms: int = 1400) -> None:
    """Pause for a randomized human-like duration using Playwright's timeout."""
    delay = random.randint(min_ms, max_ms)
    page.wait_for_timeout(delay)


def atomic_write_text(path: str, content: str, mode: Optional[int] = None) -> None:
    """
    Atomically write text to `path` via temp file + fsync + os.replace.
    When `mode` is specified (e.g. 0o600), permissions are applied to the temp
    file BEFORE os.replace() and re-applied after replace so sensitive files
    never appear briefly world-readable.
    """
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path) or "."
    os.makedirs(parent, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".tmp", dir=parent)
    try:
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, abs_path)
        if mode is not None:
            try:
                os.chmod(abs_path, mode)
            except OSError:
                pass
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def atomic_write_json(path: str, data: Any, mode: Optional[int] = None, indent: int = 2) -> None:
    """Serialize `data` as JSON and write atomically."""
    payload = json.dumps(data, indent=indent, ensure_ascii=False) + "\n"
    atomic_write_text(path, payload, mode=mode)


def validate_storage_state_dict(state_dict: Any) -> dict:
    """Ensure a parsed Playwright storage_state object has valid structure."""
    if not isinstance(state_dict, dict) or "cookies" not in state_dict:
        raise ValueError("Storage state is missing 'cookies' or is not a valid JSON object.")
    return state_dict


def load_storage_state_from_env(env_var: str = "NAUKRI_STORAGE_STATE") -> dict:
    """Decode Base64 Playwright storage_state JSON from an environment variable."""
    b64_state = os.environ.get(env_var, "").strip()
    if not b64_state:
        raise ValueError(f"{env_var} environment variable is missing or empty!")

    raw_json = base64.b64decode(b64_state.encode("utf-8")).decode("utf-8")
    state_dict = json.loads(raw_json)
    return validate_storage_state_dict(state_dict)


def load_storage_state_with_fallback(
    state_file: Optional[str] = "storage_state.json",
    env_var: str = "NAUKRI_STORAGE_STATE",
) -> tuple[dict, str]:
    """
    Load Playwright storage_state from local JSON file first, falling back to
    Base64 `NAUKRI_STORAGE_STATE` environment variable.
    Returns `(state_dict, source_label)`.
    """
    if state_file and os.path.isfile(state_file):
        with open(state_file, "r", encoding="utf-8-sig") as fh:
            state_dict = json.load(fh)
        return validate_storage_state_dict(state_dict), f"file:{state_file}"

    b64_state = os.environ.get(env_var, "").strip()
    if b64_state:
        return load_storage_state_from_env(env_var), f"env:{env_var}"

    target = state_file or "storage_state.json"
    raise FileNotFoundError(
        f"No session state found: '{target}' does not exist and '{env_var}' is unset."
    )


def save_storage_state_file(path: str, state_dict: dict) -> None:
    """Atomically persist Playwright storage_state JSON with strict 0o600 permissions."""
    validate_storage_state_dict(state_dict)
    atomic_write_json(path, state_dict, mode=0o600)


def toggle_trailing_period(text: str, max_len: int = 1000) -> str:
    """
    Safely toggle trailing period on Profile Summary text while preventing
    double punctuation ('..') or trailing whitespace corruption and strictly
    honoring `max_len`.
    """
    text = text.rstrip()
    if not text:
        return text

    if text.endswith(".."):
        return re.sub(r"\.{2,}$", "", text).rstrip()
    if text.endswith("."):
        return text[:-1].rstrip()

    if len(text) >= max_len:
        return text[: max_len - 1] + "."
    return text + "."


def toggle_headline_text(
    text: str,
    max_len: int = 250,
    prefer_restore_pipe: bool = False,
) -> tuple[Optional[str], str, dict]:
    """
    Safely mutate Resume Headline for freshness without exceeding `max_len` (250)
    or truncating any keywords.

    Rules:
    - If headline ends with '.', remove trailing period(s) cleanly.
    - If `prefer_restore_pipe` is True and a collapsed '|' (no surrounding spaces)
      fits within `max_len`, restore first '|' -> ' | '.
    - If len < `max_len`, append '.'.
    - If len >= `max_len` and does not end with '.': toggle a safe existing
      separator (' | ' -> '|', ' , ' -> ', ', ', ' -> ',', ' - ' -> '-')
      without truncating text; if none exist, return None to skip cleanly.
    """
    cleaned = text.rstrip()
    if len(cleaned) < 5:
        return None, "Current Resume Headline is empty or too short (< 5 chars). Skipping.", {}

    if cleaned.endswith(".."):
        new_text = re.sub(r"\.{2,}$", "", cleaned).rstrip()
        return new_text, "Cleaned double trailing periods on Resume Headline", {"headline_pipe_collapsed": False}

    if cleaned.endswith("."):
        new_text = cleaned[:-1].rstrip()
        return new_text, "Removed trailing period from Resume Headline", {"headline_pipe_collapsed": False}

    if prefer_restore_pipe and re.search(r"(?<! )\|(?! )", cleaned) and len(cleaned) + 2 <= max_len:
        new_text = re.sub(r"(?<! )\|(?! )", " | ", cleaned, count=1)
        return new_text, "Restored ' | ' separator in Resume Headline", {"headline_pipe_collapsed": False}

    if len(cleaned) < max_len:
        return cleaned + ".", "Added trailing period to Resume Headline", {"headline_pipe_collapsed": False}

    # Already at >= max_len (e.g. 250) without trailing period: never truncate or exceed limit.
    separator_swaps = [
        (" | ", "|", "Collapsed ' | ' -> '|' in 250-char headline", True),
        (" , ", ", ", "Collapsed ' , ' -> ', ' in 250-char headline", False),
        (", ", ",", "Collapsed ', ' -> ',' in 250-char headline", False),
        (" - ", "-", "Collapsed ' - ' -> '-' in 250-char headline", False),
        (" / ", "/", "Collapsed ' / ' -> '/' in 250-char headline", False),
    ]
    for old_sep, new_sep, desc, pipe_flag in separator_swaps:
        if old_sep in cleaned:
            new_text = cleaned.replace(old_sep, new_sep, 1)
            if len(new_text) <= max_len and new_text != cleaned:
                return new_text, desc, {"headline_pipe_collapsed": pipe_flag}

    return (
        None,
        f"Resume Headline is at {len(cleaned)}/{max_len} chars with no trailing period or safe separator; skipping without truncation.",
        {},
    )


def validate_resume_pdf(
    resume_path: Optional[str],
    max_bytes: int = DEFAULT_MAX_RESUME_BYTES,
) -> tuple[bool, str]:
    """
    Validate local ATS resume PDF before attempting upload:
    - Path configured and file exists
    - .pdf extension
    - Non-empty and <= max_bytes
    - Starts with valid '%PDF-' magic header
    """
    if not resume_path or not str(resume_path).strip():
        return False, "resume_path is not configured; skipping PDF upload cleanly."

    resolved = os.path.expanduser(str(resume_path).strip())
    if not os.path.isfile(resolved):
        return False, f"Resume PDF file not found at '{resolved}'; skipping PDF upload cleanly."

    if not resolved.lower().endswith(".pdf"):
        return False, f"Resume file '{resolved}' is not a .pdf file; skipping."

    size_bytes = os.path.getsize(resolved)
    if size_bytes <= 0:
        return False, f"Resume PDF '{resolved}' is empty (0 bytes); skipping."
    if size_bytes > max_bytes:
        mb_limit = max_bytes / (1024 * 1024)
        mb_actual = size_bytes / (1024 * 1024)
        return False, f"Resume PDF '{resolved}' is {mb_actual:.2f} MB (exceeds {mb_limit:.2f} MB limit); skipping."

    try:
        with open(resolved, "rb") as fh:
            header = fh.read(5)
    except OSError as exc:
        return False, f"Cannot read resume PDF '{resolved}': {exc}"

    if header != b"%PDF-":
        return False, f"File '{resolved}' does not have a valid %PDF- header; skipping."

    return True, f"Validated PDF '{resolved}' ({size_bytes / 1024:.1f} KB)."


def dismiss_targeted_popups(page: Any) -> None:
    """Dismiss specific known floating overlays or chatbot drawers if present."""
    specific_selectors = [
        ".chatbot_drawer_cross",
        "div.crossIcon",
        "span.crossIcon",
        "#block-cross",
        ".chat-cross",
        "div.nI-gNb-drawer__icon",
        "button:has-text('Later')",
        "button:has-text('Skip')",
        "button:has-text('Not now')",
        "button:has-text('Got it')",
        "button:has-text('Maybe later')",
        "div[class*='drawer'] [class*='close']",
        "div[class*='drawer'] [class*='cross']",
    ]
    for sel in specific_selectors:
        try:
            loc = page.locator(sel)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=1000)
                page.wait_for_timeout(300)
        except Exception:
            pass


def safe_click(page: Any, locator: Any, name: str = "element") -> bool:
    """Attempt native click with fallback to JavaScript click."""
    try:
        locator.scroll_into_view_if_needed()
        locator.click(timeout=5000)
        log(f"Native click dispatched on {name}.")
        return True
    except Exception as ne:
        log(f"Native click on {name} failed ({ne}), attempting JavaScript click fallback...")
        try:
            handle = locator.element_handle()
            if handle:
                page.evaluate("el => el.click()", handle)
                log(f"JavaScript click dispatched on {name}.")
                return True
        except Exception as jse:
            log_err(f"JavaScript click on {name} also failed: {jse}")
    return False


def is_container_hydrated(container: Any) -> bool:
    """
    Check if a container has actual interactive elements (edit button, add button,
    textarea, or content) rather than an unhydrated skeleton placeholder.
    """
    try:
        interactive_sel = (
            ".edit, [class*='edit'], a:has-text('Edit'), span:has-text('Edit'), "
            "button:has-text('Edit'), :text-is('Edit'), a:has-text('Add'), span:has-text('Add'), "
            ".add, [class*='add'], :text-is('Add'), textarea, input[type='file']"
        )
        if container.locator(interactive_sel).count() > 0:
            return True
        inner = container.inner_html() or ""
        inner_lower = inner.lower()
        if "skeleton" in inner_lower or "loading..." in inner_lower:
            return False
        if "widgethead" in inner_lower and len(inner.strip()) > 100:
            return True
    except Exception:
        pass
    return False


def scroll_and_discover_section(
    page: Any,
    container_selectors: list[str],
    title_keywords: list[str],
    sidebar_selectors: Optional[list[str]] = None,
    section_name: str = "section",
    max_scroll_steps: int = 10,
) -> Any:
    """
    Active progressive scroll & lazy-load discovery for any Naukri profile card.
    Triggers IntersectionObserver sequentially and verifies container hydration.
    """
    log(f"Beginning progressive scroll & discovery for {section_name}...")

    if sidebar_selectors:
        for sb_sel in sidebar_selectors:
            try:
                sb_link = page.locator(sb_sel).first
                if sb_link.count() > 0 and sb_link.is_visible():
                    sb_link.click(timeout=2500)
                    log(f"Clicked {section_name} quick-link via '{sb_sel}'.")
                    page.wait_for_timeout(1200)
                    break
            except Exception:
                pass

    lowered_keywords = [kw.lower() for kw in title_keywords]

    for step in range(max_scroll_steps):
        dismiss_targeted_popups(page)

        for sel in container_selectors:
            loc = page.locator(sel).first
            if loc.count() > 0:
                try:
                    loc.scroll_into_view_if_needed()
                    page.wait_for_timeout(400)
                    if is_container_hydrated(loc):
                        log(f"Found hydrated {section_name} container using '{sel}' (step {step + 1}).")
                        return loc
                except Exception:
                    pass

        found_via_js = page.evaluate(
            """
            (keywords) => {
                const headers = Array.from(document.querySelectorAll('.widgetHead, .widgetTitle, h2, h3, span, div'));
                const el = headers.find(e => {
                    const t = (e.textContent || '').trim().toLowerCase();
                    return keywords.some(kw => t === kw || t.startsWith(kw));
                });
                if (el) {
                    el.scrollIntoView({ behavior: 'instant', block: 'center' });
                    return true;
                }
                return false;
            }
            """,
            lowered_keywords,
        )

        if found_via_js:
            page.wait_for_timeout(600)
            for sel in container_selectors:
                loc = page.locator(sel).first
                if loc.count() > 0:
                    try:
                        loc.scroll_into_view_if_needed()
                        page.wait_for_timeout(300)
                        if is_container_hydrated(loc):
                            return loc
                    except Exception:
                        pass

        scroll_delta = random.randint(420, 620)
        page.evaluate(f"window.scrollBy(0, {scroll_delta});")
        page.wait_for_timeout(550)

        is_bottom = page.evaluate(
            "() => (window.innerHeight + window.scrollY) >= (document.body.scrollHeight - 50)"
        )
        if is_bottom:
            log(f"Reached bottom of document at step {step + 1}.")
            break

    log(f"Progressive scroll completed for {section_name}, performing final sweep...")
    page.evaluate("window.scrollTo(0, 0);")
    page.wait_for_timeout(500)
    for sel in container_selectors:
        loc = page.locator(sel).first
        if loc.count() > 0 and is_container_hydrated(loc):
            loc.scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            return loc

    return None


def scroll_and_discover_profile_summary(page: Any, max_scroll_steps: int = 10) -> Any:
    """Discover and return the hydrated Profile Summary container."""
    sidebar_selectors = [
        ".profile-left-bar a:has-text('Profile summary')",
        ".quick-link-wrapper a:has-text('Profile summary')",
        "nav.quick-links a:has-text('Profile summary')",
        ".quickLink:has-text('Profile summary')",
        "a[href*='ProfileSummary' i]",
        "a[href*='profile-summary' i]",
        "a[href*='profileSummary' i]",
    ]
    container_selectors = [
        "#lazyProfileSummary",
        "div#lazyProfileSummary",
        "div.card:has(.widgetTitle:text-matches('^Profile\\s*summary', 'i'))",
        "div.card:has(.widgetHead:has-text('Profile summary'))",
        "div[data-section='profileSummary']",
    ]
    return scroll_and_discover_section(
        page=page,
        container_selectors=container_selectors,
        title_keywords=["profile summary"],
        sidebar_selectors=sidebar_selectors,
        section_name="Profile Summary",
        max_scroll_steps=max_scroll_steps,
    )


def scroll_and_discover_resume_headline(page: Any, max_scroll_steps: int = 8) -> Any:
    """Discover and return the hydrated Resume Headline container."""
    sidebar_selectors = [
        ".profile-left-bar a:has-text('Resume headline')",
        ".quick-link-wrapper a:has-text('Resume headline')",
        "nav.quick-links a:has-text('Resume headline')",
        ".quickLink:has-text('Resume headline')",
        "a[href*='resumeHeadline' i]",
        "a[href*='resume-headline' i]",
    ]
    container_selectors = [
        "#lazyResumeHead",
        "div#lazyResumeHead",
        "div.card:has(.widgetTitle:text-matches('^Resume\\s*headline', 'i'))",
        "div.card:has(.widgetHead:has-text('Resume headline'))",
        "div[data-section='resumeHeadline']",
    ]
    return scroll_and_discover_section(
        page=page,
        container_selectors=container_selectors,
        title_keywords=["resume headline"],
        sidebar_selectors=sidebar_selectors,
        section_name="Resume Headline",
        max_scroll_steps=max_scroll_steps,
    )


def scroll_and_discover_attach_cv(page: Any, max_scroll_steps: int = 8) -> Any:
    """Discover and return the hydrated Resume / Attach CV container."""
    sidebar_selectors = [
        ".profile-left-bar a:has-text('Resume')",
        ".quick-link-wrapper a:has-text('Resume')",
        "a[href*='attachCV' i]",
    ]
    container_selectors = [
        "#lazyAttachCV",
        "div#lazyAttachCV",
        "div.card:has(#attachCV)",
        "div.card:has(.widgetTitle:text-matches('^Resume$', 'i'))",
        "div.card:has(.widgetHead:has-text('Resume'))",
        "div[data-section='attachCV']",
    ]
    return scroll_and_discover_section(
        page=page,
        container_selectors=container_selectors,
        title_keywords=["resume", "attach resume"],
        sidebar_selectors=sidebar_selectors,
        section_name="Resume / Attach CV",
        max_scroll_steps=max_scroll_steps,
    )


def handle_response_log(
    response: Any,
    collector: Optional["NetworkTelemetryCollector"] = None,
    log_err_fn: Optional[Callable[[str], None]] = None,
) -> None:
    """
    Log HTTP status codes >= 400 for 'cloudgateway' or 'mnjuser', explicitly
    flagging HTTP 401/403/429. Optionally records JSON payloads into `collector`.
    """
    err_logger = log_err_fn or log_err
    try:
        url_lower = response.url.lower()
        if "cloudgateway" in url_lower or "mnjuser" in url_lower:
            status = response.status
            if status >= 400:
                status_text = getattr(response, "status_text", "") or ""
                if status in (401, 403, 429):
                    flag_meaning = {
                        401: "Unauthorized / Session Expired",
                        403: "Forbidden / Akamai Bot Manager Block",
                        429: "Too Many Requests / Rate Limited",
                    }.get(status, "Auth/Rate Limit Issue")
                    err_logger(
                        f"[CRITICAL HTTP {status}] {status_text} from {response.url} - {flag_meaning}"
                    )
                    if collector is not None:
                        collector.critical_statuses.append((status, response.url))
                else:
                    err_logger(f"HTTP {status} {status_text} from {response.url}")
            elif status == 200 and collector is not None:
                collector.capture_response(response)
    except Exception:
        pass


class NetworkTelemetryCollector:
    """Captures relevant Naukri JSON API responses during a single session."""

    KEYWORDS = (
        "performance",
        "resdex",
        "appearance",
        "recruiter",
        "profile",
        "inbox",
        "nvite",
        "communicator",
        "message",
        "dashboard",
        "insight",
        "unread",
    )

    def __init__(self) -> None:
        self.json_payloads: list[tuple[str, Any]] = []
        self.critical_statuses: list[tuple[int, str]] = []

    def capture_response(self, response: Any) -> None:
        try:
            url = getattr(response, "url", "") or ""
            url_lower = url.lower()
            if not any(kw in url_lower for kw in self.KEYWORDS):
                return
            headers = getattr(response, "headers", {}) or {}
            ctype = str(headers.get("content-type", "")).lower()
            if ctype and "json" not in ctype:
                return
            data = response.json()
            if isinstance(data, (dict, list)):
                self.json_payloads.append((url, data))
        except Exception:
            pass


def setup_response_monitoring(page: Any, collector: Optional[NetworkTelemetryCollector] = None) -> None:
    """Attach response listener to page for Akamai / Naukri profile API monitoring."""
    if collector is None:
        page.on("response", handle_response_log)
    else:
        page.on("response", lambda resp: handle_response_log(resp, collector=collector))


def perform_akamai_warmup(page: Any) -> None:
    """
    Brief warm-up visit to https://www.naukri.com/ simulating mouse movement so
    Akamai's sensor script can validate the session cookie.
    """
    log(f"Performing Akamai warm-up visit to {HOME_URL}...")
    try:
        page.goto(HOME_URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
        page.mouse.move(200, 200)
        page.wait_for_timeout(2000)
        log("Akamai warm-up visit completed successfully.")
    except Exception as e:
        log(f"Akamai warm-up encountered non-critical notice: {e}. Continuing to profile...")


def wait_for_shimmer_detach(page: Any, timeout_ms: int = SHIMMER_TIMEOUT_MS) -> bool:
    """Wait up to timeout_ms for Naukri profile shimmer overlays to detach."""
    shimmer_sel = ".profilePageLevelShimmer, div.wrapper.pageShimmerActive"
    try:
        if page.locator(shimmer_sel).count() == 0:
            log("No active profile shimmer element detected.")
            return True
    except Exception:
        return True

    wait_sec = max(1, round(timeout_ms / 1000))
    log(f"Profile shimmer detected. Waiting up to {wait_sec}s for shimmer to detach...")
    start_time = time.time()

    try:
        page.wait_for_selector(".profilePageLevelShimmer", state="detached", timeout=timeout_ms)
    except Exception:
        pass

    elapsed_ms = (time.time() - start_time) * 1000
    rem_ms = int(timeout_ms - elapsed_ms)
    if rem_ms > 0:
        try:
            page.wait_for_selector("div.wrapper.pageShimmerActive", state="detached", timeout=rem_ms)
        except Exception:
            pass

    try:
        still_present = page.locator(shimmer_sel).count() > 0
        return not still_present
    except Exception:
        return True


def handle_shimmer_screen(page: Any, timeout_ms: int = SHIMMER_TIMEOUT_MS) -> None:
    """Wait for shimmer detach with 1 automatic reload recovery."""
    cleared = wait_for_shimmer_detach(page, timeout_ms=timeout_ms)
    if not cleared:
        log_err(
            "Profile shimmer (.profilePageLevelShimmer / div.wrapper.pageShimmerActive) still present after initial wait."
        )
        log("Attempting automatic recovery: reloading page with wait_until='networkidle'...")
        try:
            page.reload(wait_until="networkidle", timeout=PAGE_TIMEOUT_MS)
        except Exception as reload_err:
            log(f"Recovery reload notice: {reload_err}")

        wait_sec = max(1, round(timeout_ms / 1000))
        log(f"Waiting up to {wait_sec}s for shimmer to detach after recovery reload...")
        cleared_after_reload = wait_for_shimmer_detach(page, timeout_ms=timeout_ms)
        if not cleared_after_reload:
            raise RuntimeError(
                "Profile shimmer (.profilePageLevelShimmer / div.wrapper.pageShimmerActive) failed to detach "
                "after initial wait and post-reload recovery. "
                "Akamai Bot Manager blocked profile background XHR API requests. "
                "Session cookies (_abck, bm_sz) may have expired or runner IP was flagged. "
                "Please run export_session.py to refresh your session state."
            )
        log("Profile shimmer successfully detached following reload recovery.")
    else:
        log("Profile shimmer successfully cleared / not blocking.")


def check_auth_or_block(page: Any) -> None:
    """Raise AkamaiBlockedError or SessionExpiredError if the page is blocked or logged out."""
    page_title = (page.title() or "").lower()
    if "access denied" in page_title or "forbidden" in page_title:
        raise AkamaiBlockedError(
            "Akamai Bot Manager blocked access (HTTP 403 / Access Denied). "
            "Please re-run export_session.py to refresh your session."
        )

    current_url = (page.url or "").lower()
    if "login" in current_url or "nlogin" in current_url or "/mnjuser/" not in current_url:
        raise SessionExpiredError(
            f"Session expired or redirected to non-authenticated URL: {page.url}! Re-run export_session.py"
        )


def launch_naukri_context(
    playwright_instance: Any,
    storage_state: dict,
    headless: bool = True,
) -> tuple[Any, Any, Any]:
    """
    Launch headless Firefox with a single context aligned with export_session.py
    to preserve Akamai fingerprint consistency and minimal VPS resource usage.
    """
    log(f"Launching {'headless' if headless else 'headful'} Firefox browser...")
    browser = playwright_instance.firefox.launch(
        headless=headless,
        firefox_user_prefs={
            "dom.webdriver.enabled": False,
            "useAutomationExtension": False,
        },
    )
    context = browser.new_context(
        storage_state=storage_state,
        viewport={"width": 1366, "height": 768},
        locale="en-IN",
        timezone_id="Asia/Kolkata",
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
        extra_http_headers={"Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8"},
    )
    context.add_init_script(
        """
        Object.defineProperty(navigator, 'webdriver', {
            get: () => undefined
        });
        """
    )
    page = context.new_page()
    return browser, context, page


def _is_exact_save_button(btn: Any) -> bool:
    """
    Strictly verify that `btn` is visible, is NOT the hidden 'Save photo' button,
    and its label/value matches ^\\s*Save\\s*$ case-insensitively.
    """
    try:
        if not btn.is_visible():
            return False
        classes = (btn.get_attribute("class") or "").lower()
        if "save-photo" in classes:
            return False
        label = (btn.inner_text() or "").strip()
        if not label:
            label = (btn.get_attribute("value") or "").strip()
        return bool(re.match(r"^\s*Save\s*$", label, re.IGNORECASE))
    except Exception:
        return False


def find_strict_save_button(page: Any, textarea: Any, container: Any = None) -> Any:
    """
    Locate a visible Save button scoped inside the active editor/drawer wrapping
    `textarea` (avoiding unrelated buttons such as hidden '.save-photo' Save photo).
    """
    save_selectors = [
        "button",
        "input[type='submit']",
        ".btn-save",
        "button.btn-dark-ot",
        "a.btn-dark-ot",
    ]

    # 1. Search inside active drawer / editor / modal / form ancestor wrapping textarea
    try:
        drawer_wrapper = textarea.locator(
            "xpath=ancestor::*[contains(@class, 'drawer') or contains(@class, 'editor') "
            "or contains(@class, 'modal') or contains(@class, 'lightbox') "
            "or contains(@class, 'form') or self::form][1]"
        )
        if drawer_wrapper.count() > 0:
            for s_sel in save_selectors:
                candidates = drawer_wrapper.locator(s_sel)
                for idx in range(candidates.count()):
                    btn = candidates.nth(idx)
                    if _is_exact_save_button(btn):
                        log(f"Found strict Save button in editor drawer: '{s_sel}'.")
                        return btn
    except Exception:
        pass

    # 2. Search inside section container
    if container is not None:
        for s_sel in save_selectors:
            try:
                candidates = container.locator(s_sel)
                for idx in range(candidates.count()):
                    btn = candidates.nth(idx)
                    if _is_exact_save_button(btn):
                        log(f"Found strict Save button inside container: '{s_sel}'.")
                        return btn
            except Exception:
                pass

    # 3. Scoped page-level active editor / drawer search
    scoped_drawers = [
        ".free-user-editor",
        ".gpt-editor",
        "div.drawer:visible",
        "[class*='drawer']:visible",
        "div[class*='lightbox']:visible",
        "form:has(textarea)",
    ]
    for scope_sel in scoped_drawers:
        try:
            scope = page.locator(scope_sel)
            for s_idx in range(scope.count()):
                sc = scope.nth(s_idx)
                for s_sel in save_selectors:
                    candidates = sc.locator(s_sel)
                    for idx in range(candidates.count()):
                        btn = candidates.nth(idx)
                        if _is_exact_save_button(btn):
                            log(f"Found strict Save button via scoped '{scope_sel} {s_sel}'.")
                            return btn
        except Exception:
            pass

    return None


def close_editor_without_saving(page: Any, textarea: Any, container: Any = None) -> None:
    """Dismiss an open editor drawer/modal cleanly during --dry-run without saving."""
    cancel_selectors = [
        "button:has-text('Cancel')",
        "a:has-text('Cancel')",
        ".cancel-btn",
        "[class*='cancel' i]",
        ".crossIcon",
        "[class*='close' i]",
    ]
    try:
        drawer_wrapper = textarea.locator(
            "xpath=ancestor::*[contains(@class, 'drawer') or contains(@class, 'editor') "
            "or contains(@class, 'modal') or contains(@class, 'lightbox') "
            "or contains(@class, 'form') or self::form][1]"
        )
        scopes = [drawer_wrapper]
        if container is not None:
            scopes.append(container)
        scopes.append(page)

        for scope in scopes:
            for c_sel in cancel_selectors:
                try:
                    loc = scope.locator(c_sel).first
                    if loc.count() > 0 and loc.is_visible():
                        loc.click(timeout=2000)
                        page.wait_for_timeout(300)
                        return
                except Exception:
                    pass
    except Exception:
        pass

    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    except Exception:
        pass


def edit_text_section(
    page: Any,
    section_name: str,
    discover_fn: Callable[[Any], Any],
    textarea_selector: str,
    transform_fn: Callable[[str], tuple[Optional[str], str, dict]],
    dry_run: bool = False,
    action_timeout_ms: Optional[int] = None,
) -> dict:
    """
    Shared editor workflow for text sections (Profile Summary, Resume Headline):
    1. Discover & hydrate container
    2. Open Edit drawer/form (unless already open)
    3. Compute safe mutation via `transform_fn(current_text)`
    4. If `dry_run=True`, verify Save button presence, cancel without saving, return
    5. Fill mutated text, click strict Save button, wait for drawer/textarea closure
    """
    timeout_ms = action_timeout_ms if action_timeout_ms is not None else ACTION_TIMEOUT_MS
    result = {
        "section": section_name,
        "found": False,
        "updated": False,
        "skipped": False,
        "dry_run": dry_run,
        "action": "",
        "meta": {},
    }

    container = discover_fn(page)
    if container is None:
        log(f"{section_name} container not found or not rendered.")
        return result
    result["found"] = True

    textarea = None
    target_loc = page.locator(textarea_selector)
    try:
        for i in range(target_loc.count()):
            el = target_loc.nth(i)
            if el.is_visible():
                textarea = el
                log(f"{section_name} textarea already open.")
                break
    except Exception:
        pass

    if textarea is None:
        log(f"Locating Edit or Add trigger inside {section_name} container...")
        edit_candidates = [
            ".widgetHead .edit",
            ".widgetHead [class*='edit']",
            ".edit",
            "span.edit",
            "a.edit",
            "[class*='edit']",
            ":text-is('Edit')",
            "a:has-text('Edit')",
            "span:has-text('Edit')",
            "button:has-text('Edit')",
            "em.icon:has-text('edit')",
            "a:has-text('Add')",
            "span:has-text('Add')",
            ".add",
            "[class*='add']",
            ":text-is('Add')",
        ]

        edit_btn = None
        for cand in edit_candidates:
            loc = container.locator(cand).first
            if loc.count() > 0:
                try:
                    loc.scroll_into_view_if_needed()
                    if loc.is_visible():
                        edit_btn = loc
                        log(f"Found edit trigger inside {section_name} using: '{cand}'")
                        break
                except Exception:
                    continue

        if edit_btn is None:
            widget_head = container.locator(".widgetHead").first
            if widget_head.count() > 0:
                clickable = widget_head.locator("span:not(.widgetTitle), a, em, i").first
                if clickable.count() > 0 and clickable.is_visible():
                    edit_btn = clickable
                    log(f"Using interactive child in .widgetHead as edit trigger for {section_name}.")

        if edit_btn is None:
            log_err(f"Could not find Edit or Add button in {section_name} container.")
            return result

        if not safe_click(page, edit_btn, f"{section_name} Edit button"):
            return result

        log(f"Waiting for {section_name} textarea to become visible...")
        try:
            target_loc = page.locator(textarea_selector)
            target_loc.first.wait_for(state="visible", timeout=timeout_ms)
            for i in range(target_loc.count()):
                cand = target_loc.nth(i)
                if cand.is_visible():
                    textarea = cand
                    cand.scroll_into_view_if_needed()
                    log(f"{section_name} textarea confirmed visible.")
                    break
        except Exception:
            pass

    if textarea is None:
        log_err(f"{section_name} textarea did not become visible after clicking Edit.")
        return result

    current_text = textarea.input_value() or ""
    log(f"Current {section_name} length: {len(current_text)} characters.")

    new_text, action_desc, meta = transform_fn(current_text)
    result["action"] = action_desc
    result["meta"] = meta

    if new_text is None:
        log(f"SKIP {section_name}: {action_desc}")
        result["skipped"] = True
        close_editor_without_saving(page, textarea, container)
        return result

    save_btn = find_strict_save_button(page, textarea, container)
    if save_btn is None:
        log_err(f"Strict Save button could not be located inside {section_name} editor/drawer!")
        if dry_run:
            close_editor_without_saving(page, textarea, container)
        return result

    if dry_run:
        log(
            f"[DRY-RUN] {section_name}: would perform '{action_desc}' "
            f"({len(current_text)} -> {len(new_text)} chars). Save button verified; closing without saving."
        )
        close_editor_without_saving(page, textarea, container)
        result["updated"] = True
        return result

    log(f"Action ({section_name}): {action_desc} ({len(current_text)} -> {len(new_text)} chars).")
    textarea.fill(new_text)
    page.wait_for_timeout(random.randint(350, 750))

    if not safe_click(page, save_btn, f"{section_name} Save button"):
        return result

    try:
        textarea.wait_for(state="hidden", timeout=timeout_ms)
        log(f"{section_name} form closed successfully. Save verified.")
        result["updated"] = True
        return result
    except Exception:
        err_loc = page.locator(".error, .err, span[class*='error'], div[class*='error']").first
        if err_loc.count() > 0 and err_loc.is_visible():
            log_err(f"Form validation error displayed on {section_name} save: {err_loc.inner_text()}")
            return result

        log(f"{section_name} form closure wait timed out, verifying if content was saved...")
        container_text = container.inner_text() or ""
        if new_text in container_text and current_text not in container_text:
            log(f"Updated content detected in {section_name} container view. Save confirmed.")
            result["updated"] = True
            return result

        log_err(f"{section_name} save could not be confirmed.")
        return result


def update_profile_summary(
    page: Any,
    dry_run: bool = False,
    action_timeout_ms: Optional[int] = None,
) -> bool:
    """Locate, edit, and save the Profile Summary section cleanly."""
    summary_textarea_selector = (
        "textarea#profileSummaryTxt, "
        ".profileSummaryEdit textarea, "
        ".free-user-editor textarea.fue__text-area, "
        ".gpt-editor textarea.ge__text-area"
    )

    def _transform(current_text: str) -> tuple[Optional[str], str, dict]:
        if len(current_text.strip()) < 5:
            return None, "Current Profile Summary is empty or too short (< 5 chars).", {}
        new_text = toggle_trailing_period(current_text, max_len=1000)
        action_desc = (
            "Removed trailing period" if len(new_text) < len(current_text.rstrip()) else "Added trailing period"
        )
        return new_text, action_desc, {}

    res = edit_text_section(
        page=page,
        section_name="Profile Summary",
        discover_fn=scroll_and_discover_profile_summary,
        textarea_selector=summary_textarea_selector,
        transform_fn=_transform,
        dry_run=dry_run,
        action_timeout_ms=action_timeout_ms,
    )
    return bool(res["updated"])


def update_resume_headline(
    page: Any,
    prefer_restore_pipe: bool = False,
    dry_run: bool = False,
) -> dict:
    """
    Locate, safely mutate (250-char limit preserved), and save Resume Headline.
    Returns result dict with keys: found, updated, skipped, dry_run, action, meta.
    """
    headline_textarea_selector = (
        "textarea#resumeHeadlineTxt, "
        ".resumeHeadlineEdit textarea, "
        ".free-user-editor textarea.fue__text-area, "
        ".gpt-editor textarea.ge__text-area, "
        "div[class*='resumeHeadline' i] textarea, "
        "textarea[maxlength='250']"
    )

    def _transform(current_text: str) -> tuple[Optional[str], str, dict]:
        return toggle_headline_text(
            current_text,
            max_len=250,
            prefer_restore_pipe=prefer_restore_pipe,
        )

    return edit_text_section(
        page=page,
        section_name="Resume Headline",
        discover_fn=scroll_and_discover_resume_headline,
        textarea_selector=headline_textarea_selector,
        transform_fn=_transform,
        dry_run=dry_run,
    )


def upload_resume_pdf(
    page: Any,
    resume_path: Optional[str],
    max_bytes: int = DEFAULT_MAX_RESUME_BYTES,
    dry_run: bool = False,
) -> dict:
    """
    Re-upload local ATS resume PDF to #lazyAttachCV / #attachCV to trigger
    Resdex re-indexing. Skips gracefully on missing/invalid PDF.
    """
    result = {
        "attempted": False,
        "uploaded": False,
        "skipped": False,
        "reason": "",
    }

    is_valid, msg = validate_resume_pdf(resume_path, max_bytes=max_bytes)
    if not is_valid:
        log(f"WARNING: {msg}")
        result["skipped"] = True
        result["reason"] = msg
        return result

    resolved_path = os.path.abspath(os.path.expanduser(str(resume_path).strip()))
    container = scroll_and_discover_attach_cv(page)
    if container is None:
        reason = "Resume / Attach CV container (#lazyAttachCV) not found; skipping PDF upload."
        log_err(reason)
        result["skipped"] = True
        result["reason"] = reason
        return result

    file_input_selectors = [
        "input[type='file']#attachCV",
        "input[type='file'][id*='attach' i]",
        "input[type='file'][name='file']",
        "input[type='file'][accept*='pdf' i]",
        "input[type='file']",
    ]

    file_input = None
    for sel in file_input_selectors:
        loc = container.locator(sel).first
        if loc.count() > 0:
            file_input = loc
            log(f"Located resume file input inside container via '{sel}'.")
            break
        page_loc = page.locator(sel).first
        if page_loc.count() > 0:
            file_input = page_loc
            log(f"Located resume file input on page via '{sel}'.")
            break

    update_cta_selectors = [
        "input[type='button'][value*='Update resume' i]",
        "button:has-text('Update resume')",
        "a:has-text('Update resume')",
        ".updateResume",
        "[class*='upload' i] button",
    ]
    update_cta = None
    for cta_sel in update_cta_selectors:
        loc = container.locator(cta_sel).first
        if loc.count() > 0 and loc.is_visible():
            update_cta = loc
            break

    if dry_run:
        if file_input is not None or update_cta is not None:
            log(f"[DRY-RUN] Resume PDF validated ({msg}) and upload selector verified; skipping live upload.")
            result["attempted"] = True
            result["uploaded"] = True
            result["reason"] = "dry-run verified"
        else:
            reason = "Resume upload input/button not found during dry-run."
            log(f"WARNING: {reason}")
            result["skipped"] = True
            result["reason"] = reason
        return result

    result["attempted"] = True
    pre_text = ""
    try:
        pre_text = container.inner_text() or ""
    except Exception:
        pass

    upload_statuses: list[int] = []

    def _on_upload_resp(resp: Any) -> None:
        try:
            u = resp.url.lower()
            if any(k in u for k in ("upload", "resume", "cv", "file")):
                upload_statuses.append(resp.status)
        except Exception:
            pass

    page.on("response", _on_upload_resp)
    try:
        if file_input is not None:
            file_input.set_input_files(resolved_path)
            log(f"Attached PDF via set_input_files: {os.path.basename(resolved_path)}")
        elif update_cta is not None:
            with page.expect_file_chooser(timeout=10_000) as fc_info:
                safe_click(page, update_cta, "Update Resume CTA")
            file_chooser = fc_info.value
            file_chooser.set_files(resolved_path)
            log(f"Attached PDF via file_chooser: {os.path.basename(resolved_path)}")
        else:
            reason = "Could not locate file input or Update resume CTA; skipping upload."
            log_err(reason)
            result["skipped"] = True
            result["reason"] = reason
            return result

        # Wait for upload XHR and UI confirmation
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:
            pass
        page.wait_for_timeout(2500)

        # Verify success toast, filename, or 2xx response
        success_banner = page.locator(
            ":text-matches('Resume has been successfully uploaded|Successfully uploaded|Uploaded on', 'i')"
        ).first
        banner_visible = False
        try:
            banner_visible = success_banner.count() > 0 and success_banner.is_visible()
        except Exception:
            pass

        post_text = ""
        try:
            post_text = container.inner_text() or ""
        except Exception:
            pass

        basename = os.path.basename(resolved_path)
        has_2xx = any(200 <= s < 300 for s in upload_statuses)
        has_err_status = any(s >= 400 for s in upload_statuses)

        if has_err_status and not has_2xx:
            result["reason"] = f"Resume upload returned HTTP error status(es): {upload_statuses}"
            log_err(result["reason"])
            return result

        if banner_visible or has_2xx or basename in post_text or post_text != pre_text:
            log("Resume PDF upload verified successfully.")
            result["uploaded"] = True
            result["reason"] = "uploaded"
            return result

        log("Resume PDF upload triggered (no error detected; confirmation ambiguous).")
        result["uploaded"] = True
        result["reason"] = "uploaded (unconfirmed banner)"
        return result
    except Exception as exc:
        result["reason"] = f"Resume upload failed: {exc}"
        log_err(result["reason"])
        return result
    finally:
        try:
            page.remove_listener("response", _on_upload_resp)
        except Exception:
            pass
