"""Read the current page without navigating away from sign-in."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from playwright.async_api import Error, Page

INSTAGRAM_URL = "https://www.instagram.com/"
INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com"}
AUTH_PATHS = (
    "/challenge", "/checkpoint", "/accounts/login", "/accounts/suspended",
    "/accounts/onetap", "/accounts/two_factor", "/accounts/confirm",
)
AUTH_CHALLENGE = re.compile(
    r"confirm it.s you|verify (your identity|it.s you)|security code|two.factor authentication|"
    r"help us confirm|please wait a few minutes|you.re temporarily blocked",
    re.IGNORECASE,
)


class ChallengeRequiredError(RuntimeError):
    """Instagram requires login, verification, or a wait before proceeding."""


class NotAuthenticatedError(RuntimeError):
    """There is no usable session for this account."""


async def detect_challenge(page: Page) -> None:
    url = urlsplit(page.url)
    if url.hostname not in INSTAGRAM_HOSTS or url.path.startswith(AUTH_PATHS):
        raise ChallengeRequiredError(
            "Instagram is on a sign-in or verification page. Run `auto-ig login` and complete it in Chrome."
        )
    if await page.get_by_text(AUTH_CHALLENGE).first.is_visible():
        raise ChallengeRequiredError(
            "Instagram requested verification or temporarily limited this action. Check the account in Chrome."
        )


async def is_logged_in(page: Page) -> bool:
    """Require authenticated page navigation and this context's Instagram session."""
    if page.is_closed():
        return False
    try:
        await detect_challenge(page)
        links = page.locator('a[href="/direct/inbox/"]:visible, a[href="/reels/"]:visible')
        if not await links.count():
            return False
        cookies = await page.context.cookies(INSTAGRAM_URL)
        return any(cookie["name"] == "sessionid" and cookie["value"] for cookie in cookies)
    except (ChallengeRequiredError, Error):
        return False
