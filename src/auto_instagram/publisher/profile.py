"""Read the signed-in account and public post details from Instagram's website."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.async_api import Page

_SHORTCODE_RE = re.compile(r"/(?:p|reel)/([^/?]+)/")
# Extracts the caption from IG's og:description:
#   '0 likes, 0 comments - handle on April 23, 2026: "CAPTION". '
_OG_CAPTION_RE = re.compile(r': "(.*)"\.?\s*$', re.DOTALL)


def shortcode_from_href(href: str | None) -> str | None:
    if not href:
        return None
    m = _SHORTCODE_RE.search(href)
    return m.group(1) if m else None


def normalize_caption(s: str | None) -> str:
    """Collapse whitespace + case-fold for comparison. Empty / None → ''."""
    if not s:
        return ""
    return re.sub(r"\s+", " ", s).strip().casefold()


def captions_match(a: str | None, b: str | None) -> bool:
    na, nb = normalize_caption(a), normalize_caption(b)
    return bool(na) and na == nb


def extract_caption_from_og(og: str | None) -> str | None:
    """IG's og:description is always `<stats> - <handle> on <date>: "<caption>".`.
    Pull out just the caption inside the quotes. Falls back to returning
    the whole string if the format ever changes.
    """
    if not og:
        return None
    m = _OG_CAPTION_RE.search(og)
    if m:
        # Unescape common entities the meta content may have
        return m.group(1).replace('\\"', '"')
    return og


async def detect_own_handle(page: Page) -> str | None:
    """Use the Profile navigation link in either the labeled or compact sidebar."""
    handle = await page.evaluate(
        r"""
        () => {
          const visible = a => a.getClientRects().length > 0;
          const username = a => new URL(a.href, location.href).pathname.match(/^\/([\w.]+)\/?$/)?.[1];
          const anchors = Array.from(document.querySelectorAll('a[href]')).filter(visible);
          const explicit = anchors.find(a => [a.textContent?.trim(), a.getAttribute('aria-label')]
            .some(label => label?.toLowerCase() === 'profile') && username(a));
          if (explicit) return username(explicit);
          const direct = anchors.find(a => new URL(a.href, location.href).pathname === '/direct/inbox/');
          for (let nav = direct?.parentElement; nav && nav !== document.body; nav = nav.parentElement) {
            if (nav.querySelector('main, [role="main"]')) break;
            const matches = new Set([...nav.querySelectorAll('a[href]')].filter(visible).flatMap(a => {
              const user = username(a);
              const name = (a.getAttribute('aria-label') || a.querySelector('img[alt]')?.alt || '').toLowerCase();
              return user && name === user.toLowerCase() + "'s profile picture" ? [user] : [];
            }));
            if (matches.size === 1) return [...matches][0];
            if (matches.size > 1) return null;
          }
          return null;
        }
        """
    )
    return handle if isinstance(handle, str) else None


async def first_post_href(page: Page, handle: str, *, timeout_ms: int = 15_000) -> str | None:
    """Navigate to /<handle>/ and return the href of the first post
    thumbnail, or None if the grid is empty or didn't render in time."""
    await page.goto(f"https://www.instagram.com/{handle}/", wait_until="domcontentloaded")
    grid_link = page.locator('a[href*="/p/"], a[href*="/reel/"]').first
    try:
        await grid_link.wait_for(state="visible", timeout=timeout_ms)
    except Exception:
        return None
    return await grid_link.get_attribute("href")


async def fetch_post_caption(page: Page, shortcode: str) -> str | None:
    """Navigate to /p/<shortcode>/ and pull the caption from og:description."""
    await page.goto(
        f"https://www.instagram.com/p/{shortcode}/",
        wait_until="domcontentloaded",
    )
    og = await page.evaluate(
        """
        () => {
          const m = document.querySelector('meta[property="og:description"]') ||
                    document.querySelector('meta[name="description"]');
          return m ? m.getAttribute('content') : null;
        }
        """
    )
    return extract_caption_from_og(og)
