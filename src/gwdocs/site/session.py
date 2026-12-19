"""A logged-in session on the documentation site, through an installed browser driven by Playwright.

The Customer Community login is a JavaScript page, so a browser fills it in. The credentials come from the
environment and stay in memory: nothing here writes or logs the password, a cookie, a storage state or a trace,
and the browser profile is a temporary one that ends with the session. Playwright is the optional `site` extra
and is imported only when a session opens.
"""

import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

from gwdocs.site.catalogue import SITE, PdfInfo, pdf_url

USER_ENV = "GWDOCS_SITE_USER"
PASSWORD_ENV = "GWDOCS_SITE_PASSWORD"
LOGIN_PATH = "/customers-login?redirectTo=/"
LOGIN_HOST = "community.guidewire.com"
BROWSERS = ("msedge", "chrome")
PDF_MAGIC = b"%PDF-"
REDIRECTS = frozenset({301, 302, 303, 307, 308})
INSTALL_HINT = "Playwright is not installed: install the `site` extra (`uv sync --extra dev --extra site`)"
_SITE_URL = re.compile(r"^https://docs\.guidewire\.com/")


class SiteError(Exception):
    """The documentation site could not be used: printed as `error: ...` with exit status 1."""


def credentials(environ: Mapping[str, str] | None = None) -> tuple[str, str]:
    environ = os.environ if environ is None else environ
    user, password = environ.get(USER_ENV, ""), environ.get(PASSWORD_ENV, "")
    if not user or not password:
        raise SiteError(f"set the {USER_ENV} and {PASSWORD_ENV} environment variables to log in to {SITE}")
    return user, password


def _secret_pattern(secret: str) -> str:
    """Each character of `secret` as its `%XX` escape (also escaped again, `%252B`) or as itself, a space also as `+`.

    The escape comes first: a secret that holds a `%` must match its whole escaped form, not a prefix of it.
    """
    parts = []
    for char in secret:
        forms = ["".join(f"%(?:25)*{byte:02X}" for byte in char.encode("utf-8")), re.escape(char)]
        if char == " ":
            forms.append(r"\+")
        parts.append(f"(?:{'|'.join(forms)})")
    return "".join(parts)


def scrub(text: str, secrets: tuple[str, ...]) -> str:
    """`text` without the credentials, in any letter case and written as in a URL, wholly or partly escaped, for
    messages built from what a page, a browser or an address said."""
    for secret in sorted({secret for secret in secrets if secret}, key=len, reverse=True):
        text = re.sub(_secret_pattern(secret), "<redacted>", text, flags=re.IGNORECASE)
    return text


def _bare(url: str, secrets: tuple[str, ...] = ()) -> str:
    """Host and path of `url` without its query and without the credentials."""
    parts = urlsplit(url)
    return scrub(f"{parts.netloc}{parts.path}", secrets)


def _status_error(where: str, status: int) -> SiteError:
    if status in REDIRECTS:
        return SiteError(f"{where}: HTTP {status} (redirect not followed)")
    return SiteError(f"{where}: HTTP {status}")


class SiteSession:
    """Requests with the session's cookies. `request` is Playwright's request context (tests pass a fake).

    A request failing with one of `errors` is a `SiteError` about that URL, so the caller can go on with the
    other documents. Redirects are never followed: a 3xx answer is an error. Messages never carry the credentials.
    """

    def __init__(self, request, errors: tuple[type[BaseException], ...] = (), secrets: tuple[str, ...] = ()):
        self._request = request
        self._errors = errors
        self._secrets = secrets

    def scrub(self, text: str) -> str:
        """`text` without this session's credentials: every line printed from a URL, a path or what the site said."""
        return scrub(text, self._secrets)

    def _where(self, url: str) -> str:
        return _bare(url, self._secrets)

    def _call(self, url: str, action):
        try:
            return action()
        except self._errors as exc:
            first_line = (str(exc).splitlines() or [type(exc).__name__])[0]
            raise SiteError(f"{self._where(url)}: {scrub(first_line, self._secrets)}") from None

    def _get(self, url: str, headers: dict | None = None):
        return self._call(url, lambda: self._request.get(url, headers=headers, max_redirects=0))

    def json(self, path: str):
        url = urljoin(SITE, path)
        return self._json_answer(url, self._get(url))

    def json_or_none(self, path: str):
        """Like `json`, but a 404 is None: a document without a build record."""
        url = urljoin(SITE, path)
        response = self._get(url)
        return None if response.status == 404 else self._json_answer(url, response)

    def _json_answer(self, url: str, response):
        if response.status != 200:
            raise _status_error(self._where(response.url), response.status)
        try:
            return self._call(url, response.json)
        except SiteError:
            raise
        except Exception:
            raise SiteError(f"{self._where(response.url)}: the answer is not JSON") from None

    def pdf_info(self, doc_url: str, name: str) -> PdfInfo | None:
        """The PDF `name` of the document at `doc_url`, or None when the site serves no PDF there.

        No PDF is a 404, the site's HTML shell, or a redirect back to the document itself, which is how the site
        answers for a PDF it does not have. Any other status or redirect is an error, so a refused or failed
        request is never taken for a missing document.
        """
        url = pdf_url(doc_url, name)
        response = self._get(url, headers={"Range": "bytes=0-1023"})
        if response.status == 404:
            return None
        location = response.headers.get("location", "") if response.status in REDIRECTS else ""
        if location and urljoin(url, location).rstrip("/") == f"{SITE}/{quote(doc_url.strip('/'))}":
            return None
        if response.status not in (200, 206):
            raise _status_error(self._where(url), response.status)
        if not self._call(url, response.body).startswith(PDF_MAGIC):
            return None
        headers = response.headers
        last_modified = headers.get("last-modified", "")
        return PdfInfo(url=url, etag=headers.get("etag", "") or last_modified, last_modified=last_modified)

    def download(self, info: PdfInfo, target: Path) -> int:
        """Write the PDF to `target` and return its size; anything that is not a PDF is an error.

        The answer must carry the validator the probe saw, so the ETag stored after the import describes the
        bytes imported and not a PDF the site replaced between the two requests.
        """
        response = self._get(info.url)
        if 300 <= response.status < 400:
            raise _status_error(self._where(info.url), response.status)
        body = self._call(info.url, response.body) if response.status == 200 else b""
        if not body.startswith(PDF_MAGIC):
            raise SiteError(f"{self._where(info.url)}: not a PDF (HTTP {response.status})")
        headers = response.headers
        if info.etag and (headers.get("etag", "") or headers.get("last-modified", "")) != info.etag:
            raise SiteError(f"{self._where(info.url)}: the PDF changed between the check and the download")
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        return len(body)


def _login(page, user: str, password: str, timeout_ms: float, timeout_error) -> None:
    secrets = (user, password)
    page.goto(f"{SITE}{LOGIN_PATH}", wait_until="domcontentloaded")
    try:
        page.wait_for_selector("input[type=password]", state="visible", timeout=timeout_ms)
    except timeout_error:
        raise SiteError(f"the login page showed no password field (at {_bare(page.url, secrets)})") from None
    where = urlsplit(page.url)
    if where.scheme != "https" or where.netloc.casefold() != LOGIN_HOST:
        raise SiteError(f"the login page is not on https://{LOGIN_HOST} (at {scrub(where.netloc, secrets)}): the credentials were not typed")
    page.locator("input[type=email]:visible, input[type=text]:visible, input:not([type]):visible").first.fill(user)
    field = page.locator("input[type=password]:visible").first
    field.fill(password)
    field.press("Enter")
    try:
        page.wait_for_url(_SITE_URL, timeout=timeout_ms)
    except timeout_error:
        said = " ".join(scrub(page.inner_text("body"), secrets).split())
        said = scrub(said, tuple(" ".join(secret.split()) for secret in secrets))[:200]
        raise SiteError(f"the login did not complete (at {_bare(page.url, secrets)}): {said}") from None


@contextmanager
def open_session(browser: str = BROWSERS[0], timeout: float = 60.0) -> Iterator[SiteSession]:
    """Log in with the environment credentials and yield the session; the browser closes on exit."""
    user, password = credentials()
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SiteError(INSTALL_HINT) from None
    secrets = (user, password)
    try:
        with sync_playwright() as playwright:
            launched = playwright.chromium.launch(channel=browser, headless=True)
            try:
                context = launched.new_context()
                _login(context.new_page(), user, password, timeout * 1000, PlaywrightTimeout)
                session = SiteSession(context.request, errors=(PlaywrightError,), secrets=secrets)
                info = session.json("/userInformation")
                if not (isinstance(info, dict) and info.get("isLoggedIn") is True):
                    raise SiteError("the site did not keep the session after the login")
                yield session
            finally:
                launched.close()
    except PlaywrightError as exc:
        first_line = (str(exc).splitlines() or [type(exc).__name__])[0]
        raise SiteError(f"browser {browser}: {scrub(first_line, secrets)}") from None
