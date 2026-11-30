"""Prepare and publish media through the Instagram website in Chrome."""
from __future__ import annotations

import asyncio
import re
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, Error, Locator, Page, TimeoutError

from ..auth.session import (
    INSTAGRAM_HOSTS,
    INSTAGRAM_URL,
    ChallengeRequiredError,
    NotAuthenticatedError,
    detect_challenge,
    is_logged_in,
)
from ..browser.factory import launch_context
from ..config import AccountConfig
from ..content.models import Post, PostType
from .base import PublishResult
from .profile import (
    captions_match,
    detect_own_handle,
    fetch_post_caption,
    first_post_href,
    shortcode_from_href,
)
from .selectors import (
    CAPTION_TEXTAREA_ALTERNATIVES,
    CREATE_DIRECT_URL,
    CREATE_FILE_INPUT,
    POST_SHARED_TEXT_ALTERNATIVES,
)

UPLOAD_ERROR = re.compile(r"couldn.t (upload|share)|upload failed|file (isn.t|not) supported", re.I)
REEL_NOTICE = re.compile(r"(videos?|posts?).{0,80}(shared|posted).{0,24}(as (a )?reels?)", re.I)


class ShareUnconfirmedError(RuntimeError):
    """Share may have reached Instagram and needs manual verification before a retry."""


class PlaywrightWebPublisher:
    def __init__(self, account: AccountConfig, session_file: Path) -> None:
        self.account = account
        self.session_file = session_file

    async def _open_account(self, page: Page) -> str:
        await page.goto(INSTAGRAM_URL, wait_until="domcontentloaded")
        try:
            await page.locator('a[href="/direct/inbox/"]:visible, a[href="/reels/"]:visible').first.wait_for(
                timeout=12_000
            )
        except TimeoutError:
            await detect_challenge(page)
        await detect_challenge(page)
        if not await is_logged_in(page):
            raise NotAuthenticatedError("Run `auto-ig login` to sign in again.")
        handle = await detect_own_handle(page)
        expected = self.account.handle.lstrip("@")
        if not handle or handle.casefold() != expected.casefold():
            raise NotAuthenticatedError(
                f"Couldn't verify the signed-in account is @{expected}. Check the handle in the account YAML and sign in again."
            )
        return handle

    async def healthcheck(self) -> bool:
        if not self.session_file.exists():
            return False
        async with launch_context(self.account, self.session_file) as context:
            try:
                await self._open_account(await context.new_page())
            except (ChallengeRequiredError, NotAuthenticatedError):
                return False
        return True

    async def publish(
        self, post: Post, *, dry_run: bool = False, force: bool = False
    ) -> PublishResult:
        if not self.session_file.exists():
            raise NotAuthenticatedError("Run `auto-ig login` before publishing.")

        async with launch_context(self.account, self.session_file) as context:
            page = await context.new_page()
            handle = await self._open_account(page)
            if not dry_run and not force and post.caption:
                existing = await _duplicate_caption(context, handle, post.caption)
                if existing:
                    return PublishResult(ok=True, already_published=True, shortcode=shortcode_from_href(existing), url=existing)
            if post.location or post.user_tags:
                raise ValueError("This browser publisher supports media and captions. Remove location and user_tags before publishing.")
            try:
                upload = await _open_composer(page, post.type)
                await upload.set_input_files([str(media) for media in post.media])
                share = await _prepare_share(page, post)
            except Error:
                await detect_challenge(page)
                raise
            if dry_run:
                return PublishResult(ok=True, dry_run=True)

            await detect_challenge(page)
            try:
                await share.click(timeout=15_000)
                url = await _confirm_share(page)
            except (Error, ChallengeRequiredError, RuntimeError) as error:
                raise ShareUnconfirmedError(
                    "Share was attempted, but Instagram didn't confirm it. Check the Instagram profile before trying again."
                ) from error
            return PublishResult(ok=True, shortcode=shortcode_from_href(url), url=url)


async def _duplicate_caption(context: BrowserContext, handle: str, caption: str) -> str | None:
    page = await context.new_page()
    try:
        href = await first_post_href(page, handle, timeout_ms=5_000)
        await detect_challenge(page)
        shortcode = shortcode_from_href(href)
        if shortcode:
            recent_caption = await fetch_post_caption(page, shortcode)
            await detect_challenge(page)
            if not captions_match(recent_caption, caption):
                return None
            return INSTAGRAM_URL.rstrip("/") + urlsplit(href or "").path
        return None
    finally:
        await page.close()


def _control(page: Page, name: str) -> Locator:
    return page.get_by_role("button", name=name, exact=True).or_(page.get_by_text(name, exact=True))


async def _visible(locators: Locator) -> Locator | None:
    for candidate in await locators.all():
        if await candidate.is_visible() and await candidate.is_enabled():
            return candidate
    return None


async def _open_composer(page: Page, post_type: PostType) -> Locator:
    create = page.get_by_role("link", name=re.compile(r"^(Create|New post)$", re.I)).or_(
        page.get_by_role("button", name=re.compile(r"^(Create|New post)$", re.I))
    )
    create_button = await _visible(create)
    upload = page.locator(CREATE_FILE_INPUT).first
    if create_button is not None:
        await create_button.click()
        kind = "Reel" if post_type == PostType.REEL else "Post"
        try:
            await upload.or_(_control(page, kind)).first.wait_for(state="attached", timeout=4_000)
            choice = await _visible(_control(page, kind))
            if not await upload.count() and choice is not None:
                await choice.click()
            await upload.wait_for(state="attached", timeout=5_000)
            return upload
        except TimeoutError:
            await detect_challenge(page)

    await page.goto(CREATE_DIRECT_URL, wait_until="domcontentloaded")
    await detect_challenge(page)
    await upload.wait_for(state="attached", timeout=15_000)
    return upload


async def _prepare_share(page: Page, post: Post, *, timeout_ms: int = 120_000) -> Locator:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_ms / 1_000
    caption = page.locator(", ".join(CAPTION_TEXTAREA_ALTERNATIVES))
    advanced = 0
    while loop.time() < deadline:
        await detect_challenge(page)
        if await page.get_by_text(UPLOAD_ERROR).first.is_visible():
            raise RuntimeError("Instagram rejected the upload. Check the media format in Chrome.")
        share = await _visible(_control(page, "Share"))
        caption_field = await _visible(caption)
        if share is not None and caption_field is not None:
            await caption_field.fill(post.caption)
            return share
        if post.type == PostType.REEL and await page.get_by_text(REEL_NOTICE).first.is_visible():
            ok = await _visible(_control(page, "OK"))
            if ok is not None:
                await ok.click()
                await asyncio.sleep(0.3)
                continue
        if advanced < 3:
            next_button = await _visible(_control(page, "Next"))
            if next_button is not None:
                previous = await next_button.element_handle()
                await next_button.click()
                advanced += 1
                # Wait for the previous screen to leave before advancing again.
                if previous is not None:
                    with suppress(TimeoutError):
                        await previous.wait_for_element_state("hidden", timeout=3_000)
                continue
        await asyncio.sleep(0.4)
    raise TimeoutError("Instagram didn't reach the caption and Share screen. Check that the media opens in the web composer.")


async def _confirm_share(page: Page, *, timeout_ms: int = 180_000) -> str | None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_ms / 1_000
    while loop.time() < deadline:
        await detect_challenge(page)
        for message in POST_SHARED_TEXT_ALTERNATIVES:
            if not await page.get_by_text(message.rstrip("."), exact=False).first.is_visible():
                continue
            current = urlsplit(page.url)
            if current.hostname in INSTAGRAM_HOSTS and shortcode_from_href(current.path):
                return page.url
            dialog = page.get_by_role("dialog").filter(has_text=message.rstrip("."))
            link = await _visible(dialog.locator('a[href^="/p/"], a[href^="/reel/"]'))
            href = await link.get_attribute("href") if link is not None else None
            return INSTAGRAM_URL.rstrip("/") + href if href and shortcode_from_href(href) else None
        if await page.get_by_text(UPLOAD_ERROR).first.is_visible():
            raise RuntimeError("Instagram reported an error after Share.")
        await asyncio.sleep(0.5)
    raise TimeoutError("Instagram did not confirm Share.")
