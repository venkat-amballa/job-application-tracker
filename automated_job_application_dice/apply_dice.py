#!/usr/bin/env python3

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

from resume_matching import ResumeMatcher, normalize_text
from resume_tailoring import tailor_resume_for_job


DEFAULT_SEARCH_URL = (
    "https://www.dice.com/jobs?filters.postedDate=ONE"
    "&filters.employmentType=CONTRACTS&q=java+developer&fj=true"
)
DEFAULT_PROFILE_DIR = Path(__file__).with_name(".dice-playwright-profile")
DEFAULT_RESUME_DIR = Path(__file__).with_name("Resumes-Flavoured")
DEFAULT_TAILORED_RESUME_DIR = Path(__file__).with_name("Tailored-Resumes")
APPLIED_LOG_FILE = Path(__file__).with_name("dice_applied_jobs.json")
MAX_PAGES = 5
MAX_MODAL_STEPS = 8
DEFAULT_LOGIN_TIMEOUT_SECONDS = 1200
SHORT_CIRCUIT_W2_ONLY_FILTER = True

SYSTEM_BROWSER_CANDIDATES = [
    Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
    Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
    Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe"),
    Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
]

LOGIN_URL = "https://www.dice.com/dashboard/login"
JAVA_ROLE_SIGNALS = {
    "java": 4,
    "java developer": 4,
    "spring": 3,
    "spring boot": 3,
    "backend": 3,
    "back end": 3,
    "full stack": 3,
    "fullstack": 3,
    "microservices": 2,
    "rest api": 2,
    "angular": 1,
    "react": 1,
    "sql": 1,
    "kafka": 1,
}
TITLE_EXCLUSION_SIGNALS = {
    "lead": 4,
    "architect": 5,
    "principal": 4,
    "manager": 5,
    "director": 6,
    "staff engineer": 4,
    "tech lead": 5,
    "technical lead": 5,
}
BODY_IRRELEVANT_SIGNALS = {
    "qa": 5,
    "quality assurance": 5,
    "sdet": 5,
    "tester": 4,
    "test automation": 5,
    "python developer": 3,
    "data engineer": 4,
    "data scientist": 6,
    "machine learning": 5,
    "devops engineer": 4,
    "site reliability": 5,
    "salesforce": 6,
    "servicenow": 6,
    "sap": 6,
    "android": 5,
    "ios": 5,
    "dotnet": 5,
    ".net": 5,
    "c sharp": 5,
    "node js developer": 3,
}
CONTRACT_POSITIVE_SIGNALS = [
    "contract",
    "contractor",
    "contracts",
    "c2c",
    "corp to corp",
    "corp-to-corp",
    "1099",
    "independent contractor",
    "third party",
    "third-party",
    "hourly",
]
EMPLOYEE_ONLY_SIGNALS = [
    "full time employee",
    "full time",
    "permanent",
    "direct hire",
    "salaried",
]
W2_ONLY_SIGNALS = [
    "w2 only",
    "only w2",
    "w2 contract",
    "w2 role",
    "w2 position",
    "w2 opportunity",
    "must work on our w2",
    "need only w2",
    "no c2c",
    "not accept c2c",
    "not accepting c2c",
    "no 1099",
    "not accept 1099",
    "w-2 only",
    "only w-2",
    "w2 candidates only",
    "candidates must be on w2",
    "must be on our w2",
    "must be on w2",
    "no corp to corp",
    "no corp-to-corp",
    "not accepting corp",
    "no subcontracting",
    "no subcontract",
    "no third party vendors",
    "no vendor",
    "w2 basis only",
    "w2 direct",
    "direct w2",
    "w2 citizens",
    "w2 local",
    "w2 locals",
    "w2 consultants",
    "w2 candidates",
]
RESUME_SECTION_HINTS = ["resume", "cv", ".pdf", ".doc", ".docx"]
SUBMIT_SUCCESS_MARKERS = [
    "application submitted",
    "applied successfully",
    "successfully applied",
    "you have successfully applied",
    "thanks for applying",
    "application sent",
    "already applied",
    "you have already applied",
    "applied to this job",
]
FORM_ERROR_MARKERS = [
    "required field",
    "this field is required",
    "please complete",
    "please provide",
    "there was a problem",
    "something went wrong",
    "fix the errors",
    "upload your resume",
    "resume is required",
]
RESUME_NAME_STOPWORDS = {
    "tailored",
    "resume",
    "doc",
    "docx",
    "pdf",
    "final",
    "latest",
    "copy",
}


def load_applied_jobs() -> dict[str, dict[str, object]]:
    if not APPLIED_LOG_FILE.exists():
        return {}

    try:
        data = json.loads(APPLIED_LOG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    if isinstance(data, dict):
        return {
            str(job_id): value
            for job_id, value in data.items()
            if isinstance(job_id, str) and isinstance(value, dict)
        }

    return {}


def save_applied_jobs(applied_jobs: dict[str, dict[str, object]]) -> None:
    APPLIED_LOG_FILE.write_text(
        json.dumps(applied_jobs, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def find_system_browser() -> Path | None:
    for candidate in SYSTEM_BROWSER_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def build_page_url(base_url: str, page_num: int) -> str:
    if re.search(r"[?&]page=\d+", base_url):
        return re.sub(r"(page=)\d+", rf"\g<1>{page_num}", base_url)

    separator = "&" if "?" in base_url else "?"
    return f"{base_url}{separator}page={page_num}"


def ensure_easy_apply_filter(url: str) -> str:
    if re.search(r"(?:[?&])fj=(true|false)", url, re.IGNORECASE):
        return re.sub(r"((?:[?&])fj=)(true|false)", r"\1true", url, flags=re.IGNORECASE)

    separator = "&" if "?" in url else "?"
    return f"{url}{separator}fj=true"


def _signal_score(text: str, signals: dict[str, int]) -> int:
    normalized = f" {normalize_text(text)} "
    score = 0
    for phrase, weight in signals.items():
        normalized_phrase = normalize_text(phrase)
        if normalized_phrase and f" {normalized_phrase} " in normalized:
            score += weight
    return score


def evaluate_job_fit(title: str, text: str) -> tuple[bool, str]:
    combined = f"{title}\n{text}"
    normalized = normalize_text(combined)
    normalized_title = normalize_text(title)
    normalized_body = normalize_text(text)

    # If the job title itself contains the token "w2", the posting is advertising a
    # w2-only engagement (e.g., "Java Developer (W2 Citizens Only)", "Java Dev W2 Only").
    if (not SHORT_CIRCUIT_W2_ONLY_FILTER) and " w2 " in f" {normalized_title} ":
        return False, "w2-only language detected in title"

    positive_score = _signal_score(combined, JAVA_ROLE_SIGNALS)
    title_exclusion_score = _signal_score(title, TITLE_EXCLUSION_SIGNALS)
    body_irrelevant_score = _signal_score(text, BODY_IRRELEVANT_SIGNALS)

    if title_exclusion_score >= 4:
        return False, "role looks lead/architect/irrelevant"
    if body_irrelevant_score >= 5:
        return False, "role looks lead/architect/irrelevant"
    if "java" not in normalized:
        return False, "not clearly a java role"
    if positive_score < 4:
        return False, "not focused enough on java developer work"

    has_contract_positive = any(normalize_text(signal) in normalized for signal in CONTRACT_POSITIVE_SIGNALS)
    has_employee_only = any(normalize_text(signal) in normalized for signal in EMPLOYEE_ONLY_SIGNALS)
    has_w2_only = any(normalize_text(signal) in normalized for signal in W2_ONLY_SIGNALS)
    mentions_contract = " contract " in f" {normalized} "

    if (not SHORT_CIRCUIT_W2_ONLY_FILTER) and has_w2_only:
        return False, "w2-only language detected"
    if has_employee_only and not has_contract_positive and not mentions_contract:
        return False, "employee-style role detected"
    if not has_contract_positive and not mentions_contract:
        return False, "not clearly a contract role"

    return True, "good fit"


def looks_logged_out(url: str) -> bool:
    lowered = url.lower()
    return "login" in lowered or "signin" in lowered or "register" in lowered


async def has_logged_out_markers(page) -> bool:
    # Only selectors that are unambiguously present on a Dice login/auth page.
    # Broad selectors like 'Continue' are intentionally excluded to avoid false
    # positives from cookie-consent dialogs on the main site.
    selectors = [
        "input[type='password']",
        "button:has-text('Login/Register')",
        "button:has-text('Sign in')",
        "button:has-text('Log in')",
        "text='Log in to continue'",
        "text='To see how well you match this job, please log in or create an account.'",
    ]
    for selector in selectors:
        locator = page.locator(selector).first
        try:
            if await locator.count() and await locator.is_visible():
                print(f"[auth-check] Logged-out marker matched: {selector!r}")
                return True
        except Exception:
            continue
    return False


async def launch_context(playwright, profile_dir: Path):
    launch_options: dict[str, object] = {
        "headless": False,
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--start-maximized",
        ],
        "ignore_default_args": ["--enable-automation"],
        "no_viewport": True,
    }

    browser_path = find_system_browser()
    if browser_path is not None:
        launch_options["executable_path"] = str(browser_path)

    profile_dir.mkdir(parents=True, exist_ok=True)
    return await playwright.chromium.launch_persistent_context(
        user_data_dir=str(profile_dir),
        **launch_options,
    )


async def ensure_logged_in(page, interactive_timeout_seconds: int) -> None:
    await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(1500)

    # If Dice redirected away from /dashboard/login the session is active.
    if not looks_logged_out(page.url):
        return

    print("Dice login is required in the opened browser window.")
    print("Complete login manually once; the session will be stored in the local Playwright profile.")

    deadline = time.time() + interactive_timeout_seconds
    while time.time() < deadline:
        await page.wait_for_timeout(2000)
        if not looks_logged_out(page.url):
            print("Login detected. Continuing.")
            return

    raise RuntimeError(
        "Timed out waiting for Dice login. Re-run with a larger --login-timeout if needed."
    )


async def _results_visible(page) -> bool:
    """Return True if the Dice search results container is present and visible."""
    try:
        locator = page.locator("[data-testid='job-search-results-container']").first
        await locator.wait_for(state="visible", timeout=10000)
        return True
    except Exception:
        return False


async def ensure_search_page_ready(page, target_url: str, login_timeout: int) -> None:
    await page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(1500)

    # Happy path: results container appeared — we are logged in and on the right page.
    if not looks_logged_out(page.url) and await _results_visible(page):
        return

    # Fall back to login-marker check for edge cases (e.g. soft login wall).
    if not looks_logged_out(page.url) and not await has_logged_out_markers(page):
        return

    print("Dice requested authentication before continuing the search run.")
    await ensure_logged_in(page, login_timeout)
    await page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(1500)

    if await _results_visible(page):
        return

    if looks_logged_out(page.url) or await has_logged_out_markers(page):
        raise RuntimeError(
            "Dice redirected to login again after re-authentication. Verify the account session in the automation browser and retry."
        )


async def wait_for_any(page, selectors: list[str], timeout: int = 10000):
    deadline = time.time() + timeout / 1000
    while time.time() < deadline:
        for selector in selectors:
            locator = page.locator(selector).first
            try:
                if await locator.count() and await locator.is_visible():
                    return locator
            except Exception:
                continue
        await page.wait_for_timeout(250)
    return None


async def _describe_file_input(locator) -> dict[str, str]:
    try:
        return await locator.evaluate(
            """(element) => {
                const attrText = [
                    element.getAttribute('accept') || '',
                    element.getAttribute('name') || '',
                    element.getAttribute('id') || '',
                    element.getAttribute('data-testid') || '',
                    element.getAttribute('aria-label') || '',
                ].join(' ');
                const container =
                    element.closest('[data-testid]') ||
                    element.closest('section') ||
                    element.closest('fieldset') ||
                    element.closest('form') ||
                    element.parentElement;
                const containerText = container ? (container.innerText || container.textContent || '') : '';
                return {
                    attr_text: attrText,
                    container_text: containerText,
                };
            }"""
        )
    except Exception:
        return {"attr_text": "", "container_text": ""}


def _score_file_input(details: dict[str, str], purpose: str) -> int:
    attr_text = normalize_text(details.get("attr_text", ""))
    container_text = normalize_text(details.get("container_text", ""))
    combined = f"{attr_text} {container_text}".strip()

    score = 0
    if ".pdf" in combined or ".doc" in combined or ".docx" in combined:
        score += 2

    if purpose == "resume":
        if "resume" in combined or "cv" in combined:
            score += 8
        if "cover letter" in combined or "coverletter" in combined:
            score -= 10
    else:
        if "cover letter" in combined or "coverletter" in combined:
            score += 8
        if "resume" in combined or "cv" in combined:
            score -= 10

    return score


async def find_file_input(page, prefer_last: bool = False, purpose: str = "resume"):
    selectors = [
        "[data-testid*='resume'] input[type='file']",
        "[aria-label*='resume' i] input[type='file']",
        "[name*='resume' i]",
        "[id*='resume' i]",
        "input[type='file'][accept*='.pdf']",
        "input[type='file'][accept*='.doc']",
        "input[type='file'][accept*='.docx']",
        "input[type='file']",
    ]
    best_locator = None
    best_score = -999

    for selector in selectors:
        try:
            locators = page.locator(selector)
            count = await locators.count()
            if not count:
                continue

            indexes = range(count - 1, -1, -1) if prefer_last else range(count)
            for index in indexes:
                locator = locators.nth(index)
                try:
                    await locator.evaluate("(element) => element instanceof HTMLInputElement")
                    details = await _describe_file_input(locator)
                    score = _score_file_input(details, purpose)
                    if score > best_score:
                        best_locator = locator
                        best_score = score
                    if score >= 8:
                        return locator
                except Exception:
                    continue
        except Exception:
            continue

    if best_score >= 0:
        return best_locator
    return None


async def get_page_text(page) -> str:
    try:
        return await page.locator("body").inner_text()
    except Exception:
        return ""


def _resume_name_variants(resume_path: Path) -> set[str]:
    variants = {
        normalize_text(resume_path.name),
        normalize_text(resume_path.stem),
    }
    if " - tailored - " in resume_path.stem.lower():
        base_stem = resume_path.stem.split(" - tailored - ", 1)[0].strip()
        if base_stem:
            variants.add(normalize_text(base_stem))
    return {variant for variant in variants if variant}


def _resume_selection_tokens(resume_path: Path) -> set[str]:
    tokens = set()
    for variant in _resume_name_variants(resume_path):
        for token in variant.split():
            if len(token) < 3 or token in RESUME_NAME_STOPWORDS:
                continue
            if len(token) >= 8 and re.fullmatch(r"[0-9a-f]+", token):
                continue
            tokens.add(token)
    return tokens


def resume_appears_selected(page_text: str, resume_path: Path) -> bool:
    normalized_page_text = normalize_text(page_text)
    padded_text = f" {normalized_page_text} "
    # Use strict phrase matching only. Token overlap across multiple resume names
    # can produce false positives (e.g., "java/full stack/aws" in different files).
    return any(f" {variant} " in padded_text for variant in _resume_name_variants(resume_path))


def page_mentions_any_resume(page_text: str) -> bool:
    lowered = page_text.lower()
    return any(keyword in lowered for keyword in RESUME_SECTION_HINTS)


def detect_submission_outcome(page_text: str, page_url: str) -> str | None:
    normalized_text = normalize_text(page_text)
    if any(marker in normalized_text for marker in map(normalize_text, SUBMIT_SUCCESS_MARKERS)):
        return "submitted"
    if any(marker in normalized_text for marker in map(normalize_text, FORM_ERROR_MARKERS)):
        return "validation-error"

    lowered_url = page_url.lower()
    if "submitted" in lowered_url or "confirmation" in lowered_url:
        return "submitted"
    return None


async def button_is_enabled(locator) -> bool:
    try:
        disabled = await locator.evaluate(
            """(element) => {
                const ariaDisabled = element.getAttribute('aria-disabled');
                return element.disabled || ariaDisabled === 'true';
            }"""
        )
        return not disabled
    except Exception:
        return True


async def confirm_submit_succeeded(page, timeout_ms: int = 10000) -> str:
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        page_text = await get_page_text(page)
        outcome = detect_submission_outcome(page_text, page.url)
        if outcome == "submitted":
            return "submitted"
        if outcome == "validation-error":
            return "validation-error"
        await page.wait_for_timeout(400)
    return "unknown"


async def wait_for_resume_selection(page, resume_path: Path, timeout: int = 7000) -> bool:
    deadline = time.time() + timeout / 1000
    variants = _resume_name_variants(resume_path)

    while time.time() < deadline:
        page_text = await get_page_text(page)
        if resume_appears_selected(page_text, resume_path):
            return True
        normalized_page_text = normalize_text(page_text)
        if any(variant in normalized_page_text for variant in variants):
            return True
        await page.wait_for_timeout(300)

    return False


async def upload_resume_and_confirm(page, file_input, resume_path: Path) -> bool:
    await file_input.set_input_files(str(resume_path))
    confirmed = await wait_for_resume_selection(page, resume_path)
    if confirmed:
        print(f"    Uploaded resume: {resume_path.name}")
        return True

    print(f"    Resume upload did not appear to switch selection to: {resume_path.name}")
    return False


async def wait_for_manual_review(context) -> None:
    print("Browser left open for manual review. Close the Dice window when you're finished.")
    while True:
        open_pages = [page for page in context.pages if not page.is_closed()]
        if not open_pages:
            return
        await asyncio.sleep(1)


async def prepare_resume_replacement(page, resume_path: Path, dry_run: bool) -> str | None:
    page_text = await get_page_text(page)

    if resume_appears_selected(page_text, resume_path):
        print(f"    Resume already selected in portal: {resume_path.name}")
        return "already-selected"

    if not page_mentions_any_resume(page_text):
        return None

    if dry_run:
        print(f"    [DRY RUN] Would replace existing resume with: {resume_path.name}")
        return "replace-planned"

    replace_selectors = [
        "[role='menuitem']:has-text('Replace')",
        "button:has-text('Replace')",
        "text='Replace resume'",
        "text='Replace'",
    ]

    menu_selectors = [
        "button[aria-label='File options'][aria-haspopup='true']",
        "[data-testid*='resume'] button[aria-haspopup='menu']",
        "[data-testid*='resume'] button[aria-label*='More' i]",
        "[data-testid*='resume'] button[aria-label*='Options' i]",
        "[data-testid*='resume'] button[aria-label*='Action' i]",
        "button[aria-haspopup='menu']",
        "button[aria-label*='More options' i]",
        "button[aria-label*='More' i]",
        "button[aria-label*='Options' i]",
        "button[aria-label*='Action' i]",
    ]

    replace_button = None
    for selector in menu_selectors:
        try:
            candidates = page.locator(selector)
            count = min(await candidates.count(), 8)
        except Exception:
            continue

        for index in range(count):
            candidate = candidates.nth(index)
            try:
                if not await candidate.is_visible():
                    continue
                await candidate.scroll_into_view_if_needed()
                await page.wait_for_timeout(120)
                await candidate.click(timeout=1200)
                await page.wait_for_timeout(250)
                replace_button = await wait_for_any(page, replace_selectors, timeout=900)
                if replace_button is not None:
                    break
                try:
                    await page.keyboard.press("Escape")
                except Exception:
                    pass
            except Exception:
                continue

        if replace_button is not None:
            break

    if replace_button is None:
        print("    Could not open resume options menu (three-dots) for replacement.")
        return None

    replace_button = await wait_for_any(
        page,
        replace_selectors,
        timeout=3000,
    )
    if replace_button is None:
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass
        return None

    try:
        async with page.expect_file_chooser(timeout=2500) as chooser_info:
            await replace_button.click()
        file_chooser = await chooser_info.value
        await file_chooser.set_files(str(resume_path))
        confirmed = await wait_for_resume_selection(page, resume_path)
        if confirmed:
            print(f"    Replaced existing resume with: {resume_path.name}")
            return "replace-uploaded"
        print(f"    Resume replace chooser opened, but Dice did not confirm selection: {resume_path.name}")
        return "replace-clicked"
    except Exception:
        await replace_button.click()
        await page.wait_for_timeout(1200)
        print(f"    Replacing existing resume with: {resume_path.name}")
        return "replace-clicked"


async def upload_resume_if_needed(page, resume_path: Path | None, dry_run: bool) -> bool:
    if resume_path is None:
        return False

    page_text = await get_page_text(page)
    
    # If a different resume is already selected, try the menu replacement path first
    already_selected = resume_appears_selected(page_text, resume_path)
    if already_selected:
        print(f"    Resume already selected in portal: {resume_path.name}")
        return True
    
    # Check if any resume is selected (different from our choice)
    different_resume_selected = page_mentions_any_resume(page_text) and not already_selected
    
    if different_resume_selected:
        # Try menu replacement path first when another resume is pre-selected
        resume_action = await prepare_resume_replacement(page, resume_path, dry_run)
        if resume_action == "already-selected":
            return True
        if resume_action == "replace-uploaded":
            return True
        if resume_action is not None:
            if dry_run:
                return True
            file_input = await find_file_input(page, prefer_last=True)
            if file_input is not None:
                return await upload_resume_and_confirm(page, file_input, resume_path)
            else:
                print("    Resume replace action ran, but no file input appeared.")
                return False
        # If menu replacement didn't work, fall through to main upload path

    file_input = await find_file_input(page)
    if file_input is None:
        return False

    if dry_run:
        print(f"    [DRY RUN] Would upload resume: {resume_path.name}")
        return True

    return await upload_resume_and_confirm(page, file_input, resume_path)


async def close_modal(page) -> None:
    selectors = [
        "button[aria-label='Close']",
        "button[aria-label='close']",
        "[data-testid$='close-button']",
        "[role='dialog'] button:has-text('Close')",
    ]
    for selector in selectors:
        locator = page.locator(selector).first
        try:
            if await locator.count() and await locator.is_visible():
                await locator.click()
                await page.wait_for_timeout(500)
                return
        except Exception:
            continue

    try:
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(500)
    except Exception:
        pass


async def handle_easy_apply_flow(
    page,
    job_title: str,
    dry_run: bool,
    stop_before_submit: bool,
    resume_path: Path | None,
) -> str:
    submit_selectors = [
        "button:has-text('Submit Application')",
        "button:has-text('Submit')",
        "button[type='submit'][aria-label*='submit' i]",
        "button[data-testid*='submit' i]",
    ]
    progress_selectors = [
        "button:has-text('Next')",
        "button:has-text('Continue')",
        "button:has-text('Review')",
        "button:has-text('Apply')",
        "button:has-text('Proceed')",
    ]

    dialog = await wait_for_any(
        page,
        [
            "[role='dialog']",
            "[data-testid*='modal']",
            "[data-testid*='apply']",  # e.g. data-testid='easy-apply-form'
            "section[aria-label='Drawer content']",  # Dice filter/apply drawer
            "[aria-modal='true']",
            "form",  # full-page apply form
        ],
        timeout=12000,
    )
    if dialog is None:
        # Save a debug screenshot to help diagnose missing-dialog issues
        try:
            screenshot_path = Path(__file__).with_name("apply_debug.png")
            await page.screenshot(path=str(screenshot_path), full_page=False)
            print(f"    No apply dialog appeared for: {job_title}")
            print(f"    Debug screenshot saved: {screenshot_path}")
            print(f"    Current URL: {page.url}")
        except Exception:
            print(f"    No apply dialog appeared for: {job_title}")
        return "failed"

    resume_uploaded = False
    for _ in range(MAX_MODAL_STEPS):
        if not resume_uploaded:
            resume_uploaded = await upload_resume_if_needed(page, resume_path, dry_run)
            if resume_path is not None and not resume_uploaded:
                print(f"    Required resume was not confirmed in Dice. Aborting apply flow: {resume_path.name}")
                await close_modal(page)
                return "failed"

        submit_button = await wait_for_any(
            page,
            submit_selectors,
            timeout=1500,
        )
        if submit_button is not None and await button_is_enabled(submit_button):
            if dry_run:
                print(f"    [DRY RUN] Would submit: {job_title}")
                await close_modal(page)
                return "dry-run"

            if stop_before_submit:
                print(f"    Stopped before submit: {job_title}")
                if resume_path is not None:
                    print(f"    Resume in form: {resume_path.name}")
                await close_modal(page)
                return "stopped-before-submit"

            await submit_button.click()
            outcome = await confirm_submit_succeeded(page)
            if outcome == "submitted":
                print(f"    Applied: {job_title}")
                await close_modal(page)
                return "applied"
            if outcome == "validation-error":
                print(f"    Submit was blocked by validation errors for: {job_title}")
            else:
                if page.is_closed():
                    print(f"    Applied (tab closed after submit): {job_title}")
                    return "applied"

                # Fallback: sometimes Dice dismisses submit controls without rendering
                # an explicit success banner in the same view.
                submit_still_visible = await wait_for_any(
                    page,
                    submit_selectors,
                    timeout=1200,
                )
                if submit_still_visible is None:
                    print(f"    Applied (submit controls dismissed): {job_title}")
                    await close_modal(page)
                    return "applied"

                print(f"    Submit click did not reach a confirmed success state for: {job_title}")
            await close_modal(page)
            return "failed"

        progress_button = await wait_for_any(
            page,
            progress_selectors,
            timeout=1500,
        )
        if progress_button is not None and await button_is_enabled(progress_button):
            await progress_button.click()
            await page.wait_for_timeout(1200)
            continue

        break

    print(f"    Could not find a safe next/submit action for: {job_title}")
    await close_modal(page)
    return "failed"


async def open_apply_flow(page, apply_control, results_page_url: str):
    """Navigate to the apply flow and return the page that contains the Easy Apply form.

    Returns the page object (might be a new tab) carrying the apply form and
    the detail page text used for resume selection.
    """
    context = page.context
    control_tag = await apply_control.evaluate("(element) => element.tagName.toLowerCase()")
    if control_tag == "a":
        detail_url = await apply_control.get_attribute("href") or ""
        if not detail_url:
            raise RuntimeError("Easy Apply link is missing its target URL.")
        if not detail_url.startswith("http"):
            detail_url = "https://www.dice.com" + detail_url

        await page.goto(detail_url, wait_until="domcontentloaded", timeout=45000)
        await page.wait_for_timeout(2000)
        try:
            detail_text = await page.locator("body").inner_text()
        except Exception:
            detail_text = ""

        # Find the apply button on the detail page (prefer Easy Apply over generic Apply Now)
        detail_apply_button = await wait_for_any(
            page,
            [
                "[data-testid='apply-button']",
                "button:has-text('Easy Apply')",
                "[data-testid*='easy-apply']",
                "button:has-text('Apply Now')",
            ],
            timeout=8000,
        )
        if detail_apply_button is None:
            raise RuntimeError("Dice detail page did not expose an Apply Now / Easy Apply button.")

        pages_before = set(id(p) for p in context.pages)
        await detail_apply_button.click()
        await page.wait_for_timeout(2500)

        # Check if a new tab was opened by the button click
        new_pages = [p for p in context.pages if id(p) not in pages_before]
        if new_pages:
            apply_page = new_pages[-1]
            await apply_page.wait_for_load_state("domcontentloaded", timeout=30000)
            await apply_page.wait_for_timeout(1500)
            # If the new tab landed on an external site, close and skip
            if not apply_page.url.startswith("https://www.dice.com") and not apply_page.url.startswith("https://dice.com"):
                await apply_page.close()
                raise RuntimeError(f"External apply detected ({apply_page.url[:80]}). Not a Dice Easy Apply job.")
            return apply_page, detail_text

        # No new tab — apply form should be in the current page (drawer / modal)
        if not page.url.startswith("https://www.dice.com") and not page.url.startswith("https://dice.com"):
            raise RuntimeError(f"External apply detected ({page.url[:80]}). Not a Dice Easy Apply job.")
        return page, detail_text

    await apply_control.click()
    await page.wait_for_timeout(1500)
    return page, ""


async def process_results_page(
    page,
    applied_jobs: dict[str, dict[str, object]],
    dry_run: bool,
    stop_before_submit: bool,
    max_jobs: int | None,
    results_page_url: str,
    resume_matcher: ResumeMatcher,
    tailored_resume_dir: Path,
    enable_resume_tailoring: bool,
) -> tuple[int, int, bool]:
    await page.wait_for_selector("[data-testid='job-search-results-container']", timeout=30000)
    cards = await page.locator("[data-testid='job-card']").all()
    if not cards:
        print("No Dice job cards found on this page.")
        return (0, 0, False)

    applied_count = 0
    skipped_count = 0
    processed_count = 0

    for index, card in enumerate(cards, start=1):
        if max_jobs is not None and processed_count >= max_jobs:
            break

        title_locator = card.locator("[data-testid='job-search-job-detail-link']").first
        title = (await title_locator.inner_text()).strip() if await title_locator.count() else f"Job {index}"
        job_guid = await card.get_attribute("data-job-guid") or title
        card_text = await card.inner_text()
        job_link = await title_locator.get_attribute("href") if await title_locator.count() else None
        if job_link and not job_link.startswith("http"):
            job_link = "https://www.dice.com" + job_link

        if job_guid in applied_jobs:
            print(f"[{index}] Already recorded, skipping: {title}")
            skipped_count += 1
            continue

        if re.search(r"\bApplied\b", card_text, re.IGNORECASE):
            print(f"[{index}] Already applied on Dice, skipping: {title}")
            applied_jobs[job_guid] = {
                "title": title,
                "job_link": job_link,
                "applied_at": "pre-existing",
            }
            save_applied_jobs(applied_jobs)
            skipped_count += 1
            continue

        precheck_ok, precheck_reason = evaluate_job_fit(title, card_text)
        if not precheck_ok:
            print(f"[{index}] Skipping before open: {title} ({precheck_reason})")
            skipped_count += 1
            continue

        apply_control = card.locator(
            "a:has-text('Easy Apply'), a:has-text('Apply Now'), button:has-text('Easy Apply'), button:has-text('Apply Now')"
        ).first
        if not await apply_control.count():
            print(f"[{index}] No Easy Apply button, skipping: {title}")
            skipped_count += 1
            continue

        processed_count += 1
        print(f"[{index}] Opening application flow: {title}")
        await card.scroll_into_view_if_needed()
        await page.wait_for_timeout(500)

        apply_page = page
        detail_text = ""
        try:
            apply_page, detail_text = await open_apply_flow(page, apply_control, results_page_url)
        except Exception as exc:
            print(f"    Failed to open apply flow: {exc}")
            skipped_count += 1
            # Make sure we're back on the results page before the next card
            if page.url != results_page_url:
                await page.goto(results_page_url, wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(2000)
            continue

        job_text = f"{card_text}\n{detail_text}".strip()
        fit_ok, fit_reason = evaluate_job_fit(title, job_text)
        if not fit_ok:
            print(f"    Skipping after detail review: {fit_reason}")
            if apply_page is not page:
                await apply_page.close()
            skipped_count += 1
            if page.url != results_page_url:
                await page.goto(results_page_url, wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(2000)
            continue

        match = resume_matcher.choose_resume(title, job_text)
        selected_resume = match.resume_path if match is not None else None
        upload_resume = selected_resume
        if match is not None:
            print(
                f"    Selected resume: {match.resume_path.name} "
                f"(score={match.total_score:.2f}, match={match.rationale})"
            )
            if match.matched_keywords:
                print(f"    Phase 1 matched keywords: {', '.join(match.matched_keywords[:6])}")
            if match.missing_keywords:
                print(f"    Phase 1 remaining gaps: {', '.join(match.missing_keywords[:6])}")

            if enable_resume_tailoring:
                tailored_result = tailor_resume_for_job(
                    match.resume_path,
                    title,
                    job_text,
                    tailored_resume_dir,
                )
                if tailored_result is not None:
                    upload_resume = tailored_result.tailored_path
                    print(f"    Phase 2 tailored resume: {tailored_result.tailored_path.name}")
                    print(f"    Phase 2 surfaced keywords: {', '.join(tailored_result.inserted_keywords)}")
                else:
                    print("    Phase 2 tailoring skipped: no transferable missing keywords found.")
        else:
            print("    No resume files found. Continuing without upload.")

        result = await handle_easy_apply_flow(
            apply_page,
            title,
            dry_run,
            stop_before_submit,
            upload_resume,
        )
        if result == "applied":
            applied_count += 1
            applied_jobs[job_guid] = {
                "title": title,
                "job_link": job_link,
                "applied_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "resume": upload_resume.name if upload_resume is not None else None,
                "base_resume": selected_resume.name if selected_resume is not None else None,
            }
            save_applied_jobs(applied_jobs)
        elif result == "dry-run":
            applied_count += 1
        elif result == "stopped-before-submit":
            applied_count += 1
            print(f"    [{applied_count}] Test pass: resume uploaded and form ready, NOT submitted: {title}")
        else:
            skipped_count += 1

        # Close the apply tab if it was a new tab opened by the button
        if apply_page is not page and not apply_page.is_closed():
            try:
                await apply_page.close()
            except Exception:
                pass

        if page.is_closed():
            print("    Results page was closed unexpectedly. Ending current page scan.")
            return (applied_count, skipped_count, False)

        await page.wait_for_timeout(1200)

        if not page.is_closed() and page.url != results_page_url:
            await page.goto(results_page_url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(2000)

    # If we were running in stop-before-submit test mode and processed at least one job,
    # signal to the caller that the browser should stay open for manual review.
    # We do NOT break early here so that run() can decide across pages.
    return (applied_count, skipped_count, False)


async def run(
    url: str,
    max_pages: int,
    dry_run: bool,
    stop_before_submit: bool,
    profile_dir: Path,
    login_timeout: int,
    max_jobs_per_page: int | None,
    bootstrap_login_only: bool,
    resume_dir: Path,
    tailored_resume_dir: Path,
    enable_resume_tailoring: bool,
) -> None:
    from playwright.async_api import async_playwright

    url = ensure_easy_apply_filter(url)
    applied_jobs = load_applied_jobs()
    resume_matcher = ResumeMatcher(resume_dir)
    print(f"Loaded {len(applied_jobs)} previously recorded Dice applications.")
    print(f"Resume directory: {resume_dir}")
    print(f"Discovered {resume_matcher.resume_count} resume file(s).")
    print(f"Tailored resume directory: {tailored_resume_dir}")
    if dry_run:
        print("Dry run enabled. Submit will not be clicked, and resume files will not be uploaded or replaced.")
    if stop_before_submit:
        print("Stop-before-submit enabled. Resume changes are allowed, but the script will stop at the final Submit step.")
    if SHORT_CIRCUIT_W2_ONLY_FILTER:
        print("W2-only filter bypass is enabled for this run.")
    if enable_resume_tailoring:
        print("Phase 2 tailoring enabled. Tailored docx copies will be generated when transferable keywords are found.")

    async with async_playwright() as playwright:
        context = await launch_context(playwright, profile_dir)
        page = context.pages[0] if context.pages else await context.new_page()
        keep_browser_open = False

        try:
            await ensure_logged_in(page, login_timeout)

            if bootstrap_login_only:
                print("Dice login bootstrap complete.")
                print(f"Profile directory: {profile_dir}")
                return

            total_applied = 0
            total_skipped = 0
            for page_number in range(1, max_pages + 1):
                page_url = build_page_url(url, page_number)
                print(f"\nPage {page_number}: {page_url}")
                await ensure_search_page_ready(page, page_url, login_timeout)

                page_applied, page_skipped, should_keep_open = await process_results_page(
                    page,
                    applied_jobs,
                    dry_run,
                    stop_before_submit,
                    max_jobs_per_page,
                    page_url,
                    resume_matcher,
                    tailored_resume_dir,
                    enable_resume_tailoring,
                )
                total_applied += page_applied
                total_skipped += page_skipped
                keep_browser_open = keep_browser_open or should_keep_open

                # In stop-before-submit test mode, keep going across pages until we
                # have tested max_jobs_per_page total applications (or run out of pages).
                if stop_before_submit and max_jobs_per_page is not None and total_applied >= max_jobs_per_page:
                    keep_browser_open = True
                    break

                if should_keep_open:
                    break

                next_link = page.locator("[aria-label='Next'], a[aria-label='Next']").first
                if page_number >= max_pages or not await next_link.count():
                    break

            print(
                f"\nDice automation complete. applied={total_applied}, skipped={total_skipped}"
                + (" (dry run)" if dry_run else "")
            )
            print(f"Profile directory: {profile_dir}")
            print(f"Applied log: {APPLIED_LOG_FILE}")
        finally:
            if keep_browser_open:
                await wait_for_manual_review(context)
            else:
                await context.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dice Easy Apply automation using a persistent Playwright browser profile.",
    )
    parser.add_argument("--url", default=DEFAULT_SEARCH_URL, help="Dice search URL to run")
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES, help="Maximum results pages to scan")
    parser.add_argument("--dry-run", action="store_true", help="Open the apply flow but never click Submit")
    parser.add_argument(
        "--stop-before-submit",
        action="store_true",
        help="Upload or replace the resume and advance to the final Submit step, then stop without submitting",
    )
    parser.add_argument(
        "--profile-dir",
        default=str(DEFAULT_PROFILE_DIR),
        help="Persistent Playwright profile directory used to store the Dice login session",
    )
    parser.add_argument(
        "--resume-dir",
        default=str(DEFAULT_RESUME_DIR),
        help="Directory containing resume files used for Easy Apply uploads",
    )
    parser.add_argument(
        "--tailored-resume-dir",
        default=str(DEFAULT_TAILORED_RESUME_DIR),
        help="Directory where phase 2 tailored docx copies are written",
    )
    parser.add_argument(
        "--enable-resume-tailoring",
        action="store_true",
        help="Enable phase 2 tailored resume generation before upload",
    )
    parser.add_argument(
        "--login-timeout",
        type=int,
        default=DEFAULT_LOGIN_TIMEOUT_SECONDS,
        help="Seconds to wait for the first manual Dice login",
    )
    parser.add_argument(
        "--max-jobs-per-page",
        type=int,
        default=None,
        help="Optional cap on how many Easy Apply jobs to process on each results page",
    )
    parser.add_argument(
        "--bootstrap-login-only",
        action="store_true",
        help="Wait for a successful Dice login in the persistent browser profile, then exit without scanning jobs",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.dry_run and args.stop_before_submit:
        print("--dry-run and --stop-before-submit cannot be used together.")
        sys.exit(1)
    try:
        asyncio.run(
            run(
                url=args.url,
                max_pages=args.max_pages,
                dry_run=args.dry_run,
                stop_before_submit=args.stop_before_submit,
                profile_dir=Path(args.profile_dir),
                login_timeout=args.login_timeout,
                max_jobs_per_page=args.max_jobs_per_page,
                bootstrap_login_only=args.bootstrap_login_only,
                resume_dir=Path(args.resume_dir),
                tailored_resume_dir=Path(args.tailored_resume_dir),
                enable_resume_tailoring=args.enable_resume_tailoring,
            )
        )
    except KeyboardInterrupt:
        print("\nStopped by user.")
        sys.exit(1)


if __name__ == "__main__":
    main()
