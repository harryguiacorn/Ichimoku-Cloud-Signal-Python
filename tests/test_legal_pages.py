"""The terms and privacy pages exist, link to each other, and every hand-written page links to them."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEGAL = ["terms.html", "privacy.html"]
PAGES = [
    "index.html",
    "404.html",
    "screener.html",
    "breadth.html",
    "status.html",
    "account/index.html",
    "account/reset.html",
    *sorted(str(path.relative_to(ROOT)) for path in (ROOT / "lab").glob("*.html")),
]


def ids(html: str) -> set[str]:
    return set(re.findall(r'\bid="([^"]+)"', html))


def test_every_page_links_to_terms_and_privacy():
    for page in PAGES:
        html = (ROOT / page).read_text(encoding="utf-8")
        prefix = "../" * page.count("/")
        for legal in LEGAL:
            assert f'href="{prefix}{legal}"' in html, f"{page} has no link to {legal}"


def test_legal_pages_exist_and_link_to_each_other():
    terms = (ROOT / "terms.html").read_text(encoding="utf-8")
    privacy = (ROOT / "privacy.html").read_text(encoding="utf-8")
    assert 'href="privacy.html"' in terms
    assert 'href="terms.html"' in privacy
    assert "not financial advice" in terms.lower()
    assert "information commissioner" in privacy.lower()


def test_in_page_and_cross_page_anchors_resolve():
    pages = {name: (ROOT / name).read_text(encoding="utf-8") for name in LEGAL}
    for name, html in pages.items():
        for target, anchor in re.findall(r'href="([a-z]*\.html)?#([^"]+)"', html):
            assert anchor in ids(pages[target or name]), f"{name}: #{anchor} not found in {target or name}"


def test_privacy_policy_points_to_the_delete_account_form():
    privacy = (ROOT / "privacy.html").read_text(encoding="utf-8")
    account = (ROOT / "account" / "index.html").read_text(encoding="utf-8")
    assert 'href="account/#delete-account"' in privacy
    assert "delete-account" in ids(account)
