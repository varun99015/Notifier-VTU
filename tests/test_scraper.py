"""Unit tests for VTU InternYet scraper parsing, filtering, and error handling."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.config import Internship, Settings
from src.scraper import (
    InternshipScraper,
    InvalidHTMLResponseError,
    ScraperBlockedError,
    ScraperError,
    matches_filters,
    parse_internships_from_api_payload,
    parse_internships_from_html,
)

SAMPLE_LISTING_HTML = """<!DOCTYPE html>
<html lang="en">
<body>
  <header><nav>VTU - InternYet</nav></header>
  <main>
    <div class="layout-grid-1-3">
      <article class="bg-white rounded-2xl">
        <header>
          <div>
            <span>Free</span>
            <a href="/internships/13425-full-stack-web-development">
              <h3>Full Stack Web Development</h3>
            </a>
            <a href="/companies/seoak-innovations">
              <p>at Seoak Innovations Private Limited</p>
            </a>
          </div>
        </header>
        <section>
          <a href="/internships/13425-full-stack-web-development">
            <div>
              <div><p>Internship Location:</p> Not Specified</div>
              <div><p>Work mode:</p> Remote (Online)</div>
              <div><p>Duration:</p> 3 Months</div>
              <p class="leading-relaxed line-clamp-3">Build full stack web applications with mentors.</p>
            </div>
          </a>
          <footer>
            <span>Apply by 2026-12-31</span>
            <button>Apply Now</button>
          </footer>
        </section>
      </article>

      <!-- Duplicate card with same href as can occur during infinite scroll re-renders -->
      <article class="bg-white rounded-2xl">
        <header>
          <div>
            <span>Free</span>
            <a href="/internships/13425-full-stack-web-development">
              <h3>Full Stack Web Development</h3>
            </a>
            <a href="/companies/seoak-innovations">
              <p>at Seoak Innovations Private Limited</p>
            </a>
          </div>
        </header>
        <section>
          <div><p>Work mode:</p> Remote (Online)</div>
          <div><p>Duration:</p> 3 Months</div>
          <footer><span>Apply by 2026-12-31</span></footer>
        </section>
      </article>

      <!-- Missing optional fields (no company, no description, no deadline) -->
      <article class="bg-white rounded-2xl">
        <header>
          <div>
            <span>Free</span>
            <a href="/internships/99999-ai-research-intern">
              <h3>AI Research Intern</h3>
            </a>
          </div>
        </header>
        <section>
          <div><p>Work mode:</p> Remote</div>
        </section>
      </article>
    </div>
  </main>
</body>
</html>
"""


def test_parse_internships_from_html_extracts_and_deduplicates():
    items = parse_internships_from_html(SAMPLE_LISTING_HTML)

    assert len(items) == 2

    first = items[0]
    assert first.title == "Full Stack Web Development"
    assert first.company == "Seoak Innovations Private Limited"
    assert first.url == "https://vtu.internyet.in/internships/13425-full-stack-web-development"
    assert first.slug == "13425-full-stack-web-development"
    assert first.internship_type == "Free"
    assert first.work_mode == "Remote (Online)"
    assert first.duration == "3 Months"
    assert first.deadline == "2026-12-31"
    assert "Build full stack web applications" in first.description

    second = items[1]
    assert second.title == "AI Research Intern"
    assert second.company == "Not Specified"
    assert second.duration == "Not Specified"
    assert second.deadline == "Not Specified"
    assert second.work_mode == "Remote"


def test_parse_internships_from_html_empty_and_invalid_responses():
    with pytest.raises(InvalidHTMLResponseError):
        parse_internships_from_html("")

    with pytest.raises(InvalidHTMLResponseError):
        parse_internships_from_html("just plain text without markup")

    with pytest.raises(InvalidHTMLResponseError):
        parse_internships_from_html("<html><body><div id='root'></div></body></html>")


def test_parse_internships_from_html_legitimate_empty_results():
    empty_results_html = """<!DOCTYPE html>
    <html><body><header>VTU InternYet</header><main><p>No internships found</p></main></body></html>
    """
    assert parse_internships_from_html(empty_results_html) == []


def test_parse_internships_from_html_captcha_raises_blocked():
    captcha_html = """<!DOCTYPE html>
    <html><body><div class="cf-turnstile">Verify you are human</div></body></html>
    """
    with pytest.raises(ScraperBlockedError):
        parse_internships_from_html(captcha_html)


def test_parse_internships_from_api_payload_handles_missing_fields():
    payload = {
        "data": [
            {
                "id": 21888,
                "title": "Cloud Intern",
                "slug": "123-cloud-intern",
                "type": "Free",
                "work_mode": "Remote",
                "duration": "3 month",
                "deadline": "2026-12-31",
                "description": "Cloud tasks",
                "company": {"name": "Acme Cloud"},
            },
            {
                "id": 21889,
                "title": "No Company Intern",
                "slug": "124-no-company",
                "type": "Free",
                "work_mode": "Remote",
                "company": None,
            },
        ],
        "meta": {"pagination": {"current_page": 1, "last_page": 1, "has_more": False}},
    }

    items, pagination = parse_internships_from_api_payload(payload)
    assert len(items) == 2
    assert items[0].id == "21888"
    assert items[0].company == "Acme Cloud"
    assert items[0].url == "https://vtu.internyet.in/internships/123-cloud-intern"
    assert items[1].company == "Not Specified"
    assert items[1].duration == "Not Specified"
    assert pagination["has_more"] is False


def test_matches_filters():
    free_remote = Internship(
        id="1",
        title="Backend Intern",
        company="TestCo",
        url="https://vtu.internyet.in/internships/1-backend",
        duration="3 month",
        deadline="2026-12-31",
        internship_type="Free",
        work_mode="Remote (Online)",
    )
    paid_remote = Internship(
        id="2",
        title="Paid Intern",
        company="TestCo",
        url="https://vtu.internyet.in/internships/2-paid",
        duration="3 month",
        deadline="2026-12-31",
        internship_type="Paid",
        work_mode="Remote",
    )
    free_onsite = Internship(
        id="3",
        title="Onsite Intern",
        company="TestCo",
        url="https://vtu.internyet.in/internships/3-onsite",
        duration="3 month",
        deadline="2026-12-31",
        internship_type="Free",
        work_mode="Onsite",
    )

    assert matches_filters(free_remote, "Free", "Remote") is True
    assert matches_filters(paid_remote, "Free", "Remote") is False
    assert matches_filters(free_onsite, "Free", "Remote") is False


def test_scraper_retries_with_backoff_on_failure():
    settings = Settings(scrape_max_retries=3, scrape_backoff_seconds=0.5)
    scraper = InternshipScraper(settings)

    sample = [
        Internship(
            id="10",
            title="ML Intern",
            company="AI Labs",
            url="https://vtu.internyet.in/internships/10-ml",
            duration="3 month",
            deadline="2026-12-31",
            internship_type="Free",
            work_mode="Remote",
        )
    ]

    with (
        patch.object(
            scraper,
            "_scrape_once",
            side_effect=[ScraperError("timeout"), ScraperError("502"), sample],
        ) as mock_once,
        patch("src.scraper.time.sleep") as mock_sleep,
    ):
        result = scraper.scrape()

    assert result == sample
    assert mock_once.call_count == 3
    assert [call.args[0] for call in mock_sleep.call_args_list] == [0.5, 1.0]


def test_scraper_raises_after_exhausting_retries():
    settings = Settings(scrape_max_retries=2, scrape_backoff_seconds=0.1)
    scraper = InternshipScraper(settings)

    with (
        patch.object(scraper, "_scrape_once", side_effect=ScraperError("network down")),
        patch("src.scraper.time.sleep"),
        pytest.raises(ScraperError, match="All 2 scrape attempts failed"),
    ):
        scraper.scrape()


def test_parse_scrutiny_and_application_enabled_from_api_and_html():
    payload = {
        "data": [
            {
                "id": 100,
                "title": "Open Role",
                "slug": "100-open-role",
                "type": "Free",
                "work_mode": "Remote",
                "company": {
                    "name": "OpenCo",
                    "is_under_scrutiny": False,
                    "is_application_enabled": True,
                },
            },
            {
                "id": 101,
                "title": "Scrutiny Role",
                "slug": "101-scrutiny-role",
                "type": "Free",
                "work_mode": "Remote",
                "company": {
                    "name": "ScrutinyCo",
                    "is_under_scrutiny": True,
                    "is_application_enabled": True,
                },
            },
        ]
    }
    api_items, _ = parse_internships_from_api_payload(payload)
    assert api_items[0].is_open_for_application is True
    assert api_items[1].is_under_scrutiny is True
    assert api_items[1].is_open_for_application is False

    html = """<!DOCTYPE html><html><body><main><div class="layout-grid-1-3">
      <article>
        <header><span>Free</span><a href="/internships/100-open"><h3>Open</h3></a></header>
        <section><footer><span>Apply by 2026-12-31</span><button>Apply Now</button></footer></section>
      </article>
      <article>
        <header><span>Free</span><a href="/internships/101-scrutiny"><h3>Scrutiny</h3></a></header>
        <section><footer><span>Apply by 2026-12-31</span><button disabled>Under Scrutiny</button></footer></section>
      </article>
    </div></main></body></html>"""
    dom_items = parse_internships_from_html(html)
    assert dom_items[0].is_open_for_application is True
    assert dom_items[1].is_under_scrutiny is True
    assert dom_items[1].is_open_for_application is False
