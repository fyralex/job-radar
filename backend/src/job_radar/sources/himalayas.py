"""Himalayas jobs search API (documented, public, no key): remote jobs from many
employers.

Approved by the owner in issue #47. Docs: https://himalayas.app/api; terms:
https://himalayas.app/terms, clause 113 "Terms and Conditions for API Users".

`GET https://himalayas.app/jobs/api/search` returns 20 remote jobs a page
(`page` is 1-based; there is no cursor on search). Himalayas is an aggregator,
so a board is a saved search: the slug is the query string, e.g.
`q=software engineer&country=US`. Accepted filters are `FILTERS`; the API
silently ignores unknown ones, so they're rejected here instead. The full feed
(`/jobs/api`, about 119k jobs) is never used.

Terms (clause 113): personal use is allowed without asking. Every Apply link is
the API's `applicationLink` (stored as the posting URL, unchanged); Himalayas is
credited with a visible link (`ATTRIBUTION_URL`, "via Himalayas" in the UI);
jobs are shown only in this app, never passed on (no export or JobPosting
markup); expired jobs are removed; requests stay within limits (the per-host
throttle allows one a second; the unkeyed limit is unpublished, a free key
allows 60 a minute). Clause 30A allows only the documented API.

Quirks:
- Pagination: results are requested with `sort=recent`, newest first after a
  few pinned jobs, so paging stops at the first page whose jobs are all older
  than `MAX_AGE_DAYS`, at an empty page, at a page that adds nothing new, or at
  `MAX_PAGES` (logged as a warning). `totalCount` is an estimate and isn't used.
- A board covers the last `MAX_AGE_DAYS`: older jobs (pinned ones on page 1,
  or the tail of the last page) are left out, so what a board lists doesn't
  depend on where paging happened to stop.
- `pubDate` is Unix seconds and the docs call it the last update, not the first
  publication, so a re-posted job looks newer than it is.
- `expiryDate` (Unix seconds): a job past it is skipped, so it closes like any
  posting that leaves a board.
- `org` is `companyName`, so the same job on the employer's board gets the
  same posting key (see `AGGREGATOR`).
- Every job is remote. `locationRestrictions` lists the countries applicants
  may live in. One naming the United States, or an empty list (no
  restriction), becomes "Remote - US"; anything else "Remote - <countries>".
- `employmentType` is "Full Time", "Part Time", "Contractor", "Temporary" or
  "Intern".
- Deduped on `guid`. `description` and `excerpt` are never read.
"""

from __future__ import annotations

import html
import logging
from datetime import UTC, date, datetime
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
)
from job_radar.sources.options import Option

logger = logging.getLogger(__name__)

PLATFORM_NAME = "Himalayas"
SLUG_HELP = (
    "Search as a query string, e.g. q=software engineer&country=US "
    "(filters: q, country, seniority, employment_type, company, exclude_worldwide)"
)
OPTIONS: dict[str, Option] = {}
# An aggregator: its postings never take over one that an employer's own board
# lists (services/postings_repo.py), and the UI credits the source.
AGGREGATOR = True
ATTRIBUTION_URL = "https://himalayas.app"

API_URL = "https://himalayas.app/jobs/api/search"
FILTERS = frozenset(
    {"q", "country", "seniority", "employment_type", "company", "exclude_worldwide"}
)
MAX_PAGES = 30
MAX_AGE_DAYS = 7  # the dashboard's default age filter
SHOWN_COUNTRIES = 3
_US = frozenset({"united states", "usa", "us"})


def board_url(board: Board) -> str:
    return ATTRIBUTION_URL


def parse_query(slug: str) -> dict[str, str]:
    """A board's slug as search filters. Raises ValueError on an unknown filter
    or on no filter at all."""
    params: dict[str, str] = {}
    for name, value in parse_qsl(slug.strip().lstrip("?"), keep_blank_values=True):
        if name not in FILTERS:
            allowed = ", ".join(sorted(FILTERS))
            raise ValueError(f"unknown Himalayas filter '{name}' (use {allowed})")
        if value.strip():
            params[name] = value.strip()
    if not params:
        raise ValueError("a Himalayas board needs at least one filter, e.g. country=US")
    return params


def job_location(restrictions: object) -> str:
    items = restrictions if isinstance(restrictions, list) else []
    countries = [str(c).strip() for c in items if str(c).strip()]
    if not countries or any(c.lower() in _US for c in countries):
        return US_REMOTE
    shown = ", ".join(countries[:SHOWN_COUNTRIES])
    more = len(countries) - SHOWN_COUNTRIES
    return f"Remote - {shown}" + (f" (+{more} more)" if more > 0 else "")


def _epoch_date(value: object) -> date | None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    return datetime.fromtimestamp(value, tz=UTC).date()


def parse_jobs(payload: object, board: Board, now: datetime | None = None) -> list[RawPosting]:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise BoardFetchError(f"{board.org}: unexpected Himalayas response")
    now_ts = (now or datetime.now(tz=UTC)).timestamp()
    today = (now or datetime.now(tz=UTC)).date()
    postings: list[RawPosting] = []
    for job in payload["jobs"]:
        if not isinstance(job, dict):
            continue
        expiry = job.get("expiryDate")
        if isinstance(expiry, int | float) and not isinstance(expiry, bool) and expiry < now_ts:
            continue
        title = clean_title(html.unescape(str(job.get("title") or "")))
        url = str(job.get("applicationLink") or "")
        if not title or not url.startswith("http"):
            continue
        org = clean_title(html.unescape(str(job.get("companyName") or ""))) or board.org
        published = job.get("pubDate")
        kind = normalize_employment_type(str(job.get("employmentType") or ""))
        postings.append(
            RawPosting(
                board_key=board.key,
                org=org,
                category=board.category,
                req_id=str(job.get("guid") or url),
                title=title,
                location=job_location(job.get("locationRestrictions")),
                posted_raw=str(published or ""),
                posted_age_days=age_days(_epoch_date(published), today),
                url=url,
                workplace="remote",
                employment_type=kind or employment_type_from_title(title),
            )
        )
    return postings


def _old(posting: RawPosting) -> bool:
    return posting.posted_age_days is not None and posting.posted_age_days > MAX_AGE_DAYS


def fetch_board(client: HttpClient, board: Board) -> list[RawPosting]:
    try:
        filters = parse_query(board.slug)
    except ValueError as exc:
        raise BoardFetchError(f"{board.org}: {exc}") from exc
    postings: list[RawPosting] = []
    seen: set[str] = set()
    for page in range(1, MAX_PAGES + 1):
        params: dict[str, str | int] = {**filters, "sort": "recent", "page": page}
        payload = client.get_json(API_URL, params=params)
        jobs = payload.get("jobs") if isinstance(payload, dict) else None
        parsed = parse_jobs(payload, board)
        new = [p for p in parsed if p.req_id not in seen]
        seen.update(p.req_id for p in new)
        postings += [p for p in new if not _old(p)]
        if not jobs or not new or all(_old(p) for p in new):
            break
    else:
        logger.warning(
            "%s: stopped at %d pages (%d jobs); narrow the search to see the rest",
            board.org,
            MAX_PAGES,
            len(postings),
        )
    return postings
