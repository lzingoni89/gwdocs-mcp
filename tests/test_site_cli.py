"""`gwdocs site link|confirm|update` over a temporary library, with a fake converter and a fake site session."""

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path

import pytest
import test_cli
from test_cli import DOC, fake_pdf, listed, run
from test_site import ALIAS, PASSWORD, UNSAFE_PDFS, UNSAFE_URLS, FakeRequest, FakeResponse

from gwdocs import cli
from gwdocs.registry import read_manifest
from gwdocs.site.catalogue import CATALOGUE_PATH, SITE, PdfInfo, pdf_url, selectors_path
from gwdocs.site.session import SiteError, SiteSession

PUBLISHED = "Thu, 01 Jan 2026 10:00:00 GMT"
OLDER = "Mon, 03 Nov 2025 10:00:00 GMT"
LINKED = "cloud/billing/202603"
NEWER = "cloud/billing/202607"
NO_LINKS = "error: no confirmed links: run `gwdocs site link` and `gwdocs site confirm` first\n"

library, converter = test_cli.library, test_cli.converter


class FakeSite:
    """What the site serves: the catalogue, version selectors by site id, and PDFs by document URL and name."""

    def __init__(self):
        self.catalogue: list[dict] = []
        self.selectors: dict[str, dict] = {}
        self.pdfs: dict[tuple[str, str], tuple[str, str, bytes]] = {}
        self.failing: set[str] = set()
        self.failing_json: set[str] = set()
        self.sessions: list[str] = []
        self.downloads: list[str] = []

    def add(self, site_id, url, title, versions, pdf=None, etag='"1"', last_modified=PUBLISHED, body=b"%PDF-"):
        self.catalogue.append({"id": site_id, "title": title, "url": f"/{url}/", "platformProductVersions": [{"version": {"name": v}} for v in versions]})
        if pdf:
            self.pdfs[(url, pdf)] = (etag, last_modified, body)

    def scrub(self, text):
        return text

    def json(self, path):
        if path in self.failing_json:
            raise SiteError("docs.guidewire.com/api/v2/selectors: HTTP 503")
        if path == CATALOGUE_PATH:
            return self.catalogue
        return self.selectors.get(path, {})

    def pdf_info(self, doc_url, name):
        if doc_url in self.failing:
            raise SiteError(f"docs.guidewire.com/{doc_url}/pdf/{name}: HTTP 503")
        if (doc_url, name) not in self.pdfs:
            return None
        etag, last_modified, _ = self.pdfs[(doc_url, name)]
        return PdfInfo(url=pdf_url(doc_url, name), etag=etag, last_modified=last_modified)

    def download(self, info, target):
        body = next(body for (url, name), (_, _, body) in self.pdfs.items() if pdf_url(url, name) == info.url)
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_bytes(body)
        self.downloads.append(info.url)
        return len(body)


@pytest.fixture
def site(monkeypatch) -> FakeSite:
    fake = FakeSite()

    @contextmanager
    def open_site_session(browser):
        fake.sessions.append(browser)
        yield fake

    monkeypatch.setattr(cli, "open_site_session", open_site_session)
    return fake


def imported(library: Path, tmp_path: Path, capsys, doc_id=DOC, release="2026.03", name="Billing Guide", source="BillingGuide.pdf") -> Path:
    """A library version ingested through the CLI, with the cover name and the PDF name the real pipeline records."""
    pdf = fake_pdf(tmp_path / "pdfs", doc_id, release)
    assert run(capsys, "ingest", str(pdf))[0] == 0
    version = library / doc_id / f"{release}_2026-01-01"
    manifest = read_manifest(version)
    manifest.update(document_name=name, source_file=source)
    (version / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return version


def problems(err: str) -> list[str]:
    """stderr without the index's progress lines."""
    return [line for line in err.splitlines() if not line.startswith("[gwdocs.index] ")]


def links_file(library: Path) -> Path:
    return library / "site-links.json"


def stored(library: Path) -> dict:
    return json.loads(links_file(library).read_text(encoding="utf-8"))["documents"]


def write_stored(library: Path, documents: dict) -> None:
    links_file(library).write_text(json.dumps({"documents": documents}), encoding="utf-8")


def confirmed(url=LINKED, pdf="BillingGuide.pdf", etags=None) -> dict:
    return {"status": "confirmed", "url": url, "pdf": pdf, "etags": etags or {}}


# --- link ----------------------------------------------------------------------------------------


def test_site_link_proposes_a_site_document_for_each_library_document(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    imported(library, tmp_path, capsys, doc_id="claims-doc", name="Claims Guide", source="Claims.pdf")
    imported(library, tmp_path, capsys, doc_id="other-doc", name="Other Guide", source="Other.pdf")
    site.add("billing-0326", LINKED, "Guidewire Billing", ["2026.03"], pdf="BillingGuide.pdf", etag='"b1"')
    site.add("billing-0726", NEWER, "Guidewire Billing", ["2026.07"], pdf="BillingGuide.pdf", etag='"b2"')
    site.add("claims-a", "cloud/claims/a", "Claims", ["2025.11"], pdf="Claims.pdf", last_modified=OLDER)
    site.add("claims-b", "cloud/claims/b", "Claims", ["2025.11"], pdf="Claims.pdf", last_modified=OLDER)
    site.add("billing-nopdf", "cloud/billing/nopdf", "Billing", ["2026.03"])

    code, out, err = run(capsys, "site", "link", "--browser", "chrome")

    assert (code, err) == (0, "")
    assert site.sessions == ["chrome"]
    lines = out.splitlines()
    assert [line.split() for line in lines[:-1]] == [
        ["DOC_ID", "STATUS", "SITE_URL", "VERSIONS"],
        [DOC, "proposed", LINKED, "2026.03"],
        ["claims-doc", "ambiguous", "-", "-"],
        ["candidate", "cloud/claims/a", "2025.11"],
        ["candidate", "cloud/claims/b", "2025.11"],
        ["other-doc", "unmatched", "-", "-"],
    ]
    assert lines[-1] == f"review {links_file(library)} and run `gwdocs site confirm` to accept the proposed links"
    candidate = {"title": "Claims", "versions": ["2025.11"]}
    assert stored(library) == {
        DOC: {
            "status": "proposed",
            "site_id": "billing-0326",
            "url": LINKED,
            "title": "Guidewire Billing",
            "versions": ["2026.03"],
            "pdf": "BillingGuide.pdf",
            "etags": {LINKED: '"b1"'},
        },
        "claims-doc": {
            "status": "ambiguous",
            "pdf": "Claims.pdf",
            "candidates": [{"site_id": "claims-a", "url": "cloud/claims/a", **candidate}, {"site_id": "claims-b", "url": "cloud/claims/b", **candidate}],
        },
        "other-doc": {"status": "unmatched", "pdf": "Other.pdf"},
    }


def test_site_link_proposes_from_the_latest_imported_version(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys, release="2025.11", source="Old.pdf")
    imported(library, tmp_path, capsys, release="2026.03")
    site.add("billing-0326", LINKED, "Billing", ["2026.03"], pdf="BillingGuide.pdf")
    assert run(capsys, "site", "link")[0] == 0
    assert site.sessions == ["msedge"]
    assert stored(library)[DOC]["url"] == LINKED


def test_site_link_keeps_confirmed_links_and_opens_no_session_when_all_are_confirmed(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"b1"'}), "gone-doc": {"status": "proposed", "url": "cloud/gone", "pdf": "Gone.pdf"}})
    before = links_file(library).read_bytes()

    code, out, err = run(capsys, "site", "link")
    assert (code, err) == (0, "")
    assert [line.split() for line in out.splitlines()] == [["DOC_ID", "STATUS", "SITE_URL", "VERSIONS"], [DOC, "confirmed", LINKED, "-"]]
    assert site.sessions == [] and links_file(library).read_bytes() == before

    code, out, _ = run(capsys, "site", "link", "--json")
    assert code == 0 and json.loads(out) == {DOC: confirmed(etags={LINKED: '"b1"'})}


def test_site_link_without_credentials_is_an_error(library, converter, tmp_path, capsys, monkeypatch):
    imported(library, tmp_path, capsys)
    monkeypatch.delenv("GWDOCS_SITE_USER", raising=False)
    monkeypatch.delenv("GWDOCS_SITE_PASSWORD", raising=False)
    code, out, err = run(capsys, "site", "link")
    assert (code, out) == (1, "")
    assert err == "error: set the GWDOCS_SITE_USER and GWDOCS_SITE_PASSWORD environment variables to log in to https://docs.guidewire.com\n"
    assert not links_file(library).exists()


# --- confirm -------------------------------------------------------------------------------------


def proposals(library: Path) -> dict:
    documents = {
        DOC: {"status": "proposed", "site_id": "b", "url": LINKED, "title": "Billing", "versions": ["2026.03"], "pdf": "BillingGuide.pdf", "etags": {}},
        "claims-doc": {"status": "ambiguous", "pdf": "Claims.pdf", "candidates": []},
        "other-doc": {"status": "proposed", "site_id": "o", "url": "cloud/other", "title": "Other", "versions": [], "pdf": "Other.pdf", "etags": {}},
    }
    library.mkdir(parents=True, exist_ok=True)
    write_stored(library, documents)
    return documents


def test_site_confirm_turns_every_proposed_link_into_a_confirmed_one(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    imported(library, tmp_path, capsys, doc_id="other-doc", name="Other Guide", source="Other.pdf")
    documents = proposals(library)
    code, out, err = run(capsys, "site", "confirm")
    assert (code, out, err) == (0, "confirmed 2 link(s)\n", "")
    assert stored(library) == {**documents, DOC: {**documents[DOC], "status": "confirmed"}, "other-doc": {**documents["other-doc"], "status": "confirmed"}}
    assert site.sessions == []


def test_site_confirm_without_doc_ids_leaves_the_proposals_of_documents_no_longer_in_the_library(library, converter, tmp_path, capsys):
    imported(library, tmp_path, capsys)
    documents = proposals(library)
    code, out, err = run(capsys, "site", "confirm")
    assert (code, out, err) == (0, "confirmed 1 link(s)\n", "")
    assert stored(library) == {**documents, DOC: {**documents[DOC], "status": "confirmed"}}


def test_site_confirm_named_documents_only(library, capsys):
    documents = proposals(library)
    code, out, _ = run(capsys, "site", "confirm", "other-doc")
    assert (code, out) == (0, "confirmed 1 link(s)\n")
    assert stored(library) == {**documents, "other-doc": {**documents["other-doc"], "status": "confirmed"}}
    assert run(capsys, "site", "confirm", "other-doc")[:2] == (0, "confirmed 0 link(s)\n")


@pytest.mark.parametrize(("doc_id", "status"), [("claims-doc", "ambiguous"), ("missing-doc", "missing")])
def test_site_confirm_refuses_a_document_without_a_proposed_link(library, capsys, doc_id, status):
    proposals(library)
    before = links_file(library).read_bytes()
    code, out, err = run(capsys, "site", "confirm", DOC, doc_id)
    assert (code, out) == (1, "")
    assert err == f"error: {doc_id}: its link is {status}, not proposed; pick the site document with `gwdocs site confirm {doc_id} --url <url>`\n"
    assert links_file(library).read_bytes() == before


def test_site_confirm_url_sets_the_link_of_one_library_document(library, converter, tmp_path, capsys):
    imported(library, tmp_path, capsys, doc_id="claims-doc", name="Claims Guide", source="Claims.pdf")
    imported(library, tmp_path, capsys, doc_id="unlinked-doc", source="Unlinked.pdf")
    documents = proposals(library)
    code, out, err = run(capsys, "site", "confirm", "claims-doc", "--url", "https://docs.guidewire.com/cloud/claims/b/?lang=en")
    assert (code, out, err) == (0, "claims-doc: confirmed cloud/claims/b\n", "")
    code, out, _ = run(capsys, "site", "confirm", "unlinked-doc", "--url", "/cloud/unlinked/")
    assert (code, out) == (0, "unlinked-doc: confirmed cloud/unlinked\n")
    assert stored(library) == {
        **documents,
        "claims-doc": {"status": "confirmed", "url": "cloud/claims/b", "pdf": "Claims.pdf", "etags": {}},
        "unlinked-doc": {"status": "confirmed", "url": "cloud/unlinked", "pdf": "Unlinked.pdf", "etags": {}},
    }


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["claims-doc", "other-doc"], "--url takes exactly one DOC_ID"),
        ([], "--url takes exactly one DOC_ID"),
        (["missing-doc"], "missing-doc: not in the library"),
    ],
)
def test_site_confirm_url_errors_change_nothing(library, converter, tmp_path, capsys, argv, message):
    imported(library, tmp_path, capsys, doc_id="claims-doc", name="Claims Guide", source="Claims.pdf")
    proposals(library)
    before = links_file(library).read_bytes()
    code, out, err = run(capsys, "site", "confirm", *argv, "--url", "cloud/claims/b")
    assert (code, out, err) == (1, "", f"error: {message}\n")
    assert links_file(library).read_bytes() == before


# --- update --------------------------------------------------------------------------------------


def billing_site(site: FakeSite, linked_etag='"v2"', linked_body=b"%PDF-fake billing-guide 2026.03 v2") -> None:
    site.add("billing-0326", LINKED, "Billing", ["2026.03"], pdf="BillingGuide.pdf", etag=linked_etag, body=linked_body)
    site.add("billing-0726", NEWER, "Billing", ["2026.07"], pdf="BillingGuide.pdf", etag='"n1"', body=b"%PDF-fake billing-guide 2026.07")
    site.selectors[selectors_path("billing-0326")] = {"matchingVersionSelector": {"allVersions": [{"label": "2026.03", "url": LINKED}, {"label": "2026.07", "url": NEWER}]}}


def test_site_update_without_confirmed_links_fails_and_changes_nothing(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    proposals(library)
    before, versions = links_file(library).read_bytes(), listed(capsys)
    code, out, err = run(capsys, "site", "update")
    assert (code, out, err) == (1, "", NO_LINKS)
    assert site.sessions == [] and links_file(library).read_bytes() == before and listed(capsys) == versions and len(converter) == 1


def test_site_update_without_a_links_file_fails(library, capsys, site):
    assert run(capsys, "site", "update") == (1, "", NO_LINKS)
    assert site.sessions == []


def test_site_update_dry_run_downloads_and_imports_nothing(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    billing_site(site)
    before, versions = links_file(library).read_bytes(), listed(capsys)

    code, out, err = run(capsys, "site", "update", "--dry-run")
    assert (code, err) == (0, "")
    assert out == f"{DOC}  {LINKED}  changed  (dry run)\n{DOC}  {NEWER}  new release 2026.07  (dry run)\n"
    assert site.downloads == [] and len(converter) == 1
    assert links_file(library).read_bytes() == before and listed(capsys) == versions


def test_site_update_imports_the_changed_pdf_and_the_newer_release_then_reports_unchanged(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    billing_site(site)

    code, out, err = run(capsys, "site", "update")
    assert (code, problems(err)) == (0, [])
    lines = out.splitlines()
    size_linked, size_newer = len(b"%PDF-fake billing-guide 2026.03 v2"), len(b"%PDF-fake billing-guide 2026.07")
    assert lines[:2] == [f"{DOC}  {LINKED}  changed  downloaded {size_linked} bytes", f"{DOC}  {NEWER}  new release 2026.07  downloaded {size_newer} bytes"]
    assert lines[2].startswith(f"{DOC}/2026.03_2026-01-01  ") and lines[2].endswith("(BillingGuide.pdf)")
    assert lines[3].startswith(f"{DOC}/2026.07_2026-01-01  indexed  blocks=2 images=0") and lines[3].endswith("(BillingGuide.pdf)")
    assert len(lines) == 4
    assert site.sessions == ["msedge"] and site.downloads == [pdf_url(LINKED, "BillingGuide.pdf"), pdf_url(NEWER, "BillingGuide.pdf")]
    assert [p.name for p in converter[1:]] == ["BillingGuide.pdf", "BillingGuide.pdf"]
    assert library not in converter[1].parents and not converter[1].exists() and not converter[2].exists()
    assert read_manifest(library / DOC / "2026.03_2026-01-01")["source_sha256"] == hashlib.sha256(b"%PDF-fake billing-guide 2026.03 v2").hexdigest()
    assert {key: d["status"] for key, d in listed(capsys).items()} == {f"{DOC}/2026.07_2026-01-01": "current", f"{DOC}/2026.03_2026-01-01": "superseded"}
    assert stored(library) == {DOC: confirmed(etags={LINKED: '"v2"', NEWER: '"n1"'})}

    code, out, err = run(capsys, "site", "update")
    assert (code, out, err) == (0, f"{DOC}  {LINKED}  unchanged\n{DOC}  {NEWER}  unchanged\n", "")
    assert len(site.downloads) == 2 and len(converter) == 3


def test_site_update_without_a_newer_release_or_its_pdf(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    imported(library, tmp_path, capsys, doc_id="other-doc", name="Other Guide", source="Other.pdf")
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v2"'}), "other-doc": confirmed(url="cloud/other", pdf="Other.pdf", etags={"cloud/other": '"o1"'})})
    billing_site(site)
    del site.pdfs[(NEWER, "BillingGuide.pdf")]
    site.pdfs[("cloud/other", "Other.pdf")] = ('"o1"', PUBLISHED, b"%PDF-")
    code, out, err = run(capsys, "site", "update")
    assert (code, err) == (0, "")
    assert out == (
        f"{DOC}  {LINKED}  unchanged\n"
        f"{DOC}  {NEWER}  release 2026.07 has no BillingGuide.pdf\n"
        "other-doc  cloud/other  not in the site catalogue: newer releases not checked\n"
        "other-doc  cloud/other  unchanged\n"
    )


def test_one_failing_document_does_not_stop_the_others(library, converter, tmp_path, capsys, site):
    for doc_id in ("aaa-doc", DOC, "nopdf-doc", "zzz-doc"):
        imported(library, tmp_path, capsys, doc_id=doc_id)
    site.add("aaa", "cloud/aaa", "Billing", ["2026.03"], pdf="BillingGuide.pdf")
    site.add("billing", LINKED, "Billing", ["2026.03"], pdf="BillingGuide.pdf", etag='"b2"', body=b"%PDF-fake billing-guide 2026.03 broken")
    site.add("zzz", "cloud/zzz", "Billing", ["2026.03"], pdf="BillingGuide.pdf", etag='"z2"', body=b"%PDF-fake zzz-doc 2026.03 v2")
    site.add("nopdf", "cloud/nopdf", "Billing", ["2026.03"])
    site.failing.add("cloud/aaa")
    old = {
        "aaa-doc": confirmed(url="cloud/aaa", etags={"cloud/aaa": '"a1"'}),
        DOC: confirmed(etags={LINKED: '"b1"'}),
        "zzz-doc": confirmed(url="cloud/zzz", etags={"cloud/zzz": '"z1"'}),
    }
    write_stored(library, {**old, "nopdf-doc": confirmed(url="cloud/nopdf")})

    code, out, err = run(capsys, "site", "update")

    assert code == 1
    errors = problems(err)
    assert errors[0] == "error: aaa-doc: docs.guidewire.com/cloud/aaa/pdf/BillingGuide.pdf: HTTP 503"
    assert errors[1] == "error: nopdf-doc: cloud/nopdf: the site serves no BillingGuide.pdf"
    assert errors[2].startswith("error: ") and errors[2].endswith("RuntimeError: cannot convert")
    assert errors[3:] == ["3 failed"]
    assert f"{DOC}  {LINKED}  changed  downloaded" in out and "zzz-doc/2026.03_2026-01-01  " in out
    assert site.sessions == ["msedge"]
    assert stored(library) == {**old, "zzz-doc": confirmed(url="cloud/zzz", etags={"cloud/zzz": '"z2"'}), "nopdf-doc": confirmed(url="cloud/nopdf")}


# --- help ----------------------------------------------------------------------------------------


def test_site_help_lists_the_three_actions(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["site", "--help"])
    out = capsys.readouterr().out
    assert exit_info.value.code == 0
    assert all(action in out for action in ("link", "confirm", "update"))


def test_site_update_downloads_again_a_pdf_the_site_serves_without_a_validator(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed()})
    site.add("a", LINKED, "Billing Guide", ["2026.03"], pdf="BillingGuide.pdf", etag="", last_modified="", body=b"%PDF-fake billing-guide 2026.03 first")
    assert run(capsys, "site", "update")[0] == 0
    assert stored(library)[DOC]["etags"] == {}

    site.pdfs[(LINKED, "BillingGuide.pdf")] = ("", "", b"%PDF-fake billing-guide 2026.03 second")
    code, out, _ = run(capsys, "site", "update")
    assert code == 0 and f"{DOC}  {LINKED}  changed  downloaded" in out
    assert len(site.downloads) == 2 and len(converter) == 3


# --- T7: unsafe or mistyped links ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        *[(confirmed(pdf=pdf), f"has an invalid `pdf` {pdf!r}: expected a single file name ending in .pdf") for pdf in UNSAFE_PDFS],
        *[(confirmed(url=url), f"has an invalid `url` {url!r}: expected a relative site path such as cloud/is/202607/configpc") for url in UNSAFE_URLS],
        ({**confirmed(), "etags": ["x"]}, "has invalid `etags` ['x']: expected an object of ETag strings by URL"),
        (confirmed(etags={LINKED: 1}), "has invalid `etags` {'cloud/billing/202603': 1}: expected an object of ETag strings by URL"),
    ],
)
def test_site_update_refuses_an_unsafe_or_mistyped_link_before_logging_in(library, converter, tmp_path, capsys, site, entry, message):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: entry})
    billing_site(site)
    before = links_file(library).read_bytes()
    code, out, err = run(capsys, "site", "update")
    assert (code, out, err) == (1, "", f"error: site-links.json: the confirmed link of {DOC} {message}\n")
    assert site.sessions == [] and site.downloads == [] and len(converter) == 1
    assert links_file(library).read_bytes() == before


@pytest.mark.parametrize("url", ["https://evil.example/cloud/a", "cloud/../../a", "cloud\\a", "https://docs.guidewire.com.example.invalid/cloud/book"])
def test_site_confirm_url_refuses_what_is_not_a_relative_site_path(library, converter, tmp_path, capsys, url):
    imported(library, tmp_path, capsys)
    proposals(library)
    before = links_file(library).read_bytes()
    code, out, err = run(capsys, "site", "confirm", DOC, "--url", url)
    assert (code, out) == (1, "")
    assert err == f"error: site-links.json: the confirmed link of {DOC} has an invalid `url` {url!r}: expected a relative site path such as cloud/is/202607/configpc\n"
    assert links_file(library).read_bytes() == before


@pytest.mark.parametrize("name", ["../../outside.pdf", "C:\\outside.pdf", "/tmp/outside.pdf", "sub/A.pdf", "A.txt"])
def test_the_download_target_stays_inside_the_scratch_folder(tmp_path, name):
    with pytest.raises(SiteError, match="is not a file name inside the download folder"):
        cli._download_target(tmp_path, name)
    assert list(tmp_path.iterdir()) == []


def test_the_download_target_is_a_new_subfolder_per_download(tmp_path):
    first = cli._download_target(tmp_path, "A.pdf")
    first.write_bytes(b"%PDF-")
    second = cli._download_target(tmp_path, "A.pdf")
    assert first.parent.parent == second.parent.parent == tmp_path.resolve() and first != second and first.name == second.name == "A.pdf"


# --- T7: what one document keeps when another of its targets fails ---------------------------------


def test_a_failing_newer_release_keeps_the_linked_pdf_already_downloaded(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    billing_site(site)
    site.failing.add(NEWER)

    code, out, err = run(capsys, "site", "update")

    assert code == 1
    assert problems(err) == [f"error: {DOC}: docs.guidewire.com/{NEWER}/pdf/BillingGuide.pdf: HTTP 503", "1 failed"]
    assert out.splitlines()[0] == f"{DOC}  {LINKED}  changed  downloaded {len(b'%PDF-fake billing-guide 2026.03 v2')} bytes"
    assert out.splitlines()[1].startswith(f"{DOC}/2026.03_2026-01-01  ")
    assert [p.name for p in converter[1:]] == ["BillingGuide.pdf"]
    assert read_manifest(library / DOC / "2026.03_2026-01-01")["source_sha256"] == hashlib.sha256(b"%PDF-fake billing-guide 2026.03 v2").hexdigest()
    assert stored(library) == {DOC: confirmed(etags={LINKED: '"v2"'})}


def test_a_missing_linked_pdf_is_an_error_and_the_newer_release_is_still_imported(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    billing_site(site)
    del site.pdfs[(LINKED, "BillingGuide.pdf")]

    code, out, err = run(capsys, "site", "update")

    assert code == 1
    assert problems(err) == [f"error: {DOC}: {LINKED}: the site serves no BillingGuide.pdf", "1 failed"]
    assert out.splitlines()[0] == f"{DOC}  {NEWER}  new release 2026.07  downloaded {len(b'%PDF-fake billing-guide 2026.07')} bytes"
    assert out.splitlines()[1].startswith(f"{DOC}/2026.07_2026-01-01  ")
    assert stored(library) == {DOC: confirmed(etags={LINKED: '"v1"', NEWER: '"n1"'})}


# --- T7: links of documents no longer in the library ----------------------------------------------


def test_site_update_skips_a_confirmed_link_of_a_document_no_longer_in_the_library(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    gone = confirmed(url="cloud/gone", pdf="Gone.pdf")
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v2"'}), "gone-doc": gone})
    billing_site(site)
    site.add("gone", "cloud/gone", "Gone", ["2026.03"], pdf="Gone.pdf", body=b"%PDF-fake gone-doc 2026.03")
    code, out, err = run(capsys, "site", "update")
    assert (code, problems(err)) == (0, [])
    assert out.splitlines()[:2] == ["gone-doc  not in the library: skipped", f"{DOC}  {LINKED}  unchanged"]
    assert site.downloads == [pdf_url(NEWER, "BillingGuide.pdf")]
    assert stored(library)["gone-doc"] == gone


def test_site_update_with_only_links_of_documents_no_longer_in_the_library_opens_no_session(library, capsys, site):
    library.mkdir(parents=True)
    write_stored(library, {"gone-doc": confirmed(url="cloud/gone", pdf="Gone.pdf")})
    before = links_file(library).read_bytes()
    assert run(capsys, "site", "update") == (1, "gone-doc  not in the library: skipped\n", NO_LINKS)
    assert site.sessions == [] and links_file(library).read_bytes() == before


# --- T7: a confirmation made while the update ran ---------------------------------------------------


def test_site_update_keeps_a_link_changed_while_it_converted(library, converter, tmp_path, capsys, site, monkeypatch):
    imported(library, tmp_path, capsys)
    imported(library, tmp_path, capsys, doc_id="claims-doc", name="Claims Guide", source="Claims.pdf")
    imported(library, tmp_path, capsys, doc_id="zzz-doc")
    write_stored(
        library,
        {
            DOC: confirmed(etags={LINKED: '"v1"'}),
            "claims-doc": {"status": "proposed", "url": "cloud/claims/a", "pdf": "Claims.pdf", "etags": {}},
            "zzz-doc": confirmed(url="cloud/zzz", etags={"cloud/zzz": '"z1"'}),
        },
    )
    billing_site(site)
    site.add("zzz", "cloud/zzz", "Billing", ["2026.03"], pdf="BillingGuide.pdf", etag='"z2"', body=b"%PDF-fake zzz-doc 2026.03 v2")
    convert = cli.ingest_pdf
    meanwhile = {
        "claims-doc": {"status": "confirmed", "url": "cloud/claims/a", "pdf": "Claims.pdf", "etags": {}},
        "zzz-doc": confirmed(url="cloud/zzz/v2", etags={}),
    }

    def ingest_pdf(pdf_path, out_root, pages=None, products=None):
        documents = stored(library)
        if documents["claims-doc"]["status"] != "confirmed":
            write_stored(library, {**documents, **meanwhile})
        return convert(pdf_path, out_root, pages=pages, products=products)

    monkeypatch.setattr(cli, "ingest_pdf", ingest_pdf)
    code, _, err = run(capsys, "site", "update")
    assert (code, problems(err)) == (0, [])
    assert len(converter) == 6
    assert stored(library) == {DOC: confirmed(etags={LINKED: '"v2"', NEWER: '"n1"'}), **meanwhile}


# --- T7: the real session's answers through the command -------------------------------------------


@pytest.fixture
def answers(monkeypatch) -> dict[str, FakeResponse]:
    """What the site answers by URL, read through the real `SiteSession` that `cli.open_site_session` yields."""
    served: dict[str, FakeResponse] = {}

    @contextmanager
    def open_site_session(browser):
        yield SiteSession(FakeRequest(served), errors=(ConnectionError,))

    monkeypatch.setattr(cli, "open_site_session", open_site_session)
    catalogue = [{"id": "billing-0326", "title": "Billing", "url": f"/{LINKED}/", "platformProductVersions": [{"version": {"name": "2026.03"}}]}]
    served[SITE + CATALOGUE_PATH] = FakeResponse(SITE + CATALOGUE_PATH, payload=catalogue)
    selectors = {"matchingVersionSelector": {"allVersions": [{"label": "2026.03", "url": LINKED}, {"label": "2026.07", "url": NEWER}]}}
    served[SITE + selectors_path("billing-0326")] = FakeResponse(SITE + selectors_path("billing-0326"), payload=selectors)
    return served


def serve_pdf(answers: dict, doc_url: str, body: bytes, status: int = 200, headers: dict | None = None) -> None:
    url = pdf_url(doc_url, "BillingGuide.pdf")
    answers[url] = FakeResponse(url, status=status, body=body, headers=headers)


def test_site_update_through_the_real_session_stores_no_etag_for_a_newer_release_answering_503(library, converter, tmp_path, capsys, answers):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    serve_pdf(answers, LINKED, b"%PDF-fake billing-guide 2026.03 v2", headers={"etag": '"v2"'})
    serve_pdf(answers, NEWER, b"Service Unavailable", status=503, headers={"etag": '"n1"'})

    code, out, err = run(capsys, "site", "update")

    assert code == 1
    assert problems(err) == [f"error: {DOC}: docs.guidewire.com/{NEWER}/pdf/BillingGuide.pdf: HTTP 503", "1 failed"]
    assert out.splitlines()[0].startswith(f"{DOC}  {LINKED}  changed  downloaded")
    assert NEWER not in stored(library)[DOC]["etags"]
    assert stored(library) == {DOC: confirmed(etags={LINKED: '"v2"'})}


def test_site_update_through_the_real_session_downloads_again_a_pdf_without_etag_or_last_modified(library, converter, tmp_path, capsys, answers):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed()})
    serve_pdf(answers, LINKED, b"%PDF-fake billing-guide 2026.03 first", headers={"content-type": "application/pdf"})
    serve_pdf(answers, NEWER, b"", status=404)
    code, out, err = run(capsys, "site", "update")
    assert (code, problems(err)) == (0, [])
    assert out.splitlines()[0].startswith(f"{DOC}  {LINKED}  changed  downloaded")
    assert stored(library)[DOC]["etags"] == {}

    serve_pdf(answers, LINKED, b"%PDF-fake billing-guide 2026.03 second", headers={"content-type": "application/pdf"})
    code, out, err = run(capsys, "site", "update")
    assert (code, problems(err)) == (0, [])
    assert out.splitlines()[0] == f"{DOC}  {LINKED}  changed  downloaded {len(b'%PDF-fake billing-guide 2026.03 second')} bytes"
    assert len(converter) == 3 and stored(library)[DOC]["etags"] == {}


def test_site_update_refuses_a_link_url_ending_in_a_slash_instead_of_missing_the_newer_release(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(url=f"{LINKED}/", etags={f"{LINKED}/": '"v2"'})})
    billing_site(site)
    before = links_file(library).read_bytes()

    code, out, err = run(capsys, "site", "update")

    expected = f"error: site-links.json: the confirmed link of {DOC} has an invalid `url` '{LINKED}/': expected a relative site path such as cloud/is/202607/configpc\n"
    assert (code, out, err) == (1, "", expected)
    assert site.sessions == [] and site.downloads == [] and len(converter) == 1
    assert links_file(library).read_bytes() == before


# --- T8: what the verifier of L33 found ----------------------------------------------------------------

USER_URL = "cloud/Sample%2BAlias@example.invalid"
USER_NEWER = "cloud/Sample+Alias@example.invalid/202607"


@pytest.fixture
def secret_answers(monkeypatch) -> dict[str, FakeResponse]:
    """What the site answers by URL, through the real `SiteSession` holding the credentials."""
    served: dict[str, FakeResponse] = {}

    @contextmanager
    def open_site_session(browser):
        yield SiteSession(FakeRequest(served), errors=(ConnectionError,), secrets=(ALIAS, PASSWORD))

    monkeypatch.setattr(cli, "open_site_session", open_site_session)
    served[SITE + CATALOGUE_PATH] = FakeResponse(SITE + CATALOGUE_PATH, payload=[])
    return served


def no_alias(*texts: str) -> bool:
    return not any("alias" in text.casefold() for text in texts)


def test_site_update_hides_the_credentials_in_a_link_the_site_serves_no_pdf_for(library, converter, tmp_path, capsys, secret_answers):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(url=USER_URL)})
    serve_pdf(secret_answers, USER_URL, b"", status=404)

    code, out, err = run(capsys, "site", "update")

    assert code == 1 and no_alias(out, err)
    assert out == f"{DOC}  cloud/<redacted>  not in the site catalogue: newer releases not checked\n"
    assert problems(err) == [f"error: {DOC}: cloud/<redacted>: the site serves no BillingGuide.pdf", "1 failed"]


def test_site_update_hides_the_credentials_in_a_failed_request_for_a_link(library, converter, tmp_path, capsys, secret_answers):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(url=USER_URL)})

    code, out, err = run(capsys, "site", "update")

    assert code == 1 and no_alias(out, err)
    assert problems(err)[0].startswith(f"error: {DOC}: docs.guidewire.com/cloud/<redacted>/pdf/BillingGuide.pdf: net::ERR_FAILED")


def user_newer_site(answers: dict, label: str) -> None:
    catalogue = [{"id": "billing-0326", "title": "Billing", "url": f"/{LINKED}/", "platformProductVersions": [{"version": {"name": "2026.03"}}]}]
    answers[SITE + CATALOGUE_PATH] = FakeResponse(SITE + CATALOGUE_PATH, payload=catalogue)
    selectors = {"matchingVersionSelector": {"allVersions": [{"label": "2026.03", "url": LINKED}, {"label": label, "url": USER_NEWER}]}}
    answers[SITE + selectors_path("billing-0326")] = FakeResponse(SITE + selectors_path("billing-0326"), payload=selectors)
    serve_pdf(answers, LINKED, b"%PDF-fake billing-guide 2026.03 v2", status=206, headers={"etag": '"v2"'})


def test_site_update_hides_the_credentials_in_a_newer_release_without_its_pdf(library, converter, tmp_path, capsys, secret_answers):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v2"'})})
    user_newer_site(secret_answers, "2026.07 for sample+alias@example.invalid")
    serve_pdf(secret_answers, USER_NEWER, b"", status=404)

    code, out, err = run(capsys, "site", "update")

    assert (code, err) == (0, "")
    assert out == f"{DOC}  {LINKED}  unchanged\n{DOC}  cloud/<redacted>/202607  release 2026.07 for <redacted> has no BillingGuide.pdf\n"


def test_site_update_hides_the_credentials_in_the_status_line_of_a_newer_release(library, converter, tmp_path, capsys, secret_answers):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    user_newer_site(secret_answers, "2026.07")
    serve_pdf(secret_answers, USER_NEWER, b"%PDF-fake billing-guide 2026.07", status=206, headers={"etag": '"n1"'})

    code, out, err = run(capsys, "site", "update", "--dry-run")

    assert (code, err) == (0, "")
    assert out == f"{DOC}  {LINKED}  changed  (dry run)\n{DOC}  cloud/<redacted>/202607  new release 2026.07  (dry run)\n"


@pytest.mark.parametrize("ambiguous", [False, True])
def test_site_link_stores_no_proposal_carrying_the_credentials(library, converter, tmp_path, capsys, secret_answers, ambiguous):
    imported(library, tmp_path, capsys)
    catalogue = [{"id": "b", "title": "Billing", "url": "/cloud/Sample+Alias@example.invalid/202603/", "platformProductVersions": [{"version": {"name": "2026.03"}}]}]
    serve_pdf(secret_answers, "cloud/Sample+Alias@example.invalid/202603", b"%PDF-1.7", status=206, headers={"etag": '"b1"'})
    if ambiguous:
        catalogue.append({"id": "c", "title": "Billing", "url": f"/{LINKED}/", "platformProductVersions": [{"version": {"name": "2026.03"}}]})
        serve_pdf(secret_answers, LINKED, b"%PDF-1.7", status=206, headers={"etag": '"b2"'})
    secret_answers[SITE + CATALOGUE_PATH] = FakeResponse(SITE + CATALOGUE_PATH, payload=catalogue)
    note = f"{DOC}: the site URL of its candidate carries the credentials; stored as unmatched\n"

    code, out, err = run(capsys, "site", "link")
    assert (code, err) == (0, note)
    assert [line.split() for line in out.splitlines()[:2]] == [["DOC_ID", "STATUS", "SITE_URL", "VERSIONS"], [DOC, "unmatched", "-", "-"]]
    assert stored(library) == {DOC: {"status": "unmatched", "pdf": "BillingGuide.pdf"}}

    code, out, err = run(capsys, "site", "link", "--json")
    assert (code, err) == (0, note) and json.loads(out) == {DOC: {"status": "unmatched", "pdf": "BillingGuide.pdf"}}
    assert no_alias(links_file(library).read_text(encoding="utf-8"))


@pytest.mark.parametrize("argv", [[], [DOC]])
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"pdf": "../bad.pdf"}, "has an invalid `pdf`: expected a single file name ending in .pdf"),
        ({"pdf": "NUL .pdf"}, "has an invalid `pdf`: expected a single file name ending in .pdf"),
        ({"url": "https://evil.example/cloud/a"}, "has an invalid `url`: expected a relative site path such as cloud/is/202607/configpc"),
        ({"url": f"{LINKED}/"}, "has an invalid `url`: expected a relative site path such as cloud/is/202607/configpc"),
        ({"url": f"{USER_NEWER}/"}, "has an invalid `url`: expected a relative site path such as cloud/is/202607/configpc"),
        ({"etags": {USER_NEWER: 3}}, "has invalid `etags`: expected an object of ETag strings by URL"),
    ],
)
def test_site_confirm_refuses_a_proposal_that_breaks_the_confirmed_link_rules(library, converter, tmp_path, capsys, argv, change, message):
    imported(library, tmp_path, capsys)
    imported(library, tmp_path, capsys, doc_id="other-doc", name="Other Guide", source="Other.pdf")
    documents = proposals(library)
    write_stored(library, {**documents, DOC: {**documents[DOC], **change}})
    before = links_file(library).read_bytes()
    code, out, err = run(capsys, "site", "confirm", *argv)
    assert (code, out, err) == (1, "", f"error: site-links.json: the confirmed link of {DOC} {message}\n")
    assert links_file(library).read_bytes() == before


def test_site_update_skips_a_malformed_link_of_a_document_no_longer_in_the_library(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'}), "gone-doc": confirmed(url="cloud/gone", pdf="../bad.pdf")})
    billing_site(site)
    code, out, err = run(capsys, "site", "update", "--dry-run")
    assert (code, err) == (0, "")
    assert out == f"gone-doc  not in the library: skipped\n{DOC}  {LINKED}  changed  (dry run)\n{DOC}  {NEWER}  new release 2026.07  (dry run)\n"


def test_a_failing_version_selector_still_updates_the_linked_pdf(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    billing_site(site)
    site.failing_json.add(selectors_path("billing-0326"))

    code, out, err = run(capsys, "site", "update")

    assert code == 1
    assert problems(err) == [f"error: {DOC}: docs.guidewire.com/api/v2/selectors: HTTP 503", "1 failed"]
    assert out.splitlines()[0] == f"{DOC}  {LINKED}  changed  downloaded {len(b'%PDF-fake billing-guide 2026.03 v2')} bytes"
    assert out.splitlines()[1].startswith(f"{DOC}/2026.03_2026-01-01  ")
    assert site.downloads == [pdf_url(LINKED, "BillingGuide.pdf")] and [p.name for p in converter[1:]] == ["BillingGuide.pdf"]
    assert stored(library) == {DOC: confirmed(etags={LINKED: '"v2"'})}


def test_site_update_stores_no_etag_when_the_download_is_not_the_pdf_it_probed(library, converter, tmp_path, capsys, answers, monkeypatch):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    serve_pdf(answers, NEWER, b"", status=404)
    url = pdf_url(LINKED, "BillingGuide.pdf")
    probe = FakeResponse(url, status=206, body=b"%PDF-fake billing-guide 2026.03 v2", headers={"etag": '"v2"'})
    stale = FakeResponse(url, body=b"%PDF-fake billing-guide 2026.03 v1", headers={"etag": '"v1"'})

    class Rollout(FakeRequest):
        def get(self, url, headers=None, max_redirects=None):
            self.answers[probe.url] = probe if headers else stale
            return super().get(url, headers=headers, max_redirects=max_redirects)

    @contextmanager
    def open_site_session(browser):
        yield SiteSession(Rollout(answers))

    monkeypatch.setattr(cli, "open_site_session", open_site_session)

    code, out, err = run(capsys, "site", "update")

    assert code == 1 and out == f"{DOC}  {NEWER}  release 2026.07 has no BillingGuide.pdf\n"
    assert problems(err) == [f"error: {DOC}: docs.guidewire.com/{LINKED}/pdf/BillingGuide.pdf: the PDF changed between the check and the download", "1 failed"]
    assert len(converter) == 1 and stored(library) == {DOC: confirmed(etags={LINKED: '"v1"'})}


def test_site_update_skips_a_stale_malformed_link_without_printing_its_url(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'}), "gone-doc": confirmed(url=USER_NEWER, pdf="../bad.pdf")})
    billing_site(site)
    code, out, err = run(capsys, "site", "update", "--dry-run")
    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "gone-doc  not in the library: skipped"
    assert "alias" not in (out + err).casefold()


def test_a_pdf_imported_without_a_validator_forgets_the_etag_of_the_pdf_it_replaced(library, converter, tmp_path, capsys, answers):
    version = imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed()})
    serve_pdf(answers, NEWER, b"", status=404)
    first = b"%PDF-fake billing-guide 2026.03 A"
    second = b"%PDF-fake billing-guide 2026.03 B"
    for body, headers, etags in [(first, {"etag": '"a"'}, {LINKED: '"a"'}), (second, {}, {}), (first, {"etag": '"a"'}, {LINKED: '"a"'})]:
        serve_pdf(answers, LINKED, body, headers=headers)
        code, out, _ = run(capsys, "site", "update")
        assert code == 0 and out.splitlines()[0].startswith(f"{DOC}  {LINKED}  changed  downloaded")
        assert (version / "source.pdf").read_bytes() == body
        assert stored(library)[DOC]["etags"] == etags
