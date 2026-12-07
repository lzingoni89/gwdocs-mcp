"""Metadata validation: `validate_metadata`, `metadata_kind` and `gwdocs rules validate` over invented schemas.

Every schema and document here is invented: the repository holds no Guidewire metadata.
"""
import json
from pathlib import Path

import pytest
from test_rules_studio_import import SCHEMAS, VERSION, run, studio_dir

from gwdocs import cli
from gwdocs.rules import RulesError, import_studio, metadata_kind, validate_metadata

VALID_ENTITY = '<?xml version="1.0"?>\n<entity name="Example">\n  <column name="Code"/>\n</entity>\n'
INVALID_ENTITY = '<?xml version="1.0"?>\n<entity>\n  <column/>\n  <other/>\n</entity>\n'
ENTITY_ERRORS = [
    {"line": 2, "column": 0, "message": "Element 'entity': The attribute 'name' is required but missing."},
    {"line": 3, "column": 0, "message": "Element 'column': The attribute 'name' is required but missing."},
    {"line": 4, "column": 0, "message": "Element 'other': This element is not expected. Expected is ( column )."},
]
VALID_TYPELIST = '<typelist name="ExampleType">\n  <typecode code="a"/>\n</typelist>\n'
INVALID_TYPELIST = '<typelist name="ExampleType">\n  <typecode/>\n</typelist>\n'
TYPELIST_ERRORS = [{"line": 2, "column": 0, "message": "Element 'typecode': The attribute 'code' is required but missing."}]
MALFORMED = '<entity name="a">\n  <column name="x">\n</entity>\n'
MALFORMED_ERRORS = [{"line": 3, "column": 10, "message": "Opening and ending tag mismatch: column line 2 and entity"}]
SECRET = "LOCAL-FILE-CONTENT-MUST-NOT-LEAK"
MISSING_SCHEMAS = (f"error: the Guidewire Studio ruleset {VERSION} has no metadata schemas; import the application directory again "
                   "with `gwdocs rules import <application directory>`\n")


@pytest.fixture
def schemas_dir(tmp_path) -> Path:
    directory = tmp_path / "schemas"
    directory.mkdir()
    for name, text in SCHEMAS.items():
        (directory / name).write_text(text, encoding="utf-8")
    return directory


@pytest.fixture
def library(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "library"
    monkeypatch.setenv("GWDOCS_HOME", str(root))
    monkeypatch.setenv("GWDOCS_INDEX", str(tmp_path / "index.sqlite"))
    return root


@pytest.fixture
def studio_library(library, tmp_path) -> Path:
    import_studio(studio_dir(tmp_path / "app"), library)
    return library


def metadata_file(tmp_path, name: str, text: str) -> Path:
    path = tmp_path / "metadata" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --- metadata_kind and validate_metadata ---------------------------------------------------------

@pytest.mark.parametrize(("name", "kind"), [
    ("Example.eti", "entity"), ("Example.etx", "entity"), ("Example.eto", "entity"), ("Example.ETX", "entity"),
    ("Example.tti", "typelist"), ("Example.ttx", "typelist"), ("Example.tix", "typelist"),
    ("Example.xml", None), ("Example.gs", None), ("Example", None),
])
def test_metadata_kind_follows_the_extension(name, kind):
    assert metadata_kind(Path("config") / name) == kind
    assert metadata_kind(f"config/{name}") == kind


@pytest.mark.parametrize(("content", "kind", "schema"), [(VALID_ENTITY, "entity", "datamodel.xsd"), (VALID_TYPELIST, "typelist", "typelists.xsd")])
def test_valid_metadata_has_no_errors(schemas_dir, content, kind, schema):
    assert validate_metadata(schemas_dir, content, kind) == {"schema": schema, "valid": True, "errors": []}
    assert validate_metadata(schemas_dir, content.encode("utf-8"), kind) == {"schema": schema, "valid": True, "errors": []}


def test_schema_errors_come_in_document_order(schemas_dir):
    assert validate_metadata(schemas_dir, INVALID_ENTITY, "entity") == {"schema": "datamodel.xsd", "valid": False, "errors": ENTITY_ERRORS}
    assert validate_metadata(schemas_dir, INVALID_TYPELIST, "typelist") == {"schema": "typelists.xsd", "valid": False, "errors": TYPELIST_ERRORS}


def test_the_kind_picks_the_schema(schemas_dir):
    result = validate_metadata(schemas_dir, VALID_TYPELIST, "entity")
    assert (result["schema"], result["valid"]) == ("datamodel.xsd", False)
    assert [error["line"] for error in result["errors"]] == [1]


def test_malformed_xml_is_the_single_error_of_the_parser(schemas_dir):
    assert validate_metadata(schemas_dir, MALFORMED, "entity") == {"schema": "datamodel.xsd", "valid": False, "errors": MALFORMED_ERRORS}
    assert validate_metadata(schemas_dir, "", "entity")["errors"] == [{"line": 1, "column": 1, "message": "Document is empty"}]


def test_text_with_an_encoding_declaration_still_parses(schemas_dir):
    text = '<?xml version="1.0" encoding="ISO-8859-1"?>\n<entity name="Café">\n  <column name="Ñandú"/>\n</entity>\n'
    expected = {"schema": "datamodel.xsd", "valid": True, "errors": []}
    assert validate_metadata(schemas_dir, text, "entity") == expected
    assert validate_metadata(schemas_dir, text.encode("latin-1"), "entity") == expected
    assert validate_metadata(schemas_dir, "\ufeff" + text, "entity") == expected
    utf8 = '<?xml version="1.0" encoding="UTF-8"?>\n<entity name="Café €"/>\n'
    assert validate_metadata(schemas_dir, utf8, "entity") == expected
    assert validate_metadata(schemas_dir, utf8.encode("utf-8"), "entity") == expected


def external_entity(tmp_path, body: str) -> str:
    secret = tmp_path / "secret.txt"
    secret.write_text(SECRET, encoding="utf-8")
    return f'<?xml version="1.0"?>\n<!DOCTYPE entity [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]>\n{body}\n'


def test_an_external_entity_in_content_is_never_expanded(schemas_dir, tmp_path):
    content = external_entity(tmp_path, '<entity name="a">\n  &xxe;</entity>')

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {"schema": "datamodel.xsd", "valid": False,
                      "errors": [{"line": 4, "column": 0, "message": "Entity 'xxe' is not expanded: entity references are not resolved"}]}
    assert SECRET not in json.dumps(result)


def test_an_external_entity_in_an_attribute_is_a_parse_error(schemas_dir, tmp_path):
    content = external_entity(tmp_path, '<entity name="&xxe;"/>')

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {"schema": "datamodel.xsd", "valid": False,
                      "errors": [{"line": 3, "column": 20, "message": "Attribute references external entity 'xxe'"}]}
    assert SECRET not in json.dumps(result)


def test_an_internal_entity_is_not_expanded_either(schemas_dir):
    content = '<?xml version="1.0"?>\n<!DOCTYPE entity [<!ENTITY inner "EXPANDED">]>\n<entity name="a">&inner;</entity>\n'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result["errors"] == [{"line": 3, "column": 0, "message": "Entity 'inner' is not expanded: entity references are not resolved"}]
    assert "EXPANDED" not in json.dumps(result)


def test_an_unknown_kind_or_a_missing_schema_is_an_error(schemas_dir):
    with pytest.raises(RulesError, match="unknown metadata kind 'view'; expected entity or typelist"):
        validate_metadata(schemas_dir, VALID_ENTITY, "view")
    (schemas_dir / "typelists.xsd").unlink()
    with pytest.raises(RulesError, match="metadata schema typelists.xsd not found"):
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")


def test_a_schema_that_does_not_compile_is_an_error(schemas_dir):
    (schemas_dir / "datamodel.xsd").write_text('<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element/></xs:schema>', encoding="utf-8")
    with pytest.raises(RulesError, match="cannot compile the metadata schema datamodel.xsd"):
        validate_metadata(schemas_dir, VALID_ENTITY, "entity")


# --- gwdocs rules validate -----------------------------------------------------------------------

def test_rules_validate_reports_a_valid_file(studio_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)

    assert run(capsys, "rules", "validate", str(path)) == (0, f"{path}: valid (schema datamodel.xsd, studio {VERSION})\n", "")


def test_rules_validate_prints_one_line_per_error_and_exits_1(studio_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Example.etx", INVALID_ENTITY)

    code, out, err = run(capsys, "rules", "validate", str(path))

    assert (code, err) == (1, "")
    assert out.splitlines() == [f"{path}:{error['line']}:{error['column']}: {error['message']}" for error in ENTITY_ERRORS]
    malformed = metadata_file(tmp_path, "Broken.tti", MALFORMED)
    assert run(capsys, "rules", "validate", str(malformed)) == (
        1, f"{malformed}:3:10: Opening and ending tag mismatch: column line 2 and entity\n", "")


def test_rules_validate_prints_json(studio_library, tmp_path, capsys):
    valid = metadata_file(tmp_path, "Example.ttx", VALID_TYPELIST)
    invalid = metadata_file(tmp_path, "Example.tti", INVALID_TYPELIST)

    code, out, err = run(capsys, "rules", "validate", str(valid), "--json")
    assert (code, err) == (0, "")
    assert json.loads(out) == {"version": VERSION, "schema": "typelists.xsd", "valid": True, "errors": []}
    code, out, err = run(capsys, "rules", "validate", str(invalid), "--json")
    assert (code, err) == (1, "")
    assert json.loads(out) == {"version": VERSION, "schema": "typelists.xsd", "valid": False, "errors": TYPELIST_ERRORS}


def test_rules_validate_kind_overrides_the_extension(studio_library, tmp_path, capsys):
    xml = metadata_file(tmp_path, "Example.xml", VALID_TYPELIST)
    eti = metadata_file(tmp_path, "Other.eti", VALID_TYPELIST)

    assert run(capsys, "rules", "validate", str(xml), "--kind", "typelist") == (0, f"{xml}: valid (schema typelists.xsd, studio {VERSION})\n", "")
    assert run(capsys, "rules", "validate", str(eti), "--kind", "typelist")[0] == 0
    assert run(capsys, "rules", "validate", str(eti))[0] == 1


def test_rules_validate_reads_the_file_as_bytes(studio_library, tmp_path, capsys):
    path = tmp_path / "Latin.eti"
    path.write_bytes('<?xml version="1.0" encoding="ISO-8859-1"?>\n<entity name="Café"/>\n'.encode("latin-1"))

    assert run(capsys, "rules", "validate", str(path))[0] == 0


def test_rules_validate_needs_a_known_extension_or_kind_and_an_existing_file(studio_library, tmp_path, capsys):
    xml = metadata_file(tmp_path, "Example.xml", VALID_ENTITY)
    missing = tmp_path / "Missing.eti"

    assert run(capsys, "rules", "validate", str(xml)) == (
        1, "", f"error: {xml}: cannot tell the metadata kind from the extension; pass --kind entity or --kind typelist\n")
    assert run(capsys, "rules", "validate", str(missing)) == (1, "", f"error: {missing}: not found\n")


def test_rules_validate_without_a_studio_ruleset_asks_for_the_import(library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)

    assert run(capsys, "rules", "validate", str(path)) == (
        1, "", f"error: no Guidewire Studio ruleset imported into {library.resolve()}; import one with "
               "`gwdocs rules import <application directory>`\n")
    assert not library.exists()


def test_rules_validate_with_a_ruleset_without_schemas_asks_to_import_again(library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)
    import_studio(studio_dir(tmp_path / "app", schemas=None), library)

    assert run(capsys, "rules", "validate", str(path)) == (1, "", MISSING_SCHEMAS)


def test_rules_validate_with_a_ruleset_imported_before_the_schemas_asks_to_import_again(studio_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)
    ruleset_file = studio_library / "rules" / "studio" / VERSION / "ruleset.json"
    ruleset = json.loads(ruleset_file.read_text(encoding="utf-8"))
    del ruleset["schemas"]
    ruleset_file.write_text(json.dumps(ruleset), encoding="utf-8")

    assert run(capsys, "rules", "validate", str(path)) == (1, "", MISSING_SCHEMAS)


def test_rules_validate_with_a_schema_missing_on_disk_is_an_error(studio_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)
    schemas = studio_library.resolve() / "rules" / "studio" / VERSION / "schemas"
    (schemas / "datamodel.xsd").unlink()

    assert run(capsys, "rules", "validate", str(path)) == (
        1, "", f"error: metadata schema datamodel.xsd not found in {schemas}; import the application directory again with "
               "`gwdocs rules import <application directory>`\n")


def test_rules_help_names_the_validate_command(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert exit_info.value.code == 0 and "validate" in out and "metadata" in out
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "validate", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert exit_info.value.code == 0
    assert all(text in out for text in (".eti", ".etx", ".eto", ".tti", ".ttx", ".tix", "datamodel.xsd", "typelists.xsd", "--kind {entity,typelist}"))
    assert "structure" in out


def test_an_unsupported_declared_encoding_in_text_is_one_error(schemas_dir):
    content = '<?xml version="1.0" encoding="base64"?><entity name="A"/>'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {"schema": "datamodel.xsd", "valid": False,
                      "errors": [{"line": 1, "column": 38, "message": "Unsupported encoding base64"}]}


def test_an_internal_entity_used_in_an_attribute_is_reported(schemas_dir):
    content = '<!DOCTYPE entity [<!ENTITY example "Blue">]>\n<entity name="&example;"/>'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {"schema": "datamodel.xsd", "valid": False,
                      "errors": [{"line": 1, "column": 0, "message": "Entity 'example' is declared: entity declarations are not accepted"}]}


def test_a_declared_codec_that_rejects_the_error_handler_is_one_error(schemas_dir):
    content = '<?xml version="1.0" encoding="idna"?><entity name="ok"/>'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {"schema": "datamodel.xsd", "valid": False,
                      "errors": [{"line": 1, "column": 36, "message": "Unsupported encoding idna"}]}


def test_a_doctype_without_entities_is_validated_normally(schemas_dir):
    assert validate_metadata(schemas_dir, '<!DOCTYPE entity>\n<entity name="ok"/>', "entity") == {
        "schema": "datamodel.xsd", "valid": True, "errors": []}


@pytest.mark.parametrize("encoding", ["idna", "undefined", "utf-8", "ascii"])
def test_an_unpaired_surrogate_is_an_error_and_never_raises(schemas_dir, encoding):
    content = f'<?xml version="1.0" encoding="{encoding}"?><entity name="\ud800"/>'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result["valid"] is False and len(result["errors"]) == 1 and result["errors"][0]["line"] == 1
