"""Validate Guidewire entity and typelist metadata XML against the metadata schemas of a Guidewire Studio import, and
PCF files against the `pcf.xsd` of their application.

`lxml` is imported only when validating, so `gwdocs.rules` stays light. Documents are parsed without resolving
entities, loading DTDs or touching the network; the check is structural (the schema), not whether the entities,
typelists or columns a document references exist, nor the widget ids, referenced PCF files, entities or Gosu
expressions inside PCF attributes.
"""
import codecs
import re
import threading
from pathlib import Path, PurePath

from gwdocs.rules.plugin import RulesError

ENTITY, TYPELIST, PCF = "entity", "typelist", "pcf"
METADATA_KINDS = (ENTITY, TYPELIST, PCF)
METADATA_SCHEMAS = {ENTITY: "datamodel.xsd", TYPELIST: "typelists.xsd", PCF: "pcf.xsd"}
METADATA_EXTENSIONS = {".eti": ENTITY, ".etx": ENTITY, ".eto": ENTITY, ".tti": TYPELIST, ".ttx": TYPELIST, ".tix": TYPELIST,
                       ".pcf": PCF}
UNEXPANDED_ENTITY = "Entity '{name}' is not expanded: entity references are not resolved"
DECLARED_ENTITY = "Entity '{name}' is declared: entity declarations are not accepted"

_DECLARED_ENCODING = re.compile(r"""\s*<\?xml\s[^>]*?\bencoding\s*=\s*["']([A-Za-z][\w.:-]*)["']""")


class MissingSchemaError(RulesError):
    """A metadata schema the ruleset should hold is not on disk."""


_compiled: dict[str, tuple[tuple[int, int], object]] = {}
_lock = threading.Lock()


def metadata_kind(path) -> str | None:
    """`entity` for `.eti`/`.etx`/`.eto`, `typelist` for `.tti`/`.ttx`/`.tix`, `pcf` for `.pcf` (any case), else None."""
    return METADATA_EXTENSIONS.get(PurePath(path).suffix.lower())


def _parser():
    from lxml import etree

    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _schema(path: Path):
    """The compiled schema of `path`, cached while the file keeps its size and modification time."""
    from lxml import etree

    try:
        stat = path.stat()
    except FileNotFoundError:
        raise MissingSchemaError(f"metadata schema {path.name} not found in {path.parent}") from None
    key, stamp = str(path), (stat.st_mtime_ns, stat.st_size)
    cached = _compiled.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        schema = etree.XMLSchema(etree.parse(str(path), _parser()))
    except (etree.XMLSyntaxError, etree.XMLSchemaParseError) as exc:
        raise RulesError(f"cannot compile the metadata schema {path.name}: {exc}") from None
    _compiled[key] = (stamp, schema)
    return schema


def _bytes(content: str | bytes) -> bytes:
    """Bytes as declared: a `str` is encoded with the encoding of its XML declaration (UTF-8 when there is none)."""
    if isinstance(content, bytes):
        return content
    content = content.removeprefix("\ufeff")
    declared = _DECLARED_ENCODING.match(content)
    encoding = "utf-8"
    if declared:
        try:
            encoding = codecs.lookup(declared[1]).name
        except LookupError:
            pass
    try:
        return content.encode(encoding, errors="xmlcharrefreplace")
    except (LookupError, UnicodeError):
        return content.encode("utf-8", errors="xmlcharrefreplace")


def _error(entry) -> dict:
    return {"line": entry.line, "column": entry.column, "message": entry.message}


def validate_metadata(schemas_dir, content: str | bytes, kind: str) -> dict:
    """`{schema, valid, errors: [{line, column, message}]}` of `content` against the schema of `kind` in `schemas_dir`.

    Errors come in document order; malformed XML is the single error of the parser, an entity reference (never
    expanded) is an error of its own, and so is an entity declaration (the parser expands internal entities inside
    attribute values). Raises RulesError for an unknown kind or an uncompilable schema, and MissingSchemaError for a missing one.
    """
    from lxml import etree

    if kind not in METADATA_SCHEMAS:
        raise RulesError(f"unknown metadata kind {kind!r}; expected {', '.join(METADATA_KINDS[:-1])} or {METADATA_KINDS[-1]}")
    name = METADATA_SCHEMAS[kind]
    with _lock:
        schema = _schema(Path(schemas_dir) / name)
        parser = _parser()
        try:
            document = etree.fromstring(_bytes(content), parser)
        except etree.XMLSyntaxError as exc:
            entries = [entry for entry in parser.error_log if entry.level >= etree.ErrorLevels.ERROR]
            error = _error(entries[0]) if entries else {"line": exc.position[0], "column": exc.position[1], "message": exc.msg}
            return {"schema": name, "valid": False, "errors": [error]}
        references = list(document.iter(etree.Entity))
        if references:
            errors = [{"line": node.sourceline or node.getparent().sourceline, "column": 0, "message": UNEXPANDED_ENTITY.format(name=node.name)}
                      for node in references]
            return {"schema": name, "valid": False, "errors": errors}
        subset = document.getroottree().docinfo.internalDTD
        declared = [entity.name for entity in subset.iterentities()] if subset is not None else []
        if declared:
            errors = [{"line": 1, "column": 0, "message": DECLARED_ENTITY.format(name=entity)} for entity in declared]
            return {"schema": name, "valid": False, "errors": errors}
        try:
            valid = schema.validate(document)
        except etree.XMLSchemaValidateError as exc:
            return {"schema": name, "valid": False, "errors": [{"line": document.sourceline, "column": 0, "message": str(exc)}]}
        errors = sorted((_error(entry) for entry in schema.error_log), key=lambda error: (error["line"], error["column"]))
    return {"schema": name, "valid": bool(valid), "errors": [] if valid else errors}
