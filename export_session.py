#!/usr/bin/env python3
"""
Naukri Session Exporter
-----------------------
One-time local helper to log in to Naukri.com using Playwright headful Firefox,
capture authenticated session cookies and local storage, and export them as:
1. Base64-encoded string (`secret_state.txt`) for GitHub Actions secrets, and/or
2. Raw JSON (`storage_state.json`, 0o600 permissions) for VPS `run_vps.py` & `audit_profile.py`.

Zero plaintext credentials: No email or password is ever stored or logged.
"""

import argparse
import base64
import json
import sys
import time

import naukri_core as core

OUTPUT_FILE = "secret_state.txt"
JSON_OUTPUT_FILE = "storage_state.json"
LOGIN_URL = "https://www.naukri.com/nlogin/login"
LOGIN_TIMEOUT_MS = 120_000  # 120 seconds to enter credentials & OTP


def export_session(
    b64_output: str = OUTPUT_FILE,
    json_output: str = "",
    write_b64: bool = True,
) -> None:
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
    except ImportError:
        print(
            "[-] ERROR: Playwright is not installed.\n"
            "    Run: pip install -r requirements.txt && playwright install firefox",
            file=sys.stderr,
        )
        sys.exit(1)

    print("=" * 65)
    print("           NAUKRI SESSION EXPORTER (Playwright Firefox)          ")
    print("=" * 65)
    print("Launching Firefox browser in interactive mode...\n")
    print("Please follow these steps in the opened browser:")
    print("  1. Enter your Naukri Email / Phone and Password.")
    print("  2. Complete OTP verification if prompted.")
    print("  3. Wait until you land on your Naukri dashboard or profile.")
    print(f"Waiting up to {LOGIN_TIMEOUT_MS // 1000} seconds for login completion...\n")

    with sync_playwright() as p:
        browser = p.firefox.launch(
            headless=False,
            slow_mo=50,
            firefox_user_prefs={
                "dom.webdriver.enabled": False,
                "useAutomationExtension": False,
            },
        )
        # Fingerprint aligned identically with naukri_core.py to satisfy Akamai Bot Manager
        context = browser.new_context(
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

        try:
            page.goto(LOGIN_URL, wait_until="domcontentloaded")
            page.wait_for_url("**/mnjuser/**", timeout=LOGIN_TIMEOUT_MS)
            print("[+] Login detected! Finalizing session state...")

            time.sleep(3)
            storage_state = context.storage_state()

            if json_output:
                core.save_storage_state_file(json_output, storage_state)

            if write_b64:
                json_state = json.dumps(storage_state)
                b64_state = base64.b64encode(json_state.encode("utf-8")).decode("utf-8")
                core.atomic_write_text(b64_output, b64_state, mode=0o600)

            print("\n" + "=" * 65)
            print(" [SUCCESS] Session state captured successfully!")
            if write_b64:
                print(f" Base64 state saved to: {b64_output}")
            if json_output:
                print(f" JSON state saved to:   {json_output} (0o600)")
            print("=" * 65)
            print("\nCRITICAL SECURITY INSTRUCTIONS:")
            print("  DO NOT COMMIT OR SHARE SESSION STATE FILES WITH ANYONE!")
            if json_output:
                print(f"  - For VPS: scp {json_output} root@<VPS_IP>:/root/NaukriDailyUpdater/storage_state.json")
            if write_b64:
                print(f"  - For GitHub Actions: paste '{b64_output}' into NAUKRI_STORAGE_STATE secret, then delete '{b64_output}'.")
            print("=" * 65)

        except PlaywrightTimeoutError:
            print(
                f"\n[-] ERROR: Timed out waiting for login after {LOGIN_TIMEOUT_MS // 1000} seconds.",
                file=sys.stderr,
            )
            print("    Please re-run this script and ensure you complete login and OTP.", file=sys.stderr)
            sys.exit(1)
        except Exception as e:
            print(f"\n[-] ERROR: An unexpected error occurred: {e}", file=sys.stderr)
            sys.exit(1)
        finally:
            context.close()
            browser.close()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Export authenticated Naukri session state.")
    parser.add_argument(
        "--json-out",
        default="",
        help="Optional path to also write raw Playwright storage_state.json (e.g., storage_state.json).",
    )
    parser.add_argument(
        "--vps",
        action="store_true",
        help="Shortcut for --json-out storage_state.json.",
    )
    parser.add_argument(
        "--no-b64",
        action="store_true",
        help="Skip writing secret_state.txt when --json-out/--vps is set.",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    json_target = args.json_out or (JSON_OUTPUT_FILE if args.vps else "")
    export_session(
        b64_output=OUTPUT_FILE,
        json_output=json_target,
        write_b64=not args.no_b64,
    )
