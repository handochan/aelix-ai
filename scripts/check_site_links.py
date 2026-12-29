#!/usr/bin/env python3
"""Ask every outside link of the homepage whether it leads somewhere.

``site/`` is published as it is and the tests have no network, so a link to a file that is
not there passes every gate. The Studio page (#965) was written before the release it links
to. Run this when that release is public, before the page goes to ``main``:

    uv run --frozen python scripts/check_site_links.py

After the deploy, ``--published`` asks for the site's own pages, pictures and stylesheet too.

The pages are read from this checkout, and ``tests/site/test_site_pages.py`` checks what they
link to inside it. For a heading in a Markdown file on GitHub (``.../blob/main/guide.md#install``)
the file is searched for that heading, because GitHub answers 200 without it as well.

Exit 0 when every link leads somewhere, 1 when one does not. Standard library only.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urldefrag, urljoin

SITE = Path(__file__).resolve().parent.parent / "site"
#: Where Pages publishes ``site/``.
HOME = "https://handochan.github.io/aelix-ai/"

#: The attribute that holds an address, for each tag the pages use.
ADDRESS = {"a": "href", "link": "href", "img": "src", "script": "src", "source": "srcset"}
#: The ``<meta property=...>`` whose content is an address.
META = ("og:url", "og:image")

_GITHUB_MARKDOWN = re.compile(r"https://github\.com/([^/]+/[^/]+)/blob/(.+\.md)")


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        name = "content" if tag == "meta" and values.get("property") in META else ADDRESS.get(tag)
        value = values.get(name) if name else None
        if value:
            self.found.append(value)


def address(page: Path) -> str:
    """Where Pages serves *page*: ``site/studio/index.html`` is ``<HOME>studio/``."""

    return HOME + page.relative_to(SITE).as_posix().removesuffix("index.html")


def links(page: Path) -> list[str]:
    """Every address *page* names, made absolute, in page order and without repeats."""

    parser = _Links()
    parser.feed(page.read_text(encoding="utf-8"))
    return list(dict.fromkeys(urljoin(address(page), found) for found in parser.found))


def anchors(markdown: str) -> set[str]:
    """What GitHub lets a link name after the ``#``, for the headings of *markdown*."""

    seen: dict[str, int] = {}
    found = set()
    fenced = False
    for line in markdown.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        heading = re.match(r"#{1,6}\s+(.+?)\s*$", line)
        if fenced or not heading:
            continue
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading.group(1)).lower()
        slug = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        found.add(f"{slug}-{count}" if count else slug)
    return found


def _fetch(url: str, method: str) -> str:
    request = urllib.request.Request(url, method=method, headers={"User-Agent": "aelix-site-links"})
    # Leaving the block closes the connection, so an installer is not downloaded.
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8") if method == "GET" else ""


def ask(url: str, method: str) -> str:
    """The body for ``GET``, nothing for ``HEAD``. Raises when *url* does not answer, after
    two more tries if the server is busy or cannot be reached."""

    for pause in (2, 5):
        try:
            return _fetch(url, method)
        except urllib.error.HTTPError as error:
            if error.code != 429 and error.code < 500:
                raise
        except OSError:
            pass
        time.sleep(pause)
    return _fetch(url, method)


def problem(url: str, ask: Callable[[str, str], str] = ask) -> str:
    """Why *url* leads nowhere, or ``""``."""

    page, heading = urldefrag(url)
    markdown = _GITHUB_MARKDOWN.fullmatch(page)
    try:
        if not (heading and markdown):
            ask(page, "HEAD")
            return ""
        text = ask(f"https://raw.githubusercontent.com/{markdown[1]}/{markdown[2]}", "GET")
    except urllib.error.HTTPError as error:
        return f"HTTP {error.code}"
    except OSError as error:
        return f"no answer: {error}"
    return "" if heading in anchors(text) else f"no heading #{heading}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--published", action="store_true", help="ask for the site's own addresses too")
    args = parser.parse_args(argv)

    pages = sorted(SITE.rglob("*.html"))
    every = dict.fromkeys(url for page in pages for url in links(page))
    asked = [url for url in every if args.published or not url.startswith(HOME)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(zip(asked, pool.map(problem, asked), strict=True))
    for url, why in answers:
        print(f"{why or 'ok'}  {url}")
    broken = sum(1 for _, why in answers if why)
    print(f"{len(answers)} links on {len(pages)} pages, {broken} broken")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
