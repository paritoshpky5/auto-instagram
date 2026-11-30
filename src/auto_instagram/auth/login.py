"""Headed manual login flow — opens a real browser window for the user to
log in (handling 2FA themselves), then saves storage_state JSON."""
from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import Error

from ..browser.factory import launch_context, save_storage_state
from ..config import AccountConfig
from ..publisher.profile import detect_own_handle
from ..utils.logging import get_logger
from .session import INSTAGRAM_URL, is_logged_in

log = get_logger(__name__)


async def run_login(account: AccountConfig, session_file: Path) -> None:
    """Open IG in a headed window and wait for the user to complete login,
    then persist the session to `session_file`.

    The user may hit 2FA, captchas, or "Save login info?" prompts. We
    detect login by polling `is_logged_in` every few seconds until it
    returns True or the user closes the window.
    """
    runtime = account.model_copy(update={"headless": False})

    async with launch_context(runtime, session_file=None) as context:
        page = await context.new_page()
        log.info(
            "A browser window opened. Log in to Instagram manually "
            "(complete 2FA if prompted). The session will be saved automatically "
            "once you reach the home feed."
        )
        await page.goto(INSTAGRAM_URL + "accounts/login/", wait_until="domcontentloaded")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + 600
        while loop.time() < deadline:
            if not context.pages:
                raise RuntimeError("Chrome was closed before the session was saved.")
            for active_page in context.pages:
                if not await is_logged_in(active_page):
                    continue
                try:
                    handle = await detect_own_handle(active_page)
                except Error:
                    continue
                if handle and handle.casefold() == account.handle.lstrip("@").casefold():
                    await save_storage_state(context, session_file)
                    log.info("Signed in as @%s. Session saved to %s", handle, session_file)
                    return
                if handle:
                    raise RuntimeError(
                        f"Chrome signed in as @{handle}. Use @{account.handle.lstrip('@')}, "
                        "or set the intended Instagram handle in the account YAML."
                    )
            await asyncio.sleep(1)

        raise TimeoutError("Login was not verified within 10 minutes. Check the account handle and try again.")
