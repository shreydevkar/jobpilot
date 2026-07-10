from jobpilot.score.jd_fetcher import JDFetcher, looks_like_jd

REAL_JD = """
Software Engineer, New Grad

About the role
You will join our platform team and build high-throughput payment infrastructure
that moves billions of dollars a year. You'll collaborate with product and design
to ship features end to end, own services in production, and participate in an
on-call rotation once you have ramped up.

Requirements
- BS in Computer Science or a related field, graduating by summer 2027
- Strong fundamentals in Python, SQL, and distributed systems
- Familiarity with FastAPI or a comparable web framework

Benefits
We offer competitive compensation, equity, and comprehensive health coverage.
Acme is an equal opportunity employer.
"""

# What a careers-page listing actually scrapes down to: a wall of link labels.
CAREERS_LISTING = """
Find your next role at Optiver
Department
Location
Level
Filters
AI Engineer
Shanghai
Experienced
Technology
Head of AI Engineering, Shanghai
Shanghai
Experienced
Technology
Compliance Surveillance Analyst
Chicago
Experienced
Risk, Finance & Legal
Global Mobility Manager
Amsterdam
Experienced
People
Software Engineer
Austin
Graduate
Technology
""" * 3


def test_real_jd_is_accepted():
    assert looks_like_jd(REAL_JD) is True


def test_careers_listing_is_rejected():
    """The Optiver bug: nav/listing text scored as if it were the JD."""
    assert looks_like_jd(CAREERS_LISTING) is False


def test_short_js_shell_is_rejected():
    assert looks_like_jd("Loading...") is False
    assert looks_like_jd("") is False


def test_prose_without_markers_is_rejected():
    prose = "We are a company. " * 40  # long, sentence-like, but no JD markers
    assert looks_like_jd(prose) is False


class FakeHTTP:
    def __init__(self, body: str):
        self.body = body

    def get_text(self, url: str) -> str:
        return self.body

    def close(self):
        pass


def test_fetch_rejects_listing_page_returns_none():
    fetcher = JDFetcher(http=FakeHTTP(f"<html><body>{CAREERS_LISTING}</body></html>"))
    assert fetcher.fetch("https://optiver.com/working-at-optiver/career-opportunities/1234/") is None


def test_fetch_accepts_real_jd_html():
    fetcher = JDFetcher(http=FakeHTTP(f"<html><body><main>{REAL_JD}</main></body></html>"))
    text = fetcher.fetch("https://example.com/jobs/1")
    assert text and "distributed systems" in text


def test_structured_api_payload_skips_the_heuristic():
    """Greenhouse's API returns the JD itself; don't second-guess it."""
    payload = '{"content": "<p>' + ("Build things. " * 50) + '</p>"}'
    fetcher = JDFetcher(http=FakeHTTP(payload))
    text = fetcher.fetch("https://job-boards.greenhouse.io/acme/jobs/123")
    assert text and "Build things." in text  # no JD markers, still accepted
