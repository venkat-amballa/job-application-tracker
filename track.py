import json
import html
import os
import re
import smtplib
import sys
import time
from http.cookiejar import CookieJar
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from urllib.error import URLError, HTTPError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen


DICE_JOB_URL = "https://www.dice.com/jobs?filters.postedDate=ONE&filters.employmentType=CONTRACTS&q=java+developer"
MONSTER_JOB_URL = "https://www.monster.com/jobs/search?q=java+developer&where=United+States&page=1&recency=today&rd=100&so=m.h.lh"
ZIP_RECRUITER_JOB_URL_CONTRACT = "https://www.ziprecruiter.com/jobs-search?search=java+developer&location=United+States&radius=25&days=1&refine_by_employment=employment_type%3Acontract&refine_by_location_type=&refine_by_salary=&refine_by_salary_ceil=&refine_by_apply_type=&refine_by_experience_level=&lk=vQ02JyBuZnugQyXaM6xeMA"

JOB_SOURCES = {
    "Dice": DICE_JOB_URL,
    "ZipRecruiter (Contract)": ZIP_RECRUITER_JOB_URL_CONTRACT,
}

SEEN_JOBS_FILE = Path(__file__).with_name("seen_jobs.json")
STATUS_FILE = Path(__file__).with_name("job_status.json")
TOAST_LAUNCHER_DIR = Path(__file__).with_name(".toast-launchers")
REQUEST_EVERY_MINUTES = 15
MONSTER_MANUAL_HTML_FILE = Path(
    os.getenv(
        "MONSTER_MANUAL_HTML_FILE",
        str(Path(__file__).with_name("monster_live_page.html")),
    )
)

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
}

MONSTER_HEADERS = {
    **DEFAULT_HEADERS,
    "Referer": "https://www.monster.com/",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Upgrade-Insecure-Requests": "1",
}

ZIPRECRUITER_HEADERS = {
    **DEFAULT_HEADERS,
    "Referer": "https://www.ziprecruiter.com/",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Upgrade-Insecure-Requests": "1",
}

_cookie_jar = CookieJar()
_http_opener = build_opener(HTTPCookieProcessor(_cookie_jar))
BROWSER_FETCH_SOURCES = {"Monster", "ZipRecruiter (Contract)"}
MONSTER_PROFILE_DIR = Path(__file__).with_name(".monster-playwright-profile")
MONSTER_INTERACTIVE_TIMEOUT_SECONDS = int(
    os.getenv("MONSTER_INTERACTIVE_TIMEOUT_SECONDS", "300")
)
_monster_interactive_bootstrap_attempted = False

SYSTEM_BROWSER_CANDIDATES = [
    Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
    Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
    Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe"),
    Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
]


def find_system_browser() -> Path | None:
    for candidate in SYSTEM_BROWSER_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def load_seen_jobs() -> dict[str, str]:
    if not SEEN_JOBS_FILE.exists():
        return {}

    try:
        data = json.loads(SEEN_JOBS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    if isinstance(data, dict):
        return {
            str(job_name): str(job_link)
            for job_name, job_link in data.items()
            if isinstance(job_name, str)
        }

    # Backward compatibility for old list format that stored only IDs.
    if isinstance(data, list):
        return {str(item): "" for item in data}

    return {}


def save_seen_jobs(seen_jobs: dict[str, str]) -> None:
    sorted_jobs = {name: seen_jobs[name] for name in sorted(seen_jobs)}
    SEEN_JOBS_FILE.write_text(
        json.dumps(sorted_jobs, indent=2),
        encoding="utf-8",
    )


def save_status(status: dict[str, object]) -> None:
    STATUS_FILE.write_text(
        json.dumps(status, indent=2),
        encoding="utf-8",
    )


def load_previous_totals() -> dict[str, int]:
    if not STATUS_FILE.exists():
        return {}

    try:
        data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, dict):
        return {}

    previous_totals: dict[str, int] = {}
    for source_name, source_status in sources.items():
        if not isinstance(source_status, dict):
            continue
        total_results = source_status.get("total_results")
        if isinstance(total_results, int):
            previous_totals[str(source_name)] = total_results
    return previous_totals


def parse_total_results(html: str) -> int | None:
    json_count_patterns = [
        r'"totalListings"\s*:\s*(\d+)',
        r'"jobCount"\s*:\s*(\d+)',
    ]
    for pattern in json_count_patterns:
        match = re.search(pattern, html, re.IGNORECASE)
        if match:
            return int(match.group(1))

    # Matches text like "62 results (62 new)" or "62 results".
    match = re.search(r"\b([\d,]+)\s+(results|jobs)\b", html, re.IGNORECASE)
    if not match:
        return None

    return int(match.group(1).replace(",", ""))


def fetch_html(url: str, source_name: str) -> str:
    if source_name == "Monster" and os.getenv("MONSTER_SOURCE_MODE", "auto").lower() == "manual":
        return load_manual_monster_html()

    headers = DEFAULT_HEADERS.copy()
    if source_name == "ZipRecruiter (Contract)":
        headers = ZIPRECRUITER_HEADERS.copy()
    elif source_name == "Monster":
        headers = MONSTER_HEADERS.copy()

    cookie_header = get_cookie_header(source_name)
    if cookie_header:
        headers["Cookie"] = cookie_header

    # Warm up ZipRecruiter session cookies first; their search page can reject cold requests.
    if source_name == "ZipRecruiter (Contract)":
        warmup_request = Request("https://www.ziprecruiter.com/", headers=ZIPRECRUITER_HEADERS)
        try:
            with _http_opener.open(warmup_request, timeout=30) as response:
                response.read(256)
        except (HTTPError, URLError, TimeoutError, OSError):
            # Continue with search request even if warmup fails.
            pass

    request = Request(
        url,
        headers=headers,
    )
    try:
        with _http_opener.open(request, timeout=30) as response:
            return response.read().decode("utf-8", errors="ignore")
    except HTTPError as exc:
        if source_name in BROWSER_FETCH_SOURCES and exc.code in {403, 429}:
            print(f"Direct request blocked for {source_name} ({exc.code}); trying browser fetch...")
            return fetch_html_with_browser(url, source_name)
        raise
    except (URLError, TimeoutError, OSError):
        if source_name in BROWSER_FETCH_SOURCES:
            print(f"Direct request failed for {source_name}; trying browser fetch...")
            return fetch_html_with_browser(url, source_name)
        raise


def load_manual_monster_html() -> str:
    if not MONSTER_MANUAL_HTML_FILE.exists():
        raise RuntimeError(
            f"Monster manual HTML file not found: {MONSTER_MANUAL_HTML_FILE}. "
            "Save the Monster search results page as HTML and point MONSTER_MANUAL_HTML_FILE to it."
        )

    try:
        return MONSTER_MANUAL_HTML_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(
            f"Could not read Monster manual HTML file: {MONSTER_MANUAL_HTML_FILE}"
        ) from exc


def fetch_html_with_browser(url: str, source_name: str) -> str:
    try:
        from playwright._impl._errors import TargetClosedError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError(
            f"Browser fetch requested for {source_name}, but Playwright is unavailable: {exc}"
        ) from exc

    if source_name == "Monster":
        return fetch_monster_html_with_browser(
            url,
            sync_playwright,
            PlaywrightTimeoutError,
            TargetClosedError,
        )

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                **get_browser_launch_options(headless=True)
            )
            context = browser.new_context(
                user_agent=DEFAULT_HEADERS["User-Agent"],
                locale="en-US",
            )

            add_browser_cookies(context, source_name)
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            html_content = page.content()
            context.close()
            browser.close()
            return html_content
    except PlaywrightTimeoutError as exc:
        raise RuntimeError(f"Browser fetch timed out for {source_name}: {exc}") from exc


def fetch_monster_html_with_browser(
    url: str,
    sync_playwright: object,
    timeout_error_type: type[Exception],
    target_closed_error_type: type[Exception],
) -> str:
    global _monster_interactive_bootstrap_attempted

    with sync_playwright() as playwright:
        html_content = fetch_monster_html_with_context(playwright, url, headless=True)
        if not is_monster_challenge_html(html_content):
            return html_content

        if _monster_interactive_bootstrap_attempted:
            raise RuntimeError(get_monster_manual_mode_message())

        _monster_interactive_bootstrap_attempted = True
        print(
            "Monster challenge detected. Opening a browser window. Complete the captcha/login there; "
            "the saved browser profile will be reused on later checks."
        )

        try:
            html_content = fetch_monster_html_with_context(
                playwright,
                url,
                headless=False,
                interactive_timeout_seconds=MONSTER_INTERACTIVE_TIMEOUT_SECONDS,
            )
        except timeout_error_type as exc:
            raise RuntimeError(
                "Timed out waiting for Monster challenge completion in the interactive browser window."
            ) from exc
        except target_closed_error_type as exc:
            raise RuntimeError(
                "Monster bootstrap browser window was closed before the challenge finished."
            ) from exc

        if is_monster_challenge_html(html_content):
            raise RuntimeError(get_monster_manual_mode_message())

        return html_content


def fetch_monster_html_with_context(
    playwright: object,
    url: str,
    *,
    headless: bool,
    interactive_timeout_seconds: int | None = None,
) -> str:
    launch_options = get_monster_browser_launch_options(headless=headless)
    context = playwright.chromium.launch_persistent_context(
        str(MONSTER_PROFILE_DIR),
        user_agent=DEFAULT_HEADERS["User-Agent"],
        locale="en-US",
        viewport={"width": 1440, "height": 960},
        ignore_https_errors=True,
        **launch_options,
    )
    try:
        add_browser_cookies(context, "Monster")
        add_stealth_script(context)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)

        if interactive_timeout_seconds is not None:
            deadline = time.time() + interactive_timeout_seconds
            while time.time() < deadline:
                if page.is_closed():
                    raise RuntimeError("Monster bootstrap browser page was closed.")
                html_content = page.content()
                if not is_monster_challenge_html(html_content) and "/job-openings/" in html_content:
                    return html_content
                page.wait_for_timeout(2000)
            return page.content()

        return page.content()
    finally:
        context.close()


def is_monster_challenge_html(html_content: str) -> bool:
    lowered = html_content.lower()
    return "captcha-delivery.com" in lowered or "geo.captcha-delivery.com" in lowered


def get_monster_manual_mode_message() -> str:
    return (
        "Monster is blocking automated access. Use manual mode instead: save the Monster results page "
        f"as HTML and set MONSTER_SOURCE_MODE=manual and MONSTER_MANUAL_HTML_FILE={MONSTER_MANUAL_HTML_FILE}."
    )


def get_monster_browser_launch_options(*, headless: bool) -> dict[str, object]:
    options = get_browser_launch_options(headless=headless)
    options["args"] = [
        *options.get("args", []),
        "--start-maximized",
    ]
    return options


def get_browser_launch_options(*, headless: bool) -> dict[str, object]:
    options: dict[str, object] = {
        "headless": headless,
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--disable-features=IsolateOrigins,site-per-process",
        ],
    }
    system_browser = find_system_browser()
    if system_browser is not None:
        options["executable_path"] = str(system_browser)
    return options


def add_stealth_script(context: object) -> None:
    context.add_init_script(
        """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'platform', { get: () => 'Win32' });
Object.defineProperty(navigator, 'vendor', { get: () => 'Google Inc.' });
Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
Object.defineProperty(navigator, 'plugins', {
  get: () => [1, 2, 3, 4, 5],
});
window.chrome = window.chrome || { runtime: {} };
"""
    )


def get_cookie_header(source_name: str) -> str | None:
    if source_name == "Monster":
        cookie_header = os.getenv("MONSTER_COOKIE_HEADER", "").strip()
        if cookie_header:
            return cookie_header

        datadome_cookie = os.getenv("MONSTER_DATADOME", "").strip()
        if datadome_cookie:
            return f"datadome={datadome_cookie}"

    return None


def add_browser_cookies(context: object, source_name: str) -> None:
    if source_name != "Monster":
        return

    cookie_header = os.getenv("MONSTER_COOKIE_HEADER", "").strip()
    cookies: list[dict[str, object]] = []

    if cookie_header:
        for raw_part in cookie_header.split(";"):
            if "=" not in raw_part:
                continue
            name, value = raw_part.split("=", 1)
            name = name.strip()
            value = value.strip()
            if not name:
                continue
            cookies.append(
                {
                    "name": name,
                    "value": value,
                    "domain": ".monster.com",
                    "path": "/",
                    "secure": True,
                }
            )

    if not cookies:
        datadome_cookie = os.getenv("MONSTER_DATADOME", "").strip()
        if datadome_cookie:
            cookies.append(
                {
                    "name": "datadome",
                    "value": datadome_cookie,
                    "domain": ".monster.com",
                    "path": "/",
                    "secure": True,
                }
            )

    if cookies:
        context.add_cookies(cookies)


def send_email_notification(subject: str, body: str) -> bool:
    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_username = os.getenv("SMTP_USERNAME")
    smtp_password = os.getenv("SMTP_PASSWORD")
    email_from = os.getenv("EMAIL_FROM", smtp_username or "")
    email_to = os.getenv("EMAIL_TO")

    if not (smtp_host and smtp_username and smtp_password and email_from and email_to):
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = email_from
    message["To"] = email_to
    message.set_content(body)

    with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as server:
        server.starttls()
        server.login(smtp_username, smtp_password)
        server.send_message(message)

    return True


def send_ntfy_notification(subject: str, body: str) -> bool:
    # Free option: set NTFY_TOPIC to something unique, e.g. "my-job-alerts-123".
    ntfy_topic = os.getenv("NTFY_TOPIC")
    if not ntfy_topic:
        return False

    ntfy_url = f"https://ntfy.sh/{ntfy_topic}"
    payload = body.encode("utf-8")
    request = Request(
        ntfy_url,
        data=payload,
        method="POST",
        headers={
            "Title": subject,
            "Priority": "high",
            "Content-Type": "text/plain; charset=utf-8",
        },
    )
    with urlopen(request, timeout=30):
        return True


def notify_new_jobs(new_jobs: dict[str, str]) -> None:
    if not new_jobs:
        return

    subject = f"Job Tracker: {len(new_jobs)} new job(s)"
    lines = ["New jobs found:", ""]
    for job_name in sorted(new_jobs):
        lines.append(f"- {job_name}")
        lines.append(f"  {new_jobs[job_name]}")
    body = "\n".join(lines)

    sent_via: list[str] = []
    try:
        if send_email_notification(subject, body):
            sent_via.append("email")
    except (OSError, smtplib.SMTPException) as exc:
        print(f"Email notification failed: {exc}")

    try:
        if send_ntfy_notification(subject, body):
            sent_via.append("ntfy")
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        print(f"ntfy notification failed: {exc}")

    if sent_via:
        print(f"Notification sent via: {', '.join(sent_via)}")
    else:
        print(
            "No notification channel configured. Set SMTP_* and EMAIL_* env vars "
            "for email, or set NTFY_TOPIC for free push notifications."
        )


def trim_text(text: str, max_length: int) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= max_length:
        return cleaned
    return cleaned[: max_length - 3].rstrip() + "..."


def is_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def cleanup_toast_launchers(limit: int = 50) -> None:
        if not TOAST_LAUNCHER_DIR.exists():
                return

        launcher_files = sorted(
                TOAST_LAUNCHER_DIR.glob("*.html"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
        )
        for old_file in launcher_files[limit:]:
                try:
                        old_file.unlink()
                except OSError:
                        pass


def create_toast_launcher(title: str, urls: list[str]) -> str | None:
        valid_urls: list[str] = []
        seen_urls: set[str] = set()
        for url in urls:
                if not is_http_url(url) or url in seen_urls:
                        continue
                seen_urls.add(url)
                valid_urls.append(url)

        if not valid_urls:
                return None

        TOAST_LAUNCHER_DIR.mkdir(exist_ok=True)
        cleanup_toast_launchers()

        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "jobs"
        launcher_file = TOAST_LAUNCHER_DIR / (
                f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{slug}.html"
        )
        launcher_title = html.escape(title)
        urls_json = json.dumps(valid_urls)
        links_markup = "\n".join(
                f'<li><a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">'
                f'{html.escape(url)}</a></li>'
                for url in valid_urls
        )
        launcher_html = f"""<!DOCTYPE html>
<html lang=\"en\">
<head>
    <meta charset=\"utf-8\">
    <title>{launcher_title}</title>
    <style>
        body {{ font-family: Segoe UI, sans-serif; margin: 2rem; background: #f7f9fc; color: #1f2937; }}
        main {{ max-width: 56rem; margin: 0 auto; background: white; border-radius: 12px; padding: 1.5rem; box-shadow: 0 10px 30px rgba(15, 23, 42, 0.08); }}
        h1 {{ margin-top: 0; font-size: 1.5rem; }}
        p {{ line-height: 1.5; }}
        button {{ background: #0f6cbd; color: white; border: 0; border-radius: 999px; padding: 0.75rem 1.25rem; font-size: 1rem; cursor: pointer; }}
        ul {{ padding-left: 1.25rem; }}
        li + li {{ margin-top: 0.5rem; }}
    </style>
</head>
<body>
    <main>
        <h1>{launcher_title}</h1>
        <p id=\"status\">Opening {len(valid_urls)} job link(s)...</p>
        <button id=\"open-all\" type=\"button\">Open all links again</button>
        <ul>
            {links_markup}
        </ul>
    </main>
    <script>
        const urls = {urls_json};

        function openAllLinks() {{
            let opened = 0;
            for (const url of urls) {{
                const tab = window.open(url, '_blank', 'noopener,noreferrer');
                if (tab) {{
                    opened += 1;
                }}
            }}

            const status = document.getElementById('status');
            if (opened === urls.length) {{
                status.textContent = `Opened ${{opened}} job link(s). You can close this tab.`;
            }} else {{
                status.textContent = `Attempted to open ${{urls.length}} job link(s). If the browser blocked some tabs, click the button above or use the list below.`;
            }}
        }}

        document.getElementById('open-all').addEventListener('click', openAllLinks);
        window.addEventListener('load', openAllLinks, {{ once: true }});
    </script>
</body>
</html>
"""

        launcher_file.write_text(launcher_html, encoding="utf-8")
        return launcher_file.as_uri()


def send_windows_toast_notification(title: str, body: str, click_target: str | None = None) -> bool:
    try:
        from win11toast import notify

        if click_target:
            notify(title=title, body=body, duration="long", on_click=click_target)
        else:
            notify(title=title, body=body, duration="long")
        return True
    except Exception as exc:
        print(f"Windows toast notification failed: {exc}")
        return False


def get_job_title(job_name: str) -> str:
    parts = job_name.split(" | ", 1)
    if len(parts) == 2:
        return parts[1]
    return job_name


def notify_count_increase(
    source_name: str,
    increase_count: int,
    new_jobs_for_source: dict[str, str],
) -> bool:
    title = trim_text(f"{source_name}: +{increase_count} new jobs", 60)
    lines = [f"Website: {trim_text(source_name, 35)}", f"Count increase: +{increase_count}"]
    click_target: str | None = None

    if new_jobs_for_source:
        first_job_name = sorted(new_jobs_for_source)[0]
        first_job_link = new_jobs_for_source[first_job_name]
        click_target = create_toast_launcher(
            f"{source_name} new jobs",
            sorted(new_jobs_for_source.values()),
        )
        lines.append(f"Job: {trim_text(get_job_title(first_job_name), 70)}")
        lines.append(f"Link: {trim_text(first_job_link, 90)}")
        if click_target:
            lines.append("Click this toast to open all new jobs")
        elif is_http_url(first_job_link):
            click_target = first_job_link
            lines.append("Click this toast to open the first new job")

        additional_count = len(new_jobs_for_source) - 1
        if additional_count > 0:
            lines.append(f"+{additional_count} more new jobs")
    else:
        lines.append("New jobs detected by count change")

    return send_windows_toast_notification(
        title,
        "\n".join(lines),
        click_target=click_target,
    )


def normalize_job_title(text: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", text)
    unescaped = html.unescape(without_tags)
    return re.sub(r"\s+", " ", unescaped).strip()


def parse_dice_jobs(html_content: str, source_url: str) -> dict[str, str]:
    jobs_by_url: dict[str, str] = {}
    matches = re.finditer(
        r'<a[^>]+href=["\']([^"\']*(?:/job-detail/)[^"\']+)["\'][^>]*>(.*?)</a>',
        html_content,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for match in matches:
        href = urljoin(source_url, match.group(1))
        title = normalize_job_title(match.group(2))
        if not title or title.lower() == "apply now":
            continue

        current_title = jobs_by_url.get(href)
        if current_title is None or len(title) > len(current_title):
            jobs_by_url[href] = title

    return {f"Dice | {title}": href for href, title in jobs_by_url.items()}


def parse_monster_jobs(html_content: str, source_url: str) -> dict[str, str]:
    jobs: dict[str, str] = {}

    # Monster frequently serves nested markup; URL slugs are more stable than inner text.
    href_matches = re.findall(
        r'href=["\'](//www\.monster\.com/job-openings/[^"\']+)["\']',
        html_content,
        flags=re.IGNORECASE,
    )
    for href in href_matches:
        if href.startswith("//"):
            href = "https:" + href

        full_url = urljoin(source_url, html.unescape(href))
        slug = Path(urlparse(full_url).path).name
        title_slug = slug.split("--", 1)[0].strip()
        if not title_slug:
            continue

        title = re.sub(r"-+", " ", title_slug).strip().title()
        jobs[f"Monster | {title}"] = full_url
    return jobs


def parse_ziprecruiter_jobs(html_content: str, source_url: str) -> dict[str, str]:
    jobs: dict[str, str] = {}

    # Structured payloads can appear in normal JSON or escaped JSON strings.
    paired_patterns = [
        r'"title":"(.*?)".*?"rawCanonicalZipJobPageUrl":"(.*?)"',
        r'\\"title\\":\\"(.*?)\\".*?\\"rawCanonicalZipJobPageUrl\\":\\"(.*?)\\"',
    ]
    for pattern in paired_patterns:
        json_matches = re.findall(pattern, html_content, flags=re.DOTALL)
        for raw_title, raw_path in json_matches:
            title = normalize_job_title(raw_title)
            path = raw_path.encode("utf-8").decode("unicode_escape")
            if not title or not path:
                continue
            jobs[f"ZipRecruiter (Contract) | {title}"] = urljoin(source_url, path)

    # If title-pairs are unavailable, fall back to canonical paths and derive title from slug.
    if not jobs:
        path_patterns = [
            r'"rawCanonicalZipJobPageUrl":"(.*?)"',
            r'\\"rawCanonicalZipJobPageUrl\\":\\"(.*?)\\"',
        ]
        for pattern in path_patterns:
            for raw_path in re.findall(pattern, html_content, flags=re.DOTALL):
                path = raw_path.encode("utf-8").decode("unicode_escape")
                if not path:
                    continue

                title = "ZipRecruiter Job"
                title_match = re.search(r"/Job/([^/]+)/-in-", path)
                if title_match:
                    title = re.sub(r"-+", " ", title_match.group(1)).strip().title()

                jobs[f"ZipRecruiter (Contract) | {title}"] = urljoin(source_url, path)

    # Fallback for some page variants.
    if not jobs:
        ld_json_matches = re.findall(
            r'"title"\s*:\s*"(.*?)"\s*,\s*"url"\s*:\s*"(https://www\.ziprecruiter\.com/[^"\s]+)"',
            html_content,
            flags=re.DOTALL,
        )
        for raw_title, job_url in ld_json_matches:
            title = normalize_job_title(raw_title)
            if not title:
                continue
            jobs[f"ZipRecruiter (Contract) | {title}"] = job_url

    return jobs


def parse_jobs(html_content: str, source_url: str, source_name: str) -> dict[str, str]:
    if source_name == "Dice":
        return parse_dice_jobs(html_content, source_url)
    if source_name == "Monster":
        return parse_monster_jobs(html_content, source_url)
    if source_name == "ZipRecruiter (Contract)":
        return parse_ziprecruiter_jobs(html_content, source_url)
    return {}


def fetch_jobs_snapshot(url: str, source_name: str) -> tuple[dict[str, str], int | None]:
    html_content = fetch_html(url, source_name)
    parsed_jobs = parse_jobs(html_content, url, source_name)
    parsed_total = parse_total_results(html_content)
    if parsed_total is None and parsed_jobs:
        parsed_total = len(parsed_jobs)

    return (parsed_jobs, parsed_total)


def bootstrap_monster_session() -> None:
    print("Bootstrapping Monster browser session...")
    html_content = fetch_html_with_browser(MONSTER_JOB_URL, "Monster")
    jobs = parse_monster_jobs(html_content, MONSTER_JOB_URL)
    print(f"Monster bootstrap completed. Parsed {len(jobs)} jobs.")


def track_jobs() -> None:
    seen_jobs = load_seen_jobs()
    previous_totals = load_previous_totals()

    print(f"Loaded {len(seen_jobs)} seen jobs from {SEEN_JOBS_FILE.name}")

    if previous_totals:
        print(f"Loaded previous totals for {len(previous_totals)} source(s) from {STATUS_FILE.name}")

    while True:
        started_at = datetime.now()
        print(f"\n[{started_at.isoformat(timespec='seconds')}] Checking for new jobs...")

        current_jobs: dict[str, str] = {}
        count_increase_events: list[tuple[str, int, dict[str, str]]] = []
        run_status: dict[str, object] = {
            "checked_at": started_at.isoformat(timespec="seconds"),
            "sources": {},
            "new_jobs_count": 0,
            "total_seen_jobs": len(seen_jobs),
        }
        for source_name, source_url in JOB_SOURCES.items():
            try:
                source_jobs, current_total = fetch_jobs_snapshot(source_url, source_name)
                current_jobs.update(source_jobs)
                print(f"Fetched {len(source_jobs)} job names from {source_name}")
                source_status = {
                    "ok": True,
                    "url": source_url,
                    "fetched_jobs": len(source_jobs),
                    "total_results": current_total,
                    "error": None,
                }

                if current_total is None:
                    print(f"Could not parse total results from {source_name} page.")
                else:
                    print(f"{source_name} total results: {current_total}")

                    if source_name in previous_totals:
                        delta_from_previous = current_total - previous_totals[source_name]
                        if delta_from_previous == 0:
                            print(f"{source_name} total unchanged vs previous check.")
                        elif delta_from_previous > 0:
                            print(f"{source_name} total increased by {delta_from_previous} vs previous check.")
                            new_jobs_for_source = {
                                job_name: job_link
                                for job_name, job_link in source_jobs.items()
                                if job_name not in seen_jobs
                            }
                            count_increase_events.append(
                                (source_name, delta_from_previous, new_jobs_for_source)
                            )
                        else:
                            print(f"{source_name} total decreased by {abs(delta_from_previous)} vs previous check.")

                    previous_totals[source_name] = current_total
                run_status["sources"][source_name] = source_status
            except (HTTPError, URLError, TimeoutError, OSError, RuntimeError) as exc:
                print(f"Request failed for {source_name}: {exc}")
                run_status["sources"][source_name] = {
                    "ok": False,
                    "url": source_url,
                    "fetched_jobs": 0,
                    "total_results": None,
                    "error": str(exc),
                }

        new_jobs = {
            job_name: job_link
            for job_name, job_link in current_jobs.items()
            if job_name not in seen_jobs
        }

        if new_jobs:
            print(f"Found {len(new_jobs)} new jobs:")
            for job_name in sorted(new_jobs):
                print(f"  - {job_name}")
                # print(f"    Link: {new_jobs[job_name]}")
            notify_new_jobs(new_jobs)
        else:
            print("No new jobs found.")

        if count_increase_events:
            successful_toasts = 0
            for source_name, increase_count, new_jobs_for_source in count_increase_events:
                if notify_count_increase(source_name, increase_count, new_jobs_for_source):
                    successful_toasts += 1

            if successful_toasts:
                print(
                    f"Windows toast sent for {successful_toasts} count increase event(s)."
                )
            else:
                print("No Windows toast notifications were sent.")

        seen_jobs.update(current_jobs)
        run_status["new_jobs_count"] = len(new_jobs)
        run_status["total_seen_jobs"] = len(seen_jobs)
        save_seen_jobs(seen_jobs)
        save_status(run_status)
        print(f"Status updated in {STATUS_FILE.name}")

        next_run = started_at + timedelta(minutes=REQUEST_EVERY_MINUTES)
        sleep_seconds = max(0, int((next_run - datetime.now()).total_seconds()))
        print(f"Next check in {sleep_seconds} seconds.")
        time.sleep(sleep_seconds)


if __name__ == "__main__":
    try:
        if "--bootstrap-monster" in sys.argv:
            bootstrap_monster_session()
        else:
            track_jobs()
    except KeyboardInterrupt:
        print("\nStopped by user.")
    