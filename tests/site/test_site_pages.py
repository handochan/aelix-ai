"""What the published pages link to, load and offer for download.

``site/`` goes to GitHub Pages as it is, on every push to ``main`` that touches it. A
picture that was renamed or a download with a wrong file name breaks nothing here and is
first seen by a reader. So this file follows every address that a page names: into ``site/``
on disk, and for the Studio installers (#965) against the exact names that the Studio
release is built to have.

No test here uses the network. ``scripts/check_site_links.py`` asks the outside links, by
hand, once the release they name is public. Its offline parts are tested at the end.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import urllib.error
from email.message import Message
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SITE = REPO_ROOT / "site"
SCRIPT = REPO_ROOT / "scripts" / "check_site_links.py"

#: Every published page, by its path in ``site/``.
PAGES = {
    path.relative_to(SITE).as_posix(): path.read_text(encoding="utf-8")
    for path in sorted(SITE.rglob("*.html"))
}
STUDIO = PAGES["studio/index.html"]


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_site_links", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


script = _load_script()


# --------------------------------------------------------------------------
# inside site/
# --------------------------------------------------------------------------


@pytest.mark.parametrize("page", sorted(PAGES))
def test_every_link_into_the_site_leads_to_a_file_and_a_place_in_it(page: str) -> None:
    inside = [url for url in script.links(SITE / page) if url.startswith(script.HOME)]
    assert len(inside) >= 4, f"the probe found only {inside}"
    for url in inside:
        path, _, place = url.removeprefix(script.HOME).partition("#")
        file = SITE / path
        file = file / "index.html" if file.is_dir() else file
        assert file.is_file(), f"{page} names {url}, and site/ has no such file"
        assert not place or f'id="{place}"' in file.read_text(encoding="utf-8"), (
            f"{page} names {url}, and nothing there carries that id"
        )


@pytest.mark.parametrize("page", sorted(PAGES))
def test_a_page_gives_its_own_address(page: str) -> None:
    """Copying a page keeps its canonical address, and a search engine then drops the copy."""

    own = re.escape(script.address(SITE / page))
    assert re.search(rf'<link rel="canonical" href="{own}">', PAGES[page])
    assert re.search(rf'<meta property="og:url" content="{own}">', PAGES[page])


@pytest.mark.parametrize("page", sorted(PAGES))
def test_a_page_loads_nothing_from_another_host(page: str) -> None:
    """The pages say that Aelix has no telemetry. They ask no other host for anything themselves."""

    loaded = re.findall(r'<(?:img|script|iframe)\b[^>]*\bsrc="([^"]+)"', PAGES[page])
    loaded += re.findall(r'\bsrcset="([^"]+)"', PAGES[page])
    loaded += re.findall(r'<link rel="(?:stylesheet|icon)"[^>]*\bhref="([^"]+)"', PAGES[page])
    assert loaded, "the probe found nothing that the page loads"
    assert [url for url in loaded if "//" in url] == []
    assert "@import" not in (SITE / "style.css").read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# screenshots
# --------------------------------------------------------------------------

_PICTURE = re.compile(
    r'<picture>\s*<source media="\(prefers-color-scheme: dark\)" srcset="([^"]+)">\s*'
    r'<img src="([^"]+)" width="(\d+)" height="(\d+)"([^>]*)>\s*</picture>'
)
PICTURES = [
    pytest.param(page, *found, id=f"{page}:{found[1]}")
    for page, html in PAGES.items()
    for found in _PICTURE.findall(html)
]
#: A page with its pictures should still open quickly on a phone.
MAX_PICTURE_BYTES = 300_000


def _webp_size(path: Path) -> tuple[int, int]:
    """Width and height from the header of a lossy, a lossless or an extended WebP file."""

    data = path.read_bytes()
    assert (data[:4], data[8:12]) == (b"RIFF", b"WEBP"), f"{path.name} is not a WebP file"

    def number(start: int, end: int) -> int:
        return int.from_bytes(data[start:end], "little")

    if data[12:16] == b"VP8X":
        return number(24, 27) + 1, number(27, 30) + 1
    if data[12:16] == b"VP8L":
        return (number(21, 25) & 0x3FFF) + 1, (number(21, 25) >> 14 & 0x3FFF) + 1
    return number(26, 28) & 0x3FFF, number(28, 30) & 0x3FFF


def test_every_image_is_a_picture_with_both_schemes() -> None:
    """A lone ``<img>`` shows a light window on the dark page."""

    assert PICTURES
    for page, html in PAGES.items():
        assert html.count("<img") == len(_PICTURE.findall(html)), f"{page} has an image without a pair"


@pytest.mark.parametrize(("page", "dark", "light", "width", "height", "rest"), PICTURES)
def test_a_screenshot_is_one_window_in_two_schemes(
    page: str, dark: str, light: str, width: str, height: str, rest: str
) -> None:
    assert (dark.count("-dark."), light) == (1, dark.replace("-dark.", "-light."))
    files = [(SITE / page).parent / name for name in (dark, light)]
    size, other = (_webp_size(file) for file in files)
    assert size == other, f"{dark} is {size} and {light} is {other}: the page jumps with the scheme"
    # The attributes reserve the room before the file arrives, so they need its proportions.
    assert abs(size[0] / size[1] - int(width) / int(height)) < 0.005, f"{light} is {size}"
    assert size[0] >= int(width), f"{light} is only {size[0]} pixels wide"
    for file in files:
        assert file.stat().st_size <= MAX_PICTURE_BYTES, f"{file.name}: {file.stat().st_size:,} B"
    alt = re.search(r'\balt="([^"]*)"', rest)
    assert alt and len(alt.group(1)) > 40, f"{light} needs a text that says what it shows"


def test_no_picture_is_left_over() -> None:
    used = {
        (SITE / page).parent / name
        for page, html in PAGES.items()
        for dark, light, *_ in _PICTURE.findall(html)
        for name in (dark, light)
    }
    kept = {path for path in SITE.rglob("*") if path.suffix in {".webp", ".png", ".jpg", ".gif", ".avif"}}
    assert kept == used


# --------------------------------------------------------------------------
# the Studio installers
# --------------------------------------------------------------------------

#: The version the page offers. Moving it moves every link and the visible text with it.
STUDIO_VERSION = "0.1.0-beta.1"
#: The installers of a Studio release (``scripts/studio-preview/packaging/releaseReceipt.mjs``
#: in handochan/aelix-studio; the names are those of its release rehearsal of 2026-12-28).
INSTALLERS = ("mac-arm64.dmg", "mac-x64.dmg", "win-x64.exe", "linux-amd64.deb", "linux-arm64.deb")
RELEASES = "https://github.com/handochan/aelix-studio/releases"
GUIDES = "https://github.com/handochan/aelix-studio/blob/main/docs/guides/studio"


def _downloads() -> str:
    """The Download section, so that a note elsewhere on the page does not count."""

    found = re.search(r'<section class="wrap" id="download">.*?</section>', STUDIO, re.S)
    assert found, "the Studio page has no Download section"
    return found.group()


def test_the_studio_page_offers_each_installer_of_one_release() -> None:
    offered = re.findall(rf'href="({RELEASES}/download/[^"]+)"', STUDIO)
    assert offered == [
        f"{RELEASES}/download/v{STUDIO_VERSION}/aelix-studio-{STUDIO_VERSION}-{name}" for name in INSTALLERS
    ]
    assert f'href="{RELEASES}/tag/v{STUDIO_VERSION}"' in _downloads()
    assert set(re.findall(r"\b\d+\.\d+\.\d+-[a-z]+\.\d+\b", STUDIO)) == {STUDIO_VERSION}


def test_each_download_says_what_it_is_and_for_which_computer() -> None:
    """Five buttons that all read "Download .dmg" or so are one button to a screen reader."""

    rows = re.findall(
        r'<li>\s*<div class="for"><b>[^<]+</b> <span>[^<]+</span></div>\s*'
        r'<a class="btn" aria-label="([^"]+)" href="[^"]+(\.\w+)">([^<]+)</a>\s*</li>',
        _downloads(),
    )
    assert len(rows) == len(INSTALLERS), "a row has another shape than the others"
    assert len({label for label, _, _ in rows}) == len(rows), "two downloads have the same name"
    for label, suffix, visible in rows:
        assert visible == f"Download {suffix}"
        assert label.startswith(f"{visible} for "), f"{label!r} must start with what is on the button"


def test_the_unsigned_beta_says_so_at_the_downloads() -> None:
    """macOS and Windows stop an unsigned app. The reader learns that, and where the first
    start is explained, before the download and not from the warning."""

    section = _downloads()
    assert "not code-signed" in section
    for place in ("#3-check-the-file", "#4-install"):
        assert f'href="{GUIDES}/install.md{place}"' in section
    assert "Smart App Control" in section


# --------------------------------------------------------------------------
# scripts/check_site_links.py, without its network
# --------------------------------------------------------------------------


def test_the_script_reads_each_kind_of_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(script, "SITE", tmp_path)
    page = tmp_path / "studio" / "index.html"
    page.parent.mkdir()
    page.write_text(
        '<meta property="og:title" content="no address"><meta property="og:image" content="https://a.test/card.png">'
        '<link rel="icon" href="../favicon.svg"><source srcset="dark.webp"><img src="light.webp">'
        '<a href="https://b.test/x#y">x</a><a href="../">up</a><a href="#here">here</a><a href="https://b.test/x#y">x</a>',
        encoding="utf-8",
    )
    assert script.links(page) == [
        "https://a.test/card.png",
        f"{script.HOME}favicon.svg",
        f"{script.HOME}studio/dark.webp",
        f"{script.HOME}studio/light.webp",
        "https://b.test/x#y",
        script.HOME,
        f"{script.HOME}studio/#here",
    ]


def test_the_script_names_headings_as_github_does() -> None:
    markdown = (
        "# Known limitations\n## 4. Install\n### macOS\n## Working with the terminal `aelix`\n"
        "## Update\n```sh\n# not a heading\n```\n## Update\n## See [the guide](guide.md#top)\n#hashtag\n## 설치 안내\n"
    )
    assert script.anchors(markdown) == {
        "known-limitations", "4-install", "macos", "working-with-the-terminal-aelix",
        "update", "update-1", "see-the-guide", "설치-안내",
    }


def test_the_script_says_why_a_link_leads_nowhere() -> None:
    asked = []

    def answer(url: str, method: str) -> str:
        asked.append((method, url))
        if "gone" in url:
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        if "down" in url:
            raise urllib.error.URLError("refused")
        return "## Install\n"

    guide = "https://github.com/o/r/blob/main/docs/guide.md"
    assert script.problem(f"{guide}#install", answer) == ""
    assert script.problem(f"{guide}#update", answer) == "no heading #update"
    assert script.problem(guide, answer) == ""
    assert script.problem("https://a.test/gone.dmg", answer) == "HTTP 404"
    assert "refused" in script.problem("https://down.test/", answer)
    raw = "https://raw.githubusercontent.com/o/r/main/docs/guide.md"
    assert asked == [
        ("GET", raw),
        ("GET", raw),
        ("HEAD", guide),
        ("HEAD", "https://a.test/gone.dmg"),
        ("HEAD", "https://down.test/"),
    ]


def test_the_script_asks_a_busy_server_again_but_not_for_a_missing_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers: list[Exception | str] = []

    def fetch(url: str, method: str) -> str:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def http(code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError("https://a.test/", code, "", Message(), None)

    monkeypatch.setattr(script, "_fetch", fetch)
    monkeypatch.setattr(script.time, "sleep", lambda seconds: None)
    answers[:] = [http(503), TimeoutError(), "body"]
    assert script.ask("https://a.test/", "GET") == "body"
    answers[:] = [http(404), "never asked"]
    with pytest.raises(urllib.error.HTTPError):
        script.ask("https://a.test/", "GET")
    assert answers == ["never asked"]


def test_the_script_asks_the_outside_links_and_fails_when_one_does(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []

    def not_released(url: str) -> str:
        asked.append(url)
        return "HTTP 404" if "/releases/" in url else ""

    monkeypatch.setattr(script, "problem", not_released)
    assert script.main([]) == 1
    assert not [url for url in asked if url.startswith(script.HOME)]
    missing = [url for url in asked if "/releases/" in url]
    assert len(missing) > len(INSTALLERS)
    assert f"{len(missing)} broken" in capsys.readouterr().out

    asked.clear()
    monkeypatch.setattr(script, "problem", lambda url: asked.append(url) or "")
    assert script.main(["--published"]) == 0
    assert f"{script.HOME}studio/" in asked
