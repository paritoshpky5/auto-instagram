from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from playwright.async_api import BrowserContext, Page, Route

from auto_instagram.auth.login import run_login
from auto_instagram.auth.session import ChallengeRequiredError, detect_challenge, is_logged_in
from auto_instagram.browser.factory import launch_context
from auto_instagram.config import AccountConfig
from auto_instagram.content.models import Post, PostType
from auto_instagram.publisher.playwright_web import PlaywrightWebPublisher, ShareUnconfirmedError
from auto_instagram.publisher.profile import detect_own_handle

FEED = """
<nav><a href="/direct/inbox/">Messages</a>
<a href="/my.account/"><img alt="my.account's profile picture" src="data:,"></a></nav>
<main><a href="/another/"><img alt="another's profile picture" src="data:,"></a></main>
"""
LOGIN = """<button onclick="location.href='/accounts/two_factor/'">Sign in</button>"""
TWO_FACTOR = """<button onclick="document.cookie='sessionid=local-test-only; Path=/'; location.href='/'">Verify</button>"""
COMPOSER = """
<button onclick="fetch('/test-share', {method:'POST', body:'unrelated'})">Share</button>
<button onclick="fetch('/test-share', {method:'POST', body:'unrelated'})">Next</button>
<div role="dialog" id="create">
  <input type="file" accept="video/mp4" onchange="setup()">
</div>
<a href="/p/unrelated/">An existing feed post</a>
<script>
const dialog = document.querySelector('#create');
function setup() {
  dialog.innerHTML = '<p>Your video will be shared as a reel.</p><button onclick="crop()">OK</button>';
}
function crop() { dialog.innerHTML = '<button onclick="edit()">Next</button>'; }
function edit() { dialog.innerHTML = '<button onclick="caption()">Next</button>'; }
function caption() {
  dialog.innerHTML = '<div contenteditable="true" aria-label="Add a caption..."></div>'
    + '<button onclick="share()">Share</button>';
}
function share() {
  fetch('/test-share', {method:'POST', body:dialog.querySelector('[contenteditable]').innerText});
  if (window.rejectShare) {
    dialog.innerHTML = '<p>Couldn&#39;t share</p>';
  } else {
    dialog.innerHTML = '<p>Your reel has been shared.</p><a href="/reel/test123/">View reel</a>';
  }
}
</script>
"""
CREATE_MENU = """
<a href="#" onclick="document.querySelector('#menu').hidden = false">
  <svg width="24" height="24" role="img" aria-label="New post"><title>New post</title></svg>
</a>
<div id="menu" hidden><button onclick="location.href='/create/select/'">Post</button></div>
<div role="dialog" style="position:fixed;inset:0;background:white">
  <h2>Turn on Notifications</h2>
  <button onclick="fetch('/test-share', {method:'POST', body:'unrelated'})">Turn On</button>
  <button onclick="this.closest('[role=dialog]').remove()">Not Now</button>
</div>
"""


@pytest.fixture
def account() -> AccountConfig:
    return AccountConfig(handle="my.account", headless=True)


@pytest.mark.asyncio
async def test_manual_login_leaves_verification_page_open(account: AccountConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session = tmp_path / "session.json"
    # The app normally opens headed Chrome. The fixture supplies the same
    # real Chrome channel headlessly and routes the website to local HTML.
    @asynccontextmanager
    async def stub_context(_account: AccountConfig, session_file: Path | None) -> AsyncIterator[BrowserContext]:
        async with launch_context(account, session_file) as context:
            async def route(request: Route) -> None:
                url = request.request.url
                body = TWO_FACTOR if "/accounts/two_factor/" in url else LOGIN if "/accounts/login/" in url else FEED
                await request.fulfill(content_type="text/html", body=body)

            async def complete_login() -> None:
                page = await context.wait_for_event("page")
                await page.get_by_role("button", name="Sign in").click()
                await page.get_by_role("button", name="Verify").wait_for()
                await asyncio.sleep(1.2)
                assert not await is_logged_in(page)
                with pytest.raises(ChallengeRequiredError):
                    await detect_challenge(page)
                await page.get_by_role("button", name="Verify").click()

            await context.route("https://www.instagram.com/**", route)
            helper = asyncio.create_task(complete_login())
            try:
                yield context
            finally:
                await helper

    monkeypatch.setattr("auto_instagram.auth.login.launch_context", stub_context)
    await asyncio.wait_for(run_login(account, session), timeout=45)
    assert session.is_file()
    async with launch_context(account, session) as context:
        async def route_feed(route: Route) -> None:
            await route.fulfill(content_type="text/html", body=FEED)
        await context.route("https://www.instagram.com/**", route_feed)
        page: Page = await context.new_page()
        await page.goto("https://www.instagram.com/")
        assert await is_logged_in(page)
        assert await detect_own_handle(page) == "my.account"


@pytest.mark.asyncio
async def test_reel_dry_run_unicode_and_unconfirmed_share(account: AccountConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session = tmp_path / "session.json"
    session.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
    media = tmp_path / "reel.mp4"
    media.write_bytes(b"local upload fixture")
    post = Post(type=PostType.REEL, caption="चाँद निकला ✨\n#संगीत", media=[media], source_dir=tmp_path)
    submissions: list[str | None] = []
    reject = False

    @asynccontextmanager
    async def stub_context(_account: AccountConfig, session_file: Path | None) -> AsyncIterator[BrowserContext]:
        async with launch_context(account, session_file) as context:
            await context.add_cookies([{"name":"sessionid","value":"local-test-only","url":"https://www.instagram.com/"}])
            async def route(request: Route) -> None:
                url = request.request.url
                if url.endswith("/test-share"):
                    submissions.append(request.request.post_data)
                body = COMPOSER if "/create/select/" in url else FEED + CREATE_MENU
                if reject:
                    body += "<script>window.rejectShare = true</script>"
                await request.fulfill(content_type="text/html", body=body)
            await context.route("https://www.instagram.com/**", route)
            yield context

    monkeypatch.setattr("auto_instagram.publisher.playwright_web.launch_context", stub_context)
    publisher = PlaywrightWebPublisher(account, session)
    dry_run = await publisher.publish(post, dry_run=True)
    assert dry_run.dry_run
    assert submissions == []
    posted = await publisher.publish(post, force=True)
    assert posted.url == "https://www.instagram.com/reel/test123/"
    assert submissions == [post.caption]
    reject = True
    with pytest.raises(ShareUnconfirmedError):
        await publisher.publish(post, force=True)
    assert submissions == [post.caption, post.caption]
