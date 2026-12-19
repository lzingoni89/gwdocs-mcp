"""`gwdocs site discover`: the site documents of the followed products and release that the library does not hold."""

import json
from contextlib import contextmanager

import pytest
import test_cli
from test_cli import DOC, listed, run
from test_site import ALIAS, PASSWORD, FakeRequest, FakeResponse
from test_site_cli import LINKED, PUBLISHED, FakeSite, billing_site, confirmed, imported, links_file, problems, proposals, stored, write_stored

from gwdocs import cli
from gwdocs.registry import read_manifest
from gwdocs.site import catalogue
from gwdocs.site import links as site_links
from gwdocs.site.catalogue import CATALOGUE_PATH, SITE, SiteDoc, parse_catalogue, pdf_url
from gwdocs.site.session import SiteError, SiteSession

library, converter = test_cli.library, test_cli.converter

NO_PRODUCTS = "error: name the products to follow with --product, for example --product PolicyCenter\n"
OPTIONS = {"products": ["PolicyCenter"], "release": ""}


def build_path(site_id: str) -> str:
    return f"/api/v2/docs/{site_id}/build"


def entry(site_id, url, title, products=("PolicyCenter",), releases=("Revelstoke",), versions=("2026.11",), language="en") -> dict:
    return {
        "id": site_id,
        "title": title,
        "url": f"/{url}/",
        "language": {"code": language},
        "platformProductVersions": [
            {"product": {"name": product}, **({"version": {"name": version}} if version else {})} for product in products for version in (versions or (None,))
        ],
        "releases": [{"name": release} for release in releases],
    }


class DiscoverSite(FakeSite):
    """`FakeSite` with build records by site id, and failing downloads."""

    def __init__(self):
        super().__init__()
        self.builds: dict[str, object] = {}
        self.build_requests: list[str] = []
        self.probes: list[tuple[str, str]] = []
        self.failing_downloads: set[str] = set()

    def doc(self, site_id, url, title, root=None, build_type="dita", body=None, etag='"r1"', **fields):
        self.catalogue.append(entry(site_id, url, title, **fields))
        if root is not None or build_type is not None:
            self.builds[build_path(site_id)] = {"type": build_type, **({"root": root} if root is not None else {})}
        if root is not None and body is not None:
            self.pdfs[(url, root.rsplit(".", 1)[0] + ".pdf")] = (etag, PUBLISHED, body)

    def json_or_none(self, path):
        self.build_requests.append(path)
        if path in self.failing_json:
            raise SiteError(f"docs.guidewire.com{path}: HTTP 503")
        return self.builds.get(path)

    def pdf_info(self, doc_url, name):
        self.probes.append((doc_url, name))
        return super().pdf_info(doc_url, name)

    def download(self, info, target):
        if info.url in self.failing_downloads:
            raise SiteError(f"{info.url.removeprefix('https://')}: not a PDF (HTTP 500)")
        return super().download(info, target)


@pytest.fixture
def site(monkeypatch) -> DiscoverSite:
    fake = DiscoverSite()

    @contextmanager
    def open_site_session(browser):
        fake.sessions.append(browser)
        yield fake

    monkeypatch.setattr(cli, "open_site_session", open_site_session)
    return fake


def whole_file(library) -> dict:
    return json.loads(links_file(library).read_text(encoding="utf-8"))


def revelstoke_site(site: DiscoverSite) -> None:
    """Four documents to discover and one of each kind that is left out."""
    site.doc("pc-new", "cloud/pc/202611/newpc", "New PolicyCenter Guide", root="NewPC.ditamap", body=b"%PDF-fake newpc-guide 2026.11")
    site.doc("ig", "cloud/ig/latest/guide", "Integration Gateway Guide", build_type="yarn", products=("Integration Gateway",), releases=(), versions=())
    site.doc("cm", "cloud/cm/202611/cm", "ContactManager Guide", build_type=None, products=("ContactManager",))
    site.doc("pc-nopdf", "cloud/pc/202611/nopdf", "No PDF Guide", root="NoPdf.ditamap")
    site.doc("fr", "cloud/pc/202611/fr", "Guide FR", root="Fr.ditamap", body=b"%PDF-fake fr 2026.11", language="fr")
    site.doc("sm", "self-managed/pc/10.2/x", "Self-managed", root="X.ditamap", body=b"%PDF-fake sm 10.2")
    site.doc("portal", "portal/secure/doc/pc/x", "Portal", root="X.ditamap", body=b"%PDF-fake portal 3.0")
    site.doc("l10n", "l10n/pdfs/x", "Translation", root="X.ditamap", body=b"%PDF-fake l10n 1")
    site.doc("jutro", "cloud/jutro/202611/x", "Jutro", root="J.ditamap", body=b"%PDF-fake jutro 1", products=("Jutro",))
    site.doc("old", "cloud/pc/202507/old", "Qusar Guide", root="Old.ditamap", body=b"%PDF-fake old 2025.07", releases=("Qusar",), versions=("2025.07",))
    site.doc("aspen", "cloud/pc/aspen/a", "Aspen Guide", root="A.ditamap", body=b"%PDF-fake aspen 1", releases=("Aspen",))
    site.doc("linked", "cloud/pc/202611/linked", "Linked Guide", root="L.ditamap", body=b"%PDF-fake linked 2026.11")
    site.doc("newer", "cloud/pc/202611/newer", "Newer Release", root="N.ditamap", body=b"%PDF-fake newer 2026.11")


REVELSTOKE_LISTING = (
    "cloud/cm/202611/cm  2026.11  ContactManager Guide  no PDF (no build record)\n"
    "cloud/ig/latest/guide  -  Integration Gateway Guide  no PDF (yarn)\n"
    "cloud/pc/202611/newpc  2026.11  New PolicyCenter Guide  NewPC.pdf\n"
    "cloud/pc/202611/nopdf  2026.11  No PDF Guide  no PDF (dita)\n"
)
KNOWN = {
    DOC: confirmed(url="cloud/pc/202611/linked"),
    "other-doc": {"status": "proposed", "url": "cloud/other", "pdf": "Other.pdf", "etags": {"cloud/pc/202611/newer": '"n1"'}},
}


# --- pure helpers --------------------------------------------------------------------------------


def test_parse_catalogue_reads_the_products_and_the_releases_of_a_document():
    payload = [
        {
            "id": "a1",
            "title": "Plugins",
            "url": "/cloud/is/202611/plugins/",
            "platformProductVersions": [
                {"product": {"name": "PolicyCenter"}, "version": {"name": "2026.11"}},
                {"product": {"name": "ClaimCenter"}, "version": {"name": "2026.11"}},
                {"product": {"name": "PolicyCenter"}, "version": {"name": "2026.11"}},
                {"version": {"name": "2026.11"}},
            ],
            "releases": [{"name": "Revelstoke"}, {"name": "Revelstoke"}, {}, "Qusar"],
        },
        {"id": "b2", "url": "cloud/other"},
    ]
    assert parse_catalogue(payload) == [
        SiteDoc(id="a1", title="Plugins", url="cloud/is/202611/plugins", versions=("2026.11",), language="en", products=("PolicyCenter", "ClaimCenter"), releases=("Revelstoke",)),
        SiteDoc(id="b2", title="", url="cloud/other", versions=(), language="en", products=(), releases=()),
    ]


def site_doc(url, products=("PolicyCenter",), releases=("Revelstoke",), language="en") -> SiteDoc:
    return SiteDoc(id=f"id-{url}", title="T", url=url, versions=(), language=language, products=tuple(products), releases=tuple(releases))


def test_newest_release_is_the_alphabetically_last_release_name():
    docs = [site_doc("a", releases=("Aspen", "Qusar")), site_doc("b", releases=("revelstoke",)), site_doc("c", releases=())]
    assert catalogue.newest_release(docs) == "revelstoke"
    assert catalogue.newest_release([site_doc("a", releases=())]) is None
    assert catalogue.newest_release([]) is None


def test_build_path_names_the_build_record_of_a_site_document():
    assert catalogue.build_path("abc") == "/api/v2/docs/abc/build"
    assert catalogue.build_path("a/b c") == "/api/v2/docs/a%2Fb%20c/build"


@pytest.mark.parametrize(
    ("build", "name"),
    [
        ({"root": "IntegrationGatewayFramework.ditamap", "type": "dita"}, "IntegrationGatewayFramework.pdf"),
        ({"root": "Config.PC.ditamap"}, "Config.PC.pdf"),
        ({"root": "NoExtension"}, "NoExtension.pdf"),
        ({"type": "yarn"}, None),
        ({"root": ""}, None),
        ({"root": 3}, None),
        (None, None),
        ([], None),
    ],
)
def test_pdf_name_is_the_root_of_the_build_record_without_its_extension(build, name):
    assert catalogue.pdf_name(build) == name


def test_discoverable_keeps_english_documents_of_the_products_and_release_not_yet_known():
    docs = [
        site_doc("cloud/z"),
        site_doc("cloud/a", products=("Integration Gateway",)),
        site_doc("cloud/norelease", products=("Cloud Platform",), releases=()),
        site_doc("cloud/fr", language="fr"),
        site_doc("self-managed/pc/x"),
        site_doc("portal/secure/doc/x"),
        site_doc("l10n/pdfs/x"),
        site_doc("self-managed"),
        site_doc("portalx/kept"),
        site_doc("cloud/jutro", products=("Jutro",)),
        site_doc("cloud/qusar", releases=("Qusar",)),
        site_doc("cloud/both", releases=("Qusar", "Revelstoke")),
        site_doc("cloud/known"),
    ]
    found = catalogue.discoverable(docs, ["policy-center", "integrationgateway", "CLOUD PLATFORM"], "Revelstoke", {"cloud/known"})
    assert [doc.url for doc in found] == ["cloud/a", "cloud/both", "cloud/norelease", "cloud/z", "portalx/kept"]


def test_discoverable_without_a_release_keeps_only_documents_without_one():
    docs = [site_doc("cloud/a", releases=()), site_doc("cloud/b")]
    assert [doc.url for doc in catalogue.discoverable(docs, ["PolicyCenter"], None, set())] == ["cloud/a"]


# --- session ---------------------------------------------------------------------------------------

BUILD_URL = SITE + "/api/v2/docs/x/build"


def test_session_json_or_none_is_none_for_a_document_without_a_build_record():
    session = SiteSession(FakeRequest({BUILD_URL: FakeResponse(BUILD_URL, status=404, payload={"message": "not found"})}))
    assert session.json_or_none("/api/v2/docs/x/build") is None


def test_session_json_or_none_returns_the_answer():
    session = SiteSession(FakeRequest({BUILD_URL: FakeResponse(BUILD_URL, payload={"root": "X.ditamap"})}))
    assert session.json_or_none("/api/v2/docs/x/build") == {"root": "X.ditamap"}


@pytest.mark.parametrize(("status", "message"), [(500, "HTTP 500"), (302, r"HTTP 302 \(redirect not followed\)"), (200, "the answer is not JSON")])
def test_session_json_or_none_is_an_error_for_any_other_answer(status, message):
    session = SiteSession(FakeRequest({BUILD_URL: FakeResponse(BUILD_URL, status=status, headers={"location": "/x"})}))
    with pytest.raises(SiteError, match=rf"^docs\.guidewire\.com/api/v2/docs/x/build: {message}$"):
        session.json_or_none("/api/v2/docs/x/build")


# --- links file ------------------------------------------------------------------------------------


def test_read_discover_without_a_file_or_a_key_is_no_products_and_the_newest_release(tmp_path):
    assert site_links.read_discover(tmp_path) == {"products": [], "release": ""}
    write_stored(tmp_path, {})
    assert site_links.read_discover(tmp_path) == {"products": [], "release": ""}


def test_write_discover_keeps_the_documents_and_write_links_keeps_the_options(tmp_path):
    documents = {"a-doc": confirmed(url="cloud/a", pdf="A.pdf")}
    site_links.write_discover(tmp_path, {"products": ["PolicyCenter"], "release": "Revelstoke"})
    assert whole_file(tmp_path) == {"documents": {}, "discover": {"products": ["PolicyCenter"], "release": "Revelstoke"}}
    site_links.write_links(tmp_path, documents)
    assert whole_file(tmp_path) == {"documents": documents, "discover": {"products": ["PolicyCenter"], "release": "Revelstoke"}}
    site_links.write_discover(tmp_path, {"products": ["ClaimCenter"], "release": ""})
    assert site_links.read_links(tmp_path) == documents
    assert site_links.read_discover(tmp_path) == {"products": ["ClaimCenter"], "release": ""}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["site-links.json"]


def test_write_links_without_options_writes_the_documents_only(tmp_path):
    site_links.write_links(tmp_path, {"a-doc": confirmed(url="cloud/a", pdf="A.pdf")})
    assert list(whole_file(tmp_path)) == ["documents"]


@pytest.mark.parametrize("discover", [[], {"products": "PolicyCenter", "release": ""}, {"products": [3], "release": ""}, {"products": [], "release": 3}])
def test_malformed_discover_options_are_an_error(tmp_path, discover):
    links_file(tmp_path).write_text(json.dumps({"documents": {}, "discover": discover}), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        site_links.read_discover(tmp_path)
    assert str(error.value) == f'{links_file(tmp_path)}: expected "discover": {{"products": ["<product>", ...], "release": "<release or empty>"}}'


# --- products and release --------------------------------------------------------------------------


def test_discover_without_products_fails_before_logging_in(library, capsys, site):
    assert run(capsys, "site", "discover") == (1, "", NO_PRODUCTS)
    assert run(capsys, "site", "discover", "--release", "Revelstoke") == (1, "", NO_PRODUCTS)
    assert site.sessions == [] and not links_file(library).exists()


def test_discover_lists_the_documents_the_library_does_not_hold_and_imports_nothing(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, KNOWN)
    revelstoke_site(site)
    versions = listed(capsys)

    code, out, err = run(capsys, "site", "discover", "--product", "policy center", "--product", "Integration Gateway", "--product", "contact-manager", "--browser", "chrome")

    assert (code, out, err) == (0, REVELSTOKE_LISTING, "")
    assert site.sessions == ["chrome"] and site.downloads == [] and len(converter) == 1 and listed(capsys) == versions
    assert whole_file(library) == {"documents": KNOWN, "discover": {"products": ["PolicyCenter", "IntegrationGateway", "contact-manager"], "release": ""}}
    assert site.probes == [("cloud/pc/202611/newpc", "NewPC.pdf"), ("cloud/pc/202611/nopdf", "NoPdf.pdf")]


def test_discover_remembers_the_products_and_the_release(library, capsys, site):
    revelstoke_site(site)
    assert run(capsys, "site", "discover", "--product", "PolicyCenter", "--release", "Qusar") == (0, "cloud/pc/202507/old  2025.07  Qusar Guide  Old.pdf\n", "")
    assert whole_file(library) == {"documents": {}, "discover": {"products": ["PolicyCenter"], "release": "Qusar"}}

    assert run(capsys, "site", "discover")[:2] == (0, "cloud/pc/202507/old  2025.07  Qusar Guide  Old.pdf\n")

    code, out, _ = run(capsys, "site", "discover", "--product", "ContactManager")
    assert (code, out) == (0, "")
    assert whole_file(library)["discover"] == {"products": ["ContactManager"], "release": "Qusar"}

    code, out, _ = run(capsys, "site", "discover", "--release", "")
    assert (code, out) == (0, "cloud/cm/202611/cm  2026.11  ContactManager Guide  no PDF (no build record)\n")
    assert whole_file(library)["discover"] == {"products": ["ContactManager"], "release": ""}


def test_discover_follows_the_newest_release_of_the_catalogue(library, capsys, site):
    site.doc("a", "cloud/a", "Aspen Guide", root="A.ditamap", body=b"%PDF-", releases=("Aspen",))
    site.doc("q", "cloud/q", "Qusar Guide", root="Q.ditamap", body=b"%PDF-", releases=("Qusar",))
    library.mkdir(parents=True)
    links_file(library).write_text(json.dumps({"documents": {}, "discover": OPTIONS}), encoding="utf-8")
    assert run(capsys, "site", "discover")[:2] == (0, "cloud/q  2026.11  Qusar Guide  Q.pdf\n")
    site.doc("z", "cloud/z", "Zermatt Guide", root="Z.ditamap", body=b"%PDF-", releases=("Zermatt",))
    assert run(capsys, "site", "discover")[:2] == (0, "cloud/z  2026.11  Zermatt Guide  Z.pdf\n")


def test_discover_json_prints_the_list(library, capsys, site):
    library.mkdir(parents=True)
    write_stored(library, KNOWN)
    revelstoke_site(site)
    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--product", "IntegrationGateway", "--json")
    assert (code, err) == (0, "")
    assert json.loads(out) == [
        {
            "site_id": "ig",
            "url": "cloud/ig/latest/guide",
            "title": "Integration Gateway Guide",
            "versions": [],
            "products": ["Integration Gateway"],
            "releases": [],
            "pdf": None,
            "no_pdf": "yarn",
        },
        {
            "site_id": "pc-new",
            "url": "cloud/pc/202611/newpc",
            "title": "New PolicyCenter Guide",
            "versions": ["2026.11"],
            "products": ["PolicyCenter"],
            "releases": ["Revelstoke"],
            "pdf": "NewPC.pdf",
            "no_pdf": None,
        },
        {
            "site_id": "pc-nopdf",
            "url": "cloud/pc/202611/nopdf",
            "title": "No PDF Guide",
            "versions": ["2026.11"],
            "products": ["PolicyCenter"],
            "releases": ["Revelstoke"],
            "pdf": None,
            "no_pdf": "dita",
        },
    ]


# --- import ----------------------------------------------------------------------------------------


def plugin_site(site: DiscoverSite) -> None:
    site.doc(
        "plugins", "cloud/is/202611/plugins", "Plugins", root="Plugins.ditamap", body=b"%PDF-fake plugins-guide 2026.11", products=("PolicyCenter", "Claim Center", "BillingCenter")
    )
    site.doc("gosu", "cloud/is/202611/gosu", "Gosu", root="Gosu.ditamap", body=b"%PDF-fake gosu-guide 2026.11", etag="")
    site.doc("yarn", "cloud/is/202611/api", "API", build_type="yarn")


def test_discover_import_ingests_each_pdf_tags_its_products_and_links_it(library, converter, tmp_path, capsys, site):
    plugin_site(site)

    code, out, err = run(capsys, "site", "discover", "--product", "ClaimCenter", "--product", "PolicyCenter", "--import")

    assert (code, problems(err)) == (0, [])
    lines = out.splitlines()
    assert lines[:3] == [
        "cloud/is/202611/api  2026.11  API  no PDF (yarn)",
        "cloud/is/202611/gosu  2026.11  Gosu  Gosu.pdf",
        "cloud/is/202611/plugins  2026.11  Plugins  Plugins.pdf",
    ]
    assert lines[3:5] == [
        f"cloud/is/202611/gosu  downloaded {len(b'%PDF-fake gosu-guide 2026.11')} bytes",
        f"cloud/is/202611/plugins  downloaded {len(b'%PDF-fake plugins-guide 2026.11')} bytes",
    ]
    assert lines[5].startswith("gosu-guide/2026.11_2026-01-01  indexed  blocks=2") and lines[5].endswith("(Gosu.pdf)")
    assert lines[6] == "cloud/is/202611/gosu  linked to gosu-guide"
    assert lines[7].startswith("plugins-guide/2026.11_2026-01-01  indexed  blocks=2") and lines[7].endswith("(Plugins.pdf)")
    assert lines[8:] == ["cloud/is/202611/plugins  linked to plugins-guide"]
    assert site.downloads == [pdf_url("cloud/is/202611/gosu", "Gosu.pdf"), pdf_url("cloud/is/202611/plugins", "Plugins.pdf")]
    assert all(library not in pdf.parents and not pdf.exists() for pdf in converter)
    assert {key: d["products"] for key, d in listed(capsys).items()} == {
        "gosu-guide/2026.11_2026-01-01": ["PolicyCenter"],
        "plugins-guide/2026.11_2026-01-01": ["PolicyCenter", "ClaimCenter", "BillingCenter"],
    }
    assert stored(library) == {
        "gosu-guide": confirmed(url="cloud/is/202611/gosu", pdf="Gosu.pdf"),
        "plugins-guide": confirmed(url="cloud/is/202611/plugins", pdf="Plugins.pdf", etags={"cloud/is/202611/plugins": '"r1"'}),
    }

    assert run(capsys, "site", "discover", "--import") == (0, "cloud/is/202611/api  2026.11  API  no PDF (yarn)\n", "")
    assert len(converter) == 2


def test_discover_import_limit_imports_the_first_documents_with_a_pdf(library, converter, tmp_path, capsys, site):
    plugin_site(site)
    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import", "--limit", "1")
    assert (code, problems(err)) == (0, [])
    assert site.downloads == [pdf_url("cloud/is/202611/gosu", "Gosu.pdf")] and [p.name for p in converter] == ["Gosu.pdf"]
    assert list(stored(library)) == ["gosu-guide"]
    assert out.splitlines()[-1] == "cloud/is/202611/gosu  linked to gosu-guide"


@pytest.mark.parametrize("limit", ["0", "-1", "x"])
def test_discover_limit_is_a_whole_number_of_1_or_more(library, capsys, site, limit):
    with pytest.raises(SystemExit):
        cli.main(["site", "discover", "--product", "PolicyCenter", "--import", "--limit", limit])
    assert f"expected a whole number of 1 or more, got {limit!r}" in capsys.readouterr().err
    assert site.sessions == []


def test_discover_import_adds_only_the_etag_to_a_document_already_linked(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    old = confirmed(etags={LINKED: '"v1"'})
    write_stored(library, {DOC: old})
    site.doc("billing-1126", "cloud/billing/202611", "Billing", root="BillingGuide.ditamap", body=b"%PDF-fake billing-guide 2026.11", products=("BillingCenter",))
    site.doc("billing-pc", "cloud/billing/pc/202611", "Billing", root="BillingGuide.ditamap", body=b"%PDF-fake billing-guide 2026.11", etag="", products=("BillingCenter",))

    code, out, err = run(capsys, "site", "discover", "--product", "BillingCenter", "--import")

    assert (code, problems(err)) == (0, [])
    lines = out.splitlines()
    assert lines[-4].startswith(f"{DOC}/2026.11_2026-01-01  indexed")
    assert lines[-3] == f"cloud/billing/202611  ETag recorded in the link of {DOC}"
    assert lines[-2].startswith(f"{DOC}/2026.11_2026-01-01  unchanged")
    assert lines[-1] == f"cloud/billing/pc/202611  {DOC} is already linked; the site sent no ETag to record"
    assert stored(library) == {DOC: confirmed(etags={LINKED: '"v1"', "cloud/billing/202611": '"r1"'})}
    assert set(listed(capsys)) == {f"{DOC}/2026.11_2026-01-01", f"{DOC}/2026.03_2026-01-01"}


def test_discover_import_links_a_pdf_the_library_already_holds(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    site.doc("billing", "cloud/billing/202611", "Billing", root="BillingGuide.ditamap", body=b"%PDF-fake billing-guide 2026.03 ", products=("BillingCenter",))

    code, out, err = run(capsys, "site", "discover", "--product", "BillingCenter", "--import")

    assert (code, problems(err)) == (0, [])
    assert out.splitlines()[-2].startswith(f"{DOC}/2026.03_2026-01-01  unchanged") and len(converter) == 1
    assert stored(library) == {DOC: confirmed(url="cloud/billing/202611", etags={"cloud/billing/202611": '"r1"'})}
    assert listed(capsys)[f"{DOC}/2026.03_2026-01-01"]["products"] == ["BillingCenter"]


def test_one_failing_document_does_not_stop_the_others(library, converter, tmp_path, capsys, site):
    site.doc("a", "cloud/a", "A", root="A.ditamap", body=b"%PDF-fake a-doc 2026.11")
    site.doc("b", "cloud/b", "B", root="B.ditamap", body=b"%PDF-fake b-doc 2026.11")
    site.doc("c", "cloud/c", "C", root="C.ditamap", body=b"%PDF-fake c-doc 2026.11 broken")
    site.doc("d", "cloud/d", "D", root="D.ditamap", body=b"%PDF-fake d-doc 2026.11")
    site.doc("e", "cloud/e", "E", root="E.ditamap", body=b"%PDF-fake e-doc 2026.11")
    site.failing.add("cloud/a")
    site.failing_json.add(build_path("b"))
    site.failing_downloads.add(pdf_url("cloud/d", "D.pdf"))

    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import")

    assert code == 1
    errors = problems(err)
    assert errors[:2] == ["error: cloud/a: docs.guidewire.com/cloud/a/pdf/A.pdf: HTTP 503", "error: cloud/b: docs.guidewire.com/api/v2/docs/b/build: HTTP 503"]
    assert errors[2] == "error: cloud/d: docs.guidewire.com/cloud/d/pdf/D.pdf: not a PDF (HTTP 500)"
    assert errors[3].startswith("error: ") and errors[3].endswith("RuntimeError: cannot convert")
    assert errors[4:] == ["error: cloud/c: the ingest failed", "4 failed"]
    assert out.splitlines()[:3] == ["cloud/c  2026.11  C  C.pdf", "cloud/d  2026.11  D  D.pdf", "cloud/e  2026.11  E  E.pdf"]
    assert out.splitlines()[-1] == "cloud/e  linked to e-doc"
    assert stored(library) == {"e-doc": confirmed(url="cloud/e", pdf="E.pdf", etags={"cloud/e": '"r1"'})}
    assert list(listed(capsys)) == ["e-doc/2026.11_2026-01-01"]


@pytest.mark.parametrize("root", ["../evil.ditamap", "sub/X.ditamap", "C:\\X.ditamap", "NUL.ditamap", ".ditamap"])
def test_a_build_record_naming_no_single_pdf_file_is_an_error_for_that_document(library, converter, capsys, site, root):
    site.doc("bad", "cloud/bad", "Bad", root=root)
    site.doc("good", "cloud/good", "Good", root="Good.ditamap", body=b"%PDF-fake good-doc 2026.11")
    name = catalogue.pdf_name({"root": root})

    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import")

    assert code == 1
    assert problems(err) == [f"error: cloud/bad: the build record names {name!r}, not a single PDF file name", "1 failed"]
    assert out.splitlines()[0] == "cloud/good  2026.11  Good  Good.pdf"
    assert site.probes == [("cloud/good", "Good.pdf")] and site.downloads == [pdf_url("cloud/good", "Good.pdf")]
    assert list(stored(library)) == ["good-doc"]


@pytest.mark.parametrize("url", ["cloud/../../outside", "https://evil.example/cloud/a", "cloud\\a"])
def test_a_catalogue_url_that_is_not_a_relative_site_path_is_an_error_for_that_document(library, converter, capsys, site, url):
    site.doc("bad", url, "Bad", root="Bad.ditamap", body=b"%PDF-fake bad-doc 2026.11")
    site.doc("good", "cloud/good", "Good", root="Good.ditamap", body=b"%PDF-fake good-doc 2026.11")

    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import")

    assert code == 1
    assert problems(err) == [f"error: {url!r}: the catalogue URL is not a relative site path", "1 failed"]
    assert site.build_requests == [build_path("good")] and site.downloads == [pdf_url("cloud/good", "Good.pdf")]
    assert list(stored(library)) == ["good-doc"]


def test_an_interrupted_import_keeps_the_links_it_finished(library, converter, capsys, site, monkeypatch):
    plugin_site(site)
    convert = cli.ingest_pdf

    def ingest_pdf(pdf_path, out_root, pages=None, products=None):
        if len(converter) == 1:
            assert list(stored(library)) == ["gosu-guide"]
            raise KeyboardInterrupt
        return convert(pdf_path, out_root, pages=pages, products=products)

    monkeypatch.setattr(cli, "ingest_pdf", ingest_pdf)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["site", "discover", "--product", "PolicyCenter", "--import"])
    capsys.readouterr()
    assert stored(library) == {"gosu-guide": confirmed(url="cloud/is/202611/gosu", pdf="Gosu.pdf")}


def test_discover_import_keeps_a_link_changed_while_it_converted(library, converter, capsys, site, monkeypatch):
    plugin_site(site)
    convert = cli.ingest_pdf
    meanwhile = {"claims-doc": confirmed(url="cloud/claims", pdf="Claims.pdf")}

    def ingest_pdf(pdf_path, out_root, pages=None, products=None):
        if len(converter) == 0:
            data = whole_file(library)
            links_file(library).write_text(json.dumps({**data, "documents": {**data["documents"], **meanwhile}}), encoding="utf-8")
        return convert(pdf_path, out_root, pages=pages, products=products)

    monkeypatch.setattr(cli, "ingest_pdf", ingest_pdf)
    code, _, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import")
    assert (code, problems(err)) == (0, [])
    assert stored(library) == {
        **meanwhile,
        "gosu-guide": confirmed(url="cloud/is/202611/gosu", pdf="Gosu.pdf"),
        "plugins-guide": confirmed(url="cloud/is/202611/plugins", pdf="Plugins.pdf", etags={"cloud/is/202611/plugins": '"r1"'}),
    }
    assert whole_file(library)["discover"] == OPTIONS


def test_discover_import_with_an_invalid_product_map_fails_before_logging_in(library, capsys, site):
    library.mkdir(parents=True)
    (library / "products.json").write_text("[]", encoding="utf-8")
    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import")
    assert (code, out) == (1, "") and err.startswith("error: ") and "products.json" in err
    assert site.sessions == []


# --- product tags ----------------------------------------------------------------------------------


def product_map(library) -> dict:
    path = library / "products.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def test_a_new_document_gets_the_products_of_the_catalogue(library, converter, capsys, site):
    site.doc("ig", "cloud/ig/202611/guide", "IG", root="IG.ditamap", body=b"%PDF-fake ig-guide 2026.11", products=("Integration Gateway", "App Events"))
    code, _, err = run(capsys, "site", "discover", "--product", "IntegrationGateway", "--import")
    assert (code, problems(err)) == (0, [])
    assert product_map(library) == {"ig-guide": ["IntegrationGateway", "AppEvents"]}
    assert {key: d["products"] for key, d in listed(capsys).items()} == {"ig-guide/2026.11_2026-01-01": ["IntegrationGateway", "AppEvents"]}


def test_a_document_already_tagged_keeps_its_tags_whatever_the_catalogue_says(library, converter, tmp_path, capsys, site):
    pdf = test_cli.fake_pdf(tmp_path / "pdfs", DOC, "2026.03")
    assert run(capsys, "ingest", str(pdf), "--product", "PolicyCenter")[0] == 0
    site.doc("new", "cloud/billing/202611", "Billing", root="BillingGuide.ditamap", body=b"%PDF-fake billing-guide 2026.11", products=("BillingCenter", "ClaimCenter"))
    site.doc("same", "cloud/billing/same", "Billing", root="BillingGuide.ditamap", body=b"%PDF-fake billing-guide 2026.03 ", products=("BillingCenter",))

    code, out, err = run(capsys, "site", "discover", "--product", "BillingCenter", "--import")

    assert (code, problems(err)) == (0, [])
    assert f"{DOC}/2026.11_2026-01-01  indexed" in out and f"{DOC}/2026.03_2026-01-01  unchanged" in out
    assert product_map(library) == {DOC: ["PolicyCenter"]}
    assert {key: d["products"] for key, d in listed(capsys).items()} == {f"{DOC}/2026.11_2026-01-01": ["PolicyCenter"], f"{DOC}/2026.03_2026-01-01": ["PolicyCenter"]}
    assert read_manifest(library / DOC / "2026.11_2026-01-01")["products"] == read_manifest(library / DOC / "2026.03_2026-01-01")["products"] == ["PolicyCenter"]


def test_a_new_document_whose_catalogue_entry_names_no_product_gets_no_tags(library, converter, capsys, site, monkeypatch):
    # `discoverable` never keeps such a document; the filter is bypassed to reach the tagging rule.
    site.doc("none", "cloud/none", "None", root="None.ditamap", body=b"%PDF-fake none-guide 2026.11", products=())
    monkeypatch.setattr(cli, "discoverable", lambda docs, products, release, known: [doc for doc in docs if doc.url not in known])
    code, _, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import")
    assert (code, problems(err)) == (0, [])
    assert product_map(library) == {}
    assert listed(capsys)["none-guide/2026.11_2026-01-01"]["products"] == []
    assert list(stored(library)) == ["none-guide"]


def test_gwdocs_products_keeps_its_output_and_retags_every_version(library, converter, tmp_path, capsys):
    for release in ("2026.03", "2026.07"):
        assert run(capsys, "ingest", str(test_cli.fake_pdf(tmp_path / "pdfs", DOC, release)))[0] == 0
    code, out, err = run(capsys, "products", f"{DOC}/2026.07_2026-01-01", "--set", "policy center", "Kafka")
    assert (code, out, err) == (0, f"{DOC}/2026.07_2026-01-01: products = PolicyCenter, Kafka\nalso tagged 1 other version(s) of {DOC}\n", "")
    assert product_map(library) == {DOC: ["PolicyCenter", "Kafka"]}
    assert {key: d["products"] for key, d in listed(capsys).items()} == {
        f"{DOC}/2026.07_2026-01-01": ["PolicyCenter", "Kafka"],
        f"{DOC}/2026.03_2026-01-01": ["PolicyCenter", "Kafka"],
    }


# --- the real session ------------------------------------------------------------------------------


@pytest.fixture
def secret_answers(monkeypatch) -> dict[str, FakeResponse]:
    served: dict[str, FakeResponse] = {}

    @contextmanager
    def open_site_session(browser):
        yield SiteSession(FakeRequest(served), errors=(ConnectionError,), secrets=(ALIAS, PASSWORD))

    monkeypatch.setattr(cli, "open_site_session", open_site_session)
    return served


def serve(answers: dict, path: str, **fields) -> None:
    answers[SITE + path] = FakeResponse(SITE + path, **fields)


def test_discover_through_the_real_session_reads_build_records_and_pdfs(library, converter, capsys, secret_answers):
    catalogue_answer = [entry("none", "cloud/none", "None"), entry("moved", "cloud/moved", "Moved"), entry("pdf", "cloud/pdf", "Pdf")]
    serve(secret_answers, CATALOGUE_PATH, payload=catalogue_answer)
    serve(secret_answers, build_path("none"), status=404, payload={"message": "not found"})
    serve(secret_answers, build_path("moved"), status=302, headers={"location": "/elsewhere"})
    serve(secret_answers, build_path("pdf"), payload={"root": "Pdf.ditamap", "type": "dita"})
    serve(secret_answers, "/cloud/pdf/pdf/Pdf.pdf", body=b"%PDF-fake pdf-doc 2026.11", headers={"etag": '"p1"'})

    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import")

    assert code == 1
    assert problems(err) == ["error: cloud/moved: docs.guidewire.com/api/v2/docs/moved/build: HTTP 302 (redirect not followed)", "1 failed"]
    assert out.splitlines()[:2] == ["cloud/none  2026.11  None  no PDF (no build record)", "cloud/pdf  2026.11  Pdf  Pdf.pdf"]
    assert out.splitlines()[-1] == "cloud/pdf  linked to pdf-doc"
    assert stored(library) == {"pdf-doc": confirmed(url="cloud/pdf", pdf="Pdf.pdf", etags={"cloud/pdf": '"p1"'})}


def test_discover_hides_the_credentials_and_never_stores_them(library, converter, capsys, secret_answers):
    url = "cloud/Sample+Alias@example.invalid/202611"
    serve(secret_answers, CATALOGUE_PATH, payload=[entry("user", url, "Guide for sample+alias@example.invalid"), entry("plain", "cloud/plain", "Plain")])
    serve(secret_answers, build_path("user"), payload={"root": "User.ditamap"})
    serve(secret_answers, build_path("plain"), payload={"root": "Plain.ditamap"})
    user_pdf = pdf_url(url, "User.pdf")
    secret_answers[user_pdf] = FakeResponse(user_pdf, status=206, body=b"%PDF-fake user-doc 2026.11", headers={"etag": '"u1"'})
    serve(secret_answers, "/cloud/plain/pdf/Plain.pdf", status=206, body=b"%PDF-fake plain-doc 2026.11", headers={"etag": f'"{ALIAS}"'})

    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter")
    assert (code, err) == (0, "")
    assert out == "cloud/<redacted>/202611  2026.11  Guide for <redacted>  User.pdf\ncloud/plain  2026.11  Plain  Plain.pdf\n"

    code, out, err = run(capsys, "site", "discover", "--json")
    assert code == 0 and "alias" not in out.casefold() and json.loads(out)[0]["url"] == "cloud/<redacted>/202611"

    code, out, err = run(capsys, "site", "discover", "--import")
    assert code == 1 and "alias" not in (out + err).casefold()
    assert problems(err) == [
        "error: cloud/<redacted>/202611: its site URL, PDF name or ETag carries the credentials; not imported",
        "error: cloud/plain: its site URL, PDF name or ETag carries the credentials; not imported",
        "2 failed",
    ]
    assert len(converter) == 0 and "alias" not in links_file(library).read_text(encoding="utf-8").casefold()


# --- help ----------------------------------------------------------------------------------------


def test_site_help_lists_discover(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["site", "--help"])
    out = capsys.readouterr().out
    assert exit_info.value.code == 0 and "discover" in out
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["site", "discover", "--help"])
    out = capsys.readouterr().out
    assert exit_info.value.code == 0
    assert all(option in out for option in ("--product", "--release", "--import", "--limit", "--browser", "--json"))


# --- what the existing commands keep ---------------------------------------------------------------


def with_options(library) -> None:
    data = whole_file(library)
    links_file(library).write_text(json.dumps({**data, "discover": OPTIONS}), encoding="utf-8")


def test_site_link_keeps_the_options_and_proposes_from_a_catalogue_with_products_and_releases(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    site.doc("billing-0326", LINKED, "Billing", versions=("2026.03",), releases=("Qusar",), products=("BillingCenter",))
    site.pdfs[(LINKED, "BillingGuide.pdf")] = ('"b1"', PUBLISHED, b"%PDF-")
    write_stored(library, {})
    with_options(library)
    code, _, err = run(capsys, "site", "link")
    assert (code, err) == (0, "")
    assert whole_file(library) == {
        "documents": {
            DOC: {
                "status": "proposed",
                "site_id": "billing-0326",
                "url": LINKED,
                "title": "Billing",
                "versions": ["2026.03"],
                "pdf": "BillingGuide.pdf",
                "etags": {LINKED: '"b1"'},
            }
        },
        "discover": OPTIONS,
    }


def test_site_confirm_keeps_the_options(library, converter, tmp_path, capsys):
    imported(library, tmp_path, capsys)
    documents = proposals(library)
    with_options(library)
    assert run(capsys, "site", "confirm", DOC) == (0, "confirmed 1 link(s)\n", "")
    assert whole_file(library) == {"documents": {**documents, DOC: {**documents[DOC], "status": "confirmed"}}, "discover": OPTIONS}


def test_site_update_keeps_the_options_and_finds_the_newer_release_in_a_catalogue_with_products(library, converter, tmp_path, capsys, site):
    imported(library, tmp_path, capsys)
    write_stored(library, {DOC: confirmed(etags={LINKED: '"v1"'})})
    with_options(library)
    billing_site(site)
    for item in site.catalogue:
        item["releases"] = [{"name": "Revelstoke"}]
        item["platformProductVersions"] = [{"product": {"name": "BillingCenter"}, **version} for version in item["platformProductVersions"]]
    code, out, err = run(capsys, "site", "update", "--dry-run")
    assert (code, err) == (0, "")
    assert out == f"{DOC}  {LINKED}  changed  (dry run)\n{DOC}  cloud/billing/202607  new release 2026.07  (dry run)\n"
    code, _, err = run(capsys, "site", "update")
    assert (code, problems(err)) == (0, [])
    assert whole_file(library) == {"documents": {DOC: confirmed(etags={LINKED: '"v2"', "cloud/billing/202607": '"n1"'})}, "discover": OPTIONS}


def test_discover_json_with_import_keeps_stdout_json_and_reports_progress_on_stderr(library, converter, capsys, site):
    plugin_site(site)
    code, out, err = run(capsys, "site", "discover", "--product", "PolicyCenter", "--import", "--json")
    assert code == 0
    assert {"cloud/is/202611/gosu", "cloud/is/202611/plugins"} <= {item["url"] for item in json.loads(out)}
    assert "cloud/is/202611/gosu  downloaded" in err and "cloud/is/202611/gosu  linked to gosu-guide" in err
    assert "gosu-guide/2026.11_2026-01-01  indexed" in err
    assert set(stored(library)) == {"gosu-guide", "plugins-guide"}


def test_products_assigned_while_a_new_version_converts_are_kept(library, converter, tmp_path, capsys, site, monkeypatch):
    pdf = test_cli.fake_pdf(tmp_path / "pdfs", DOC, "2026.03")
    assert run(capsys, "ingest", str(pdf))[0] == 0
    site.doc("new", "cloud/billing/202611", "Billing", root="BillingGuide.ditamap", body=b"%PDF-fake billing-guide 2026.11", products=("BillingCenter", "ClaimCenter"))
    convert = cli.ingest_pdf

    def ingest_pdf(pdf_path, out_root, pages=None, products=None):
        assert cli.main(["products", f"{DOC}/2026.03_2026-01-01", "--set", "PolicyCenter"]) == 0
        return convert(pdf_path, out_root, pages=pages, products=products)

    monkeypatch.setattr(cli, "ingest_pdf", ingest_pdf)
    code, _, err = run(capsys, "site", "discover", "--product", "BillingCenter", "--import")
    assert (code, problems(err)) == (0, [])
    assert product_map(library) == {DOC: ["PolicyCenter"]}
    assert {key: d["products"] for key, d in listed(capsys).items()} == {f"{DOC}/2026.11_2026-01-01": ["PolicyCenter"], f"{DOC}/2026.03_2026-01-01": ["PolicyCenter"]}
