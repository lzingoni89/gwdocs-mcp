"""Pure index helpers: chunking, FTS query building, identifier expansion, fusion, image paths."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_index_store import FakeEmbedder

from gwdocs.index.chunking import chunk_blocks, split_table
from gwdocs.index.embed import SentenceTransformerEmbedder
from gwdocs.index.retrieve import safe_join
from gwdocs.index.search import rrf
from gwdocs.index.store import window_inputs
from gwdocs.index.text import compact_table, embed_input, expand_identifiers, fts_query, identifier_terms


def block(kind, text, path=("Guide", "Intro"), page=1):
    return {"id": f"p{page}-x", "kind": kind, "page": page, "section_path": list(path), "text": text}


def table(rows: int, cell: str = "value", caption: str | None = None) -> str:
    lines = ["| Name | Description |", "|------|-------------|"]
    lines += [f"| name{i} | {cell} {i} |" for i in range(rows)]
    body = "\n".join(lines)
    return f"**{caption}**\n\n{body}" if caption else body


# --- chunking -------------------------------------------------------------------------------


def test_consecutive_blocks_of_one_section_share_a_chunk():
    chunks = chunk_blocks([block("paragraph", "alpha"), block("list_item", "- beta", page=2)])
    assert len(chunks) == 1
    assert chunks[0].text == "alpha\n\n- beta"
    assert (chunks[0].page_start, chunks[0].page_end) == (1, 2)
    assert chunks[0].kinds == ("paragraph", "list_item")
    assert chunks[0].section_path == ("Guide", "Intro")


def test_chunk_page_range_includes_block_page_end():
    listing = block("code", "```\na\nb\n```", page=53) | {"page_end": 54}
    chunks = chunk_blocks([block("paragraph", "intro", page=53), listing])
    assert (chunks[0].page_start, chunks[0].page_end) == (53, 54)


def test_section_change_starts_a_new_chunk():
    chunks = chunk_blocks([block("paragraph", "alpha"), block("paragraph", "beta", path=("Guide", "Other"))])
    assert [c.text for c in chunks] == ["alpha", "beta"]
    assert chunks[1].section_path == ("Guide", "Other")


def test_heading_starts_a_new_chunk_within_the_same_section():
    chunks = chunk_blocks([block("paragraph", "alpha"), block("heading", "#### Detail"), block("paragraph", "beta")])
    assert [c.text for c in chunks] == ["alpha", "#### Detail\n\nbeta"]


def test_heading_only_chunks_are_dropped():
    chunks = chunk_blocks([block("heading", "# Guide", path=("Guide",)), block("heading", "## Intro"), block("paragraph", "x")])
    assert [c.text for c in chunks] == ["## Intro\n\nx"]


def test_chunks_target_size_and_never_exceed_max_for_small_blocks():
    paragraphs = [block("paragraph", "w" * 500) for _ in range(12)]
    chunks = chunk_blocks(paragraphs, target=1800, max_chars=3000)
    assert len(chunks) > 1
    assert all(len(c.text) <= 3000 for c in chunks)
    assert all(len(c.text) >= 1800 for c in chunks[:-1])
    assert "".join(c.text.replace("\n\n", "") for c in chunks) == "w" * 6000


def test_code_block_is_never_split_and_oversized_code_stays_whole():
    code = "```java\n" + "\n".join(f"int v{i} = {i};" for i in range(400)) + "\n```"
    chunks = chunk_blocks([block("paragraph", "before"), block("code", code), block("paragraph", "after")])
    holders = [c for c in chunks if "int v0 = 0;" in c.text]
    assert len(holders) == 1 and code in holders[0].text
    assert sum("int v399 = 399;" in c.text for c in chunks) == 1


def test_table_that_fits_is_not_split_across_chunks():
    text = table(20)
    chunks = chunk_blocks([block("paragraph", "p" * 1500), block("table", text)])
    assert sum(text in c.text for c in chunks) == 1


def test_oversized_table_is_split_by_rows_repeating_the_header():
    text = table(200, cell="long description text", caption="Settings")
    pieces = split_table(text, max_chars=3000)
    assert len(pieces) > 1
    for piece in pieces:
        assert len(piece) <= 3000
        lines = piece.splitlines()
        assert lines[0] == "**Settings**"
        assert lines[2:4] == ["| Name | Description |", "|------|-------------|"]
    rows = [l for p in pieces for l in p.splitlines()[4:]]
    assert rows == text.splitlines()[4:]


def test_oversized_table_yields_one_chunk_per_piece():
    chunks = chunk_blocks([block("table", table(200, cell="long description text"))], max_chars=3000)
    assert len(chunks) > 1
    assert all(c.text.startswith("| Name | Description |") for c in chunks)


def test_oversized_paragraph_is_split_on_word_boundaries():
    words = " ".join(f"word{i}" for i in range(1000))
    chunks = chunk_blocks([block("paragraph", words)], max_chars=3000)
    assert len(chunks) > 1
    assert all(len(c.text) <= 3000 for c in chunks)
    assert " ".join(c.text for c in chunks).split() == words.split()


def test_image_blocks_stay_inline():
    chunks = chunk_blocks([block("paragraph", "See the figure."), block("image", "![Architecture](images/p13_1.png)")])
    assert chunks[0].text == "See the figure.\n\n![Architecture](images/p13_1.png)"
    assert "image" in chunks[0].kinds


def test_embed_input_prefixes_document_and_section_path():
    assert embed_input("Integration Gateway", ["A", "B"], "body") == "Integration Gateway > A > B\n\nbody"
    assert embed_input("Integration Gateway", [], "body") == "Integration Gateway\n\nbody"


# --- compact tables ------------------------------------------------------------------------


def test_compact_table_collapses_cell_padding_and_separator_runs():
    padded = "|  Name        |  Description            |\n|--------------|-------------------------|\n|  a  |  first   value  |"
    assert compact_table(padded) == "| Name | Description |\n|---|---|\n| a | first value |"


def test_compact_table_keeps_alignment_colons_and_short_separators():
    assert compact_table("|:-------|--------:|:------:|---|") == "|:---|---:|:---:|---|"
    assert compact_table("  |\tx\t\t|  y |") == " |\tx | y |"


def test_compact_table_leaves_non_table_lines_alone():
    text = "**Caption   with   spaces**\n\n    indented  text  ---------\n| a   | b |\nafter  the ----- table"
    assert compact_table(text) == "**Caption   with   spaces**\n\n    indented  text  ---------\n| a | b |\nafter  the ----- table"


def test_compact_table_is_idempotent():
    once = compact_table("|  x   |   y  |\n|:-----|-----:|\n| 1 |  2   |")
    assert compact_table(once) == once


# --- windows over long chunks --------------------------------------------------------------


def test_window_inputs_keep_a_fitting_chunk_whole():
    embedder = FakeEmbedder(max_tokens=20)
    text = " ".join(f"w{i}" for i in range(15))  # header "Doc > A" is 3 words + 2 special tokens: 20 in total
    assert window_inputs(embedder, "Doc", ["A"], text) == [embed_input("Doc", ["A"], text)]


def test_window_inputs_split_a_long_chunk_into_overlapping_header_prefixed_windows():
    embedder = FakeEmbedder(max_tokens=20)
    words = [f"w{i}" for i in range(50)]
    inputs = window_inputs(embedder, "Doc", ["A"], " ".join(words))
    assert len(inputs) > 1
    assert all(text.startswith("Doc > A\n\n") for text in inputs)
    assert all(embedder.count_tokens(text) <= embedder.max_tokens for text in inputs)
    bodies = [text.split("\n\n", 1)[1].split() for text in inputs]
    assert bodies[0][0] == "w0" and bodies[-1][-1] == "w49"
    assert all(later[0] in earlier for earlier, later in zip(bodies, bodies[1:]))
    assert {word for body in bodies for word in body} == set(words)


class StubTokenizer:
    """Whitespace tokens with BERT-style special tokens and character offsets, like a fast tokenizer."""

    def __call__(self, text, add_special_tokens=True, return_offsets_mapping=False, verbose=True):
        spans = [m.span() for m in re.finditer(r"\S+", text)]
        result = {"input_ids": ([101] if add_special_tokens else []) + [7] * len(spans) + ([102] if add_special_tokens else [])}
        if return_offsets_mapping:
            result["offset_mapping"] = spans
        return result


def test_sentence_transformer_embedder_counts_and_splits_with_its_tokenizer():
    embedder = SentenceTransformerEmbedder("BAAI/bge-base-en-v1.5")
    embedder._model = SimpleNamespace(tokenizer=StubTokenizer(), max_seq_length=512)
    assert embedder.max_tokens == 512
    assert embedder.count_tokens("a b c") == 5  # special tokens included
    text = "alpha beta  gamma\ndelta epsilon"
    # Windows are slices of the original text, so spacing and newlines survive.
    assert embedder.split_tokens(text, 2, 1) == ["alpha beta", "beta  gamma", "gamma\ndelta", "delta epsilon"]
    assert embedder.split_tokens(text, 3, 2) == ["alpha beta  gamma", "gamma\ndelta epsilon"]
    assert embedder.split_tokens("one two", 5, 4) == ["one two"]


# --- identifier expansion ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("set allowOverwrite to true", "allow overwrite"),
        ("ig.rest.global.library", "ig rest global library"),
        ("the PolicyPeriod entity", "policy period"),
        ("spec_copy", "spec copy"),
        ("HTTPServer", "http server"),
        ("plain words only", ""),
    ],
)
def test_expand_identifiers(text, expected):
    assert expand_identifiers(text) == expected


def test_expand_identifiers_deduplicates():
    assert expand_identifiers("allowOverwrite and allowOverwrite(true)") == "allow overwrite"


# --- FTS query building --------------------------------------------------------------------


def test_fts_query_quotes_terms_and_ands_them():
    assert fts_query("camel route") == '"camel" AND "route"'


def test_fts_query_or_mode():
    assert fts_query("camel route", mode="or") == '"camel" OR "route"'


def test_fts_query_strips_fts_syntax_and_keywords_are_quoted():
    assert fts_query('NOT "camel* (route) ^x:y') == '"NOT" AND "camel" AND "route" AND "x" AND "y"'


def test_fts_query_keeps_identifiers_whole():
    assert fts_query("ig.rest.global.spec_copy") == '"ig.rest.global.spec_copy"'
    assert fts_query("allowOverwrite.") == '"allowOverwrite"'


def test_fts_query_drops_stopwords_unless_nothing_remains():
    assert fts_query("how to define a Camel route") == '"define" AND "Camel" AND "route"'
    assert fts_query("how to") == '"how" AND "to"'


def test_fts_query_without_terms_is_none():
    assert fts_query('  "*()" ') is None


def test_identifier_terms():
    assert identifier_terms("how to use allowOverwrite with ig.rest.global.spec_copy") == [
        "allowOverwrite",
        "ig.rest.global.spec_copy",
    ]
    assert identifier_terms("plain question") == []


# --- fusion --------------------------------------------------------------------------------


def test_rrf_sums_reciprocal_ranks():
    scores = rrf([["a", "b"], ["b", "c"]], k=60)
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["a"] == pytest.approx(1 / 61)
    assert scores["c"] == pytest.approx(1 / 62)
    assert max(scores, key=scores.get) == "b"


def test_rrf_empty():
    assert rrf([[], []]) == {}


# --- image paths ---------------------------------------------------------------------------


def test_safe_join_accepts_paths_inside_base(tmp_path: Path):
    assert safe_join(tmp_path, "images/p13_1.png") == (tmp_path / "images" / "p13_1.png").resolve()


@pytest.mark.parametrize("rel", ["../secret.txt", "images/../../x.png", "/etc/passwd", "C:/Windows/win.ini", "C:x.png", ""])
def test_safe_join_rejects_traversal(tmp_path: Path, rel):
    with pytest.raises(ValueError):
        safe_join(tmp_path / "version", rel)


# --- config --------------------------------------------------------------------------------


def test_index_path_defaults_inside_library(monkeypatch, tmp_path: Path):
    from gwdocs.config import index_path

    monkeypatch.setenv("GWDOCS_HOME", str(tmp_path))
    monkeypatch.delenv("GWDOCS_INDEX", raising=False)
    assert index_path() == tmp_path.resolve() / "index.sqlite"
    monkeypatch.setenv("GWDOCS_INDEX", str(tmp_path / "other.sqlite"))
    assert index_path() == (tmp_path / "other.sqlite").resolve()


def test_embed_model_default_and_override(monkeypatch):
    from gwdocs.config import embed_model

    monkeypatch.delenv("GWDOCS_EMBED_MODEL", raising=False)
    assert embed_model() == "BAAI/bge-base-en-v1.5"
    monkeypatch.setenv("GWDOCS_EMBED_MODEL", "BAAI/bge-m3")
    assert embed_model() == "BAAI/bge-m3"
