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
from ..utils.logging import get_logger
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
log = get_logger(__name__)


class ShareUnconfirmedError(RuntimeError):
    """Share may have reached Instagram and needs manual verification before a retry."""


class ComposerError(RuntimeError):
    """The upload or caption step failed before Share was attempted."""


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
            log.debug("Verified the Chrome account.")
            if not dry_run and not force and post.caption:
                existing = await _duplicate_caption(context, handle, post.caption)
                if existing:
                    return PublishResult(ok=True, already_published=True, shortcode=shortcode_from_href(existing), url=existing)
            if post.location or post.user_tags:
                raise ValueError("This browser publisher supports media and captions. Remove location and user_tags before publishing.")
            try:
                upload = await _open_composer(page, post.type)
                await upload.set_input_files([str(media) for media in post.media])
                log.debug("Selected the file in the Instagram composer.")
                share = await _prepare_share(page, post)
            except Error as error:
                log.debug("Instagram browser step failed: %s", error.message.split("\n", 1)[0])
                await detect_challenge(page)
                raise ComposerError("Chrome didn't reach the caption and Share screen. Check the MP4 in Instagram's composer.") from error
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


def _control(page: Page | Locator, name: str) -> Locator:
    return page.get_by_role("button", name=name, exact=True).or_(page.get_by_text(name, exact=True))


async def _visible(locators: Locator) -> Locator | None:
    for candidate in await locators.all():
        if await candidate.is_visible() and await candidate.is_enabled():
            return candidate
    return None


async def _open_composer(page: Page, post_type: PostType) -> Locator:
    create_name = re.compile(r"^(?:Create|New post)(?:\s+(?:Create|New post))*$", re.I)
    sidebar_create = page.locator(
        'a[href="#"]:has([aria-label="New post" i]), '
        'a[href="#"]:has(svg title:text-is("New post")), '
        'a[href="#"]:has([aria-label="Create" i])'
    )
    create = page.get_by_role("link", name=create_name).or_(
        page.get_by_role("button", name=create_name)
    ).or_(sidebar_create)
    try:
        await create.first.wait_for(state="visible", timeout=8_000)
    except TimeoutError:
        await detect_challenge(page)
    create_button = await _visible(create)
    upload = page.get_by_role("dialog").locator(CREATE_FILE_INPUT).first
    if create_button is not None:
        log.debug("Found Instagram's Create control.")
        await _dismiss_notification_prompt(page)
        try:
            await create_button.click(timeout=7_000)
        except TimeoutError:
            if not await _dismiss_notification_prompt(page):
                raise
            await create_button.click(timeout=7_000)
        post_choice = _control(page, "Post")
        reel_choice = _control(page, "Reel")
        try:
            await upload.or_(reel_choice).or_(post_choice).first.wait_for(state="attached", timeout=4_000)
            if not await upload.count():
                choice = await _visible(reel_choice) if post_type == PostType.REEL else None
                choice = choice or await _visible(post_choice)
                if choice is not None:
                    log.debug("Found a post type in Instagram's Create menu.")
                    await choice.click()
            await upload.wait_for(state="attached", timeout=5_000)
            return upload
        except TimeoutError:
            log.debug("No composer file input appeared from Create.")
            await detect_challenge(page)

    log.debug("Trying Instagram's direct composer entry point.")
    await page.goto(CREATE_DIRECT_URL, wait_until="domcontentloaded")
    await detect_challenge(page)
    await upload.wait_for(state="attached", timeout=15_000)
    return upload


async def _dismiss_notification_prompt(page: Page) -> bool:
    prompt = page.get_by_role("dialog").filter(has=page.get_by_role("heading", name="Turn on Notifications", exact=True))
    dismiss = await _visible(prompt.get_by_role("button", name="Not Now", exact=True))
    if dismiss is None:
        return False
    await dismiss.click(timeout=5_000)
    return True


async def _prepare_share(page: Page, post: Post, *, timeout_ms: int = 120_000) -> Locator:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_ms / 1_000
    dialogs = page.get_by_role("dialog")
    caption_selector = ", ".join(CAPTION_TEXTAREA_ALTERNATIVES)
    advanced = 0
    while loop.time() < deadline:
        await detect_challenge(page)
        if await dialogs.get_by_text(UPLOAD_ERROR).first.is_visible():
            raise ComposerError("Instagram rejected the upload. Check the MP4 in Chrome.")
        share_control = _control(page, "Share")
        composer = dialogs.filter(has=share_control)
        share = await _visible(_control(composer, "Share"))
        caption_field = await _visible(composer.get_by_role("textbox", name=re.compile(r"^(Add|Write) a caption", re.I)).or_(composer.locator(caption_selector)))
        if share is not None and caption_field is not None:
            await caption_field.fill(post.caption)
            return share
        if post.type == PostType.REEL and await dialogs.get_by_text(REEL_NOTICE).first.is_visible():
            ok = await _visible(_control(dialogs, "OK"))
            if ok is not None:
                await ok.click()
                await asyncio.sleep(0.3)
                continue
        if advanced < 3:
            next_button = await _visible(_control(dialogs, "Next"))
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
    raise ComposerError("Instagram didn't reach the caption and Share screen. Check the MP4 in Chrome.")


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
