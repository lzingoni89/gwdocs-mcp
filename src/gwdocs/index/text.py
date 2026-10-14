"""Text helpers shared by indexing and search: embedding input, identifier expansion, FTS queries."""
import re

# Query terms: a word optionally continued by dotted/underscored/dashed parts (identifiers stay whole).
_TERM = re.compile(r"\w+(?:[.\-/]\w+)*")
# Identifier candidates in document text, e.g. allowOverwrite, ig.rest.global.library, spec_copy.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# Padding in Docling's markdown tables: column-wide cells and separator rows.
_BLANK_RUN = re.compile(r"[ \t]{2,}")
_DASH_RUN = re.compile(r"-{3,}")

STOPWORDS = frozenset(
    "a an and are as at be by can do does for from how i in into is it of on or should that the "
    "this to was what when where which who why will with you your".split()
)


def embed_input(document_name: str, section_path, text: str) -> str:
    """Text that is embedded and whose hash keys the embedding cache."""
    context = " > ".join([document_name, *section_path])
    return f"{context}\n\n{text}"


def compact_table(text: str) -> str:
    """Collapse the padding of markdown table rows (lines starting with `|`): runs of spaces/tabs become one
    space and runs of dashes `---`, so alignment colons and cell text are kept. Other lines are untouched."""
    return "\n".join(
        _DASH_RUN.sub("---", _BLANK_RUN.sub(" ", line)) if line.lstrip().startswith("|") else line
        for line in text.split("\n")
    )


def split_identifier(token: str) -> list[str]:
    """Split on dots, underscores and camelCase boundaries: `ig.rest.HTTPServer_x` -> ig rest http server x."""
    parts = []
    for piece in re.split(r"[._]+", token):
        parts += [p.lower() for p in _CAMEL.split(piece) if p]
    return parts


def expand_identifiers(text: str) -> str:
    """Space-separated word expansions of compound identifiers in `text`, deduplicated, in order."""
    seen: dict[str, None] = {}
    for token in _IDENT.findall(text):
        parts = split_identifier(token)
        if len(parts) > 1:
            seen.setdefault(" ".join(parts))
    return " ".join(seen)


def is_identifier(term: str) -> bool:
    """Compound code identifiers (camelCase, dotted or snake_case), as opposed to plain words."""
    return len(split_identifier(term)) > 1 and not re.search(r"[\-/]", term)


def query_terms(query: str) -> list[str]:
    return _TERM.findall(query)


def identifier_terms(query: str) -> list[str]:
    return [t for t in query_terms(query) if is_identifier(t)]


def fts_query(query: str, mode: str = "and") -> str | None:
    """Build a safe FTS5 MATCH expression: every term quoted, FTS syntax dropped, stopwords removed.

    Returns None when the query has no searchable terms.
    """
    terms = query_terms(query)
    content = [t for t in terms if t.lower() not in STOPWORDS]
    terms = content or terms
    if not terms:
        return None
    operator = {"and": " AND ", "or": " OR "}[mode]
    return operator.join(f'"{t}"' for t in dict.fromkeys(terms))
