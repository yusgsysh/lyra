"""Cookie jar snapshot/merge helpers used for DAG chain isolation."""

from __future__ import annotations

import copy
from collections.abc import Iterable

import httpx
from http.cookiejar import Cookie, CookieJar


def cookie_list(cookies: httpx.Cookies) -> list[Cookie]:
    """Return independent copies of all cookies currently in a jar."""

    return [copy.deepcopy(cookie) for cookie in cookies.jar]


def empty_cookie_list() -> list[Cookie]:
    return []


def clone_cookies(cookies: httpx.Cookies) -> httpx.Cookies:
    return cookies_from_list(cookie_list(cookies))


def cookies_from_list(cookies: Iterable[Cookie]) -> httpx.Cookies:
    jar = CookieJar()
    for cookie in cookies:
        jar.set_cookie(copy.deepcopy(cookie))
    return httpx.Cookies(jar)


def merge_cookie_lists(sources: Iterable[Iterable[Cookie]]) -> list[Cookie]:
    """Merge cookie snapshots deterministically; later sources win conflicts."""

    jar = CookieJar()
    for source in sources:
        for cookie in source:
            jar.set_cookie(copy.deepcopy(cookie))
    return [copy.deepcopy(cookie) for cookie in jar]


def cookie_dict(cookies: httpx.Cookies) -> dict[str, str]:
    """Map cookie names to values (browser-style; last one wins)."""

    result: dict[str, str] = {}
    for cookie in cookies.jar:
        result[cookie.name] = cookie.value or ""
    return result
