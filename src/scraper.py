"""Playwright + BeautifulSoup scraper for VTU InternYet internships."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from playwright.sync_api import (
    Error as PlaywrightError,
    Page,
    Response,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from src.config import DEFAULT_BASE_URL, Internship, Settings, normalize_url

logger = logging.getLogger(__name__)

_CAPTCHA_MARKERS = (
    "verify you are human",
    "checking your browser",
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "captcha",
    "access denied",
)

_EMPTY_STATE_MARKERS = (
    "no internships found",
    "no internship found",
    "no matching internships",
    "no results found",
)


class ScraperError(RuntimeError):
    """Base error raised when scraping cannot complete reliably."""


class ScraperBlockedError(ScraperError):
    """Raised when target site presents CAPTCHA, auth wall, or anti-bot block."""


class InvalidHTMLResponseError(ScraperError):
    """Raised when the page response is empty, unrendered, or structurally invalid."""


def _clean_text(value: Any) -> str:
    """Normalize whitespace in scraped text."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _extract_slug_from_url(url: str) -> str:
    """Extract the internship slug from a URL like /internships/<slug>."""
    cleaned = normalize_url(url)
    match = re.search(r"/internships/([^/?#]+)$", cleaned)
    return match.group(1) if match else ""


def matches_filters(
    internship: Internship,
    internship_type: str = "Free",
    internship_mode: str = "Remote",
) -> bool:
    """Verify an internship matches configured type and mode filters."""
    if internship_type:
        actual_type = internship.internship_type.strip().lower()
        if actual_type and actual_type != internship_type.strip().lower():
            return False

    if internship_mode:
        actual_mode = internship.work_mode.strip().lower()
        expected_mode = internship_mode.strip().lower()
        if actual_mode and expected_mode not in actual_mode:
            return False

    return True


def parse_internships_from_api_payload(
    payload: dict[str, Any],
    base_url: str = DEFAULT_BASE_URL,
) -> tuple[list[Internship], dict[str, Any]]:
    """Parse internships and pagination metadata from the InternYet v2 JSON payload."""
    if not isinstance(payload, dict):
        raise InvalidHTMLResponseError("API payload is not a JSON object.")

    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        raise InvalidHTMLResponseError("API payload missing 'data' list.")

    internships: list[Internship] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue

        slug = _clean_text(item.get("slug"))
        raw_id = _clean_text(item.get("id"))
        if slug:
            url = normalize_url(f"/internships/{slug}", base_url=base_url)
        else:
            url = normalize_url(_clean_text(item.get("url")), base_url=base_url)
            slug = _extract_slug_from_url(url)

        title = _clean_text(item.get("title"))
        if not title or not (raw_id or url):
            continue

        company_obj = item.get("company")
        if isinstance(company_obj, dict):
            company = _clean_text(company_obj.get("name"))
            comp_scrutiny = bool(company_obj.get("is_under_scrutiny", False))
            comp_enabled = bool(company_obj.get("is_application_enabled", True))
        else:
            company = _clean_text(company_obj)
            comp_scrutiny = False
            comp_enabled = True

        is_under_scrutiny = bool(item.get("is_under_scrutiny", comp_scrutiny))
        is_application_enabled = bool(item.get("is_application_enabled", comp_enabled))

        internships.append(
            Internship(
                id=raw_id or slug,
                slug=slug,
                title=title,
                company=company or "Not Specified",
                url=url,
                duration=_clean_text(item.get("duration")) or "Not Specified",
                deadline=_clean_text(item.get("deadline")) or "Not Specified",
                internship_type=_clean_text(item.get("type")) or "Unknown",
                work_mode=_clean_text(item.get("work_mode")) or "Unknown",
                description=_clean_text(item.get("description")),
                is_under_scrutiny=is_under_scrutiny,
                is_application_enabled=is_application_enabled,
            )
        )

    meta = payload.get("meta")
    pagination = meta.get("pagination", {}) if isinstance(meta, dict) else {}
    return internships, pagination if isinstance(pagination, dict) else {}


def _extract_labeled_value(card: Tag, label_prefix: str) -> str:
    """Extract the text following a labeled <p> inside a card metadata row."""
    prefix_lower = label_prefix.lower()
    for p_tag in card.find_all("p"):
        label_text = _clean_text(p_tag.get_text(" ", strip=True))
        if label_text.lower().startswith(prefix_lower):
            parent = p_tag.parent
            if parent:
                full_text = _clean_text(parent.get_text(" ", strip=True))
                remainder = full_text[len(label_text) :].strip(" :")
                if remainder:
                    return remainder
    return ""


def _parse_card_element(card: Tag, base_url: str) -> Internship | None:
    """Parse a single <article> internship card from rendered DOM HTML."""
    internship_links = [
        a
        for a in card.find_all("a", href=True)
        if "/internships/" in (a.get("href") or "")
    ]
    if not internship_links:
        return None

    href = _clean_text(internship_links[0].get("href"))
    canonical_url = normalize_url(urljoin(base_url, href), base_url=base_url)
    slug = _extract_slug_from_url(canonical_url)

    title_tag = card.find(["h3", "h2"])
    title = _clean_text(title_tag.get_text(" ", strip=True)) if title_tag else ""
    if not title:
        for link in internship_links:
            candidate = _clean_text(link.get_text(" ", strip=True))
            if candidate:
                title = candidate
                break

    if not title or not canonical_url:
        return None

    company_link = card.find("a", href=re.compile(r"/companies/"))
    company = ""
    if company_link:
        company = _clean_text(company_link.get_text(" ", strip=True))
        company = re.sub(r"^at\s+", "", company, flags=re.IGNORECASE).strip()

    internship_type = ""
    header = card.find("header")
    if header:
        badge = header.find("span")
        if badge:
            internship_type = _clean_text(badge.get_text(" ", strip=True))

    work_mode = _extract_labeled_value(card, "Work mode:")
    duration = _extract_labeled_value(card, "Duration:")

    deadline = ""
    is_under_scrutiny = False
    is_application_enabled = True
    footer = card.find("footer")
    if footer:
        deadline_span = footer.find("span")
        if deadline_span:
            deadline = _clean_text(deadline_span.get_text(" ", strip=True))
            deadline = re.sub(r"^Apply by\s+", "", deadline, flags=re.IGNORECASE).strip()
        action_button = footer.find("button")
        if action_button:
            btn_text = _clean_text(action_button.get_text(" ", strip=True)).lower()
            if "scrutiny" in btn_text:
                is_under_scrutiny = True
            elif action_button.has_attr("disabled") and "apply" not in btn_text:
                is_application_enabled = False

    description = ""
    desc_tag = card.find("p", class_=re.compile(r"leading-relaxed|line-clamp-3"))
    if desc_tag:
        description = _clean_text(desc_tag.get_text(" ", strip=True))

    data_id = _clean_text(
        card.get("data-internship-id") or card.get("data-id") or slug or canonical_url
    )

    return Internship(
        id=data_id,
        slug=slug,
        title=title,
        company=company or "Not Specified",
        url=canonical_url,
        duration=duration or "Not Specified",
        deadline=deadline or "Not Specified",
        internship_type=internship_type or "Unknown",
        work_mode=work_mode or "Unknown",
        description=description,
        is_under_scrutiny=is_under_scrutiny,
        is_application_enabled=is_application_enabled,
    )


def parse_internships_from_html(
    html: str,
    base_url: str = DEFAULT_BASE_URL,
) -> list[Internship]:
    """Parse deduplicated internship listings from rendered HTML using BeautifulSoup."""
    if not html or not html.strip():
        raise InvalidHTMLResponseError("Received empty HTML response.")

    lowered = html.lower()
    if "<html" not in lowered and "<article" not in lowered and "<div" not in lowered:
        raise InvalidHTMLResponseError("Response does not appear to be valid HTML.")

    soup = BeautifulSoup(html, "lxml")

    root_div = soup.find(id="root")
    body_text = _clean_text(soup.body.get_text(" ", strip=True)) if soup.body else ""
    if root_div is not None and not root_div.contents and not body_text:
        raise InvalidHTMLResponseError(
            "Page root container is empty; JavaScript content did not render."
        )

    for marker in _CAPTCHA_MARKERS:
        if marker in body_text.lower() and not soup.find("article"):
            raise ScraperBlockedError(
                f"Detected anti-bot or CAPTCHA challenge on page ({marker})."
            )

    grid = soup.find("div", class_=re.compile(r"\blayout-grid-1-3\b"))
    if grid is not None:
        cards = grid.find_all("article")
    else:
        cards = [
            article
            for article in soup.find_all("article")
            if article.find("a", href=re.compile(r"/internships/"))
        ]

    if not cards:
        if any(marker in body_text.lower() for marker in _EMPTY_STATE_MARKERS):
            return []
        if "internships" in body_text.lower() or soup.find("header") or soup.find("nav"):
            return []
        raise InvalidHTMLResponseError(
            "Unable to locate internship listings or expected page layout."
        )

    seen_keys: set[str] = set()
    results: list[Internship] = []
    for card in cards:
        parsed = _parse_card_element(card, base_url=base_url)
        if parsed is None:
            continue
        dedup_key = parsed.canonical_url or parsed.unique_key
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        results.append(parsed)

    return results


def _merge_unique_internships(
    api_items: list[Internship],
    dom_items: list[Internship],
) -> list[Internship]:
    """Combine API items (preferred for numeric IDs) with DOM fallback items."""
    merged: list[Internship] = []
    seen_urls: set[str] = set()
    seen_ids: set[str] = set()

    for item in api_items:
        url_key = item.canonical_url
        if url_key and url_key in seen_urls:
            continue
        if item.id and item.id in seen_ids:
            continue
        if url_key:
            seen_urls.add(url_key)
        if item.id:
            seen_ids.add(item.id)
        merged.append(item)

    for item in dom_items:
        url_key = item.canonical_url
        if url_key and url_key in seen_urls:
            continue
        if item.id and item.id in seen_ids:
            continue
        if url_key:
            seen_urls.add(url_key)
        if item.id:
            seen_ids.add(item.id)
        merged.append(item)

    return merged


class InternshipScraper:
    """Scrapes VTU InternYet listings using Playwright with API + DOM extraction."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def scrape(self) -> list[Internship]:
        """Fetch all matching internships with exponential backoff retries."""
        last_error: Exception | None = None
        max_attempts = max(1, self.settings.scrape_max_retries)

        for attempt in range(1, max_attempts + 1):
            try:
                logger.info(
                    "Scraping VTU InternYet (attempt %d/%d): %s",
                    attempt,
                    max_attempts,
                    self.settings.target_url,
                )
                return self._scrape_once()
            except ScraperBlockedError:
                raise
            except (PlaywrightTimeoutError, PlaywrightError, ScraperError, OSError) as exc:
                last_error = exc
                logger.warning(
                    "Scrape attempt %d/%d failed: %s", attempt, max_attempts, exc
                )
                if attempt < max_attempts:
                    delay = self.settings.scrape_backoff_seconds * (2 ** (attempt - 1))
                    logger.info("Retrying scrape in %.1f seconds...", delay)
                    time.sleep(delay)

        raise ScraperError(
            f"All {max_attempts} scrape attempts failed: {last_error}"
        ) from last_error

    def _scrape_once(self) -> list[Internship]:
        """Run a single Playwright browser session to collect all paginated listings."""
        api_items: list[Internship] = []
        pagination_state: dict[str, Any] = {
            "has_more": None,
            "last_page": None,
            "current_page": 0,
            "responses_count": 0,
        }

        def handle_response(response: Response) -> None:
            url = response.url
            if "/api/" not in url or "internships" not in url:
                return
            if response.status >= 400:
                return
            content_type = response.headers.get("content-type", "")
            if "json" not in content_type.lower():
                return
            try:
                payload = json.loads(response.text())
                items, pagination = parse_internships_from_api_payload(
                    payload, base_url=self.settings.base_url
                )
            except Exception as exc:
                logger.debug("Skipping non-listing JSON response from %s: %s", url, exc)
                return

            api_items.extend(items)
            pagination_state["responses_count"] += 1
            if pagination:
                pagination_state["has_more"] = pagination.get("has_more")
                pagination_state["last_page"] = pagination.get("last_page")
                pagination_state["current_page"] = pagination.get(
                    "current_page", pagination_state["current_page"]
                )

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1280, "height": 900},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            page.on("response", handle_response)

            try:
                main_response = page.goto(
                    self.settings.target_url,
                    wait_until="domcontentloaded",
                    timeout=self.settings.scrape_timeout_ms,
                )
                if main_response is None:
                    raise ScraperError("No HTTP response received from target URL.")
                if main_response.status in (401, 403, 429):
                    raise ScraperBlockedError(
                        f"Access restricted with HTTP status {main_response.status}."
                    )
                if main_response.status >= 500:
                    raise ScraperError(
                        f"Target server returned HTTP {main_response.status}."
                    )

                self._wait_for_initial_render(page)
                self._load_all_pages(page, pagination_state)

                rendered_html = page.content()
            finally:
                context.close()
                browser.close()

        dom_items = parse_internships_from_html(
            rendered_html, base_url=self.settings.base_url
        )
        combined = _merge_unique_internships(api_items, dom_items)

        filtered = [
            item
            for item in combined
            if matches_filters(
                item,
                internship_type=self.settings.internship_type_filter,
                internship_mode=self.settings.internship_mode_filter,
            )
        ]

        logger.info(
            "Scrape complete: %d API items, %d DOM items, %d unique, %d matching filters.",
            len(api_items),
            len(dom_items),
            len(combined),
            len(filtered),
        )
        return filtered

    def _wait_for_initial_render(self, page: Page) -> None:
        """Wait until React finishes initial data fetch or renders listings."""
        try:
            page.wait_for_load_state(
                "networkidle", timeout=min(self.settings.scrape_timeout_ms, 20_000)
            )
        except PlaywrightTimeoutError:
            logger.debug("Network idle wait timed out; checking rendered DOM.")

        try:
            page.wait_for_selector(
                "article a[href*='/internships/'], main, header",
                timeout=min(self.settings.scrape_timeout_ms, 15_000),
            )
        except PlaywrightTimeoutError:
            logger.debug("Initial selector wait timed out.")

    def _load_all_pages(self, page: Page, pagination_state: dict[str, Any]) -> None:
        """Trigger infinite scroll or next-page pagination until all listings load."""
        stagnant_scrolls = 0
        previous_unique_hrefs = self._count_unique_dom_hrefs(page)
        previous_api_count = pagination_state["responses_count"]

        for scroll_idx in range(self.settings.scrape_max_scrolls):
            has_more = pagination_state.get("has_more")
            last_page = pagination_state.get("last_page")
            current_page = pagination_state.get("current_page")

            if has_more is False:
                logger.debug("Stopping pagination: API reported has_more=False.")
                break
            if (
                isinstance(last_page, int)
                and isinstance(current_page, int)
                and last_page > 0
                and current_page >= last_page
            ):
                logger.debug(
                    "Stopping pagination: reached last_page (%d/%d).",
                    current_page,
                    last_page,
                )
                break

            # Support explicit pagination controls only if clearly marked as Next page
            # (avoid matching internship cards whose description mentions e.g. "Next.js").
            next_button = page.locator(
                "nav[aria-label*='pagination' i] button:text-is('Next'):not([disabled]), "
                "nav[aria-label*='pagination' i] a[rel='next'], "
                "button:text-is('Next'):not([disabled])"
            )
            if next_button.count() > 0 and next_button.first.is_visible():
                next_button.first.click()
            else:
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")

            page.wait_for_timeout(self.settings.scrape_scroll_pause_ms)

            current_unique_hrefs = self._count_unique_dom_hrefs(page)
            current_api_count = pagination_state["responses_count"]

            if (
                current_unique_hrefs > previous_unique_hrefs
                or current_api_count > previous_api_count
            ):
                stagnant_scrolls = 0
                previous_unique_hrefs = current_unique_hrefs
                previous_api_count = current_api_count
                logger.debug(
                    "Scroll %d loaded more listings (unique DOM hrefs=%d, api_pages=%d).",
                    scroll_idx + 1,
                    current_unique_hrefs,
                    current_api_count,
                )
            else:
                stagnant_scrolls += 1
                if stagnant_scrolls >= 2:
                    logger.debug(
                        "Stopping pagination after %d stagnant scrolls.",
                        stagnant_scrolls,
                    )
                    break

    @staticmethod
    def _count_unique_dom_hrefs(page: Page) -> int:
        """Count distinct internship links currently present in the DOM."""
        try:
            hrefs: list[str] = page.eval_on_selector_all(
                "article a[href*='/internships/']",
                "els => els.map(e => e.getAttribute('href') || '')",
            )
            return len({h for h in hrefs if h})
        except PlaywrightError:
            return 0
