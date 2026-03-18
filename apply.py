#!/usr/bin/env python3
"""
Monster Quick Apply automation script.

HOW TO USE
----------
1. FIRST, start Chrome with remote-debugging enabled.
   Close all Chrome windows, then run in PowerShell:

       & "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" `
           --remote-debugging-port=9222 `
           --user-data-dir="$env:LOCALAPPDATA\\Google\\Chrome\\User Data" `
           --profile-directory="Default"

   (You only need to do this once per session; leave that Chrome window open.)

2. Log in to Monster in that Chrome window if not already signed in.

3. Then run this script:

       python apply.py                          # apply with default search URL
       python apply.py --dry-run               # preview without submitting anything
       python apply.py --max-pages 3           # only scan first 3 pages
       python apply.py --url "https://www.monster.com/jobs/search?q=java+developer&where=United+States"

Applied jobs are tracked in applied_jobs.json so they are never applied to twice.
"""

import argparse
import asyncio
import json
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

# ── Configuration ──────────────────────────────────────────────────────────────

DEFAULT_SEARCH_URL = (
    "https://www.monster.com/jobs/search?q=java+developer"
    "&where=United+States&page=1&so=m.h.s"
)

MAX_PAGES = 10

APPLIED_LOG_FILE = Path(__file__).with_name("applied_jobs.json")

CHROME_CANDIDATES = [
    Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
    Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
    Path.home() / "AppData/Local/Google/Chrome/Application/chrome.exe",
]
CHROME_USER_DATA_DIR = Path.home() / "AppData/Local/Google/Chrome/User Data"

# Human-like random delays (seconds)
DELAY_BETWEEN_CARDS = (1.5, 3.0)
DELAY_AFTER_CLICK   = (0.7, 1.5)
DELAY_PAGE_LOAD     = (2.5, 4.5)
DELAY_MODAL_STEP    = (0.6, 1.2)

# ── Persistence ────────────────────────────────────────────────────────────────

def load_applied_jobs() -> dict:
    if APPLIED_LOG_FILE.exists():
        try:
            return json.loads(APPLIED_LOG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_applied_jobs(applied: dict) -> None:
    APPLIED_LOG_FILE.write_text(
        json.dumps(applied, indent=2, ensure_ascii=False), encoding="utf-8"
    )

# ── Chrome launch helpers ──────────────────────────────────────────────────────

def find_chrome() -> Optional[Path]:
    for p in CHROME_CANDIDATES:
        if p.exists():
            return p
    return None


def is_chrome_running() -> bool:
    """Return True if any chrome.exe process is running."""
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return "chrome.exe" in out
    except Exception:
        return False


def list_chrome_profiles() -> list[tuple[str, str]]:
    """Return list of (profile_dir_name, email) tuples found in Chrome user data."""
    results = []
    base = CHROME_USER_DATA_DIR
    if not base.exists():
        return results
    import json as _json
    for entry in sorted(base.iterdir()):
        if not re.match(r'^(Default|Profile \d+)$', entry.name):
            continue
        prefs = entry / "Preferences"
        if not prefs.exists():
            continue
        try:
            data = _json.loads(prefs.read_text(encoding="utf-8", errors="ignore"))
            accounts = data.get("account_info", [])
            email = accounts[0].get("email", "(not signed in)") if accounts else "(not signed in)"
        except Exception:
            email = "(unknown)"
        results.append((entry.name, email))
    return results


async def kill_chrome_if_running() -> None:
    """Force-close all chrome.exe processes if running, then clean up lock files."""
    if not is_chrome_running():
        return
    print(
        "Chrome is running in the background. "
        "Closing all chrome.exe processes so we can launch with your profile..."
    )
    subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], capture_output=True)
    await asyncio.sleep(2)
    if is_chrome_running():
        raise RuntimeError(
            "Could not close background Chrome processes.\n"
            "Please open Task Manager, end all chrome.exe processes, then run the script again."
        )
    print("Chrome closed.")
    # Remove singleton lock files so Chrome starts cleanly
    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lock = CHROME_USER_DATA_DIR / lock_name
        try:
            lock.unlink(missing_ok=True)
        except Exception:
            pass


async def launch_browser_context(playwright, profile_dir: str = "Default"):
    """
    Launch Chrome with Playwright's persistent context using the real user profile.
    Returns (context, page).
    Playwright controls the launch via a pipe — no port 9222 needed.
    """
    chrome = find_chrome()
    if chrome is None:
        raise RuntimeError(
            "Google Chrome not found. Please install Chrome or adjust CHROME_CANDIDATES."
        )

    await kill_chrome_if_running()

    profile_path = CHROME_USER_DATA_DIR / profile_dir
    print(f"Launching Chrome with profile: {profile_dir} ({profile_path})")

    context = await playwright.chromium.launch_persistent_context(
        user_data_dir=str(profile_path),
        executable_path=str(chrome),
        headless=False,
        args=[
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-blink-features=AutomationControlled",
        ],
        ignore_default_args=["--enable-automation"],
        no_viewport=True,
    )
    print("Chrome launched successfully.")
    return context
# ── Utility ────────────────────────────────────────────────────────────────────

def human_delay(lo: float, hi: float) -> None:
    time.sleep(random.uniform(lo, hi))


def build_page_url(base_url: str, page_num: int) -> str:
    if re.search(r"[?&]page=\d+", base_url):
        return re.sub(r"(page=)\d+", rf"\g<1>{page_num}", base_url)
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}page={page_num}"


async def wait_for(page, selector: str, timeout: int = 10_000):
    """Return first matching element or None."""
    try:
        await page.wait_for_selector(selector, timeout=timeout)
        return await page.query_selector(selector)
    except Exception:
        return None

# ── Modal handling ─────────────────────────────────────────────────────────────

async def close_modal(page) -> None:
    """Dismiss any open dialog/modal."""
    for sel in [
        "[data-testid='modal-close-button']",
        "button[aria-label='Close']",
        "button[aria-label='close']",
        "[aria-label='Close dialog']",
        "button.close",
    ]:
        btn = await page.query_selector(sel)
        if btn:
            try:
                await btn.click()
            except Exception:
                pass
            await asyncio.sleep(0.4)
            return
    await page.keyboard.press("Escape")
    await asyncio.sleep(0.4)


async def handle_quick_apply_modal(page, job_title: str, dry_run: bool) -> bool:
    """
    Handle the Quick Apply modal after it opens.
    Returns True if application was (or would be, in dry-run) submitted.
    """
    # Wait for a dialog/modal to appear
    modal = await wait_for(
        page,
        (
            "[data-testid='quick-apply-modal'], "
            "[data-testid='apply-modal'], "
            "[role='dialog'], "
            "[class*='QuickApply'], "
            "[class*='Modal'][class*='apply' i], "
            "[class*='apply-modal' i]"
        ),
        timeout=10_000,
    )
    if modal is None:
        # Modal might still have opened under a different selector — give it a moment
        await asyncio.sleep(1.5)
        modal = await page.query_selector("[role='dialog']")

    if modal is None:
        print(f"    ! No application modal appeared for: {job_title}")
        return False

    # Walk through up to 6 steps (some modals have multiple pages)
    for step in range(6):
        await asyncio.sleep(random.uniform(*DELAY_MODAL_STEP))

        # --- Submit / finish button (try multiple labels) ---
        submit_btn = None
        for sel in [
            "button:has-text('Submit Application')",
            "button:has-text('Submit')",
            "button:has-text('Apply Now')",
            "button:has-text('Send Application')",
            "button[type='submit']",
            "[data-testid='submit-button']",
            "[data-testid='apply-button']",
        ]:
            submit_btn = await page.query_selector(sel)
            if submit_btn:
                break

        if submit_btn:
            if dry_run:
                print(f"    [DRY RUN] Would submit application for: {job_title}")
                await close_modal(page)
                return True
            await submit_btn.click()
            await asyncio.sleep(random.uniform(1.2, 2.0))
            print(f"    ✓ Applied: {job_title}")
            # Dismiss any post-submit confirmation
            await close_modal(page)
            return True

        # --- Next / Continue button ---
        next_btn = None
        for sel in [
            "button:has-text('Next')",
            "button:has-text('Continue')",
            "button:has-text('Proceed')",
        ]:
            next_btn = await page.query_selector(sel)
            if next_btn:
                break

        if next_btn:
            await next_btn.click()
            continue

        # Nothing recognisable — bail
        print(f"    ! Unrecognised modal state at step {step+1} for: {job_title}")
        await close_modal(page)
        return False

    print(f"    ! Exceeded max modal steps for: {job_title}")
    await close_modal(page)
    return False

# ── Page processing ────────────────────────────────────────────────────────────

async def process_page(page, applied: dict, dry_run: bool) -> tuple[int, int]:
    """
    Process one Monster results page.
    Returns (applied_this_page, skipped_this_page).
    """
    try:
        await page.wait_for_selector('[data-testid="JobCard"]', timeout=20_000)
    except Exception:
        print("  Timed out waiting for job cards — page may be empty or blocked.")
        return 0, 0

    cards = await page.query_selector_all('[data-testid="JobCard"]')
    if not cards:
        print("  No job cards found on this page.")
        return 0, 0

    print(f"  Found {len(cards)} job cards.")
    applied_count = 0
    skipped_count = 0

    for idx, card in enumerate(cards, start=1):
        # Extract job ID and title
        card_btn   = await card.query_selector('[data-testid="JobCardButton"]')
        title_el   = await card.query_selector('[data-testid="jobTitle"]')
        job_id     = (await card_btn.get_attribute("data-job-id")).strip() if card_btn else None
        job_title  = (await title_el.inner_text()).strip() if title_el else f"Job {idx}"

        # Skip if already applied
        if job_id and job_id in applied:
            print(f"  [{idx}] Already applied, skipping: {job_title}")
            skipped_count += 1
            continue

        # Skip if card shows "Applied" state
        card_text = await card.inner_text()
        if re.search(r"\bApplied\b", card_text, re.IGNORECASE):
            print(f"  [{idx}] Shows 'Applied' on card, skipping: {job_title}")
            if job_id:
                applied[job_id] = {"title": job_title, "applied_at": "pre-existing"}
                save_applied_jobs(applied)
            skipped_count += 1
            continue

        # Only proceed if Quick Apply button is present
        qa_btn = await card.query_selector('[data-testid="quick-apply-button"]')
        if qa_btn is None:
            print(f"  [{idx}] No Quick Apply button, skipping: {job_title}")
            skipped_count += 1
            continue

        print(f"  [{idx}] Quick Applying to: {job_title}")

        # Scroll card into view and click Quick Apply
        await card.scroll_into_view_if_needed()
        human_delay(*DELAY_AFTER_CLICK)

        try:
            await qa_btn.click()
        except Exception as e:
            print(f"    ! Could not click Quick Apply button: {e}")
            skipped_count += 1
            continue

        human_delay(*DELAY_AFTER_CLICK)

        # Handle the apply modal
        success = await handle_quick_apply_modal(page, job_title, dry_run)

        if success:
            applied_count += 1
            if job_id:
                applied[job_id] = {
                    "title": job_title,
                    "applied_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "dry_run": dry_run,
                }
                save_applied_jobs(applied)
        else:
            skipped_count += 1

        human_delay(*DELAY_BETWEEN_CARDS)

    return applied_count, skipped_count

# ── Main flow ──────────────────────────────────────────────────────────────────

async def run(search_url: str, max_pages: int, dry_run: bool, chrome_profile: str = "Default") -> None:
    from playwright.async_api import async_playwright

    applied = load_applied_jobs()
    print(f"Loaded {len(applied)} previously applied jobs from {APPLIED_LOG_FILE.name}")
    if dry_run:
        print("[DRY RUN] No actual applications will be submitted.\n")

    # Show available profiles once so user knows their options
    profiles = list_chrome_profiles()
    if profiles:
        chosen_email = next((e for p, e in profiles if p == chrome_profile), "(unknown)")
        print(f"Chrome profile : {chrome_profile}  ({chosen_email})")
        if chosen_email == "(unknown)" or "not signed in" in chosen_email:
            print("Available profiles (use --chrome-profile to switch):")
            for p, e in profiles:
                marker = " <-- current" if p == chrome_profile else ""
                print(f"  {p:12s}  {e}{marker}")

    async with async_playwright() as pw:
        context = await launch_browser_context(pw, chrome_profile)
        try:
            if context.pages:
                page = context.pages[0]
                print(f"Using existing tab: {page.url}")
            else:
                page = await context.new_page()

            total_applied = 0
            print("\nBrowser ready. Starting to scan Monster job pages...")

            for page_num in range(1, max_pages + 1):
                url = build_page_url(search_url, page_num)
                print(f"\n{'='*60}")
                print(f"Page {page_num}: {url}")
                print("=" * 60)

                print("  Navigating...")
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                except Exception as e:
                    print(f"  Navigation error: {e}")
                    break

                print(f"  Loaded: {page.url}")
                human_delay(*DELAY_PAGE_LOAD)

                # Stop if redirected to login
                if "login" in page.url or "signin" in page.url:
                    print(
                        "  Redirected to login page. Please log in to Monster in the\n"
                        "  Chrome window and re-run the script."
                    )
                    break

                # Stop if no-results page
                no_results = await page.query_selector(
                    '[data-testid="no-results"], [class*="no-results" i]'
                )
                if no_results:
                    print("  No more results — stopping.")
                    break

                n_applied, n_skipped = await process_page(page, applied, dry_run)
                total_applied += n_applied
                print(
                    f"\n  Page {page_num} summary: "
                    f"applied={n_applied}, skipped/no-quick-apply={n_skipped}"
                )

                if n_applied + n_skipped == 0:
                    print("  Page returned nothing — stopping.")
                    break

            print(f"\n{'='*60}")
            print(
                f"Session complete. "
                f"New applications this run: {total_applied}"
                + (" (DRY RUN — nothing was actually submitted)" if dry_run else "")
            )
            print("=" * 60)

        finally:
            # Leave Chrome open — the user may still be using it
            pass


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Monster Quick Apply automation — applies to all matching jobs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_SEARCH_URL,
        help="Monster search URL to use (default: java developer / United States)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=MAX_PAGES,
        help=f"Maximum result pages to scan (default: {MAX_PAGES})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview mode: walks through jobs but never clicks Submit",
    )
    parser.add_argument(
        "--chrome-profile",
        default="Profile 7",
        metavar="PROFILE",
        help=(
            "Chrome profile directory name to use, e.g. 'Profile 1'. "
            "Run with --list-profiles to see all options. Default: 'Default'"
        ),
    )
    parser.add_argument(
        "--list-profiles",
        action="store_true",
        help="List available Chrome profiles with their emails and exit",
    )
    args = parser.parse_args()

    if args.list_profiles:
        profiles = list_chrome_profiles()
        if not profiles:
            print("No Chrome profiles found.")
        else:
            print("Available Chrome profiles:")
            for p, e in profiles:
                print(f"  --chrome-profile \"{p}\"   ({e})")
        sys.exit(0)

    asyncio.run(run(args.url, args.max_pages, args.dry_run, args.chrome_profile))


if __name__ == "__main__":
    main()
