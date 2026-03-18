import asyncio
from playwright.async_api import async_playwright

PROFILE = r"C:\Users\mutya\AppData\Local\Google\Chrome\User Data\Profile 7"
CHROME  = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
URL     = "https://www.monster.com/jobs/search?q=java+developer&where=United+States&page=1"

import re as _re

async def main():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            user_data_dir=PROFILE,
            executable_path=CHROME,
            headless=False,
            args=["--no-first-run", "--no-default-browser-check"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        # Check login state
        await page.goto("https://www.monster.com", wait_until="domcontentloaded", timeout=15000)
        html = await page.content()
        signed_in = "sign-out" in html.lower() or "signout" in html.lower() or '"isLoggedIn":true' in html
        profile_link = await page.query_selector('[data-testid="profile-link"]')
        print(f"Logged in to Monster: {signed_in} | profile-link present: {profile_link is not None}")

        # Scan pages for quick-apply buttons
        total_qa = 0
        for pg in range(1, 4):
            url = _re.sub(r"page=\d+", f"page={pg}", URL)
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:
                await page.wait_for_selector('[data-testid="JobCard"]', timeout=12000)
            except Exception:
                print(f"Page {pg}: timed out waiting for cards")
                continue
            cards = await page.query_selector_all('[data-testid="JobCard"]')
            qa_btns = await page.query_selector_all('[data-testid="quick-apply-button"]')
            print(f"Page {pg}: {len(cards)} cards, {len(qa_btns)} quick-apply buttons")
            for qa in qa_btns:
                title_el = await (await qa.evaluate_handle("el => el.closest('article')")).query_selector('[data-testid="jobTitle"]')
                title = (await title_el.inner_text()).strip() if title_el else "(unknown)"
                print(f"  Quick Apply: {title}")
            total_qa += len(qa_btns)

        print(f"\nTotal quick-apply jobs found across 3 pages: {total_qa}")
        await ctx.close()

asyncio.run(main())
