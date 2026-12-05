#!/usr/bin/env python3
"""
Naukri Profile & JD Keyword Gap Auditor (`audit_profile.py`)
------------------------------------------------------------
On-demand CLI tool:
- `--scrape`: Read-only scrape of Naukri profile into `profile_snapshot.json`
  (Headline, Key Skills, IT Skills table, Profile Summary, Preferred Locations,
  Notice Period, Completeness %).
- `--analyze`: Offline 4-Zone Alignment Audit against `target_jds/*.txt`,
  producing `audit_report.md` for manual review (never auto-overwrites profile).
"""

from __future__ import annotations

import argparse
from collections import Counter
import glob
import json
import math
import os
import re
import sys
from typing import Any, Optional

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:
        return False

import naukri_core as core

CURRENT_AUDIT_YEAR = 2026

# Canonical technical keywords mapped to lowercase match variants
TECH_KEYWORD_ALIASES: dict[str, tuple[str, ...]] = {
    "Python": ("python", "python3", "py"),
    "FastAPI": ("fastapi",),
    "Django": ("django", "drf", "django rest framework"),
    "Flask": ("flask",),
    "JavaScript": ("javascript", "js", "es6"),
    "TypeScript": ("typescript", "ts"),
    "Node.js": ("node.js", "nodejs", "node js"),
    "Express.js": ("express.js", "expressjs", "express"),
    "React": ("react", "reactjs", "react.js"),
    "Next.js": ("next.js", "nextjs"),
    "Vue.js": ("vue.js", "vuejs", "vue"),
    "Angular": ("angular",),
    "HTML5": ("html5", "html"),
    "CSS3": ("css3", "css"),
    "Tailwind CSS": ("tailwind", "tailwindcss", "tailwind css"),
    "Java": ("java",),
    "Spring Boot": ("spring boot", "springboot"),
    "Go": ("golang",),
    "Rust": ("rust",),
    "C++": ("c++",),
    "C#": ("c#",),
    ".NET": (".net", "dotnet", "asp.net"),
    "SQL": ("sql",),
    "PostgreSQL": ("postgresql", "postgres", "psql"),
    "MySQL": ("mysql",),
    "SQLite": ("sqlite",),
    "MongoDB": ("mongodb", "mongo"),
    "Redis": ("redis",),
    "Elasticsearch": ("elasticsearch", "elastic search"),
    "Kafka": ("kafka", "apache kafka"),
    "RabbitMQ": ("rabbitmq",),
    "Celery": ("celery",),
    "REST API": ("rest api", "restful", "rest apis", "rest"),
    "GraphQL": ("graphql",),
    "gRPC": ("grpc",),
    "Microservices": ("microservices", "microservice"),
    "System Design": ("system design", "distributed systems", "high level design", "hld"),
    "Docker": ("docker", "containerization", "containers"),
    "Kubernetes": ("kubernetes", "k8s"),
    "AWS": ("aws", "amazon web services"),
    "EC2": ("ec2",),
    "S3": ("s3",),
    "AWS Lambda": ("aws lambda", "lambda"),
    "GCP": ("gcp", "google cloud", "google cloud platform"),
    "Azure": ("azure", "microsoft azure"),
    "Terraform": ("terraform", "iac", "infrastructure as code"),
    "Ansible": ("ansible",),
    "Linux": ("linux", "ubuntu", "bash", "shell scripting"),
    "Nginx": ("nginx",),
    "Git": ("git", "github", "gitlab", "bitbucket"),
    "CI/CD": ("ci/cd", "cicd", "ci cd", "continuous integration", "continuous deployment"),
    "GitHub Actions": ("github actions",),
    "Jenkins": ("jenkins",),
    "Playwright": ("playwright",),
    "Selenium": ("selenium",),
    "Pytest": ("pytest",),
    "Unit Testing": ("unit testing", "unittest", "tdd"),
    "SQLAlchemy": ("sqlalchemy",),
    "Pydantic": ("pydantic",),
    "Pandas": ("pandas",),
    "NumPy": ("numpy",),
    "Scikit-learn": ("scikit-learn", "sklearn"),
    "PyTorch": ("pytorch",),
    "TensorFlow": ("tensorflow",),
    "LLM": ("llm", "llms", "large language model", "large language models"),
    "RAG": ("rag", "retrieval augmented generation"),
    "LangChain": ("langchain",),
    "OpenAI API": ("openai", "gpt-4"),
    "Prompt Engineering": ("prompt engineering",),
    "OAuth2": ("oauth2", "oauth 2.0", "oauth"),
    "JWT": ("jwt", "json web token"),
    "Data Structures": ("data structures", "dsa", "algorithms"),
    "Agile": ("agile", "scrum"),
    "Prometheus": ("prometheus",),
    "Grafana": ("grafana",),
}

SOFT_SKILL_FLUFF_TERMS: set[str] = {
    "communication",
    "good communication",
    "communication skills",
    "verbal communication",
    "written communication",
    "teamwork",
    "team player",
    "team work",
    "leadership",
    "time management",
    "problem solving",
    "problem-solving",
    "analytical skills",
    "analytical thinking",
    "critical thinking",
    "hardworking",
    "hard working",
    "quick learner",
    "fast learner",
    "self motivated",
    "self-motivated",
    "adaptability",
    "flexibility",
    "multitasking",
    "multi-tasking",
    "interpersonal skills",
    "ms office",
    "microsoft office",
    "microsoft word",
    "ms word",
    "ms excel",
    "microsoft excel",
    "powerpoint",
    "presentation skills",
    "detail oriented",
    "attention to detail",
    "decision making",
    "collaboration",
    "proactive",
    "work ethic",
    "positive attitude",
    "enthusiastic",
    "dedicated",
    "motivated",
    "negotiation",
    "creativity",
}

JD_STOPWORDS: set[str] = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "can",
    "candidate", "company", "create", "design", "develop", "developer", "development",
    "engineer", "engineering", "etc", "experience", "experienced", "for", "from",
    "good", "have", "having", "ideal", "in", "including", "into", "is", "it",
    "job", "knowledge", "looking", "must", "need", "of", "on", "or", "our",
    "position", "preferred", "product", "products", "requirements", "required",
    "responsibilities", "role", "senior", "should", "skills", "software", "solutions",
    "strong", "team", "teams", "technical", "technologies", "technology", "that",
    "the", "their", "this", "to", "understanding", "using", "we", "will", "with",
    "work", "working", "would", "year", "years", "you", "your", "plus", "bachelor",
    "degree", "computer", "science", "related", "field", "ability", "build", "building",
    "write", "writing", "code", "clean", "scalable", "high", "performance", "systems",
    "application", "applications", "services", "platform", "end", "full", "stack",
    "backend", "frontend", "hands", "excellent", "join", "opportunity", "salary",
    "location", "hybrid", "remote", "onsite", "notice", "period", "immediate",
}


def scrape_profile_snapshot(
    state_file: str = "storage_state.json",
    output_path: str = "profile_snapshot.json",
) -> dict[str, Any]:
    """
    Read-only scrape of Naukri profile sections into `profile_snapshot.json`:
    Headline, Key Skills, IT Skills table, Profile Summary, Preferred Locations,
    Notice Period, and Completeness %.
    """
    load_dotenv()
    storage_state, source_label = core.load_storage_state_with_fallback(
        state_file=state_file,
        env_var="NAUKRI_STORAGE_STATE",
    )
    core.log(f"Loaded session state from {source_label} for read-only snapshot.")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is not installed. Run: pip install -r requirements.txt") from exc

    collector = core.NetworkTelemetryCollector()

    with sync_playwright() as p:
        browser, context, page = core.launch_naukri_context(p, storage_state, headless=True)
        core.setup_response_monitoring(page, collector=collector)

        try:
            core.perform_akamai_warmup(page)
            core.log(f"Navigating to {core.PROFILE_URL} for read-only snapshot...")
            page.goto(core.PROFILE_URL, wait_until="load", timeout=core.PAGE_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=10_000)
            except Exception:
                pass
            core.human_pause(page, 1200, 2000)

            core.check_auth_or_block(page)
            core.handle_shimmer_screen(page, timeout_ms=core.SHIMMER_TIMEOUT_MS)
            core.dismiss_targeted_popups(page)

            # Progressive scroll down entire profile so every lazy card hydrates
            core.log("Scrolling through profile page to hydrate all lazy sections...")
            for _ in range(14):
                page.evaluate("window.scrollBy(0, 520);")
                page.wait_for_timeout(450)
                at_bottom = page.evaluate(
                    "() => (window.innerHeight + window.scrollY) >= (document.body.scrollHeight - 40)"
                )
                if at_bottom:
                    break
            page.evaluate("window.scrollTo(0, 0);")
            page.wait_for_timeout(600)

            snapshot = extract_profile_snapshot_from_page(page, collector)
        finally:
            context.close()
            browser.close()

    core.atomic_write_json(output_path, snapshot, mode=0o600)
    core.log(f"Saved read-only profile snapshot to '{output_path}'.")
    return snapshot


def extract_profile_snapshot_from_page(
    page: Any,
    collector: Optional[core.NetworkTelemetryCollector] = None,
) -> dict[str, Any]:
    """Extract structured profile snapshot from hydrated Naukri profile DOM + network JSON."""
    raw_dom = page.evaluate(
        """
        () => {
            const getCleanText = (el) => el ? (el.innerText || el.textContent || '').trim() : '';

            const findSection = (ids, titleRegex) => {
                for (const id of ids) {
                    const el = document.getElementById(id) || document.querySelector(id);
                    if (el) return el;
                }
                const cards = Array.from(document.querySelectorAll('.card, section, div[id^="lazy"]'));
                return cards.find(c => {
                    const h = c.querySelector('.widgetTitle, .widgetHead, h2, h3');
                    return h && titleRegex.test((h.textContent || '').trim());
                }) || null;
            };

            const stripHeader = (card, headerRegex) => {
                if (!card) return '';
                const clone = card.cloneNode(true);
                clone.querySelectorAll('.widgetHead, .widgetTitle, .edit, button, a.edit, span.edit').forEach(n => n.remove());
                let txt = (clone.innerText || clone.textContent || '').trim();
                txt = txt.replace(headerRegex, '').trim();
                return txt;
            };

            // 1. Resume Headline
            const hlCard = findSection(['lazyResumeHead', '[data-section="resumeHeadline"]'], /^resume\\s*headline/i);
            let headline = '';
            if (hlCard) {
                const bodyEl = hlCard.querySelector('.prefill, .resumeHeadline, .widgetCont, p, div:not(.widgetHead)');
                headline = bodyEl ? getCleanText(bodyEl) : stripHeader(hlCard, /^resume\\s*headline/i);
                headline = headline.replace(/^(edit|add)\\s+/i, '').trim();
            }

            // 2. Profile Summary
            const sumCard = findSection(['lazyProfileSummary', '[data-section="profileSummary"]'], /^profile\\s*summary/i);
            let profileSummary = '';
            if (sumCard) {
                const bodyEl = sumCard.querySelector('.prefill, .profileSummary, .widgetCont, p, div:not(.widgetHead)');
                profileSummary = bodyEl ? getCleanText(bodyEl) : stripHeader(sumCard, /^profile\\s*summary/i);
                profileSummary = profileSummary.replace(/^(edit|add)\\s+/i, '').trim();
            }

            // 3. Key Skills
            const ksCard = findSection(['lazyKeySkills', '[data-section="keySkills"]'], /^key\\s*skills/i);
            const keySkills = [];
            if (ksCard) {
                const chipSelectors = ['.chip', '.tag', 'span.chip', 'a.chip', '.keySkills span', '.prefill span'];
                const seen = new Set();
                for (const sel of chipSelectors) {
                    ksCard.querySelectorAll(sel).forEach(el => {
                        const t = getCleanText(el);
                        if (t && !/^(edit|add|key skills)$/i.test(t) && t.length <= 60 && !seen.has(t.toLowerCase())) {
                            seen.add(t.toLowerCase());
                            keySkills.push(t);
                        }
                    });
                }
                if (keySkills.length === 0) {
                    const txt = stripHeader(ksCard, /^key\\s*skills/i);
                    txt.split(/[,\\n•|]/).map(s => s.trim()).filter(Boolean).forEach(s => {
                        if (s.length <= 60 && !/^(edit|add)$/i.test(s)) keySkills.push(s);
                    });
                }
            }

            // 4. IT Skills Table
            const itCard = findSection(['lazyITSkills', '[data-section="itSkills"]'], /^it\\s*skills/i);
            const itSkills = [];
            if (itCard) {
                const tableRows = itCard.querySelectorAll('tbody tr, table tr, .it-skill-row, .collection .row, ul > li');
                tableRows.forEach(row => {
                    if (row.querySelector('th')) return;
                    const cells = Array.from(row.querySelectorAll('td, .col, span')).map(c => getCleanText(c)).filter(Boolean);
                    if (cells.length >= 2) {
                        const skill = cells[0];
                        if (!skill || /^(skill|skills|it skills|edit|add)$/i.test(skill)) return;
                        const version = cells.length >= 4 ? cells[1] : '';
                        const lastUsed = cells.length >= 4 ? cells[2] : (cells.length === 3 ? cells[1] : '');
                        const expRaw = cells[cells.length - 1] || '';
                        itSkills.push({
                            skill: skill,
                            version: version,
                            last_used: lastUsed,
                            raw_experience: expRaw
                        });
                    }
                });
            }

            // 5. Preferred Locations
            const prefCard = findSection(['lazyDesiredProfile', '[data-section="desiredProfile"]'], /career\\s*profile|desired\\s*profile/i);
            const preferredLocations = [];
            if (prefCard) {
                const text = getCleanText(prefCard);
                const m = text.match(/preferred\\s+(?:work\\s+)?location[s]?\\s*[:\\n]+([^\\n]+)/i);
                if (m && m[1]) {
                    m[1].split(/[,/]/).map(s => s.trim()).filter(Boolean).forEach(loc => preferredLocations.push(loc));
                }
            }

            // 6. Notice Period & Completeness %
            const fullBody = document.body ? document.body.innerText : '';
            let noticePeriod = '';
            const npMatch = fullBody.match(/notice\\s*period\\s*[:\\n]+([^\\n]+)/i)
                         || fullBody.match(/(\\d+\\s*(?:days?|months?)|immediate\\s*joiner|serving\\s*notice[^\\n]*)/i);
            if (npMatch) {
                noticePeriod = (npMatch[1] || '').trim();
            }

            let completenessPct = null;
            const compEl = document.querySelector('.user-percentage, .progress-percentage, [class*="completeness" i]');
            if (compEl) {
                const cm = getCleanText(compEl).match(/(\\d{1,3})\\s*%/);
                if (cm) completenessPct = parseInt(cm[1], 10);
            }
            if (completenessPct === null) {
                const bm = fullBody.match(/(?:profile\\s+(?:completeness|strength)|completed)[^\\d%]{0,20}(\\d{1,3})\\s*%/i)
                        || fullBody.match(/(\\d{1,3})\\s*%\\s*(?:profile\\s+)?complet/i);
                if (bm) completenessPct = parseInt(bm[1], 10);
            }

            return {
                headline,
                key_skills: keySkills,
                it_skills: itSkills,
                profile_summary: profileSummary,
                preferred_locations: preferredLocations,
                notice_period: noticePeriod,
                completeness_pct: completenessPct
            };
        }
        """
    )

    # Normalize IT skills experience years/months
    normalized_it_skills: list[dict[str, Any]] = []
    for row in raw_dom.get("it_skills") or []:
        raw_exp = str(row.get("raw_experience") or "").strip()
        yr_m = re.search(r"(\d+)\s*(?:yr|year)", raw_exp, re.IGNORECASE)
        mo_m = re.search(r"(\d+)\s*(?:mo|month)", raw_exp, re.IGNORECASE)
        exp_years = int(yr_m.group(1)) if yr_m else None
        exp_months = int(mo_m.group(1)) if mo_m else None
        normalized_it_skills.append(
            {
                "skill": str(row.get("skill") or "").strip(),
                "version": str(row.get("version") or "").strip(),
                "last_used": str(row.get("last_used") or "").strip(),
                "experience_years": exp_years,
                "experience_months": exp_months,
                "raw_experience": raw_exp,
            }
        )

    snapshot: dict[str, Any] = {
        "scraped_at_ist": core.now_ist().isoformat(timespec="seconds"),
        "headline": str(raw_dom.get("headline") or "").strip(),
        "key_skills": list(raw_dom.get("key_skills") or []),
        "it_skills": normalized_it_skills,
        "profile_summary": str(raw_dom.get("profile_summary") or "").strip(),
        "preferred_locations": list(raw_dom.get("preferred_locations") or []),
        "notice_period": str(raw_dom.get("notice_period") or "").strip(),
        "completeness_pct": raw_dom.get("completeness_pct"),
    }

    # Supplement from intercepted JSON if DOM missed any field
    if collector is not None:
        _supplement_snapshot_from_json(snapshot, collector)

    return snapshot


def _supplement_snapshot_from_json(
    snapshot: dict[str, Any],
    collector: core.NetworkTelemetryCollector,
) -> None:
    """Fill missing snapshot fields if Naukri profile API JSON was captured."""
    for _url, payload in collector.json_payloads:
        if not isinstance(payload, dict):
            continue
        if not snapshot["headline"] and isinstance(payload.get("resumeHeadline"), str):
            snapshot["headline"] = payload["resumeHeadline"].strip()
        if not snapshot["profile_summary"] and isinstance(payload.get("summary"), str):
            snapshot["profile_summary"] = payload["summary"].strip()
        if not snapshot["key_skills"] and isinstance(payload.get("keySkills"), list):
            snapshot["key_skills"] = [str(s).strip() for s in payload["keySkills"] if str(s).strip()]


def load_target_jds(jds_dir: str = "target_jds") -> list[tuple[str, str]]:
    """Load all *.txt Job Description files from `jds_dir`."""
    if not os.path.isdir(jds_dir):
        return []
    paths = sorted(glob.glob(os.path.join(jds_dir, "*.txt")))
    docs: list[tuple[str, str]] = []
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8-sig", errors="replace") as fh:
                content = fh.read().strip()
            if content:
                docs.append((os.path.basename(p), content))
        except OSError as exc:
            core.log_err(f"Could not read JD '{p}': {exc}")
    return docs


def _term_in_text(text_lower: str, alias: str) -> bool:
    """Word/token boundary aware substring match handling C++, C#, .NET, Node.js."""
    if not alias:
        return False
    escaped = re.escape(alias.lower())
    pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    return bool(re.search(pattern, text_lower))


def extract_jd_keywords(jd_docs: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """
    Extract canonical and discovered high-frequency technical keywords from JD texts.
    Returns sorted list of dicts: {keyword, doc_count, total_mentions, aliases}.
    """
    doc_freq: Counter[str] = Counter()
    mention_freq: Counter[str] = Counter()
    aliases_map: dict[str, tuple[str, ...]] = {k: v for k, v in TECH_KEYWORD_ALIASES.items()}

    # Precompute lowercase texts
    lowered_docs = [(name, text, text.lower()) for name, text in jd_docs]

    # 1. Count curated canonical tech keywords
    for canonical, aliases in TECH_KEYWORD_ALIASES.items():
        for _name, _raw, text_lower in lowered_docs:
            count_in_doc = 0
            for alias in aliases:
                escaped = re.escape(alias.lower())
                matches = re.findall(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", text_lower)
                count_in_doc += len(matches)
            if count_in_doc > 0:
                doc_freq[canonical] += 1
                mention_freq[canonical] += count_in_doc

    # 2. Discover additional capitalized / symbolic tech terms not in curated list
    known_aliases_lower = {a.lower() for al in TECH_KEYWORD_ALIASES.values() for a in al}
    extra_doc_freq: Counter[str] = Counter()
    extra_mentions: Counter[str] = Counter()
    display_form: dict[str, str] = {}

    token_rx = re.compile(r"\b[A-Za-z][A-Za-z0-9.+#/-]{1,24}\b")
    for _name, raw_text, _tl in lowered_docs:
        seen_in_doc: Counter[str] = Counter()
        for tok in token_rx.findall(raw_text):
            tl = tok.lower().strip(".,;:/-")
            if (
                not tl
                or len(tl) < 2
                or tl in JD_STOPWORDS
                or tl in SOFT_SKILL_FLUFF_TERMS
                or tl in known_aliases_lower
                or tl.isdigit()
            ):
                continue
            # Keep likely tech tokens: uppercase acronym, mixed camel/PascalCase, or contains . + #
            is_tech_shape = (
                tok.isupper()
                or any(c in tok for c in (".", "+", "#"))
                or (any(c.isupper() for c in tok[1:]) and any(c.islower() for c in tok))
            )
            if is_tech_shape:
                seen_in_doc[tl] += 1
                if tl not in display_form:
                    display_form[tl] = tok.strip(".,;:/-")

        for tl, cnt in seen_in_doc.items():
            extra_doc_freq[tl] += 1
            extra_mentions[tl] += cnt

    min_extra_docs = 2 if len(jd_docs) >= 2 else 1
    for tl, dcnt in extra_doc_freq.items():
        if dcnt >= min_extra_docs and extra_mentions[tl] >= 2:
            canon = display_form[tl]
            if canon not in doc_freq:
                doc_freq[canon] = dcnt
                mention_freq[canon] = extra_mentions[tl]
                aliases_map[canon] = (tl,)

    ranked = []
    for kw, dcnt in doc_freq.items():
        ranked.append(
            {
                "keyword": kw,
                "doc_count": dcnt,
                "total_mentions": mention_freq[kw],
                "aliases": aliases_map.get(kw, (kw.lower(),)),
            }
        )

    ranked.sort(key=lambda item: (item["doc_count"], item["total_mentions"], item["keyword"]), reverse=True)
    return ranked


def _keyword_present(text_lower: str, aliases: tuple[str, ...]) -> bool:
    return any(_term_in_text(text_lower, alias) for alias in aliases)


def _is_soft_skill_fluff(skill: str) -> bool:
    sl = re.sub(r"\s+", " ", skill.strip().lower())
    if sl in SOFT_SKILL_FLUFF_TERMS:
        return True
    return any(fluff in sl for fluff in ("communication", "team player", "time management", "soft skill", "hard working"))


def _parse_last_used_year(last_used: str) -> Optional[int]:
    if not last_used:
        return None
    m = re.search(r"(19\d{2}|20\d{2})", str(last_used))
    return int(m.group(1)) if m else None


def analyze_profile_vs_jds(
    snapshot: dict[str, Any],
    jd_docs: list[tuple[str, str]],
    current_year: int = CURRENT_AUDIT_YEAR,
) -> dict[str, Any]:
    """Compute the 4-Zone Alignment Audit data structure."""
    headline = snapshot.get("headline") or ""
    key_skills = snapshot.get("key_skills") or []
    it_skills = snapshot.get("it_skills") or []
    summary = snapshot.get("profile_summary") or ""

    hl_lower = headline.lower()
    ks_lower = " , ".join(key_skills).lower()
    sum_lower = summary.lower()
    it_lower = " , ".join(str(r.get("skill") or "") for r in it_skills).lower()

    ranked_kws = extract_jd_keywords(jd_docs)
    # Focus on high-frequency keywords (top 25 or appearing in >= 30% of JDs)
    min_doc_threshold = max(1, math.ceil(len(jd_docs) * 0.3)) if jd_docs else 1

    # Zone 1: Coverage Matrix across 4 zones
    zone1_gaps: list[dict[str, Any]] = []
    for kw_info in ranked_kws[:30]:
        aliases = kw_info["aliases"]
        in_hl = _keyword_present(hl_lower, aliases)
        in_ks = _keyword_present(ks_lower, aliases)
        in_sum = _keyword_present(sum_lower, aliases)
        in_it = _keyword_present(it_lower, aliases)

        missing_zones = []
        if not in_hl:
            missing_zones.append("Headline")
        if not in_ks:
            missing_zones.append("Key Skills")
        if not in_sum:
            missing_zones.append("Profile Summary")
        if not in_it:
            missing_zones.append("IT Skills")

        if missing_zones and (kw_info["doc_count"] >= min_doc_threshold or len(zone1_gaps) < 15):
            zone1_gaps.append(
                {
                    **kw_info,
                    "in_headline": in_hl,
                    "in_key_skills": in_ks,
                    "in_summary": in_sum,
                    "in_it_skills": in_it,
                    "missing_zones": missing_zones,
                }
            )

    # Zone 2: Soft-skill fluff in Key Skills
    fluff_skills = [s for s in key_skills if _is_soft_skill_fluff(s)]
    missing_from_ks = [g["keyword"] for g in zone1_gaps if not g["in_key_skills"]]

    # Zone 3: IT Skills metadata audit
    it_issues: list[dict[str, Any]] = []
    for row in it_skills:
        issues = []
        yr = row.get("experience_years")
        mo = row.get("experience_months")
        raw_exp = str(row.get("raw_experience") or "").strip()
        if yr is None and mo is None and (not raw_exp or raw_exp in ("-", "N/A", "0")):
            issues.append("Missing experience years/months")
        elif (yr or 0) == 0 and (mo or 0) == 0:
            issues.append("Zero/missing experience duration")

        lu_raw = str(row.get("last_used") or "").strip()
        lu_year = _parse_last_used_year(lu_raw)
        if lu_year is None:
            issues.append("Missing Last Used year")
        elif lu_year < current_year:
            issues.append(f"Outdated Last Used ({lu_year} < {current_year})")

        if issues:
            it_issues.append(
                {
                    "skill": row.get("skill") or "(unknown)",
                    "last_used": lu_raw or "Missing",
                    "raw_experience": raw_exp or "Missing",
                    "issues": issues,
                }
            )

    missing_from_it = [g["keyword"] for g in zone1_gaps if not g["in_it_skills"]]

    # Zone 4: Rewrite drafts (<= 250 char Headline, <= 1000 char Summary)
    headline_drafts = _build_headline_drafts(headline, [g["keyword"] for g in zone1_gaps if not g["in_headline"]])
    summary_draft = _build_summary_draft(summary, [g["keyword"] for g in zone1_gaps if not g["in_summary"]])

    return {
        "jd_count": len(jd_docs),
        "jd_files": [name for name, _ in jd_docs],
        "ranked_keywords": ranked_kws,
        "zone1_gaps": zone1_gaps,
        "zone2_fluff": fluff_skills,
        "zone2_replacements": missing_from_ks[:10],
        "zone3_it_issues": it_issues,
        "zone3_missing_it_skills": missing_from_it[:12],
        "zone4_headline_drafts": headline_drafts,
        "zone4_summary_draft": summary_draft,
    }


def _build_headline_drafts(current_headline: str, missing_hl_keywords: list[str]) -> list[str]:
    """Generate <= 250-char concrete Resume Headline rewrite drafts without inventing experience."""
    base = " ".join(current_headline.split()).rstrip(".")
    if not base:
        base = "Software Engineer"

    drafts: list[str] = []

    # Variant 1: Append top missing keywords cleanly onto existing headline base
    candidate = base
    for kw in missing_hl_keywords:
        sep = " | " if "|" in candidate else ", "
        addition = f"{sep}{kw}"
        if len(candidate) + len(addition) <= 250:
            candidate += addition
    if candidate != base:
        drafts.append(candidate)

    # Variant 2: Core role prefix + prioritized pipe-separated JD stack (fits 250 chars cleanly)
    role_prefix = re.split(r"[|•]", base)[0].strip()
    if len(role_prefix) > 100:
        role_prefix = role_prefix[:100].rsplit(" ", 1)[0]
    existing_parts = [p.strip() for p in re.split(r"[|,•]", base)[1:] if p.strip()]
    ordered_tags = []
    seen = {role_prefix.lower()}
    for tag in missing_hl_keywords[:8] + existing_parts:
        tl = tag.lower()
        if tl not in seen:
            seen.add(tl)
            ordered_tags.append(tag)

    v2 = role_prefix
    for tag in ordered_tags:
        addition = f" | {tag}"
        if len(v2) + len(addition) <= 250:
            v2 += addition
    if v2 and v2 not in drafts:
        drafts.append(v2)

    if not drafts:
        drafts.append(base[:250])
    return drafts


def _build_summary_draft(current_summary: str, missing_sum_keywords: list[str]) -> str:
    """Generate <= 1000-char Profile Summary rewrite draft preserving factual user base."""
    base = " ".join(current_summary.split()).strip()
    if not missing_sum_keywords:
        return base[:1000] if base else "Add a concise 3-4 sentence engineering summary highlighting core stack and measurable impact."

    kw_block = "Core Technologies & Tooling: " + ", ".join(missing_sum_keywords[:12]) + "."
    if not base:
        return kw_block[:1000]

    combined = f"{base.rstrip('.')}. {kw_block}"
    if len(combined) <= 1000:
        return combined

    # Keep original summary intact as much as possible while fitting within 1000 chars
    budget_for_base = 1000 - len(kw_block) - 2
    if budget_for_base >= 200:
        trimmed_base = base[:budget_for_base].rsplit(" ", 1)[0].rstrip(".,;:")
        return f"{trimmed_base}. {kw_block}"[:1000]

    return base[:1000]


def render_audit_report(snapshot: dict[str, Any], analysis: dict[str, Any]) -> str:
    """Render the 4-Zone Alignment Report as clean Markdown."""
    jd_count = analysis["jd_count"]
    lines: list[str] = [
        "# Naukri Profile & JD Keyword Gap Alignment Report",
        "",
        f"- **Snapshot Scraped (IST):** `{snapshot.get('scraped_at_ist', 'Unknown')}`",
        f"- **Profile Completeness:** `{snapshot.get('completeness_pct', 'N/A')}%`",
        f"- **Notice Period:** `{snapshot.get('notice_period') or 'Not detected'}`",
        f"- **Preferred Locations:** {', '.join(snapshot.get('preferred_locations') or []) or 'Not detected'}",
        f"- **Target JDs Analyzed:** `{jd_count}` ({', '.join(analysis['jd_files']) or 'None found in target_jds/'})",
        "",
        "> **Safety Note:** This report is read-only. Review and manually paste approved edits into Naukri.com so every listed skill accurately reflects your experience.",
        "",
        "---",
        "",
        "## Zone 1: High-Frequency JD Keyword Coverage Gaps",
        "",
    ]

    if jd_count == 0:
        lines.append("_No `.txt` job descriptions found in `target_jds/`. Add target JD files and re-run `python audit_profile.py --analyze`._")
    elif not analysis["zone1_gaps"]:
        lines.append("All top extracted JD keywords are covered across your Headline, Key Skills, Profile Summary, and IT Skills!")
    else:
        lines.extend([
            "| Keyword | JD Docs | Mentions | Headline | Key Skills | Summary | IT Skills |",
            "|---|---:|---:|:---:|:---:|:---:|:---:|",
        ])
        for g in analysis["zone1_gaps"]:
            mark = lambda ok: "OK" if ok else "**MISSING**"
            lines.append(
                f"| {g['keyword']} | {g['doc_count']}/{jd_count} | {g['total_mentions']} | "
                f"{mark(g['in_headline'])} | {mark(g['in_key_skills'])} | {mark(g['in_summary'])} | {mark(g['in_it_skills'])} |"
            )

    lines.extend([
        "",
        "---",
        "",
        "## Zone 2: Soft-Skill Fluff Wasting Key Skills Slots",
        "",
        f"- **Current Key Skills Count:** `{len(snapshot.get('key_skills') or [])}`",
    ])
    if analysis["zone2_fluff"]:
        lines.append(f"- **Soft-Skill Fluff Detected ({len(analysis['zone2_fluff'])} slot(s)):** {', '.join(f'`{s}`' for s in analysis['zone2_fluff'])}")
    else:
        lines.append("- **Soft-Skill Fluff Detected:** None found.")
    if analysis["zone2_replacements"]:
        lines.append(f"- **Recommended Technical Replacements:** {', '.join(f'`{s}`' for s in analysis['zone2_replacements'])}")

    lines.extend([
        "",
        "---",
        "",
        f"## Zone 3: IT Skills Table Metadata Audit (Target Last Used >= {CURRENT_AUDIT_YEAR})",
        "",
        f"- **Total IT Skills Rows:** `{len(snapshot.get('it_skills') or [])}`",
    ])
    if analysis["zone3_it_issues"]:
        lines.extend([
            "",
            "| Skill | Last Used | Experience | Issue(s) |",
            "|---|---|---|---|",
        ])
        for row in analysis["zone3_it_issues"]:
            lines.append(
                f"| {row['skill']} | {row['last_used']} | {row['raw_experience']} | {'; '.join(row['issues'])} |"
            )
    else:
        lines.append("- All existing IT Skills rows have experience and `Last Used >= 2026`.")

    if analysis["zone3_missing_it_skills"]:
        lines.append(
            f"- **High-Frequency JD Skills Missing from IT Skills Table:** "
            f"{', '.join(f'`{s}`' for s in analysis['zone3_missing_it_skills'])}"
        )

    lines.extend([
        "",
        "---",
        "",
        "## Zone 4: Rewrite Suggestions (Manual Review Only)",
        "",
        f"### Current Resume Headline ({len(snapshot.get('headline') or '')}/250 chars)",
        f"```text\n{snapshot.get('headline') or '(empty)'}\n```",
        "",
        "### Suggested Resume Headline Drafts (<= 250 chars)",
    ])
    for idx, draft in enumerate(analysis["zone4_headline_drafts"], start=1):
        lines.append(f"**Draft {idx}** (`{len(draft)}/250` chars):")
        lines.append(f"```text\n{draft}\n```")

    sum_draft = analysis["zone4_summary_draft"]
    lines.extend([
        "",
        f"### Current Profile Summary ({len(snapshot.get('profile_summary') or '')}/1000 chars)",
        f"```text\n{snapshot.get('profile_summary') or '(empty)'}\n```",
        "",
        f"### Suggested Profile Summary Draft ({len(sum_draft)}/1000 chars)",
        f"```text\n{sum_draft}\n```",
        "",
    ])

    return "\n".join(lines)


def run_audit_cli(args: argparse.Namespace) -> int:
    do_scrape = args.scrape or args.all
    do_analyze = args.analyze or args.all

    if not do_scrape and not do_analyze:
        if os.path.isfile(args.snapshot):
            do_analyze = True
        else:
            print(
                "No snapshot found at "
                f"'{args.snapshot}'. Run `python audit_profile.py --scrape --analyze` first "
                "or pass `--scrape` / `--analyze` explicitly.",
                file=sys.stderr,
            )
            return 1

    snapshot: Optional[dict[str, Any]] = None
    if do_scrape:
        snapshot = scrape_profile_snapshot(
            state_file=args.state_file,
            output_path=args.snapshot,
        )

    if do_analyze:
        if snapshot is None:
            if not os.path.isfile(args.snapshot):
                core.log_err(f"Snapshot file '{args.snapshot}' not found. Run with `--scrape` first.")
                return 1
            with open(args.snapshot, "r", encoding="utf-8-sig") as fh:
                snapshot = json.load(fh)

        jd_docs = load_target_jds(args.jds_dir)
        analysis = analyze_profile_vs_jds(snapshot, jd_docs)
        report_md = render_audit_report(snapshot, analysis)
        core.atomic_write_text(args.output, report_md)
        core.log(
            f"Generated 4-Zone Alignment Report at '{args.output}' "
            f"(analyzed {analysis['jd_count']} JD(s), {len(analysis['zone1_gaps'])} keyword gap row(s))."
        )

    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Offline Naukri Profile & Target JD Keyword Gap Auditor"
    )
    parser.add_argument("--scrape", action="store_true", help="Scrape Naukri profile read-only into profile_snapshot.json.")
    parser.add_argument("--analyze", action="store_true", help="Analyze profile_snapshot.json against target_jds/*.txt offline.")
    parser.add_argument("--all", action="store_true", help="Run both --scrape and --analyze.")
    parser.add_argument("--state-file", default="storage_state.json", help="Path to storage_state.json (default: storage_state.json).")
    parser.add_argument("--snapshot", default="profile_snapshot.json", help="Path to profile_snapshot.json.")
    parser.add_argument("--jds-dir", default="target_jds", help="Directory containing target JD .txt files (default: target_jds).")
    parser.add_argument("--output", default="audit_report.md", help="Output Markdown report path (default: audit_report.md).")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(run_audit_cli(parse_args()))
