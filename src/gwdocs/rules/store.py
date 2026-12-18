"""Rulesets in the library: `<library>/rules/<language>/<version>/ruleset.json`, plus the imported `source.zip` for a
Cloud Assurances plugin (the Java-only plugin is language `java`, the InsuranceSuite plugin `insurancesuite`, stored by
its plugin version; a Guidewire Studio import, language `studio`, keeps the ruleset and the metadata schemas in
`schemas/`). An application directory also leaves its PCF schema in `<library>/rules/pcf/<Product>/` (`pcf.xsd` and
`schema.json`), one per product: it is not a ruleset.

The current ruleset of a language is the last imported one, whatever its version; re-importing the same
zip keeps its import time, so it keeps its place (the same rule as document versions).
"""

import hashlib
import json
import shutil
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from gwdocs.ingest.version import import_time
from gwdocs.rules.plugin import INSURANCESUITE, RulesError, parse_plugin
from gwdocs.rules.studio import _VERSION, PCF_SCHEMA_FILE, PRODUCT_NAME, parse_pcf_schema, parse_studio

RULESET_SCHEMA = 1
RULES_DIR = "rules"
RULESET_FILE = "ruleset.json"
STUDIO_LANGUAGE = "studio"
STUDIO_PLUGIN_ID = "guidewire-studio"
SOURCE_FILE = "source.zip"
SCHEMAS_DIR = "schemas"
PCF_DIR = "pcf"
PCF_SCHEMA_JSON = "schema.json"
PCF_SCHEMA_VERSION = 1
INSURANCESUITE_LANGUAGES = ("xml", "json", "yaml")
# Seconds to wait before each retry of a swap rename that Windows denied (antivirus and indexer locks).
RENAME_RETRY_DELAYS = (0.5, 1, 2, 4, 8)


def rules_dir(library) -> Path:
    return Path(library).resolve() / RULES_DIR


def ruleset_dirs(library) -> list[Path]:
    """`<library>/rules/<language>/<version>/` directories holding a ruleset, skipping hidden in-progress copies."""
    root = rules_dir(library)
    if not root.is_dir():
        return []
    return sorted(path.parent for path in root.glob(f"*/*/{RULESET_FILE}") if path.is_file() and not any(part.startswith(".") for part in path.parent.relative_to(root).parts))


def read_ruleset(path) -> dict:
    """A ruleset from its `ruleset.json` or the directory holding it."""
    path = Path(path)
    return json.loads((path / RULESET_FILE if path.is_dir() else path).read_text(encoding="utf-8"))


def _rank(ruleset: dict) -> tuple:
    return (ruleset.get("imported_at") or "", ruleset.get("version") or "")


def list_rulesets(library) -> list[dict]:
    """A summary of every imported ruleset, by language and newest first; `status` is `current` or `superseded`."""
    loaded = [(path, read_ruleset(path)) for path in ruleset_dirs(library)]
    current = {}
    for _, ruleset in loaded:
        best = current.get(ruleset["language"])
        if best is None or _rank(ruleset) > _rank(best):
            current[ruleset["language"]] = ruleset
    loaded.sort(key=lambda item: _rank(item[1]), reverse=True)
    loaded.sort(key=lambda item: item[1]["language"])
    return [
        {
            "language": ruleset["language"],
            "version": ruleset["version"],
            "status": "current" if current[ruleset["language"]] is ruleset else "superseded",
            "imported_at": ruleset.get("imported_at"),
            "plugin_id": ruleset.get("plugin_id"),
            "rules": len(ruleset.get("rules", [])),
            "reference_rules": len(ruleset.get("reference_rules", [])),
            "internal_api": len(ruleset.get("internal_api", {})),
            "warnings": len(ruleset.get("warnings", [])),
            "path": path,
        }
        for path, ruleset in loaded
    ]


def list_pcf_schemas(library) -> list[dict]:
    """The `schema.json` of every imported PCF schema with its directory as `path`, by product name."""
    root = rules_dir(library) / PCF_DIR
    if not root.is_dir():
        return []
    found = []
    for path in root.glob(f"*/{PCF_SCHEMA_JSON}"):
        if path.is_file() and not path.parent.name.startswith(".") and PRODUCT_NAME.fullmatch(path.parent.name):
            found.append({**json.loads(path.read_text(encoding="utf-8")), "path": path.parent})
    return sorted(found, key=lambda schema: (str(schema.get("product")).casefold(), str(schema.get("product"))))


def pcf_schema(library, product: str | None = None) -> dict | None:
    """The imported PCF schema of `product` (any case), or the only one when `product` is empty; None when none was
    imported. Raises RulesError for an unknown product or, without one, when several products have a PCF schema."""
    schemas = list_pcf_schemas(library)
    if not schemas:
        return None
    names = ", ".join(str(schema.get("product")) for schema in schemas)
    if not product or not product.strip():
        if len(schemas) == 1:
            return schemas[0]
        raise RulesError(f"PCF schemas are imported for several products ({names}); pass the product")
    wanted = product.strip().casefold()
    for schema in schemas:
        if str(schema.get("product")).casefold() == wanted:
            return schema
    raise RulesError(f"no PCF schema imported for product {product!r}; imported products: {names}")


def insurancesuite_summary(ruleset: dict, language: str) -> dict:
    """`{version, studio_version, rules}` of the InsuranceSuite `ruleset` for an agent: the rules whose language is
    `language` (any case) or that have none, each with id, title, language, standard, level, description and
    `checked: false` (check_code does not check them)."""
    wanted = language.casefold()
    rules = [
        {
            "id": rule["id"],
            "title": rule.get("title"),
            "language": rule.get("language"),
            "standard": rule.get("standard"),
            "level": rule.get("level"),
            "description": rule.get("description"),
            "checked": False,
        }
        for rule in ruleset.get("rules", [])
        if not rule.get("language") or rule["language"].casefold() == wanted
    ]
    return {"version": ruleset.get("version"), "studio_version": ruleset.get("studio_version"), "rules": rules}


def studio_schemas_dir(library, version: str) -> Path:
    """`<library>/rules/studio/<version>/schemas/`, where the import keeps the metadata schemas of that Studio version."""
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise RulesError(f"invalid Guidewire Studio ruleset version {version!r}")
    return rules_dir(library) / STUDIO_LANGUAGE / version / SCHEMAS_DIR


def current_ruleset(library, language: str) -> dict | None:
    """The last imported ruleset of `language` (e.g. `java`), or None when none was imported."""
    rulesets = [ruleset for ruleset in map(read_ruleset, ruleset_dirs(library)) if ruleset.get("language") == language]
    return max(rulesets, key=_rank) if rulesets else None


def _rename(src: Path, dest: Path) -> None:
    for delay in (*RENAME_RETRY_DELAYS, None):
        try:
            src.rename(dest)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def _write_dir(target: Path, files: dict[str, bytes]) -> None:
    """Build the directory in a hidden sibling and swap it in, replacing any previous copy; a file name may hold
    `/`-separated subdirectories."""
    target.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:8]
    tmp = target.with_name(f".{target.name}.tmp-{token}")
    try:
        tmp.mkdir()
        for name, data in files.items():
            path = tmp.joinpath(*name.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    # Windows cannot rename onto an existing directory, so move the old copy aside first.
    old = target.with_name(f".{target.name}.old-{token}")
    try:
        if target.exists():
            _rename(target, old)
        try:
            _rename(tmp, target)
        except BaseException:
            if old.exists():
                _rename(old, target)
            raise
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)


def import_plugin(zip_path, library, *, now: str | None = None) -> dict:
    """Import a Cloud Assurances plugin zip as `<library>/rules/<language>/<version>/`: `java/<version>` for the
    Java-only plugin, `insurancesuite/<plugin version>` (with `studio_version`) for the InsuranceSuite plugin.

    Returns `{"status": "imported" | "reimported", "path": <version dir>, "ruleset": {...}}`. Raises
    RulesError (a ValueError) before writing anything when the zip is not a plugin.
    """
    label = str(zip_path)
    path = Path(zip_path)
    if not path.is_file():
        raise RulesError(f"{label}: not found")
    data = path.read_bytes()
    parsed = parse_plugin(data, label)
    sha256 = hashlib.sha256(data).hexdigest()
    target = rules_dir(library) / parsed["language"] / parsed["version"]
    try:
        previous = read_ruleset(target)
    except (OSError, ValueError):
        previous = {}
    now = now or datetime.now(UTC).isoformat(timespec="microseconds")
    ruleset = {
        "schema": RULESET_SCHEMA,
        "plugin_id": parsed["plugin_id"],
        "language": parsed["language"],
        "version": parsed["version"],
        **({"studio_version": parsed["studio_version"]} if parsed["language"] == INSURANCESUITE else {}),
        "imported_at": import_time(previous, sha256, now),
        "source_sha256": sha256,
        "rules": parsed["rules"],
        "reference_rules": parsed["reference_rules"],
        "internal_api": parsed["internal_api"],
        "settings": parsed["settings"],
        "warnings": parsed["warnings"],
    }
    status = "reimported" if target.exists() else "imported"
    _write_dir(target, {RULESET_FILE: json.dumps(ruleset, ensure_ascii=False, indent=2).encode("utf-8"), SOURCE_FILE: data})
    return {"status": status, "path": target, "ruleset": ruleset}


def _import_pcf(pcf: dict, library, now: str) -> dict:
    data = pcf["data"]
    sha256 = hashlib.sha256(data).hexdigest()
    target = rules_dir(library) / PCF_DIR / pcf["product"]
    try:
        previous = json.loads((target / PCF_SCHEMA_JSON).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    unchanged = isinstance(previous, dict) and previous.get("sha256") == sha256 and previous.get("imported_at")
    schema = {
        "schema": PCF_SCHEMA_VERSION,
        "product": pcf["product"],
        "product_code": pcf["product_code"],
        "app_version": pcf["app_version"],
        "sha256": sha256,
        "imported_at": previous["imported_at"] if unchanged else now,
    }
    status = "reimported" if target.exists() else "imported"
    _write_dir(target, {PCF_SCHEMA_FILE: data, PCF_SCHEMA_JSON: json.dumps(schema, ensure_ascii=False, indent=2).encode("utf-8")})
    return {"status": status, "path": target, "schema": schema}


def import_studio(directory, library, *, now: str | None = None) -> dict:
    """Import a Guidewire Studio directory (the application, its `studio/` or its plugins directory) as
    `<library>/rules/studio/<version>/ruleset.json`, with the metadata schemas in `schemas/`; the jars are not copied.
    Given the application directory, its `modules/pcf.xsd` is also stored as `<library>/rules/pcf/<Product>/`.

    Returns `{"status": "imported" | "reimported", "path": <version dir>, "ruleset": {...}, "pcf": {"status", "path",
    "schema"} | None, "pcf_warnings": [...]}`. Raises RulesError (a ValueError) before writing anything when the
    directory has no Guidewire Inspections plugin.
    """
    parsed = parse_studio(directory, str(directory))
    pcf, pcf_warnings = parse_pcf_schema(directory)
    sources = dict(sorted(parsed["sources"].items()))
    sha256 = hashlib.sha256("\n".join(f"{name}:{digest}" for name, digest in sources.items()).encode("utf-8")).hexdigest()
    target = rules_dir(library) / STUDIO_LANGUAGE / parsed["version"]
    try:
        previous = read_ruleset(target)
    except (OSError, ValueError):
        previous = {}
    now = now or datetime.now(UTC).isoformat(timespec="microseconds")
    ruleset = {
        "schema": RULESET_SCHEMA,
        "plugin_id": STUDIO_PLUGIN_ID,
        "language": STUDIO_LANGUAGE,
        "version": parsed["version"],
        "imported_at": import_time(previous, sha256, now),
        "source_sha256": sha256,
        "sources": sources,
        "rules": parsed["rules"],
        "reference_rules": [],
        "internal_api": {},
        "settings": {},
        "conventions": parsed["conventions"],
        "gosu_errors": parsed["gosu_errors"],
        "schemas": {name: hashlib.sha256(data).hexdigest() for name, data in parsed["schemas"].items()},
        "warnings": parsed["warnings"],
    }
    status = "reimported" if target.exists() else "imported"
    files = {RULESET_FILE: json.dumps(ruleset, ensure_ascii=False, indent=2).encode("utf-8")}
    files.update({f"{SCHEMAS_DIR}/{name}": data for name, data in parsed["schemas"].items()})
    _write_dir(target, files)
    stored = _import_pcf(pcf, library, now) if pcf else None
    return {"status": status, "path": target, "ruleset": ruleset, "pcf": stored, "pcf_warnings": pcf_warnings}
