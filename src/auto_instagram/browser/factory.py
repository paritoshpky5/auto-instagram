"""Open an isolated context in the installed Chrome browser."""
from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from playwright.async_api import BrowserContext, Error, async_playwright

from ..config import AccountConfig


@asynccontextmanager
async def launch_context(
    account: AccountConfig, session_file: Path | None
) -> AsyncIterator[BrowserContext]:
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(channel="chrome", headless=account.headless)
        except Error as error:
            raise RuntimeError("Couldn't open Google Chrome. Check that Chrome is installed and can launch.") from error
        try:
            context = await browser.new_context(
                locale=account.locale,
                timezone_id=account.timezone,
                viewport={"width": account.viewport.width, "height": account.viewport.height},
                storage_state=session_file if session_file and session_file.exists() else None,
            )
            try:
                yield context
            finally:
                await context.close()
        finally:
            await browser.close()


async def save_storage_state(context: BrowserContext, session_file: Path) -> None:
    state = await context.storage_state(indexed_db=True)
    session_file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=session_file.parent, suffix=".tmp", delete=False
    ) as temp:
        temporary = Path(temp.name)
        try:
            json.dump(state, temp)
            temp.close()
            os.replace(temporary, session_file)
        finally:
            temporary.unlink(missing_ok=True)
