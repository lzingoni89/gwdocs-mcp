"""Validate metadata XML or a PCF file against the schema imported into a library: the metadata schemas of the
current Guidewire Studio ruleset, or the `pcf.xsd` of a product.

Each way the imported schema can be missing raises its own error, so the CLI and the MCP server word it their own way.
"""

from pathlib import Path
from typing import NamedTuple

from gwdocs.rules.metadata import METADATA_SCHEMAS, PCF, validate_metadata
from gwdocs.rules.plugin import RulesError
from gwdocs.rules.store import pcf_schema, studio_schemas_dir


class NoStudioRulesetError(RulesError):
    """No Guidewire Studio ruleset has been imported."""


class NoStudioSchemasError(RulesError):
    """The Guidewire Studio ruleset of `version` holds no metadata schemas."""

    def __init__(self, version):
        super().__init__(f"the Guidewire Studio ruleset {version} has no metadata schemas")
        self.version = version


class NoPcfSchemaError(RulesError):
    """No PCF schema has been imported."""


class ImportedSchema(NamedTuple):
    """Where a document of `kind` is validated: the schema directory, the sha256 values the import recorded, and the
    Studio ruleset or PCF schema record (`origin`) whose `key` (`version` or `product`) leads the result."""

    kind: str
    directory: Path
    recorded: dict
    origin: dict
    key: str


def studio_metadata_schema(library, studio: dict | None, kind: str) -> ImportedSchema:
    """The metadata schemas of `studio`, the current Studio ruleset of `library`, for `kind`.

    Raises NoStudioRulesetError when `studio` is None, NoStudioSchemasError when it holds no mapping of schemas, and
    RulesError for an invalid version.
    """
    if studio is None:
        raise NoStudioRulesetError("no Guidewire Studio ruleset imported")
    if not studio.get("schemas") or not isinstance(studio["schemas"], dict):
        raise NoStudioSchemasError(studio.get("version"))
    return ImportedSchema(kind, studio_schemas_dir(library, studio["version"]), studio["schemas"], studio, "version")


def pcf_metadata_schema(library, product: str | None = None) -> ImportedSchema:
    """The PCF schema of `product` imported into `library` (see `pcf_schema`); NoPcfSchemaError when none was imported."""
    schema = pcf_schema(library, product)
    if schema is None:
        raise NoPcfSchemaError("no PCF schema imported")
    return ImportedSchema(PCF, schema["path"], {METADATA_SCHEMAS[PCF]: schema.get("sha256")}, schema, "product")


def validate_imported(schema: ImportedSchema, content: str | bytes) -> dict:
    """`{version | product, schema, valid, errors}` of `content` against `schema`; raises what `validate_metadata` raises."""
    validation = validate_metadata(schema.directory, content, schema.kind, recorded=schema.recorded)
    return {schema.key: schema.origin[schema.key], **validation}
