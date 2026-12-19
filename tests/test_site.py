"""The documentation site modules without a browser or the network: catalogue, links file and session requests."""

import json
import sys

import pytest

from gwdocs.site.catalogue import (
    CATALOGUE_PATH,
    PdfInfo,
    SiteDoc,
    modified_date,
    newest_version,
    normalize_release,
    parse_catalogue,
    pdf_url,
    propose,
    selectors_path,
    site_path,
    title_key,
)
from gwdocs.site.links import LINKS_FILE, confirmed_links, is_pdf_name, read_links, write_links
from gwdocs.site.session import LOGIN_HOST, PASSWORD_ENV, USER_ENV, SiteError, SiteSession, _login, credentials, scrub

PUBLISHED = "Fri, 31 Jul 2026 10:00:00 GMT"
OLDER = "Mon, 02 Mar 2026 10:00:00 GMT"


def site_doc(url: str, title: str = "PolicyCenter Configuration", versions=("2026.07",), language: str = "en") -> SiteDoc:
    return SiteDoc(id=f"id-{url}", title=title, url=url, versions=tuple(versions), language=language)


def library_doc(name: str = "PolicyCenter Configuration Guide", release: str = "2026.07.0", revision: str = "2026-07-31", source_file: str = "ConfigPC.pdf") -> dict:
    return {"doc_id": "policycenter-configuration-guide", "document_name": name, "release": release, "revision": revision, "source_file": source_file}


def serving(pdfs: dict[str, str]):
    """A `pdf_info` that serves `<url>/pdf/ConfigPC.pdf` for the URLs in `pdfs` (URL -> Last-Modified)."""
    calls = []

    def pdf_info(doc_url, name):
        calls.append((doc_url, name))
        if doc_url not in pdfs or name != "ConfigPC.pdf":
            return None
        return PdfInfo(url=pdf_url(doc_url, name), etag=f'"etag-{doc_url}"', last_modified=pdfs[doc_url])

    pdf_info.calls = calls
    return pdf_info


# --- catalogue ---------------------------------------------------------------------------------------


def test_parse_catalogue_keeps_documents_with_an_id_and_a_url():
    payload = [
        {
            "id": "a1",
            "title": "PolicyCenter Configuration",
            "url": "/cloud/is/202607/configpc/",
            "platformProductVersions": [{"version": {"name": "2026.07"}}, {"version": {"name": "2026.07"}}, {"version": {"name": "2026.03"}}],
            "language": {"code": "fr"},
        },
        {"id": "b2", "url": "cloud/other"},
        {"id": "", "url": "cloud/no-id"},
        {"id": "c3"},
        "not a document",
    ]
    assert parse_catalogue(payload) == [
        SiteDoc(id="a1", title="PolicyCenter Configuration", url="cloud/is/202607/configpc", versions=("2026.07", "2026.03"), language="fr"),
        SiteDoc(id="b2", title="", url="cloud/other", versions=(), language="en"),
    ]


def test_parse_catalogue_refuses_an_answer_that_is_not_a_list():
    with pytest.raises(ValueError, match="not a list"):
        parse_catalogue({"message": "Resource not available"})


@pytest.mark.parametrize(
    ("cover", "site"),
    [("Gosu Reference Guide", "Gosu Reference"), ("Observability Guide", "InsuranceSuite Observability"), ("Cloud Standards", "Guidewire Cloud Standards")],
)
def test_title_key_ignores_guide_guidewire_and_insurancesuite(cover, site):
    assert title_key(cover) == title_key(site)


def test_title_key_keeps_distinctive_words():
    assert title_key("PolicyCenter Configuration Guide") != title_key("BillingCenter Configuration Guide")


@pytest.mark.parametrize(("release", "expected"), [("2026.07.0", "2026.07"), ("2026.07", "2026.07"), ("Latest", ""), (None, ""), ("Laslenas", "Laslenas")])
def test_normalize_release_spells_the_library_release_like_the_site(release, expected):
    assert normalize_release(release) == expected


def test_site_path_pdf_url_and_selectors_path():
    assert site_path("https://docs.guidewire.com/cloud/is/202607/configpc/?x=1#top") == "cloud/is/202607/configpc"
    assert site_path("/cloud/is/202607/configpc/") == "cloud/is/202607/configpc"
    assert pdf_url("/cloud/is/202607/configpc/", "Config PC.pdf") == "https://docs.guidewire.com/cloud/is/202607/configpc/pdf/Config%20PC.pdf"
    assert selectors_path("a/b c") == "/api/v2/selectors?docId=a%2Fb%20c"
    assert CATALOGUE_PATH.startswith("/safeConfig/")


def test_modified_date_reads_a_last_modified_header():
    assert modified_date(PUBLISHED) == "2026-07-31"
    assert modified_date("") == "" and modified_date("not a date") == ""


def test_propose_a_single_candidate_matching_the_title_without_guide():
    proposal = propose(library_doc(), [site_doc("cloud/is/202607/configpc")], serving({"cloud/is/202607/configpc": PUBLISHED}))
    assert proposal == {
        "status": "proposed",
        "site_id": "id-cloud/is/202607/configpc",
        "url": "cloud/is/202607/configpc",
        "title": "PolicyCenter Configuration",
        "versions": ["2026.07"],
        "pdf": "ConfigPC.pdf",
        "etags": {"cloud/is/202607/configpc": '"etag-cloud/is/202607/configpc"'},
    }


def test_propose_needs_the_pdf_of_the_library_on_the_candidate():
    pdf_info = serving({"cloud/is/202607/configpc": PUBLISHED})
    docs = [site_doc("cloud/no-pdf"), site_doc("cloud/is/202607/configpc")]
    assert propose(library_doc(), docs, pdf_info)["url"] == "cloud/is/202607/configpc"
    assert pdf_info.calls == [("cloud/no-pdf", "ConfigPC.pdf"), ("cloud/is/202607/configpc", "ConfigPC.pdf")]


def test_propose_skips_other_titles_and_other_languages_without_asking_for_their_pdf():
    pdf_info = serving({"cloud/fr": PUBLISHED, "cloud/billing": PUBLISHED})
    docs = [site_doc("cloud/fr", language="fr"), site_doc("cloud/billing", title="BillingCenter Configuration")]
    assert propose(library_doc(), docs, pdf_info) == {"status": "unmatched", "pdf": "ConfigPC.pdf"}
    assert pdf_info.calls == []


def test_propose_without_a_source_file_is_unmatched():
    assert propose(library_doc(source_file=""), [site_doc("cloud/a")], serving({"cloud/a": PUBLISHED})) == {"status": "unmatched", "pdf": ""}


def test_propose_breaks_a_tie_by_the_release_2026_07_0_being_2026_07():
    docs = [site_doc("cloud/is/202603/configpc", versions=("2026.03",)), site_doc("cloud/is/202607/configpc", versions=("2026.07",))]
    pdf_info = serving({"cloud/is/202603/configpc": OLDER, "cloud/is/202607/configpc": OLDER})
    proposal = propose(library_doc(revision="2026-01-01"), docs, pdf_info)
    assert proposal["status"] == "proposed" and proposal["url"] == "cloud/is/202607/configpc"
    assert proposal["etags"] == {}


def test_propose_breaks_a_tie_by_the_publication_date_equal_to_the_revision():
    docs = [site_doc("cloud/a"), site_doc("cloud/b")]
    proposal = propose(library_doc(), docs, serving({"cloud/a": OLDER, "cloud/b": PUBLISHED}))
    assert proposal["status"] == "proposed" and proposal["url"] == "cloud/b"
    assert proposal["etags"] == {"cloud/b": '"etag-cloud/b"'}


def test_propose_lists_the_candidates_when_still_ambiguous():
    docs = [site_doc("cloud/a", versions=("2025.11",)), site_doc("cloud/b", versions=("2025.11",))]
    proposal = propose(library_doc(), docs, serving({"cloud/a": OLDER, "cloud/b": OLDER}))
    assert proposal == {
        "status": "ambiguous",
        "pdf": "ConfigPC.pdf",
        "candidates": [
            {"site_id": "id-cloud/a", "url": "cloud/a", "title": "PolicyCenter Configuration", "versions": ["2025.11"]},
            {"site_id": "id-cloud/b", "url": "cloud/b", "title": "PolicyCenter Configuration", "versions": ["2025.11"]},
        ],
    }


def test_propose_records_no_etag_when_the_publication_date_differs_from_the_revision():
    proposal = propose(library_doc(), [site_doc("cloud/a")], serving({"cloud/a": OLDER}))
    assert proposal["status"] == "proposed" and proposal["etags"] == {}


def selectors(*versions: tuple[str, str]) -> dict:
    return {"matchingVersionSelector": {"allVersions": [{"label": label, "url": url} for label, url in versions]}}


def test_newest_version_answers_a_newer_release():
    answer = selectors(("2026.03", "/cloud/is/202603/configpc/"), ("2026.07", "cloud/is/202607/configpc"), ("latest", "cloud/is/latest/configpc"))
    assert newest_version(answer, "cloud/is/202603/configpc") == ("2026.07", "cloud/is/202607/configpc")


def test_newest_version_gives_no_answer_when_already_the_newest():
    answer = selectors(("2026.03", "cloud/is/202603/configpc"), ("2026.07", "cloud/is/202607/configpc"))
    assert newest_version(answer, "/cloud/is/202607/configpc/") is None


def test_newest_version_gives_no_answer_when_the_current_url_is_not_listed():
    answer = selectors(("2026.03", "cloud/is/202603/configpc"), ("2026.07", "cloud/is/202607/configpc"))
    assert newest_version(answer, "cloud/is/202511/configpc") is None
    assert newest_version({"message": "not found"}, "cloud/is/202603/configpc") is None


# --- links file ------------------------------------------------------------------------------------


def test_links_round_trip(tmp_path):
    assert read_links(tmp_path / "library") == {}
    links = {"z-doc": {"status": "unmatched", "pdf": "Z.pdf"}, "a-doc": {"status": "confirmed", "url": "cloud/a", "pdf": "A.pdf", "etags": {"cloud/a": '"1"'}}}
    write_links(tmp_path / "library", links)
    assert read_links(tmp_path / "library") == links
    stored = json.loads((tmp_path / "library" / LINKS_FILE).read_text(encoding="utf-8"))
    assert list(stored["documents"]) == ["a-doc", "z-doc"]
    assert [p.name for p in (tmp_path / "library").iterdir()] == [LINKS_FILE]


@pytest.mark.parametrize("text", ["{not json", '{"documents": []}', '{"documents": {"a": "confirmed"}}', "[]"])
def test_a_malformed_links_file_is_an_error(tmp_path, text):
    (tmp_path / LINKS_FILE).write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=LINKS_FILE):
        read_links(tmp_path)


def test_confirmed_links_keeps_the_confirmed_entries():
    links = {"b": {"status": "confirmed", "url": "cloud/b", "pdf": "B.pdf"}, "a": {"status": "proposed", "url": "cloud/a", "pdf": "A.pdf"}}
    assert confirmed_links(links) == {"b": links["b"]}


@pytest.mark.parametrize("missing", ["url", "pdf"])
def test_a_confirmed_link_without_url_or_pdf_is_an_error(missing):
    entry = {"status": "confirmed", "url": "cloud/a", "pdf": "A.pdf"}
    del entry[missing]
    with pytest.raises(ValueError, match="the confirmed link of a-doc needs `url` and `pdf`"):
        confirmed_links({"a-doc": entry})


# --- session -----------------------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, url, status=200, body=b"", headers=None, payload=None):
        self.url, self.status, self._body, self.headers, self._payload = url, status, body, headers or {}, payload

    def body(self):
        return self._body

    def json(self):
        if self._payload is None:
            raise ValueError("Unexpected token <")
        return self._payload


class FakeRequest:
    """Playwright's request context: answers by URL and records what was asked; redirects must never be followed."""

    def __init__(self, answers: dict[str, FakeResponse]):
        self.answers, self.calls = answers, []

    def get(self, url, headers=None, max_redirects=None):
        assert max_redirects == 0, f"{url} requested with max_redirects={max_redirects!r}"
        self.calls.append((url, headers))
        if url not in self.answers:
            raise ConnectionError(f"net::ERR_FAILED at {url}")
        return self.answers[url]


PDF_URL = "https://docs.guidewire.com/cloud/a/pdf/A.pdf"


def test_credentials_come_from_the_environment():
    assert credentials({USER_ENV: "user", PASSWORD_ENV: "secret"}) == ("user", "secret")


@pytest.mark.parametrize("environ", [{}, {USER_ENV: "user"}, {PASSWORD_ENV: "secret"}])
def test_missing_credentials_name_both_variables(environ):
    with pytest.raises(SiteError) as error:
        credentials(environ)
    assert USER_ENV in str(error.value) and PASSWORD_ENV in str(error.value)
    assert "secret" not in str(error.value)


def test_scrub_hides_the_credentials():
    assert scrub("user typed secret for user", ("user", "secret", "")) == "<redacted> typed <redacted> for <redacted>"


def test_session_json_returns_the_answer():
    request = FakeRequest({"https://docs.guidewire.com/userInformation": FakeResponse("https://docs.guidewire.com/userInformation", payload={"isLoggedIn": True})})
    assert SiteSession(request).json("/userInformation") == {"isLoggedIn": True}


def test_session_json_refuses_a_status_other_than_200():
    url = "https://docs.guidewire.com/api/v2/selectors?docId=x"
    session = SiteSession(FakeRequest({url: FakeResponse(url, status=404, payload={})}))
    with pytest.raises(SiteError, match=r"^docs\.guidewire\.com/api/v2/selectors: HTTP 404$"):
        session.json("/api/v2/selectors?docId=x")


def test_session_json_refuses_an_answer_that_is_not_json():
    url = "https://docs.guidewire.com/userInformation"
    session = SiteSession(FakeRequest({url: FakeResponse(url, body=b"<html>")}))
    with pytest.raises(SiteError, match="the answer is not JSON"):
        session.json("/userInformation")


def test_session_turns_a_failed_request_into_a_site_error():
    session = SiteSession(FakeRequest({}), errors=(ConnectionError,))
    with pytest.raises(SiteError, match=r"^docs\.guidewire\.com/userInformation: net::ERR_FAILED"):
        session.json("/userInformation")
    with pytest.raises(SiteError, match="net::ERR_FAILED"):
        session.pdf_info("cloud/a", "A.pdf")


def test_pdf_info_reads_the_headers_of_a_pdf_with_a_range_request():
    headers = {"etag": '"abc"', "last-modified": PUBLISHED}
    request = FakeRequest({PDF_URL: FakeResponse(PDF_URL, status=206, body=b"%PDF-1.7 ...", headers=headers)})
    assert SiteSession(request).pdf_info("cloud/a", "A.pdf") == PdfInfo(url=PDF_URL, etag='"abc"', last_modified=PUBLISHED)
    assert request.calls == [(PDF_URL, {"Range": "bytes=0-1023"})]


def test_pdf_info_falls_back_to_last_modified_without_an_etag():
    request = FakeRequest({PDF_URL: FakeResponse(PDF_URL, body=b"%PDF-1.7", headers={"last-modified": PUBLISHED})})
    assert SiteSession(request).pdf_info("cloud/a", "A.pdf").etag == PUBLISHED


@pytest.mark.parametrize(("status", "body"), [(200, b"<!doctype html><html>"), (404, b"%PDF-1.7")])
def test_pdf_info_is_none_when_the_site_serves_no_pdf(status, body):
    request = FakeRequest({PDF_URL: FakeResponse(PDF_URL, status=status, body=body, headers={"etag": '"abc"'})})
    assert SiteSession(request).pdf_info("cloud/a", "A.pdf") is None


def test_download_writes_the_pdf(tmp_path):
    request = FakeRequest({PDF_URL: FakeResponse(PDF_URL, body=b"%PDF-1.7 whole file", headers={"etag": '"abc"'})})
    target = tmp_path / "1" / "A.pdf"
    assert SiteSession(request).download(PdfInfo(PDF_URL, '"abc"', PUBLISHED), target) == len(b"%PDF-1.7 whole file")
    assert target.read_bytes() == b"%PDF-1.7 whole file"
    assert request.calls == [(PDF_URL, None)]


@pytest.mark.parametrize(("status", "body"), [(200, b"<!doctype html>"), (403, b"%PDF-1.7")])
def test_download_refuses_what_is_not_a_pdf(tmp_path, status, body):
    request = FakeRequest({PDF_URL: FakeResponse(PDF_URL, status=status, body=body)})
    with pytest.raises(SiteError, match=rf"^docs\.guidewire\.com/cloud/a/pdf/A\.pdf: not a PDF \(HTTP {status}\)$"):
        SiteSession(request).download(PdfInfo(PDF_URL, '"abc"', PUBLISHED), tmp_path / "A.pdf")
    assert not (tmp_path / "A.pdf").exists()


def test_the_site_modules_do_not_import_playwright():
    import gwdocs.site.session  # noqa: F401

    assert not any(name == "playwright" or name.startswith("playwright.") for name in sys.modules)


def test_propose_records_no_etag_for_another_release_published_on_the_revision_date():
    proposal = propose(library_doc(), [site_doc("cloud/b", versions=("2026.11",))], serving({"cloud/b": PUBLISHED}))
    assert proposal["status"] == "proposed" and proposal["etags"] == {}


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_pdf_info_is_an_error_when_the_request_fails(status):
    request = FakeRequest({PDF_URL: FakeResponse(PDF_URL, status=status, body=b"busy")})
    with pytest.raises(SiteError, match=f"HTTP {status}"):
        SiteSession(request).pdf_info("cloud/a", "A.pdf")


# --- T7: links file validation -----------------------------------------------------------------------

UNSAFE_PDFS = [
    "../../outside.pdf",
    "..\\outside.pdf",
    "sub/A.pdf",
    "/tmp/outside.pdf",
    "C:\\Temp\\outside.pdf",
    "C:outside.pdf",
    "\\\\server\\share\\outside.pdf",
    "A.txt",
    "..",
    ".pdf",
    " ",
    "A.pdf\x00.pdf",
    "NUL .pdf",
    "COM¹.pdf",
    "LPT².pdf",
    "CONIN$.pdf",
    "conout$.pdf",
    ["A.pdf"],
    3,
]
UNSAFE_URLS = ["https://docs.guidewire.com/cloud/a", "//evil.example/cloud/a", "/cloud/a", "cloud/../../a", "..", "cloud\\a", "c:/cloud/a", ["cloud/a"], 3]


@pytest.mark.parametrize("pdf", UNSAFE_PDFS)
def test_a_confirmed_link_whose_pdf_is_not_a_single_pdf_file_name_is_an_error(pdf):
    with pytest.raises(ValueError) as error:
        confirmed_links({"a-doc": {"status": "confirmed", "url": "cloud/a", "pdf": pdf}})
    assert str(error.value) == f"{LINKS_FILE}: the confirmed link of a-doc has an invalid `pdf` {pdf!r}: expected a single file name ending in .pdf"


@pytest.mark.parametrize("url", UNSAFE_URLS)
def test_a_confirmed_link_whose_url_is_not_a_relative_site_path_is_an_error(url):
    with pytest.raises(ValueError) as error:
        confirmed_links({"a-doc": {"status": "confirmed", "url": url, "pdf": "A.pdf"}})
    assert str(error.value) == f"{LINKS_FILE}: the confirmed link of a-doc has an invalid `url` {url!r}: expected a relative site path such as cloud/is/202607/configpc"


@pytest.mark.parametrize("etags", [[], "x", {"cloud/a": 1}, {"cloud/a": None}, {"cloud/a": ["1"]}])
def test_a_confirmed_link_whose_etags_are_not_strings_by_url_is_an_error(etags):
    with pytest.raises(ValueError) as error:
        confirmed_links({"a-doc": {"status": "confirmed", "url": "cloud/a", "pdf": "A.pdf", "etags": etags}})
    assert str(error.value) == f"{LINKS_FILE}: the confirmed link of a-doc has invalid `etags` {etags!r}: expected an object of ETag strings by URL"


def test_a_confirmed_link_accepts_a_url_recorded_with_an_empty_etag():
    entry = {"status": "confirmed", "url": "cloud/a", "pdf": "A.pdf", "etags": {"cloud/a": "", "cloud/b": '"1"'}}
    assert confirmed_links({"a-doc": entry}) == {"a-doc": entry}


def test_a_confirmed_link_keeps_safe_names_and_paths():
    entry = {"status": "confirmed", "url": "cloud/is/202607/configpc", "pdf": "Config PC..v2.PDF", "etags": {"cloud/is/202607/configpc": '"1"'}}
    assert confirmed_links({"a-doc": entry}) == {"a-doc": entry}


# --- T7: credentials in messages ---------------------------------------------------------------------

USER, PASSWORD = "jdoe@example.com", "Tr0ub4dor&3xyz"


class FakeTimeout(Exception):
    pass


class FakePage:
    """The login page: a password field or not, and a login that never returns to the site."""

    def __init__(self, url: str, body: str = "", password_field: bool = True):
        self.url, self.body, self.password_field, self.filled = url, body, password_field, []

    def goto(self, url, wait_until=None):
        pass

    def wait_for_selector(self, selector, state=None, timeout=None):
        if not self.password_field:
            raise FakeTimeout()

    def locator(self, selector):
        return self

    @property
    def first(self):
        return self

    def fill(self, text):
        self.filled.append(text)

    def press(self, key):
        pass

    def wait_for_url(self, pattern, timeout=None):
        raise FakeTimeout()

    def inner_text(self, selector):
        return self.body


def login_error(page: FakePage) -> str:
    with pytest.raises(SiteError) as error:
        _login(page, USER, PASSWORD, 1000, FakeTimeout)
    return str(error.value)


def test_a_failed_login_never_shows_the_start_of_a_password_crossing_the_cut():
    message = login_error(FakePage("https://community.guidewire.com/s/login/", body="x" * 195 + " " + PASSWORD + " was rejected"))
    assert message.startswith("the login did not complete (at community.guidewire.com/s/login/): ")
    assert PASSWORD[:4] not in message and "<red" in message


@pytest.mark.parametrize("user_in_path", [USER, "jdoe%40example.com", "JDOE@EXAMPLE.COM"])
@pytest.mark.parametrize("password_field", [True, False])
def test_a_failed_login_hides_the_user_in_the_page_address(user_in_path, password_field):
    message = login_error(FakePage(f"https://community.guidewire.com/s/login/{user_in_path}/x?un=other", body="Wrong password", password_field=password_field))
    assert "jdoe" not in message.casefold() and "community.guidewire.com/s/login/<redacted>/x" in message


def secret_session(answers: dict[str, FakeResponse]) -> SiteSession:
    return SiteSession(FakeRequest(answers), errors=(ConnectionError,), secrets=(USER, PASSWORD))


USER_JSON = "https://docs.guidewire.com/people/jdoe@example.com/info"
USER_PDF = "https://docs.guidewire.com/cloud/jdoe%40example.com/pdf/A.pdf"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (FakeResponse(USER_JSON, status=500), "docs.guidewire.com/people/<redacted>/info: HTTP 500"),
        (FakeResponse(USER_JSON, body=b"<html>"), "docs.guidewire.com/people/<redacted>/info: the answer is not JSON"),
    ],
)
def test_session_json_errors_hide_the_credentials_in_the_address(answer, expected):
    with pytest.raises(SiteError) as error:
        secret_session({USER_JSON: answer}).json("/people/jdoe@example.com/info")
    assert str(error.value) == expected


def test_session_request_failures_hide_the_credentials_in_the_address_and_the_error():
    with pytest.raises(SiteError) as error:
        secret_session({}).json("/people/jdoe@example.com/info")
    assert "jdoe" not in str(error.value) and str(error.value).startswith("docs.guidewire.com/people/<redacted>/info: net::ERR_FAILED")


def test_pdf_info_and_download_errors_hide_the_credentials_in_the_address(tmp_path):
    with pytest.raises(SiteError) as error:
        secret_session({USER_PDF: FakeResponse(USER_PDF, status=503)}).pdf_info("cloud/jdoe@example.com", "A.pdf")
    assert str(error.value) == "docs.guidewire.com/cloud/<redacted>/pdf/A.pdf: HTTP 503"
    with pytest.raises(SiteError) as error:
        secret_session({USER_PDF: FakeResponse(USER_PDF, body=b"<html>")}).download(PdfInfo(USER_PDF, "", ""), tmp_path / "A.pdf")
    assert str(error.value) == "docs.guidewire.com/cloud/<redacted>/pdf/A.pdf: not a PDF (HTTP 200)"


# --- T7: redirects -----------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_never_followed_and_is_an_error(tmp_path, status):
    answer = FakeResponse(PDF_URL, status=status, body=b"%PDF-1.7", headers={"location": "https://evil.example/A.pdf"})
    session = SiteSession(FakeRequest({PDF_URL: answer, "https://docs.guidewire.com/userInformation": answer}))
    redirect = rf"HTTP {status} \(redirect not followed\)$"
    with pytest.raises(SiteError, match=r"^docs\.guidewire\.com/cloud/a/pdf/A\.pdf: " + redirect):
        session.pdf_info("cloud/a", "A.pdf")
    with pytest.raises(SiteError, match=r"^docs\.guidewire\.com/cloud/a/pdf/A\.pdf: " + redirect):
        session.download(PdfInfo(PDF_URL, '"abc"', PUBLISHED), tmp_path / "A.pdf")
    with pytest.raises(SiteError, match=redirect):
        session.json("/userInformation")
    assert not (tmp_path / "A.pdf").exists()


# --- T7: ETag seeding and empty validators -----------------------------------------------------------


@pytest.mark.parametrize("release", ["", "Latest", None])
def test_propose_records_no_etag_when_the_library_release_is_unknown(release):
    proposal = propose(library_doc(release=release), [site_doc("cloud/a")], serving({"cloud/a": PUBLISHED}))
    assert proposal["status"] == "proposed" and proposal["url"] == "cloud/a" and proposal["etags"] == {}


def test_pdf_info_without_etag_or_last_modified_has_an_empty_validator():
    request = FakeRequest({PDF_URL: FakeResponse(PDF_URL, status=206, body=b"%PDF-1.7", headers={"content-type": "application/pdf"})})
    assert SiteSession(request).pdf_info("cloud/a", "A.pdf") == PdfInfo(url=PDF_URL, etag="", last_modified="")


@pytest.mark.parametrize("location", ["/cloud/a", "/cloud/a/", "https://docs.guidewire.com/cloud/a"])
def test_pdf_info_is_none_when_the_site_redirects_the_pdf_to_its_document(location):
    answer = FakeResponse(PDF_URL, status=302, body=b"Found", headers={"location": location})
    assert SiteSession(FakeRequest({PDF_URL: answer})).pdf_info("cloud/a", "A.pdf") is None


@pytest.mark.parametrize("location", ["/cloud/b", "/gw-login?redirectTo=/cloud/a", "//evil.example/cloud/a", ""])
def test_pdf_info_is_an_error_when_the_redirect_goes_elsewhere(location):
    answer = FakeResponse(PDF_URL, status=302, body=b"Found", headers={"location": location})
    with pytest.raises(SiteError, match=r"HTTP 302 \(redirect not followed\)$"):
        SiteSession(FakeRequest({PDF_URL: answer})).pdf_info("cloud/a", "A.pdf")


def test_a_confirmed_link_url_ending_in_a_slash_is_an_error():
    with pytest.raises(ValueError, match="invalid `url` 'cloud/a/'"):
        confirmed_links({"a-doc": {"status": "confirmed", "url": "cloud/a/", "pdf": "A.pdf"}})


# --- T8: what the verifier of L33 found ----------------------------------------------------------------

ALIAS = "Sample+Alias@example.invalid"


@pytest.mark.parametrize(
    "written",
    [
        "Sample%2BAlias@example.invalid",
        "Sample%2bAlias@example.invalid",
        "sample%2BALIAS%40example.invalid",
        "Sample%2BAlias%40example%2Einvalid",
        "%53ample+Alias@example.invalid",
        ALIAS,
        "SAMPLE+ALIAS@EXAMPLE.INVALID",
    ],
)
def test_scrub_hides_a_credential_written_partly_or_fully_url_encoded(written):
    assert scrub(f"at /people/{written}/info", (ALIAS, "secret")) == "at /people/<redacted>/info"


@pytest.mark.parametrize("written", ["open sesame", "open+sesame", "open%20sesame", "OPEN%20Sesame"])
def test_scrub_hides_a_space_written_as_a_plus_or_its_escape(written):
    assert scrub(f"[{written}]", ("open sesame",)) == "[<redacted>]"


def test_scrub_keeps_other_text():
    assert scrub("Sample-Alias@example.invalid Sample%2CAlias", (ALIAS,)) == "Sample-Alias@example.invalid Sample%2CAlias"


def test_the_session_scrubs_text_with_its_secrets():
    session = SiteSession(FakeRequest({}), secrets=(ALIAS, PASSWORD))
    assert session.scrub(f"cloud/Sample%2BAlias%40example.invalid {PASSWORD}") == "cloud/<redacted> <redacted>"
    assert SiteSession(FakeRequest({})).scrub("cloud/a") == "cloud/a"


@pytest.mark.parametrize("name", ["NUL .pdf", "COM¹.pdf", "LPT².pdf", "CONIN$.pdf", "conout$.pdf", "nul.pdf", "com1.pdf"])
def test_is_pdf_name_refuses_the_windows_device_names(name):
    assert not is_pdf_name(name)


@pytest.mark.parametrize("name", ["A.pdf", "Config PC..v2.PDF", "Console.pdf", "COM.pdf", "LPT10.pdf", "NULL.pdf"])
def test_is_pdf_name_keeps_names_that_only_start_like_a_device(name):
    assert is_pdf_name(name)


@pytest.mark.parametrize(
    "url",
    ["https://docs.guidewire.com.example.invalid/cloud/book", "https://docs.guidewire.comevil/cloud/book", "https://docs.guidewire.com@evil.example/cloud/book"],
)
def test_site_path_keeps_an_address_that_only_starts_like_the_site(url):
    assert site_path(url) == url


@pytest.mark.parametrize(
    ("url", "expected"),
    [("https://docs.guidewire.com", ""), ("https://docs.guidewire.com/", ""), ("https://docs.guidewire.com?x=1", ""), ("https://docs.guidewire.com#top", "")],
)
def test_site_path_of_the_site_itself_is_empty(url, expected):
    assert site_path(url) == expected


def test_pdf_info_takes_a_304_for_an_http_error_and_not_for_a_redirect():
    answer = FakeResponse(PDF_URL, status=304, body=b"", headers={"location": "/cloud/a"})
    with pytest.raises(SiteError, match=r"^docs\.guidewire\.com/cloud/a/pdf/A\.pdf: HTTP 304$"):
        SiteSession(FakeRequest({PDF_URL: answer})).pdf_info("cloud/a", "A.pdf")


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://evil.example/s/login/", "evil.example"),
        ("http://community.guidewire.com/s/login/", "community.guidewire.com"),
        ("https://community.guidewire.com.evil.example/s/login/", "community.guidewire.com.evil.example"),
        ("https://jdoe@example.com@evil.example/s/login/", "<redacted>@evil.example"),
    ],
)
def test_the_login_types_nothing_into_a_page_that_is_not_the_community_over_https(url, host):
    page = FakePage(url)
    message = login_error(page)
    assert message == f"the login page is not on https://{LOGIN_HOST} (at {host}): the credentials were not typed"
    assert page.filled == []


def test_the_login_types_the_credentials_into_the_community_page():
    page = FakePage("https://Community.Guidewire.com/s/login/?ec=302")
    assert login_error(page).startswith("the login did not complete")
    assert page.filled == [USER, PASSWORD] and LOGIN_HOST == "community.guidewire.com"


def test_download_refuses_a_pdf_whose_validator_is_not_the_probed_one(tmp_path):
    request = FakeRequest({PDF_URL: FakeResponse(PDF_URL, body=b"%PDF-1.7 previous", headers={"etag": '"old"'})})
    with pytest.raises(SiteError, match=r"^docs\.guidewire\.com/cloud/a/pdf/A\.pdf: the PDF changed between the check and the download$"):
        SiteSession(request).download(PdfInfo(PDF_URL, '"new"', PUBLISHED), tmp_path / "A.pdf")
    assert not (tmp_path / "A.pdf").exists()


@pytest.mark.parametrize("text", ["Sundial9%2525", "Sundial9%25", "sundial9%252525"])
def test_scrub_hides_the_whole_escaped_form_of_a_password_holding_a_percent_sign(text):
    assert scrub(f"at {text}/x", ("Sundial9%25",)) == "at <redacted>/x"


def test_confirmed_links_can_report_a_refusal_without_the_refused_value():
    with pytest.raises(ValueError) as error:
        confirmed_links({"a-doc": {"status": "confirmed", "url": "cloud/secret/", "pdf": "A.pdf"}}, show_values=False)
    assert str(error.value) == "site-links.json: the confirmed link of a-doc has an invalid `url`: expected a relative site path such as cloud/is/202607/configpc"
