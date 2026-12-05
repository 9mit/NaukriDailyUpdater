#!/usr/bin/env python3
"""
Naukri Profile Summary Updater (GitHub Actions / Base64 Secret Entrypoint)
--------------------------------------------------------------------------
Backward-compatible runner that shares core browser, Akamai warm-up, shimmer
recovery, strict Save button resolution, and clean Profile Summary toggle logic
from `naukri_core.py`, plus optional GH_PAT repository secret rotation.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys

import naukri_core as core

HOME_URL = core.HOME_URL
PROFILE_URL = core.PROFILE_URL
PAGE_TIMEOUT_MS = core.PAGE_TIMEOUT_MS
ACTION_TIMEOUT_MS = core.ACTION_TIMEOUT_MS
SHIMMER_TIMEOUT_MS = core.SHIMMER_TIMEOUT_MS

log = core.log
log_err = core.log_err
toggle_trailing_period = core.toggle_trailing_period
dismiss_targeted_popups = core.dismiss_targeted_popups
safe_click = core.safe_click
is_container_hydrated = core.is_container_hydrated
scroll_and_discover_profile_summary = core.scroll_and_discover_profile_summary
perform_akamai_warmup = core.perform_akamai_warmup
wait_for_shimmer_detach = core.wait_for_shimmer_detach
handle_shimmer_screen = core.handle_shimmer_screen


def load_storage_state() -> dict:
    """Load Base64-encoded Playwright storage_state JSON from NAUKRI_STORAGE_STATE."""
    try:
        return core.load_storage_state_from_env("NAUKRI_STORAGE_STATE")
    except Exception as e:
        if "missing or empty" in str(e):
            log_err("NAUKRI_STORAGE_STATE environment variable is missing or empty!")
            log_err("Please configure NAUKRI_STORAGE_STATE in your GitHub Repository Secrets.")
        else:
            log_err(f"Failed to decode NAUKRI_STORAGE_STATE from base64 JSON: {e}")
        sys.exit(1)


def handle_response_log(response) -> None:
    """Delegate response status logging using this module's log_err handler."""
    core.handle_response_log(response, log_err_fn=log_err)


def setup_response_monitoring(page) -> None:
    """Attach response listener to page for Akamai / Naukri profile API monitoring."""
    page.on("response", handle_response_log)


def update_profile_summary(page) -> bool:
    """Locate, edit, and save the Profile Summary section strictly."""
    return core.update_profile_summary(page, dry_run=False, action_timeout_ms=ACTION_TIMEOUT_MS)


def refresh_github_secret(context) -> None:
    """
    Optional Self-Healing Cookie Refresh:
    If GH_PAT is present, export updated context.storage_state(), Base64-encode it,
    and update the NAUKRI_STORAGE_STATE repository secret via `gh secret set`.
    """
    gh_pat = os.environ.get("GH_PAT", "").strip()
    if not gh_pat:
        log("GH_PAT environment variable not set. Skipping self-healing cookie refresh.")
        return

    log("GH_PAT detected. Exporting updated session storage state...")
    try:
        gh_path = shutil.which("gh")
        if not gh_path:
            log("GitHub CLI ('gh') is not installed or not in PATH. Skipping secret refresh.")
            return

        updated_state = context.storage_state()
        state_json = json.dumps(updated_state)
        b64_state = base64.b64encode(state_json.encode("utf-8")).decode("utf-8")

        cmd = [gh_path, "secret", "set", "NAUKRI_STORAGE_STATE"]
        repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        if repo:
            cmd.extend(["--repo", repo])

        env = os.environ.copy()
        env["GH_TOKEN"] = gh_pat
        env["GITHUB_TOKEN"] = gh_pat

        log("Updating NAUKRI_STORAGE_STATE secret via GitHub CLI...")
        res = subprocess.run(
            cmd,
            input=b64_state.encode("utf-8"),
            capture_output=True,
            text=False,
            env=env,
            timeout=30,
        )
        if res.returncode == 0:
            log("Successfully updated NAUKRI_STORAGE_STATE secret with fresh session cookies.")
        else:
            err_msg = res.stderr.decode("utf-8", errors="replace").strip()
            log_err(f"gh secret set failed (exit code {res.returncode}): {err_msg}")
    except Exception as e:
        log_err(f"Exception during self-healing cookie refresh: {e}")


def update_profile() -> None:
    storage_state = load_storage_state()
    log("Loaded session storage state into memory (0 disk writes).")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log_err("Playwright is not installed. Run: pip install -r requirements.txt && playwright install firefox")
        sys.exit(1)

    with sync_playwright() as p:
        browser, context, page = core.launch_naukri_context(p, storage_state, headless=True)
        setup_response_monitoring(page)

        try:
            perform_akamai_warmup(page)

            log(f"Navigating to {PROFILE_URL}...")
            page.goto(PROFILE_URL, wait_until="load", timeout=PAGE_TIMEOUT_MS)

            try:
                page.wait_for_load_state("networkidle", timeout=10_000)
            except Exception:
                pass

            page.wait_for_timeout(2000)
            log(f"Current URL: {page.url} | Title: {page.title()}")

            try:
                core.check_auth_or_block(page)
            except (core.AkamaiBlockedError, core.SessionExpiredError) as auth_err:
                log_err(str(auth_err))
                sys.exit(1)

            handle_shimmer_screen(page, timeout_ms=SHIMMER_TIMEOUT_MS)
            dismiss_targeted_popups(page)

            try:
                page.wait_for_selector(
                    ".card, .widgetHead, div[class*='profile'], nav, .quickLink",
                    state="attached",
                    timeout=15000,
                )
                log("Initial profile page structure detected.")
            except Exception:
                log("Proceeding to section discovery...")

            success = update_profile_summary(page)
            if not success:
                raise RuntimeError(
                    "Failed to update Profile Summary. Per strict security and safety requirements, "
                    "no other profile fields (headline, resume, skills) were modified."
                )

            log("Profile Summary update complete! Candidate profile freshness refreshed.")
            refresh_github_secret(context)

        except Exception as e:
            try:
                page.screenshot(path="error_screenshot.png", full_page=True)
                log("Captured error screenshot: error_screenshot.png")
            except Exception as sc_err:
                log_err(f"Failed to capture screenshot: {sc_err}")

            try:
                core.atomic_write_text("error_page.html", page.content())
                log("Captured page HTML dump: error_page.html")
            except Exception as html_err:
                log_err(f"Failed to dump page HTML: {html_err}")

            if "login" in page.url.lower() or "nlogin" in page.url.lower() or "/mnjuser/" not in page.url.lower():
                log_err("Session expired! Re-run export_session.py")
            else:
                log_err(f"Failure during profile update: {e}")
            sys.exit(1)
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    update_profile()
