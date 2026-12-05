#!/usr/bin/env python3
"""
Comprehensive Test Suite for update_naukri.py
Tests:
1. Base64 storage state parsing and validation
2. Trailing period toggle logic (normal, max length boundaries, empty strings)
3. Container hydration detection (prevents false positives on skeleton loaders)
4. Safe click mechanics (native and JS fallback)
5. Popup dismissal
6. Lazy loading discovery via progressive scrolling on simulated Naukri DOM
7. Profile summary update with trailing period toggle (classic DOM)
8. Fallback selectors for Naukri's new editor DOM (.free-user-editor, .gpt-editor, .profileSummaryEdit)
9. Verification that missing Profile Summary returns False without touching any other fields
10. Akamai response monitoring & critical status flagging (HTTP 401/403/429)
11. Shimmer screen detach detection and reload recovery on persistent shimmer
12. Optional self-healing cookie refresh (GH_PAT present, missing, gh CLI handling)
"""

import base64
import csv
from datetime import datetime, timedelta
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from playwright.sync_api import sync_playwright

import audit_profile
import naukri_core
import run_vps
import update_naukri


class TestNaukriUpdaterUnit(unittest.TestCase):

    def setUp(self):
        self._orig_env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._orig_env)

    def test_load_storage_state_valid(self):
        sample_state = {"cookies": [{"name": "test_cookie", "value": "123"}], "origins": []}
        b64 = base64.b64encode(json.dumps(sample_state).encode("utf-8")).decode("utf-8")
        os.environ["NAUKRI_STORAGE_STATE"] = b64

        loaded = update_naukri.load_storage_state()
        self.assertEqual(loaded["cookies"][0]["name"], "test_cookie")

    def test_load_storage_state_invalid_json(self):
        os.environ["NAUKRI_STORAGE_STATE"] = base64.b64encode(b"not json").decode("utf-8")
        with self.assertRaises(SystemExit):
            update_naukri.load_storage_state()

    def test_load_storage_state_missing_cookies(self):
        sample = {"some_key": "val"}
        os.environ["NAUKRI_STORAGE_STATE"] = base64.b64encode(json.dumps(sample).encode("utf-8")).decode("utf-8")
        with self.assertRaises(SystemExit):
            update_naukri.load_storage_state()

    def test_toggle_trailing_period_normal(self):
        # Adding period
        self.assertEqual(update_naukri.toggle_trailing_period("Python Developer"), "Python Developer.")
        # Removing period
        self.assertEqual(update_naukri.toggle_trailing_period("Python Developer."), "Python Developer")

    def test_toggle_trailing_period_max_boundary(self):
        text_1000 = "A" * 1000
        toggled = update_naukri.toggle_trailing_period(text_1000, max_len=1000)
        self.assertEqual(len(toggled), 1000)
        self.assertTrue(toggled.endswith("."))

        toggled_back = update_naukri.toggle_trailing_period(toggled, max_len=1000)
        self.assertEqual(len(toggled_back), 999)
        self.assertFalse(toggled_back.endswith("."))

    def test_toggle_trailing_period_empty(self):
        self.assertEqual(update_naukri.toggle_trailing_period(""), "")

    def test_toggle_trailing_period_cleans_whitespace_and_double_dots(self):
        self.assertEqual(naukri_core.toggle_trailing_period("Python Developer.  "), "Python Developer")
        self.assertEqual(naukri_core.toggle_trailing_period("Python Developer.."), "Python Developer")

    def test_toggle_headline_text_under_limit(self):
        new_txt, _desc, _meta = naukri_core.toggle_headline_text("Senior Python Backend Engineer", max_len=250)
        self.assertEqual(new_txt, "Senior Python Backend Engineer.")
        reverted, _desc2, _meta2 = naukri_core.toggle_headline_text(new_txt, max_len=250)
        self.assertEqual(reverted, "Senior Python Backend Engineer")

    def test_toggle_headline_text_250_pipe_and_skip(self):
        # Exactly 250 chars with " | " separator and no trailing period
        prefix = "Senior Python Engineer | FastAPI"
        hl_250 = prefix + " " + ("X" * (250 - len(prefix) - 1))
        self.assertEqual(len(hl_250), 250)

        collapsed, _desc, meta = naukri_core.toggle_headline_text(hl_250, max_len=250)
        self.assertIsNotNone(collapsed)
        self.assertLessEqual(len(collapsed), 250)
        self.assertTrue(meta.get("headline_pipe_collapsed"))
        self.assertIn("Engineer|FastAPI", collapsed)

        restored, _desc2, meta2 = naukri_core.toggle_headline_text(
            collapsed, max_len=250, prefer_restore_pipe=True
        )
        self.assertEqual(restored, hl_250)
        self.assertFalse(meta2.get("headline_pipe_collapsed"))

        # 250 chars with no trailing period and no safe separator -> must skip cleanly
        solid_250 = "A" * 250
        skipped, reason, _meta3 = naukri_core.toggle_headline_text(solid_250, max_len=250)
        self.assertIsNone(skipped)
        self.assertIn("skipping", reason.lower())

    def test_validate_resume_pdf(self):
        tmp_dir = tempfile.mkdtemp()
        try:
            ok, msg = naukri_core.validate_resume_pdf("")
            self.assertFalse(ok)
            self.assertIn("not configured", msg)

            ok, msg = naukri_core.validate_resume_pdf(os.path.join(tmp_dir, "missing.pdf"))
            self.assertFalse(ok)
            self.assertIn("not found", msg)

            bad_ext = os.path.join(tmp_dir, "resume.docx")
            with open(bad_ext, "wb") as fh:
                fh.write(b"%PDF-1.4")
            self.assertFalse(naukri_core.validate_resume_pdf(bad_ext)[0])

            bad_magic = os.path.join(tmp_dir, "fake.pdf")
            with open(bad_magic, "wb") as fh:
                fh.write(b"NOTAPDF")
            self.assertFalse(naukri_core.validate_resume_pdf(bad_magic)[0])

            good_pdf = os.path.join(tmp_dir, "ats_resume.pdf")
            with open(good_pdf, "wb") as fh:
                fh.write(b"%PDF-1.7 sample content")
            self.assertTrue(naukri_core.validate_resume_pdf(good_pdf)[0])
            # Oversized check
            self.assertFalse(naukri_core.validate_resume_pdf(good_pdf, max_bytes=5)[0])
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @patch("naukri_core.os.chmod")
    def test_save_and_load_storage_state_file_permissions(self, mock_chmod):
        tmp_dir = tempfile.mkdtemp()
        try:
            state_path = os.path.join(tmp_dir, "storage_state.json")
            sample = {"cookies": [{"name": "nauk_at", "value": "abc"}], "origins": []}
            naukri_core.save_storage_state_file(state_path, sample)

            self.assertTrue(os.path.isfile(state_path))
            chmod_modes = [call.args[1] for call in mock_chmod.call_args_list]
            self.assertIn(0o600, chmod_modes)

            loaded, source = naukri_core.load_storage_state_with_fallback(state_file=state_path)
            self.assertEqual(source, f"file:{state_path}")
            self.assertEqual(loaded["cookies"][0]["name"], "nauk_at")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


class TestVpsTelemetryAndAlerts(unittest.TestCase):

    def setUp(self):
        self._orig_env = dict(os.environ)
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._orig_env)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_record_metrics_and_weekly_summary(self):
        csv_path = os.path.join(self.tmp_dir, "metrics_history.csv")
        json_path = os.path.join(self.tmp_dir, "metrics_history.json")
        now_dt = naukri_core.now_ist()
        week_ago = now_dt - timedelta(days=7)

        run_vps.record_metrics(
            csv_path,
            json_path,
            {
                "timestamp_ist": week_ago.isoformat(timespec="seconds"),
                "date_ist": week_ago.strftime("%Y-%m-%d"),
                "search_appearances_90d": 195,
                "recruiter_actions_90d": 21,
                "profile_completeness_pct": 92,
                "top_search_keywords": ["Python", "FastAPI"],
                "unread_recruiter_messages": 0,
                "actions_executed": ["summary_updated"],
                "dry_run": False,
            },
        )
        # Dry-run entry should be ignored by weekly delta math
        run_vps.record_metrics(
            csv_path,
            json_path,
            {
                "timestamp_ist": now_dt.isoformat(timespec="seconds"),
                "date_ist": now_dt.strftime("%Y-%m-%d"),
                "search_appearances_90d": 9999,
                "recruiter_actions_90d": 999,
                "profile_completeness_pct": 95,
                "top_search_keywords": [],
                "unread_recruiter_messages": 0,
                "actions_executed": ["summary_verified_dry_run"],
                "dry_run": True,
            },
        )
        history = run_vps.record_metrics(
            csv_path,
            json_path,
            {
                "timestamp_ist": now_dt.isoformat(timespec="seconds"),
                "date_ist": now_dt.strftime("%Y-%m-%d"),
                "search_appearances_90d": 260,
                "recruiter_actions_90d": 35,
                "profile_completeness_pct": 95,
                "top_search_keywords": ["Python", "Docker", "AWS"],
                "unread_recruiter_messages": 2,
                "actions_executed": ["summary_updated", "headline_refreshed"],
                "dry_run": False,
            },
        )

        self.assertEqual(len(history), 3)
        with open(csv_path, "r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[2]["search_appearances_90d"], "260")

        msg = run_vps.build_weekly_summary_message(history, now_dt)
        self.assertIn("260 (+65 vs last week)", msg)
        self.assertIn("35 (+14 vs last week)", msg)

    @patch("run_vps.send_notifications")
    def test_evaluate_and_send_alerts_dedup(self, mock_notify):
        state = run_vps.load_automation_state(os.path.join(self.tmp_dir, "missing.json"))
        now_dt = naukri_core.now_ist()
        inbox = {
            "unread_count": 1,
            "items": [{"sender": "Acme HR", "subject": "Backend Role", "snippet": "Interested?", "source": "inbox"}],
        }
        history = [
            {
                "timestamp_ist": now_dt.isoformat(timespec="seconds"),
                "search_appearances_90d": 200,
                "recruiter_actions_90d": 22,
                "profile_completeness_pct": 90,
                "top_search_keywords": [],
                "dry_run": False,
            }
        ]
        run_vps.evaluate_and_send_alerts(state, inbox, history, now_dt, dry_run=False)
        self.assertEqual(mock_notify.call_count, 2)  # 1 unread msg + 1 initial weekly summary

        # Re-running same unread item should NOT re-alert
        mock_notify.reset_mock()
        run_vps.evaluate_and_send_alerts(state, inbox, history, now_dt, dry_run=False)
        mock_notify.assert_not_called()

    def test_send_notifications_disabled_without_env(self):
        for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL"):
            os.environ.pop(k, None)
        self.assertFalse(run_vps.send_notifications("hello", dry_run=False))


class TestAuditProfileOffline(unittest.TestCase):

    def test_four_zone_audit_report(self):
        snapshot = {
            "scraped_at_ist": "2026-12-05T09:10:00+05:30",
            "headline": "Python Backend Developer | Django",
            "key_skills": ["Python", "Django", "Communication", "Team Player"],
            "it_skills": [
                {"skill": "Python", "version": "3.12", "last_used": "2026", "experience_years": 3, "experience_months": 0, "raw_experience": "3 Years"},
                {"skill": "Django", "version": "4.2", "last_used": "2024", "experience_years": None, "experience_months": None, "raw_experience": ""},
            ],
            "profile_summary": "Backend engineer building REST APIs with Python and Django.",
            "preferred_locations": ["Bengaluru", "Remote"],
            "notice_period": "30 Days",
            "completeness_pct": 88,
        }
        jds = [
            ("jd1.txt", "Looking for Python FastAPI PostgreSQL Docker AWS Kubernetes CI/CD engineer."),
            ("jd2.txt", "Backend role requiring Python, FastAPI, Redis, PostgreSQL, Docker, AWS."),
        ]

        analysis = audit_profile.analyze_profile_vs_jds(snapshot, jds, current_year=2026)
        self.assertIn("Communication", analysis["zone2_fluff"])
        self.assertIn("Team Player", analysis["zone2_fluff"])
        self.assertEqual(len(analysis["zone3_it_issues"]), 1)
        self.assertEqual(analysis["zone3_it_issues"][0]["skill"], "Django")
        self.assertTrue(any(g["keyword"] == "FastAPI" for g in analysis["zone1_gaps"]))
        for draft in analysis["zone4_headline_drafts"]:
            self.assertLessEqual(len(draft), 250)
        self.assertLessEqual(len(analysis["zone4_summary_draft"]), 1000)

        md = audit_profile.render_audit_report(snapshot, analysis)
        self.assertIn("Zone 1: High-Frequency JD Keyword Coverage Gaps", md)
        self.assertIn("Zone 2: Soft-Skill Fluff Wasting Key Skills Slots", md)
        self.assertIn("Zone 3: IT Skills Table Metadata Audit", md)
        self.assertIn("Zone 4: Rewrite Suggestions", md)


class TestAkamaiAndNetworkMonitoring(unittest.TestCase):

    @patch("update_naukri.log_err")
    def test_handle_response_log_critical_statuses(self, mock_log_err):
        # Test 401 on cloudgateway
        res_401 = MagicMock()
        res_401.url = "https://www.naukri.com/cloudgateway/services/profile"
        res_401.status = 401
        res_401.status_text = "Unauthorized"
        update_naukri.handle_response_log(res_401)
        mock_log_err.assert_called()
        self.assertIn("CRITICAL HTTP 401", mock_log_err.call_args[0][0])
        self.assertIn("Session Expired", mock_log_err.call_args[0][0])

        # Test 403 on mnjuser (Akamai Block)
        res_403 = MagicMock()
        res_403.url = "https://www.naukri.com/mnjuser/profile/getProfileData"
        res_403.status = 403
        res_403.status_text = "Forbidden"
        update_naukri.handle_response_log(res_403)
        self.assertIn("CRITICAL HTTP 403", mock_log_err.call_args[0][0])
        self.assertIn("Akamai Bot Manager Block", mock_log_err.call_args[0][0])

        # Test 429 on cloudgateway
        res_429 = MagicMock()
        res_429.url = "https://www.naukri.com/cloudgateway/v1/user"
        res_429.status = 429
        res_429.status_text = "Too Many Requests"
        update_naukri.handle_response_log(res_429)
        self.assertIn("CRITICAL HTTP 429", mock_log_err.call_args[0][0])

        # Test 500 (general error >= 400)
        res_500 = MagicMock()
        res_500.url = "https://www.naukri.com/cloudgateway/v1/user"
        res_500.status = 500
        res_500.status_text = "Internal Server Error"
        update_naukri.handle_response_log(res_500)
        self.assertIn("HTTP 500", mock_log_err.call_args[0][0])

    @patch("update_naukri.log_err")
    def test_handle_response_log_ignores_success_and_unrelated(self, mock_log_err):
        # HTTP 200 on cloudgateway should not log an error
        res_200 = MagicMock()
        res_200.url = "https://www.naukri.com/cloudgateway/v1/user"
        res_200.status = 200
        update_naukri.handle_response_log(res_200)
        mock_log_err.assert_not_called()

        # HTTP 500 on static asset / analytics should not log
        res_other = MagicMock()
        res_other.url = "https://static.naukimg.com/s/7/0/assets/analytics.js"
        res_other.status = 500
        update_naukri.handle_response_log(res_other)
        mock_log_err.assert_not_called()

    def test_setup_response_monitoring(self):
        mock_page = MagicMock()
        update_naukri.setup_response_monitoring(mock_page)
        mock_page.on.assert_called_once_with("response", update_naukri.handle_response_log)

    def test_perform_akamai_warmup(self):
        mock_page = MagicMock()
        update_naukri.perform_akamai_warmup(mock_page)
        mock_page.goto.assert_called_once_with(
            "https://www.naukri.com/",
            wait_until="domcontentloaded",
            timeout=update_naukri.PAGE_TIMEOUT_MS
        )
        mock_page.mouse.move.assert_called_once_with(200, 200)
        mock_page.wait_for_timeout.assert_called_once_with(2000)


class TestSelfHealingCookieRefresh(unittest.TestCase):

    def setUp(self):
        self._orig_env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._orig_env)

    def test_refresh_github_secret_no_pat(self):
        if "GH_PAT" in os.environ:
            del os.environ["GH_PAT"]
        mock_context = MagicMock()
        with patch("subprocess.run") as mock_sub:
            update_naukri.refresh_github_secret(mock_context)
            mock_sub.assert_not_called()
            mock_context.storage_state.assert_not_called()

    @patch("shutil.which", return_value=None)
    def test_refresh_github_secret_no_gh_cli(self, mock_which):
        os.environ["GH_PAT"] = "test_pat_token_123"
        mock_context = MagicMock()
        with patch("subprocess.run") as mock_sub:
            # Must complete gracefully without error even when gh CLI is missing
            update_naukri.refresh_github_secret(mock_context)
            mock_sub.assert_not_called()

    @patch("shutil.which", return_value="/usr/bin/gh")
    @patch("subprocess.run")
    def test_refresh_github_secret_success(self, mock_sub, mock_which):
        os.environ["GH_PAT"] = "test_pat_token_123"
        os.environ["GITHUB_REPOSITORY"] = "9mit/NaukriDailyUpdater"
        mock_context = MagicMock()
        mock_context.storage_state.return_value = {"cookies": [{"name": "_abck", "value": "fresh_token"}]}
        mock_sub.return_value = MagicMock(returncode=0)

        update_naukri.refresh_github_secret(mock_context)

        mock_context.storage_state.assert_called_once()
        mock_sub.assert_called_once()
        call_args, call_kwargs = mock_sub.call_args
        self.assertEqual(call_args[0], ["/usr/bin/gh", "secret", "set", "NAUKRI_STORAGE_STATE", "--repo", "9mit/NaukriDailyUpdater"])
        self.assertEqual(call_kwargs["env"]["GH_TOKEN"], "test_pat_token_123")
        # Ensure payload is base64 encoded JSON
        decoded_payload = json.loads(base64.b64decode(call_kwargs["input"]).decode("utf-8"))
        self.assertEqual(decoded_payload["cookies"][0]["name"], "_abck")


class TestPlaywrightInteractions(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.firefox.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context(
            viewport={"width": 1366, "height": 768},
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0"
        )
        self.page = self.context.new_page()

    def tearDown(self):
        self.context.close()

    def test_dismiss_popups(self):
        html = """
        <html>
            <body>
                <div class="chatbot_drawer_cross" style="width:20px;height:20px;cursor:pointer;" onclick="this.style.display='none'">X</div>
                <button id="later-btn" onclick="this.style.display='none'">Later</button>
            </body>
        </html>
        """
        self.page.set_content(html)
        self.assertTrue(self.page.locator(".chatbot_drawer_cross").is_visible())
        self.assertTrue(self.page.locator("#later-btn").is_visible())

        update_naukri.dismiss_targeted_popups(self.page)
        self.assertFalse(self.page.locator(".chatbot_drawer_cross").is_visible())

    def test_container_hydration_detection_skeleton(self):
        html = """
        <div id="test-container" class="card">
            <div class="skeleton">Loading profile summary...</div>
        </div>
        """
        self.page.set_content(html)
        container = self.page.locator("#test-container")
        self.assertFalse(update_naukri.is_container_hydrated(container))

    def test_wait_for_shimmer_detach_when_absent(self):
        self.page.set_content("<div class='profile-page'>Profile ready</div>")
        cleared = update_naukri.wait_for_shimmer_detach(self.page, timeout_ms=1000)
        self.assertTrue(cleared)

    def test_wait_for_shimmer_detach_when_present_and_resolves(self):
        html = """
        <div class="wrapper pageShimmerActive">
            <div class="profilePageLevelShimmer">Loading...</div>
        </div>
        <script>
            setTimeout(() => {
                const shimmer = document.querySelector('.profilePageLevelShimmer');
                if (shimmer) shimmer.remove();
                const wrap = document.querySelector('.wrapper');
                if (wrap) wrap.classList.remove('pageShimmerActive');
            }, 300);
        </script>
        """
        self.page.set_content(html)
        cleared = update_naukri.wait_for_shimmer_detach(self.page, timeout_ms=3000)
        self.assertTrue(cleared)

    def test_handle_shimmer_screen_success_initial(self):
        html = """
        <div class="wrapper pageShimmerActive">
            <div class="profilePageLevelShimmer">Loading...</div>
        </div>
        <script>
            setTimeout(() => {
                const shimmer = document.querySelector('.profilePageLevelShimmer');
                if (shimmer) shimmer.remove();
                const wrap = document.querySelector('.wrapper');
                if (wrap) wrap.classList.remove('pageShimmerActive');
            }, 200);
        </script>
        """
        self.page.set_content(html)
        # Should clear cleanly without error or reload
        with patch.object(self.page, "reload") as mock_reload:
            update_naukri.handle_shimmer_screen(self.page, timeout_ms=3000)
            mock_reload.assert_not_called()

    def test_handle_shimmer_screen_success_after_reload(self):
        html = """
        <div class="wrapper pageShimmerActive">
            <div class="profilePageLevelShimmer">Loading stuck...</div>
        </div>
        """
        self.page.set_content(html)

        def mock_reload(**kwargs):
            self.page.evaluate("""
                const s = document.querySelector('.profilePageLevelShimmer');
                if (s) s.remove();
                const w = document.querySelector('.wrapper');
                if (w) w.classList.remove('pageShimmerActive');
            """)

        with patch.object(self.page, "reload", side_effect=mock_reload):
            update_naukri.handle_shimmer_screen(self.page, timeout_ms=400)

    def test_handle_shimmer_screen_failure_after_reload(self):
        # Persistent shimmer that stays attached
        html = """
        <div class="wrapper pageShimmerActive">
            <div class="profilePageLevelShimmer">Loading stuck...</div>
        </div>
        """
        self.page.set_content(html)
        with patch.object(self.page, "reload"):
            with self.assertRaises(RuntimeError) as ctx:
                update_naukri.handle_shimmer_screen(self.page, timeout_ms=400)
            self.assertIn("Profile shimmer", str(ctx.exception))
            self.assertIn("failed to detach", str(ctx.exception))

    def test_profile_summary_lazy_load_and_update_classic_dom(self):
        html = """
        <!DOCTYPE html>
        <html>
        <head>
            <style>
                body { min-height: 2500px; margin: 0; font-family: sans-serif; }
                .spacer { height: 1400px; background: #fafafa; }
                .card { padding: 20px; border: 1px solid #ccc; margin: 20px; }
                .hidden { display: none; }
            </style>
        </head>
        <body>
            <div class="profile-left-bar">
                <a href="#lazyProfileSummary" id="nav-link">Profile summary</a>
            </div>
            <div class="spacer">Top profile sections (Resume, Skills, etc.)</div>
            <div id="lazyProfileSummary" class="card">
                <div class="widgetHead">
                    <span class="widgetTitle">Profile summary</span>
                    <span class="edit" id="edit-btn" style="cursor:pointer;">Edit</span>
                </div>
                <div id="summary-view">Senior Backend Engineer with 6 years experience in distributed systems.</div>
                <div id="summary-form" class="hidden">
                    <textarea id="profileSummaryTxt">Senior Backend Engineer with 6 years experience in distributed systems.</textarea>
                    <button type="submit" id="save-btn">Save</button>
                </div>
            </div>

            <script>
                document.getElementById('nav-link').onclick = (e) => {
                    e.preventDefault();
                    document.getElementById('lazyProfileSummary').scrollIntoView();
                };
                document.getElementById('edit-btn').onclick = () => {
                    document.getElementById('summary-view').classList.add('hidden');
                    document.getElementById('summary-form').classList.remove('hidden');
                };
                document.getElementById('save-btn').onclick = (e) => {
                    e.preventDefault();
                    const val = document.getElementById('profileSummaryTxt').value;
                    document.getElementById('summary-view').textContent = val;
                    document.getElementById('summary-form').classList.add('hidden');
                    document.getElementById('summary-view').classList.remove('hidden');
                };
            </script>
        </body>
        </html>
        """
        self.page.set_content(html)

        # 1. Update Profile Summary (should remove trailing period)
        success = update_naukri.update_profile_summary(self.page)
        self.assertTrue(success)

        new_text = self.page.locator("#summary-view").inner_text()
        self.assertFalse(new_text.endswith("."))
        self.assertTrue(new_text.endswith("distributed systems"))

        # 2. Update again (should re-add trailing period)
        success2 = update_naukri.update_profile_summary(self.page)
        self.assertTrue(success2)

        new_text2 = self.page.locator("#summary-view").inner_text()
        self.assertTrue(new_text2.endswith("."))

    def test_profile_summary_update_new_free_user_editor(self):
        """Test Naukri's updated DOM using .free-user-editor textarea.fue__text-area."""
        html = """
        <!DOCTYPE html>
        <html>
        <head>
            <style>
                .hidden { display: none; }
            </style>
        </head>
        <body>
            <div id="lazyProfileSummary" class="card">
                <div class="widgetHead">
                    <span class="widgetTitle">Profile summary</span>
                    <span class="edit" id="edit-btn" style="cursor:pointer;">Edit</span>
                </div>
                <div id="summary-view">Full Stack Architect specializing in cloud infrastructure.</div>
            </div>

            <!-- New Editor Drawer rendered outside container -->
            <div id="edit-drawer" class="drawer hidden">
                <div class="free-user-editor">
                    <textarea class="fue__text-area">Full Stack Architect specializing in cloud infrastructure.</textarea>
                    <button type="submit" class="btn-save">Save</button>
                </div>
            </div>

            <script>
                document.getElementById('edit-btn').onclick = () => {
                    document.getElementById('edit-drawer').classList.remove('hidden');
                };
                document.querySelector('.free-user-editor button').onclick = (e) => {
                    e.preventDefault();
                    const val = document.querySelector('.free-user-editor textarea').value;
                    document.getElementById('summary-view').textContent = val;
                    document.getElementById('edit-drawer').classList.add('hidden');
                };
            </script>
        </body>
        </html>
        """
        self.page.set_content(html)

        success = update_naukri.update_profile_summary(self.page)
        self.assertTrue(success)

        updated_val = self.page.locator("#summary-view").inner_text()
        self.assertFalse(updated_val.endswith("."))
        self.assertEqual(updated_val, "Full Stack Architect specializing in cloud infrastructure")

    def test_profile_summary_update_new_gpt_editor(self):
        """Test Naukri's updated DOM using .gpt-editor textarea.ge__text-area."""
        html = """
        <!DOCTYPE html>
        <html>
        <head>
            <style>
                .hidden { display: none; }
            </style>
        </head>
        <body>
            <div id="lazyProfileSummary" class="card">
                <div class="widgetHead">
                    <span class="widgetTitle">Profile summary</span>
                    <span class="edit" id="edit-btn" style="cursor:pointer;">Edit</span>
                </div>
                <div id="summary-view">Lead AI Engineer with deep learning expertise</div>
            </div>

            <!-- GPT Editor Drawer -->
            <div id="gpt-drawer" class="drawer hidden">
                <div class="gpt-editor">
                    <textarea class="ge__text-area">Lead AI Engineer with deep learning expertise</textarea>
                    <button type="submit" class="btn-dark-ot">Save</button>
                </div>
            </div>

            <script>
                document.getElementById('edit-btn').onclick = () => {
                    document.getElementById('gpt-drawer').classList.remove('hidden');
                };
                document.querySelector('.gpt-editor button').onclick = (e) => {
                    e.preventDefault();
                    const val = document.querySelector('.gpt-editor textarea').value;
                    document.getElementById('summary-view').textContent = val;
                    document.getElementById('gpt-drawer').classList.add('hidden');
                };
            </script>
        </body>
        </html>
        """
        self.page.set_content(html)

        success = update_naukri.update_profile_summary(self.page)
        self.assertTrue(success)

        updated_val = self.page.locator("#summary-view").inner_text()
        self.assertTrue(updated_val.endswith("."))
        self.assertEqual(updated_val, "Lead AI Engineer with deep learning expertise.")

    def test_profile_summary_update_profile_summary_edit_class(self):
        """Test fallback selector .profileSummaryEdit textarea."""
        html = """
        <!DOCTYPE html>
        <html>
        <head>
            <style>
                .hidden { display: none; }
            </style>
        </head>
        <body>
            <div id="lazyProfileSummary" class="card">
                <div class="widgetHead">
                    <span class="widgetTitle">Profile summary</span>
                    <span class="edit" id="edit-btn" style="cursor:pointer;">Edit</span>
                </div>
                <div id="summary-view">DevOps Specialist with Kubernetes and Terraform experience.</div>
                <div class="profileSummaryEdit hidden">
                    <textarea>DevOps Specialist with Kubernetes and Terraform experience.</textarea>
                    <button type="submit">Save</button>
                </div>
            </div>

            <script>
                document.getElementById('edit-btn').onclick = () => {
                    document.querySelector('.profileSummaryEdit').classList.remove('hidden');
                };
                document.querySelector('.profileSummaryEdit button').onclick = (e) => {
                    e.preventDefault();
                    const val = document.querySelector('.profileSummaryEdit textarea').value;
                    document.getElementById('summary-view').textContent = val;
                    document.querySelector('.profileSummaryEdit').classList.add('hidden');
                };
            </script>
        </body>
        </html>
        """
        self.page.set_content(html)

        success = update_naukri.update_profile_summary(self.page)
        self.assertTrue(success)

        updated_val = self.page.locator("#summary-view").inner_text()
        self.assertFalse(updated_val.endswith("."))

    def test_profile_summary_missing_does_not_modify_anything(self):
        html = """
        <!DOCTYPE html>
        <html>
        <head>
            <style>
                body { min-height: 1200px; }
                .card { padding: 15px; margin: 15px; }
            </style>
        </head>
        <body>
            <div id="lazyResumeHead" class="card">
                <div class="widgetHead">
                    <span class="widgetTitle">Resume headline</span>
                    <span class="edit" id="edit-hl">Edit</span>
                </div>
                <div id="hl-view">Senior Python Engineer</div>
            </div>
        </body>
        </html>
        """
        self.page.set_content(html)

        # Primary update should fail cleanly because Profile Summary is absent
        success = update_naukri.update_profile_summary(self.page)
        self.assertFalse(success)

        # Verify Resume Headline remains 100% untouched
        val = self.page.locator("#hl-view").inner_text()
        self.assertEqual(val, "Senior Python Engineer")

    def test_profile_summary_save_confirmation_fallback_success(self):
        html = """
        <!DOCTYPE html>
        <html>
        <head>
            <style>.hidden { display: none; }</style>
        </head>
        <body>
            <div id="lazyProfileSummary" class="card">
                <div class="widgetHead">
                    <span class="widgetTitle">Profile summary</span>
                    <span class="edit" id="edit-btn">Edit</span>
                </div>
                <div id="summary-view">Software Engineer with experience.</div>
                <div id="summary-form" class="hidden">
                    <textarea id="profileSummaryTxt">Software Engineer with experience.</textarea>
                    <button type="submit" id="save-btn">Save</button>
                </div>
            </div>
            <script>
                document.getElementById('edit-btn').onclick = () => {
                    document.getElementById('summary-form').classList.remove('hidden');
                };
                document.getElementById('save-btn').onclick = (e) => {
                    e.preventDefault();
                    // Update content in container view, but simulate drawer not auto-closing
                    const val = document.getElementById('profileSummaryTxt').value;
                    document.getElementById('summary-view').textContent = val;
                };
            </script>
        </body>
        </html>
        """
        self.page.set_content(html)
        with patch.object(update_naukri, "ACTION_TIMEOUT_MS", 300):
            success = update_naukri.update_profile_summary(self.page)
            self.assertTrue(success)

    def test_profile_summary_save_confirmation_fallback_failure(self):
        html = """
        <!DOCTYPE html>
        <html>
        <head>
            <style>.hidden { display: none; }</style>
        </head>
        <body>
            <div id="lazyProfileSummary" class="card">
                <div class="widgetHead">
                    <span class="widgetTitle">Profile summary</span>
                    <span class="edit" id="edit-btn">Edit</span>
                </div>
                <div id="summary-view">Software Engineer with experience.</div>
                <div id="summary-form" class="hidden">
                    <textarea id="profileSummaryTxt">Software Engineer with experience.</textarea>
                    <button type="submit" id="save-btn">Save</button>
                </div>
            </div>
            <script>
                document.getElementById('edit-btn').onclick = () => {
                    document.getElementById('summary-form').classList.remove('hidden');
                };
                document.getElementById('save-btn').onclick = (e) => {
                    e.preventDefault();
                    // Form fails to save and fails to close
                };
            </script>
        </body>
        </html>
        """
        self.page.set_content(html)
        with patch.object(update_naukri, "ACTION_TIMEOUT_MS", 300):
            success = update_naukri.update_profile_summary(self.page)
            self.assertFalse(success)

    def test_strict_save_button_ignores_hidden_save_photo(self):
        """Verify hidden '.save-photo' Save photo button is never clicked."""
        html = """
        <!DOCTYPE html>
        <html>
        <head><style>.hidden { display: none; }</style></head>
        <body>
            <!-- Unrelated hidden Save photo button appearing earlier in DOM -->
            <button id="submit" class="btn-dark-ot save-photo hidden">Save photo</button>
            <button id="other-save" class="btn-dark-ot save-photo" style="display:none;">Save photo</button>

            <div id="lazyResumeHead" class="card">
                <div class="widgetHead">
                    <span class="widgetTitle">Resume headline</span>
                    <span class="edit" id="edit-hl">Edit</span>
                </div>
                <div id="hl-view">Senior Python Engineer</div>
            </div>

            <div id="hl-drawer" class="drawer hidden">
                <div class="resumeHeadlineEdit">
                    <textarea id="resumeHeadlineTxt" maxlength="250">Senior Python Engineer</textarea>
                    <button type="button" class="cancel-btn" id="cancel-hl">Cancel</button>
                    <button type="submit" id="real-save-hl">Save</button>
                </div>
            </div>

            <script>
                window.photoClicked = false;
                document.getElementById('submit').onclick = () => { window.photoClicked = true; };
                document.getElementById('edit-hl').onclick = () => {
                    document.getElementById('hl-drawer').classList.remove('hidden');
                };
                document.getElementById('cancel-hl').onclick = () => {
                    document.getElementById('hl-drawer').classList.add('hidden');
                };
                document.getElementById('real-save-hl').onclick = (e) => {
                    e.preventDefault();
                    document.getElementById('hl-view').textContent = document.getElementById('resumeHeadlineTxt').value;
                    document.getElementById('hl-drawer').classList.add('hidden');
                };
            </script>
        </body>
        </html>
        """
        self.page.set_content(html)

        # 1. Dry-run verifies selectors and cancels without mutating DOM
        dry_res = naukri_core.update_resume_headline(self.page, dry_run=True)
        self.assertTrue(dry_res["updated"])
        self.assertEqual(self.page.locator("#hl-view").inner_text(), "Senior Python Engineer")
        self.assertFalse(self.page.evaluate("window.photoClicked"))

        # 2. Live run clicks strict 'Save', closes drawer, and never touches 'Save photo'
        live_res = naukri_core.update_resume_headline(self.page, dry_run=False)
        self.assertTrue(live_res["updated"])
        self.assertEqual(self.page.locator("#hl-view").inner_text(), "Senior Python Engineer.")
        self.assertFalse(self.page.evaluate("window.photoClicked"))


if __name__ == "__main__":
    unittest.main()
