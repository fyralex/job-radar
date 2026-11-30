"""Parser tests against recorded public board responses (tests/fixtures), plus
small inline cases for each platform's quirks."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import responses

from job_radar.http import HttpClient
from job_radar.sources import (
    PLATFORMS,
    ashby,
    attribution,
    breezy,
    greenhouse,
    himalayas,
    is_aggregator,
    jobicy,
    jobvite,
    jsonld,
    lever,
    recruitee,
    teamtailor,
    workable,
)
from job_radar.sources.common import US_REMOTE, BoardFetchError, RawPosting
from tests.conftest import fixture_json, fixture_text, make_board


def _complete(postings: list[RawPosting]) -> None:
    assert postings
    for p in postings:
        assert p.title and p.title == " ".join(p.title.split())
        assert p.req_id
        assert p.url.startswith("http")
        assert p.org == "Example Org"
        assert p.board_key == "1"


class TestGreenhouse:
    def test_fixture(self) -> None:
        postings = greenhouse.parse_jobs(
            fixture_json("greenhouse.json"), make_board("greenhouse", "gitlab")
        )
        _complete(postings)
        first = postings[0]
        assert first.location == "Remote, United States"
        assert first.posted_age_days is not None
        assert first.url.startswith("https://job-boards.greenhouse.io/gitlab/jobs/")

    def test_offices_and_us_remote_locations(self) -> None:
        job = {
            "id": 1,
            "title": "Engineer",
            "location": {"name": "United States"},
            "offices": [{"name": "Remote (United States)"}],
            "absolute_url": "https://example.com/1",
        }
        board = make_board("greenhouse", "x", use_offices=True)
        assert greenhouse.parse_jobs({"jobs": [job]}, board)[0].location == (
            "United States; Remote (United States)"
        )
        board = make_board("greenhouse", "x", us_remote_locations=["United States"])
        assert greenhouse.parse_jobs({"jobs": [job]}, board)[0].location == US_REMOTE

    def test_bad_payload(self) -> None:
        with pytest.raises(BoardFetchError):
            greenhouse.parse_jobs({"error": "nope"}, make_board("greenhouse", "x"))


class TestLever:
    def test_fixture(self) -> None:
        postings = lever.parse_jobs(fixture_json("lever.json"), make_board("lever", "spotify"))
        _complete(postings)
        assert postings[0].workplace == "hybrid"
        assert postings[0].employment_type == "full_time"
        assert "/" in (postings[3].location or "")  # allLocations joined

    def test_remote_flag_and_undated(self) -> None:
        job = {
            "id": "a",
            "text": "Engineer",
            "hostedUrl": "https://jobs.lever.co/x/a",
            "workplaceType": "remote",
            "country": "US",
            "createdAt": 1_600_000_000_000,
            "categories": {"location": "United States", "allLocations": ["United States"]},
        }
        posting = lever.parse_jobs([job], make_board("lever", "x"))[0]
        assert posting.location == f"United States / {US_REMOTE}"
        assert posting.posted_age_days is not None
        undated = lever.parse_jobs([job], make_board("lever", "x", undated=True))[0]
        assert undated.posted_age_days is None

    def test_unspecified_workplace_is_none(self) -> None:
        job = {"id": "a", "text": "Engineer", "workplaceType": "unspecified", "categories": {}}
        assert lever.parse_jobs([job], make_board("lever", "x"))[0].workplace is None


class TestAshby:
    def test_fixture(self) -> None:
        postings = ashby.parse_jobs(fixture_json("ashby.json"), make_board("ashby", "linear"))
        _complete(postings)
        assert all(p.workplace == "remote" for p in postings)
        assert any(p.location and US_REMOTE in p.location for p in postings)

    def test_empty_board_is_valid(self) -> None:
        assert ashby.parse_jobs({"jobs": []}, make_board("ashby", "x")) == []

    def test_unlisted_jobs_are_skipped(self) -> None:
        payload = {"jobs": [{"id": "1", "title": "Engineer", "isListed": False}]}
        assert ashby.parse_jobs(payload, make_board("ashby", "x")) == []


class TestWorkable:
    def test_fixture_groups_rows_by_shortcode(self) -> None:
        payload = fixture_json("workable.json")
        postings = workable.parse_jobs(payload, make_board("workable", "huggingface"))
        _complete(postings)
        assert len({p.req_id for p in postings}) == len(postings)
        assert len(postings) <= len(payload["jobs"])

    def test_multi_location_rows(self) -> None:
        rows = [
            {"shortcode": "A1", "title": "Engineer", "city": "Austin", "state": "Texas",
             "country": "United States", "published_on": "2026-01-01"},
            {"shortcode": "A1", "title": "Engineer", "city": "Denver", "state": "Colorado",
             "country": "United States", "published_on": "2026-01-01"},
        ]  # fmt: skip
        postings = workable.parse_jobs({"jobs": rows}, make_board("workable", "x"))
        assert len(postings) == 1
        assert (
            postings[0].location == "Austin, Texas, United States / Denver, Colorado, United States"
        )


class TestTeamtailor:
    def test_fixture(self) -> None:
        postings = teamtailor.parse_feed(
            fixture_json("teamtailor.json"), make_board("teamtailor", "career.teamtailor.com")
        )
        _complete(postings)
        assert postings[0].employment_type == "full_time"
        assert postings[0].location and "Stockholm" in postings[0].location

    def test_board_url_accepts_scheme(self) -> None:
        board = make_board("teamtailor", "https://careers.example.com/")
        assert teamtailor.board_url(board) == "https://careers.example.com"


class TestBreezy:
    def test_fixture(self) -> None:
        postings = breezy.parse_positions(
            fixture_json("breezy.json"), make_board("breezy", "breezy-hr")
        )
        _complete(postings)

    def test_us_remote_keeps_city(self) -> None:
        pos = {
            "id": "p1",
            "name": "Engineer",
            "url": "https://x.breezy.hr/p/p1",
            "type": {"id": "fullTime", "name": "Full-Time"},
            "location": {
                "city": "Austin",
                "state": {"name": "Texas"},
                "country": {"id": "US", "name": "United States"},
                "is_remote": True,
            },
        }
        posting = breezy.parse_positions([pos], make_board("breezy", "x"))[0]
        assert posting.location == f"Austin, Texas, United States / {US_REMOTE}"
        assert posting.workplace == "remote"
        assert posting.employment_type == "full_time"


class TestJobvite:
    def test_fixture_groups_locations(self) -> None:
        board = make_board("jobvite", "q6NaVfwI/tylertech", us_remote_locations=["United States"])
        postings = jobvite.parse_feed(fixture_text("jobvite.xml"), board)
        _complete(postings)
        assert len({p.req_id for p in postings}) == len(postings)
        assert any(p.location and "; " in p.location for p in postings)
        assert any(p.location == US_REMOTE for p in postings)
        assert postings[0].url.startswith("https://jobs.jobvite.com/tylertech/job/")

    def test_bad_xml(self) -> None:
        with pytest.raises(BoardFetchError):
            jobvite.parse_feed("<result><job>", make_board("jobvite", "c/s"))


class TestRecruitee:
    def test_fixture(self) -> None:
        postings = recruitee.parse_offers(
            fixture_json("recruitee.json"), make_board("recruitee", "bunq")
        )
        _complete(postings)
        assert postings[0].workplace == "hybrid"
        assert postings[0].employment_type == "full_time"
        assert postings[0].location == "Amsterdam, Netherlands"

    def test_state_codes_only_count_in_the_us(self) -> None:
        offer = {
            "id": 1,
            "title": "Engineer",
            "remote": False,
            "locations": [
                {"city": "Austin", "state_code": "TX", "country_code": "US"},
                {"city": "Port Harcourt", "state_code": "RI", "country_code": "NG",
                 "country": "Nigeria"},
            ],
        }  # fmt: skip
        posting = recruitee.parse_offers({"offers": [offer]}, make_board("recruitee", "x"))[0]
        assert posting.location == "Austin, TX; Port Harcourt, Nigeria"

    def test_remote_only_us_when_every_location_is_us(self) -> None:
        austin = {"city": "Austin", "state_code": "TX", "country_code": "US"}
        offer = {"id": 1, "title": "Engineer", "remote": True, "locations": [austin]}
        posting = recruitee.parse_offers({"offers": [offer]}, make_board("recruitee", "x"))[0]
        assert posting.location == f"{US_REMOTE}; Austin, TX"


class TestJsonLd:
    def test_fixture(self) -> None:
        board = make_board("jsonld", "https://career.teamtailor.com/jobs/8742767")
        postings = jsonld.parse_page(fixture_text("jsonld.html"), board)
        _complete(postings)
        assert postings[0].employment_type == "full_time"

    def test_telecommute_with_only_a_country_is_us_remote(self) -> None:
        html = """<script type="application/ld+json">{"@context": "https://schema.org",
          "@graph": [{"@type": "JobPosting", "title": "Engineer", "url": "/jobs/1",
          "jobLocationType": "TELECOMMUTE",
          "applicantLocationRequirements": {"@type": "Country", "name": "US"}}]}</script>"""
        board = make_board("jsonld", "https://example.com/careers")
        posting = jsonld.parse_page(html, board)[0]
        assert posting.location == US_REMOTE
        assert posting.url == "https://example.com/jobs/1"
        assert posting.workplace == "remote"


class TestJobicy:
    BOARD = make_board("jobicy", "geo=usa&industry=engineering")

    def test_fixture(self) -> None:
        postings = jobicy.parse_jobs(fixture_json("jobicy.json"), self.BOARD)
        assert len(postings) == 4
        for p in postings:
            assert p.board_key == "1"
            assert p.req_id
            assert p.url.startswith("https://jobicy.com/jobs/")
            assert p.workplace == "remote"
            assert p.employment_type == "full_time"
            assert p.posted_age_days is not None
        # Each posting is the employer's, not the board's, so keys match employer boards.
        assert [p.org for p in postings] == ["Homebound", "TeamSnap", "Juniper Square",
                                             "hims & hers"]  # fmt: skip
        assert postings[2].location == US_REMOTE  # "Canada,  USA"

    @pytest.mark.parametrize(
        ("geo", "location"),
        [
            ("USA", US_REMOTE),
            ("Anywhere", US_REMOTE),
            ("EMEA,  LATAM,  Canada,  USA", US_REMOTE),
            ("Europe,  UK", "Remote - Europe, UK"),
            ("", "Remote"),
            (None, "Remote"),
        ],
    )
    def test_location(self, geo: str | None, location: str) -> None:
        assert jobicy.job_location(geo) == location

    def test_contract_and_entities(self) -> None:
        job = {"id": 7, "url": "https://jobicy.com/jobs/7", "jobTitle": "R&amp;D  Engineer",
               "companyName": "", "jobType": ["Contract"], "jobGeo": "USA"}  # fmt: skip
        posting = jobicy.parse_jobs({"jobs": [job]}, self.BOARD)[0]
        assert posting.title == "R&D Engineer"
        assert posting.org == "Example Org"  # no company name: the board's org
        assert posting.employment_type == "contract"

    def test_query(self) -> None:
        assert jobicy.parse_query("?geo=usa&tag=python,react&industry=") == {
            "geo": "usa",
            "tag": "python,react",
        }
        with pytest.raises(ValueError, match="sort"):
            jobicy.parse_query("geo=usa&sort=new")
        with pytest.raises(ValueError, match="at least one filter"):
            jobicy.parse_query("industry=")

    def test_bad_payload(self) -> None:
        with pytest.raises(BoardFetchError):
            jobicy.parse_jobs({"success": False, "error": "bad geo"}, self.BOARD)
        with pytest.raises(BoardFetchError):
            jobicy.parse_jobs({"jobs": "none"}, self.BOARD)

    def test_aggregator_and_attribution(self) -> None:
        assert is_aggregator("jobicy")
        assert not is_aggregator("greenhouse")
        assert attribution("jobicy") == {"name": "Jobicy", "url": "https://jobicy.com"}
        assert attribution("greenhouse") is None

    @responses.activate
    def test_fetch_follows_the_cursor(self, client_no_wait: HttpClient) -> None:
        responses.get("https://jobicy.com/robots.txt", body="User-agent: *\nAllow: /\n")
        job = {"jobTitle": "Engineer", "companyName": "Acme", "jobGeo": "USA"}
        first = {"jobs": [{**job, "id": 1, "url": "https://jobicy.com/jobs/1"}], "nextCursor": "c2"}
        last = {"jobs": [{**job, "id": 2, "url": "https://jobicy.com/jobs/2"}], "nextCursor": None}
        page2 = responses.get(
            "https://jobicy.com/api/jobs",
            json=last,
            match=[responses.matchers.query_param_matcher(
                {"geo": "usa", "industry": "engineering", "count": "100", "cursor": "c2"})],
        )  # fmt: skip
        page1 = responses.get(
            "https://jobicy.com/api/jobs",
            json=first,
            match=[responses.matchers.query_param_matcher(
                {"geo": "usa", "industry": "engineering", "count": "100"})],
        )  # fmt: skip
        postings = jobicy.fetch_board(client_no_wait, self.BOARD)
        assert [p.req_id for p in postings] == ["1", "2"]
        assert page1.call_count == page2.call_count == 1

    @responses.activate
    def test_fetch_stops_on_a_page_with_nothing_new(self, client_no_wait: HttpClient) -> None:
        responses.get("https://jobicy.com/robots.txt", body="User-agent: *\nAllow: /\n")
        job = {"id": 1, "url": "https://jobicy.com/jobs/1", "jobTitle": "Engineer"}
        api = responses.get(
            "https://jobicy.com/api/jobs", json={"jobs": [job], "nextCursor": "again"}
        )
        assert len(jobicy.fetch_board(client_no_wait, self.BOARD)) == 1
        assert api.call_count == 2

    @responses.activate
    def test_fetch_warns_at_the_page_cap(
        self,
        client_no_wait: HttpClient,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(jobicy, "MAX_PAGES", 2)
        responses.get("https://jobicy.com/robots.txt", body="User-agent: *\nAllow: /\n")
        for n in (1, 2):
            job = {"id": n, "url": f"https://jobicy.com/jobs/{n}", "jobTitle": "Engineer"}
            responses.get(
                "https://jobicy.com/api/jobs", json={"jobs": [job], "nextCursor": f"c{n + 1}"}
            )
        assert len(jobicy.fetch_board(client_no_wait, self.BOARD)) == 2
        assert "stopped at 2 pages (2 jobs)" in caplog.text

    def test_fetch_rejects_a_bad_slug(self, client_no_wait: HttpClient) -> None:
        with pytest.raises(BoardFetchError, match="unknown Jobicy filter"):
            jobicy.fetch_board(client_no_wait, make_board("jobicy", "q=python"))


class TestHimalayas:
    BOARD = make_board("himalayas", "q=software engineer&country=US")
    NOW = datetime(2026, 11, 30, 18, tzinfo=UTC)

    def test_fixture(self) -> None:
        postings = himalayas.parse_jobs(fixture_json("himalayas.json"), self.BOARD, self.NOW)
        assert len(postings) == 4
        for p in postings:
            assert p.board_key == "1"
            assert p.req_id.startswith("https://himalayas.app/companies/")
            # Terms 113(a): the Apply link is the API's applicationLink, unchanged.
            assert p.url.endswith("?utm_source=api")
            assert p.workplace == "remote"
            assert p.employment_type == "full_time"
            assert p.location == US_REMOTE  # every fixture job lists the United States
            assert p.posted_age_days is not None
        assert [p.org for p in postings[2:]] == ["PSI Services LLC", "Surge AI"]
        assert postings[2].title == "Senior Certification Exam Developer"

    @pytest.mark.parametrize(
        ("restrictions", "location"),
        [
            (["United States"], US_REMOTE),
            (["Canada", "United States"], US_REMOTE),
            ([], US_REMOTE),  # no restriction: open anywhere
            (None, US_REMOTE),
            (["Canada"], "Remote - Canada"),
            (["Germany", "France", "Spain", "Italy", "Poland"],
             "Remote - Germany, France, Spain (+2 more)"),
        ],
    )  # fmt: skip
    def test_location(self, restrictions: list[str] | None, location: str) -> None:
        assert himalayas.job_location(restrictions) == location

    def test_expired_jobs_are_skipped(self) -> None:
        now = self.NOW.timestamp()
        job = {"title": "Engineer", "companyName": "Acme", "employmentType": "Contractor",
               "applicationLink": "https://himalayas.app/x?utm_source=api", "guid": "g",
               "pubDate": now - 86400, "locationRestrictions": ["United States"]}  # fmt: skip
        live = himalayas.parse_jobs(
            {"jobs": [{**job, "expiryDate": now + 60}]}, self.BOARD, self.NOW
        )
        assert [(p.employment_type, p.posted_age_days) for p in live] == [("contract", 1)]
        gone = {**job, "expiryDate": now - 60}
        assert himalayas.parse_jobs({"jobs": [gone]}, self.BOARD, self.NOW) == []

    def test_query(self) -> None:
        assert himalayas.parse_query("q=data engineer&country=US&seniority=") == {
            "q": "data engineer",
            "country": "US",
        }
        with pytest.raises(ValueError, match="unknown Himalayas filter 'sort'"):
            himalayas.parse_query("q=x&sort=salaryDesc")
        with pytest.raises(ValueError, match="at least one filter"):
            himalayas.parse_query("country=")

    def test_bad_payload(self) -> None:
        with pytest.raises(BoardFetchError):
            himalayas.parse_jobs({"error": "nope"}, self.BOARD)

    @staticmethod
    def _job(n: int, age_days: int) -> dict[str, object]:
        published = datetime.now(tz=UTC).timestamp() - age_days * 86400
        return {"title": f"Engineer {n}", "companyName": "Acme", "guid": f"g{n}",
                "applicationLink": f"https://himalayas.app/{n}", "pubDate": published}  # fmt: skip

    @responses.activate
    def test_fetch_pages_until_a_page_has_nothing_new(self, client_no_wait: HttpClient) -> None:
        responses.get("https://himalayas.app/robots.txt", body="User-agent: *\nAllow: /\n")
        expired = {**self._job(3, 1), "expiryDate": 1}
        pages = {
            1: [self._job(1, 40), self._job(2, 1)],  # old jobs are kept: filters run at read time
            2: [expired],  # nothing to keep, but a new job: keep paging
            3: [self._job(4, 2)],
            4: [self._job(1, 40), self._job(2, 1)],  # all seen already: stop
            5: [self._job(5, 1)],
        }
        query = {"q": "software engineer", "country": "US", "sort": "recent"}
        calls = {
            n: responses.get(
                "https://himalayas.app/jobs/api/search",
                json={"jobs": jobs},
                match=[responses.matchers.query_param_matcher({**query, "page": str(n)})],
            )
            for n, jobs in pages.items()
        }
        postings = himalayas.fetch_board(client_no_wait, self.BOARD)
        assert [p.title for p in postings] == ["Engineer 1", "Engineer 2", "Engineer 4"]
        assert [calls[n].call_count for n in pages] == [1, 1, 1, 1, 0]

    @responses.activate
    def test_fetch_stops_on_an_empty_page_and_warns_at_the_cap(
        self,
        client_no_wait: HttpClient,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        responses.get("https://himalayas.app/robots.txt", body="User-agent: *\nAllow: /\n")
        url = "https://himalayas.app/jobs/api/search"
        responses.get(url, json={"jobs": [self._job(1, 1)]})
        responses.get(url, json={"jobs": []})
        assert len(himalayas.fetch_board(client_no_wait, self.BOARD)) == 1
        assert "stopped at" not in caplog.text

        monkeypatch.setattr(himalayas, "MAX_PAGES", 2)
        responses.replace(responses.GET, url, json={"jobs": [self._job(1, 1)]})
        responses.add(responses.GET, url, json={"jobs": [self._job(2, 1)]})
        assert len(himalayas.fetch_board(client_no_wait, self.BOARD)) == 2
        assert "stopped at 2 pages (2 jobs)" in caplog.text

    def test_aggregator_and_attribution(self) -> None:
        assert is_aggregator("himalayas")
        assert attribution("himalayas") == {"name": "Himalayas", "url": "https://himalayas.app"}


@responses.activate
def test_fetch_board_goes_through_polite_client(client_no_wait: HttpClient) -> None:
    responses.get("https://boards-api.greenhouse.io/robots.txt", body="User-agent: *\nAllow: /\n")
    responses.get(
        "https://boards-api.greenhouse.io/v1/boards/gitlab/jobs",
        json=fixture_json("greenhouse.json"),
    )
    postings = greenhouse.fetch_board(client_no_wait, make_board("greenhouse", "gitlab"))
    assert len(postings) == 4
    sent = responses.calls[1].request
    assert str(sent.headers["User-Agent"]).startswith("job-radar/")


def test_every_platform_exports_the_contract() -> None:
    for key, module in PLATFORMS.items():
        assert module.PLATFORM_NAME, key
        assert module.SLUG_HELP, key
        assert isinstance(module.OPTIONS, dict), key
        assert module.board_url(make_board(key, "https://example.com/x")).startswith("https://")
