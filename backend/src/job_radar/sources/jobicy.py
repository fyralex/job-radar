"""Jobicy Jobs API (documented, public, no key): remote jobs from many employers.

Approved by the owner in issue #46. Docs: https://jobicy.com/jobs-rss-feed
(linked from the API's `documentationUrl`, https://jobi.cy/apidocs).

`GET https://jobicy.com/api/jobs` returns remote listings published in the last
7 days, newest first, up to 100 per page. Jobicy is an aggregator, so a board
is a saved search rather than one employer: the slug is the query string,
e.g. `geo=usa&industry=engineering` or `geo=usa&tag=python,react`. Only `geo`,
`industry` and `tag` are accepted; unsupported values come back as HTTP 400.

Terms (the docs' "Fair use" section): no approval is needed for normal
integrations; credit Jobicy as the source and never present its listings as
your own (`ATTRIBUTION_URL`, shown as "via Jobicy" in the UI); keep the Jobicy
listing URL; mark closed jobs as unavailable (they drop out of the feed and are
closed like any other posting); stay under 30 requests a second (the per-host
throttle allows one). Storing listing data is allowed.

Quirks:
- `url` is the Jobicy listing page, not the employer's. The employer's link is
  a paid feature (Bearer key, $0.01 a job), which isn't used.
- Pagination: pass `nextCursor` back as `cursor` with the same filters until it
  is null. Pages also stop when one adds nothing new, and at `MAX_PAGES`
  (1,000 jobs), which logs a warning: a search that broad should be narrowed.
- The 7-day window means a job leaves the feed, and is closed here, a week
  after it was published even if it's still open. The employer's own board, if
  followed, keeps it open (see `AGGREGATOR`).
- `org` is the posting's `companyName`, not the board's org, so the same job
  seen on the employer's board gets the same posting key.
- Every job is remote. `jobGeo` lists where applicants may live ("USA",
  "Canada,  USA", "Anywhere"). A list naming the USA, or "Anywhere", becomes
  "Remote - US"; anything else stays as "Remote - <list>", and an empty one
  as plain "Remote" for the location rule to judge.
- `jobType` is a list such as ["Full-Time"] or ["Contract"].
- `jobDescription` and `jobExcerpt` are never read. Titles may carry HTML
  entities ("R&amp;D"), which are unescaped.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any
from urllib.parse import parse_qsl

from job_radar.http import HttpClient
from job_radar.sources.common import (
    US_REMOTE,
    Board,
    BoardFetchError,
    RawPosting,
    age_days,
    clean_title,
    employment_type_from_title,
    normalize_employment_type,
    parse_iso_date,
)
from job_radar.sources.options import Option

logger = logging.getLogger(__name__)

PLATFORM_NAME = "Jobicy"
SLUG_HELP = (
    "Search as a query string, e.g. geo=usa&industry=engineering (filters: geo, industry, tag)"
)
OPTIONS: dict[str, Option] = {}
# An aggregator: its postings never take over one that an employer's own board
# already lists (services/postings_repo.py), and the UI credits the source.
AGGREGATOR = True
ATTRIBUTION_URL = "https://jobicy.com"

API_URL = "https://jobicy.com/api/jobs"
FILTERS = frozenset({"geo", "industry", "tag"})
PAGE_SIZE = 100
MAX_PAGES = 10
_GEO_SPLIT_RE = re.compile(r"\s*,\s*")
_US_GEO = frozenset({"usa", "us", "united states", "anywhere"})


def board_url(board: Board) -> str:
    return ATTRIBUTION_URL


def parse_query(slug: str) -> dict[str, str]:
    """A board's slug as API filters. Raises ValueError on anything but geo,
    industry and tag, or on no filter at all, so a typo is caught instead of
    fetching the whole feed."""
    params: dict[str, str] = {}
    for name, value in parse_qsl(slug.strip().lstrip("?"), keep_blank_values=True):
        if name not in FILTERS:
            raise ValueError(f"unknown Jobicy filter '{name}' (use geo, industry or tag)")
        if value.strip():
            params[name] = value.strip()
    if not params:
        raise ValueError("a Jobicy board needs at least one filter, e.g. geo=usa")
    return params


def job_location(geo: object) -> str:
    places = [p for p in _GEO_SPLIT_RE.split(str(geo or "").strip()) if p]
    if not places:
        return "Remote"
    if any(p.lower() in _US_GEO for p in places):
        return US_REMOTE
    return "Remote - " + ", ".join(places)


def _employment_type(job: dict[str, Any], title: str) -> str | None:
    for value in job.get("jobType") or []:
        kind = normalize_employment_type(str(value))
        if kind:
            return kind
    return employment_type_from_title(title)


def parse_jobs(payload: object, board: Board) -> list[RawPosting]:
    if (
        not isinstance(payload, dict)
        or payload.get("success") is False
        or not isinstance(payload.get("jobs"), list)
    ):
        raise BoardFetchError(f"{board.org}: unexpected Jobicy response")
    postings: list[RawPosting] = []
    for job in payload["jobs"]:
        if not isinstance(job, dict):
            continue
        title = clean_title(html.unescape(str(job.get("jobTitle") or "")))
        url = str(job.get("url") or "")
        if not title or not url.startswith("http"):
            continue
        org = clean_title(html.unescape(str(job.get("companyName") or ""))) or board.org
        published = str(job.get("pubDate") or "")
        postings.append(
            RawPosting(
                board_key=board.key,
                org=org,
                category=board.category,
                req_id=str(job.get("id") or url),
                title=title,
                location=job_location(job.get("jobGeo")),
                posted_raw=published,
                posted_age_days=age_days(parse_iso_date(published)),
                url=url,
                workplace="remote",
                employment_type=_employment_type(job, title),
            )
        )
    return postings


def fetch_board(client: HttpClient, board: Board) -> list[RawPosting]:
    try:
        filters = parse_query(board.slug)
    except ValueError as exc:
        raise BoardFetchError(f"{board.org}: {exc}") from exc
    postings: list[RawPosting] = []
    seen: set[str] = set()
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        params: dict[str, str | int] = {**filters, "count": PAGE_SIZE}
        if cursor:
            params["cursor"] = cursor
        payload = client.get_json(API_URL, params=params)
        new = [p for p in parse_jobs(payload, board) if p.url not in seen]
        seen.update(p.url for p in new)
        postings += new
        next_cursor = payload.get("nextCursor") if isinstance(payload, dict) else None
        if not new or not isinstance(next_cursor, str) or not next_cursor:
            break
        cursor = next_cursor
    else:
        # Jobs past the cap are left out, and closed if they were open before.
        logger.warning(
            "%s: stopped at %d pages (%d jobs); narrow the search to see the rest",
            board.org,
            MAX_PAGES,
            len(postings),
        )
    return postings
