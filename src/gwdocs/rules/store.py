"""Rulesets in the library: `<library>/rules/<language>/<version>/ruleset.json`, plus the imported `source.zip` for a
Cloud Assurances plugin (a Guidewire Studio import, language `studio`, keeps the ruleset and the metadata schemas in
`schemas/`).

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
from gwdocs.rules.plugin import RulesError, parse_plugin
from gwdocs.rules.studio import _VERSION, parse_studio

RULESET_SCHEMA = 1
RULES_DIR = "rules"
RULESET_FILE = "ruleset.json"
STUDIO_LANGUAGE = "studio"
STUDIO_PLUGIN_ID = "guidewire-studio"
SOURCE_FILE = "source.zip"
SCHEMAS_DIR = "schemas"
# Seconds to wait before each retry of a swap rename that Windows denied (antivirus and indexer locks).
RENAME_RETRY_DELAYS = (0.5, 1, 2, 4, 8)


def rules_dir(library) -> Path:
    return Path(library).resolve() / RULES_DIR


def ruleset_dirs(library) -> list[Path]:
    """`<library>/rules/<language>/<version>/` directories holding a ruleset, skipping hidden in-progress copies."""
    root = rules_dir(library)
    if not root.is_dir():
        return []
    return sorted(
        path.parent
        for path in root.glob(f"*/*/{RULESET_FILE}")
        if path.is_file() and not any(part.startswith(".") for part in path.parent.relative_to(root).parts)
    )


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
            "language": ruleset["language"], "version": ruleset["version"],
            "status": "current" if current[ruleset["language"]] is ruleset else "superseded",
            "imported_at": ruleset.get("imported_at"), "plugin_id": ruleset.get("plugin_id"),
            "rules": len(ruleset.get("rules", [])), "reference_rules": len(ruleset.get("reference_rules", [])),
            "internal_api": len(ruleset.get("internal_api", {})), "warnings": len(ruleset.get("warnings", [])), "path": path,
        }
        for path, ruleset in loaded
    ]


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
    """Import a Cloud Assurances plugin zip as `<library>/rules/<language>/<version>/`.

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
        "schema": RULESET_SCHEMA, "plugin_id": parsed["plugin_id"], "language": parsed["language"], "version": parsed["version"],
        "imported_at": import_time(previous, sha256, now), "source_sha256": sha256, "rules": parsed["rules"],
        "reference_rules": parsed["reference_rules"], "internal_api": parsed["internal_api"], "settings": parsed["settings"],
        "warnings": parsed["warnings"],
    }
    status = "reimported" if target.exists() else "imported"
    _write_dir(target, {RULESET_FILE: json.dumps(ruleset, ensure_ascii=False, indent=2).encode("utf-8"), SOURCE_FILE: data})
    return {"status": status, "path": target, "ruleset": ruleset}


def import_studio(directory, library, *, now: str | None = None) -> dict:
    """Import a Guidewire Studio directory (the application, its `studio/` or its plugins directory) as
    `<library>/rules/studio/<version>/ruleset.json`, with the metadata schemas in `schemas/`; the jars are not copied.

    Returns `{"status": "imported" | "reimported", "path": <version dir>, "ruleset": {...}}`. Raises
    RulesError (a ValueError) before writing anything when the directory has no Guidewire Inspections plugin.
    """
    parsed = parse_studio(directory, str(directory))
    sources = dict(sorted(parsed["sources"].items()))
    sha256 = hashlib.sha256("\n".join(f"{name}:{digest}" for name, digest in sources.items()).encode("utf-8")).hexdigest()
    target = rules_dir(library) / STUDIO_LANGUAGE / parsed["version"]
    try:
        previous = read_ruleset(target)
    except (OSError, ValueError):
        previous = {}
    now = now or datetime.now(UTC).isoformat(timespec="microseconds")
    ruleset = {
        "schema": RULESET_SCHEMA, "plugin_id": STUDIO_PLUGIN_ID, "language": STUDIO_LANGUAGE, "version": parsed["version"],
        "imported_at": import_time(previous, sha256, now), "source_sha256": sha256, "sources": sources, "rules": parsed["rules"],
        "reference_rules": [], "internal_api": {}, "settings": {}, "conventions": parsed["conventions"],
        "gosu_errors": parsed["gosu_errors"],
        "schemas": {name: hashlib.sha256(data).hexdigest() for name, data in parsed["schemas"].items()}, "warnings": parsed["warnings"],
    }
    status = "reimported" if target.exists() else "imported"
    files = {RULESET_FILE: json.dumps(ruleset, ensure_ascii=False, indent=2).encode("utf-8")}
    files.update({f"{SCHEMAS_DIR}/{name}": data for name, data in parsed["schemas"].items()})
    _write_dir(target, files)
    return {"status": status, "path": target, "ruleset": ruleset}
