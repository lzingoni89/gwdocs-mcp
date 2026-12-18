"""Metadata validation: `validate_metadata`, `metadata_kind` and `gwdocs rules validate` over invented schemas.

Every schema and document here is invented: the repository holds no Guidewire metadata.
"""

import hashlib
import json
import os
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from test_rules_studio_import import APP_VERSION, ENTITY_XSD, OTHER_PCF_XSD, PCF_PRODUCT, PCF_XSD, SCHEMAS, VERSION, pcf_app, run, studio_dir

from gwdocs import cli
from gwdocs.mcp_server import RulesService
from gwdocs.rules import METADATA_SCHEMAS, RulesError, import_studio, metadata_kind, validate_metadata
from gwdocs.rules import metadata as metadata_module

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
MISSING_SCHEMAS = (
    f"error: the Guidewire Studio ruleset {VERSION} has no metadata schemas; import the application directory again with `gwdocs rules import <application directory>`\n"
)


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


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Example.eti", "entity"),
        ("Example.etx", "entity"),
        ("Example.eto", "entity"),
        ("Example.ETX", "entity"),
        ("Example.tti", "typelist"),
        ("Example.ttx", "typelist"),
        ("Example.tix", "typelist"),
        ("Example.xml", None),
        ("Example.gs", None),
        ("Example", None),
        ("Example.pcf", "pcf"),
        ("Example.PCF", "pcf"),
    ],
)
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

    assert result == {
        "schema": "datamodel.xsd",
        "valid": False,
        "errors": [{"line": 4, "column": 0, "message": "Entity 'xxe' is not expanded: entity references are not resolved"}],
    }
    assert SECRET not in json.dumps(result)


def test_an_external_entity_in_an_attribute_is_a_parse_error(schemas_dir, tmp_path):
    content = external_entity(tmp_path, '<entity name="&xxe;"/>')

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {"schema": "datamodel.xsd", "valid": False, "errors": [{"line": 3, "column": 20, "message": "Attribute references external entity 'xxe'"}]}
    assert SECRET not in json.dumps(result)


def test_an_internal_entity_is_not_expanded_either(schemas_dir):
    content = '<?xml version="1.0"?>\n<!DOCTYPE entity [<!ENTITY inner "EXPANDED">]>\n<entity name="a">&inner;</entity>\n'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result["errors"] == [{"line": 3, "column": 0, "message": "Entity 'inner' is not expanded: entity references are not resolved"}]
    assert "EXPANDED" not in json.dumps(result)


def test_an_unknown_kind_or_a_missing_schema_is_an_error(schemas_dir):
    with pytest.raises(RulesError, match="unknown metadata kind 'view'; expected entity, typelist or pcf"):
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
    assert run(capsys, "rules", "validate", str(malformed)) == (1, f"{malformed}:3:10: Opening and ending tag mismatch: column line 2 and entity\n", "")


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
        1,
        "",
        f"error: {xml}: cannot tell the metadata kind from the extension; pass --kind entity, --kind typelist or --kind pcf\n",
    )
    assert run(capsys, "rules", "validate", str(missing)) == (1, "", f"error: {missing}: not found\n")


def test_rules_validate_without_a_studio_ruleset_asks_for_the_import(library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)

    assert run(capsys, "rules", "validate", str(path)) == (
        1,
        "",
        f"error: no Guidewire Studio ruleset imported into {library.resolve()}; import one with `gwdocs rules import <application directory>`\n",
    )
    assert not library.exists()


def test_rules_validate_with_a_ruleset_without_schemas_asks_to_import_again(library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)
    import_studio(studio_dir(tmp_path / "app", schemas=None), library)

    assert run(capsys, "rules", "validate", str(path)) == (1, "", MISSING_SCHEMAS)


@pytest.mark.parametrize("schemas", [["datamodel.xsd", "typelists.xsd"], "datamodel.xsd", 7])
def test_rules_validate_with_schemas_that_are_not_a_mapping_asks_to_import_again(studio_library, tmp_path, capsys, schemas):
    # Given
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)
    ruleset_file = studio_library / "rules" / "studio" / VERSION / "ruleset.json"
    ruleset = json.loads(ruleset_file.read_text(encoding="utf-8"))
    ruleset["schemas"] = schemas
    ruleset_file.write_text(json.dumps(ruleset), encoding="utf-8")

    # When
    result = run(capsys, "rules", "validate", str(path))

    # Then
    assert result == (1, "", MISSING_SCHEMAS)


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
        1,
        "",
        f"error: metadata schema datamodel.xsd not found in {schemas}; import the application directory again with `gwdocs rules import <application directory>`\n",
    )


def test_rules_help_names_the_validate_command(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert exit_info.value.code == 0 and "validate" in out and "metadata" in out
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "validate", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert exit_info.value.code == 0
    assert all(text in out for text in (".eti", ".etx", ".eto", ".tti", ".ttx", ".tix", "datamodel.xsd", "typelists.xsd", "--kind {entity,typelist,pcf}"))
    assert "structure" in out
    assert all(text in out for text in (".pcf", "pcf.xsd", "--product P", "widget ids"))


def test_an_unsupported_declared_encoding_in_text_is_one_error(schemas_dir):
    content = '<?xml version="1.0" encoding="base64"?><entity name="A"/>'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {"schema": "datamodel.xsd", "valid": False, "errors": [{"line": 1, "column": 38, "message": "Unsupported encoding base64"}]}


def test_an_internal_entity_used_in_an_attribute_is_reported(schemas_dir):
    content = '<!DOCTYPE entity [<!ENTITY example "Blue">]>\n<entity name="&example;"/>'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {
        "schema": "datamodel.xsd",
        "valid": False,
        "errors": [{"line": 1, "column": 0, "message": "Entity 'example' is declared: entity declarations are not accepted"}],
    }


def test_a_declared_codec_that_rejects_the_error_handler_is_one_error(schemas_dir):
    content = '<?xml version="1.0" encoding="idna"?><entity name="ok"/>'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result == {"schema": "datamodel.xsd", "valid": False, "errors": [{"line": 1, "column": 36, "message": "Unsupported encoding idna"}]}


def test_a_doctype_without_entities_is_validated_normally(schemas_dir):
    assert validate_metadata(schemas_dir, '<!DOCTYPE entity>\n<entity name="ok"/>', "entity") == {"schema": "datamodel.xsd", "valid": True, "errors": []}


@pytest.mark.parametrize("encoding", ["idna", "undefined", "utf-8", "ascii"])
def test_an_unpaired_surrogate_is_an_error_and_never_raises(schemas_dir, encoding):
    content = f'<?xml version="1.0" encoding="{encoding}"?><entity name="\ud800"/>'

    result = validate_metadata(schemas_dir, content, "entity")

    assert result["valid"] is False and len(result["errors"]) == 1 and result["errors"][0]["line"] == 1


# --- PCF -----------------------------------------------------------------------------------------

VALID_PCF = '<?xml version="1.0"?>\n<PCF xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="../pcf.xsd">\n  <Page id="ExamplePage"/>\n</PCF>\n'
INVALID_PCF = '<?xml version="1.0"?>\n<PCF>\n  <Page/>\n  <Other/>\n</PCF>\n'
PCF_ERRORS = [
    {"line": 3, "column": 0, "message": "Element 'Page': The attribute 'id' is required but missing."},
    {"line": 4, "column": 0, "message": "Element 'Other': This element is not expected. Expected is ( Page )."},
]
NO_PCF_SCHEMA = "no PCF schema imported into {library}; import an application directory with `gwdocs rules import <application directory>`"
SEVERAL_PCF = "PCF schemas are imported for several products (ExampleCenter, OtherCenter); pass the product"
UNKNOWN_PCF = "no PCF schema imported for product 'Nowhere'; imported products: ExampleCenter, OtherCenter"


@pytest.fixture
def pcf_library(library, tmp_path) -> Path:
    import_studio(pcf_app(tmp_path / "app"), library)
    return library


@pytest.fixture
def two_pcf_library(pcf_library, tmp_path) -> Path:
    import_studio(pcf_app(tmp_path / "other", product="OtherCenter", code="ot", app_version=None, xsd=OTHER_PCF_XSD), pcf_library)
    return pcf_library


def test_validate_metadata_checks_pcf_against_pcf_xsd(tmp_path):
    directory = tmp_path / "pcf"
    directory.mkdir()
    (directory / "pcf.xsd").write_text(PCF_XSD, encoding="utf-8")

    assert validate_metadata(directory, VALID_PCF, "pcf") == {"schema": "pcf.xsd", "valid": True, "errors": []}
    assert validate_metadata(directory, INVALID_PCF, "pcf") == {"schema": "pcf.xsd", "valid": False, "errors": PCF_ERRORS}
    assert str(directory / "pcf.xsd") in metadata_module._compiled


def test_rules_validate_checks_a_pcf_file_against_the_only_imported_product(pcf_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)
    invalid = metadata_file(tmp_path, "Broken.pcf", INVALID_PCF)

    assert run(capsys, "rules", "validate", str(path)) == (0, f"{path}: valid (schema pcf.xsd, {PCF_PRODUCT} {APP_VERSION})\n", "")
    code, out, err = run(capsys, "rules", "validate", str(invalid))
    assert (code, err) == (1, "")
    assert out.splitlines() == [f"{invalid}:{error['line']}:{error['column']}: {error['message']}" for error in PCF_ERRORS]
    code, out, err = run(capsys, "rules", "validate", str(invalid), "--json")
    assert (code, err) == (1, "")
    assert json.loads(out) == {"product": PCF_PRODUCT, "schema": "pcf.xsd", "valid": False, "errors": PCF_ERRORS}
    assert list(json.loads(out)) == ["product", "schema", "valid", "errors"]


def test_rules_validate_kind_pcf_overrides_the_extension(pcf_library, tmp_path, capsys):
    xml = metadata_file(tmp_path, "ExamplePage.xml", VALID_PCF)

    assert run(capsys, "rules", "validate", str(xml), "--kind", "pcf", "--json") == (
        0,
        json.dumps({"product": PCF_PRODUCT, "schema": "pcf.xsd", "valid": True, "errors": []}, indent=2) + "\n",
        "",
    )


def test_rules_validate_pcf_needs_the_product_when_several_are_imported(two_pcf_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)

    assert run(capsys, "rules", "validate", str(path)) == (1, "", f"error: {SEVERAL_PCF}\n")
    assert run(capsys, "rules", "validate", str(path), "--product", "Nowhere") == (1, "", f"error: {UNKNOWN_PCF}\n")
    assert run(capsys, "rules", "validate", str(path), "--product", "ExampleCenter") == (0, f"{path}: valid (schema pcf.xsd, ExampleCenter {APP_VERSION})\n", "")
    assert run(capsys, "rules", "validate", str(path), "--product", "examplecenter")[0] == 0
    code, out, err = run(capsys, "rules", "validate", str(path), "--product", "OtherCenter")
    assert (code, err) == (1, "")
    assert out.splitlines()[0] == f"{path}:3:0: Element 'Page': This element is not expected. Expected is ( Popup )."
    popup = metadata_file(tmp_path, "ExamplePopup.pcf", VALID_PCF.replace("Page", "Popup"))
    assert run(capsys, "rules", "validate", str(popup), "--product", "OtherCenter") == (0, f"{popup}: valid (schema pcf.xsd, OtherCenter)\n", "")


def test_rules_validate_pcf_without_a_pcf_schema_asks_to_import_an_application(studio_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)

    assert run(capsys, "rules", "validate", str(path)) == (1, "", f"error: {NO_PCF_SCHEMA.format(library=studio_library.resolve())}\n")
    assert run(capsys, "rules", "validate", str(path), "--product", PCF_PRODUCT) == (1, "", f"error: {NO_PCF_SCHEMA.format(library=studio_library.resolve())}\n")


def test_rules_validate_pcf_does_not_need_the_studio_ruleset(pcf_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)
    for item in (pcf_library / "rules" / "studio").rglob("*"):
        if item.is_file():
            item.unlink()

    assert run(capsys, "rules", "validate", str(path))[0] == 0


def test_rules_validate_pcf_with_a_schema_missing_on_disk_is_an_error(pcf_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)
    directory = pcf_library.resolve() / "rules" / "pcf" / PCF_PRODUCT
    (directory / "pcf.xsd").unlink()

    assert run(capsys, "rules", "validate", str(path)) == (
        1,
        "",
        f"error: metadata schema pcf.xsd not found in {directory}; import the application directory again with `gwdocs rules import <application directory>`\n",
    )


def test_a_pcf_document_is_parsed_without_expanding_entities(pcf_library, tmp_path, capsys):
    path = metadata_file(tmp_path, "Entity.pcf", external_entity(tmp_path, "<PCF>\n  &xxe;</PCF>"))

    code, out, err = run(capsys, "rules", "validate", str(path), "--json")

    assert (code, err) == (1, "")
    assert json.loads(out)["errors"] == [{"line": 4, "column": 0, "message": "Entity 'xxe' is not expanded: entity references are not resolved"}]
    assert SECRET not in out


def test_entity_and_typelist_validation_ignore_the_product(two_pcf_library, tmp_path, capsys):
    entity = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)
    typelist = metadata_file(tmp_path, "Example.tti", INVALID_TYPELIST)

    for path in (entity, typelist):
        for extra in ([], ["--json"]):
            assert run(capsys, "rules", "validate", str(path), "--product", "Nowhere", *extra) == run(capsys, "rules", "validate", str(path), *extra)
    assert run(capsys, "rules", "validate", str(entity), "--product", "Nowhere") == (0, f"{entity}: valid (schema datamodel.xsd, studio {VERSION})\n", "")
    code, out, err = run(capsys, "rules", "validate", str(typelist), "--json", "--product", "OtherCenter")
    assert (code, err) == (1, "")
    assert out == json.dumps({"version": VERSION, "schema": "typelists.xsd", "valid": False, "errors": TYPELIST_ERRORS}, indent=2) + "\n"


OUTSIDE_XSD = """\
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
  <xs:element name="typecode">
    <xs:complexType>
      <xs:attribute name="code" use="required">
        <xs:simpleType><xs:restriction base="xs:string"><xs:enumeration value="OUTSIDE-ONLY-VALUE"/></xs:restriction></xs:simpleType>
      </xs:attribute>
    </xs:complexType>
  </xs:element>
</xs:schema>
"""


@pytest.mark.parametrize("location", ["../outside/typecode.xsd", "{absolute}", "{uri}"])
def test_a_schema_never_loads_a_file_outside_its_directory(schemas_dir, tmp_path, location):
    # Given
    outside = tmp_path / "outside" / "typecode.xsd"
    outside.parent.mkdir()
    outside.write_text(OUTSIDE_XSD, encoding="utf-8")
    location = location.format(absolute=outside.as_posix(), uri=outside.as_uri())
    schema = schemas_dir / "typelists.xsd"
    schema.write_text(schema.read_text(encoding="utf-8").replace('schemaLocation="typecode.xsd"', f'schemaLocation="{location}"'), encoding="utf-8")

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")

    # Then
    message = str(raised.value)
    assert message.startswith("cannot compile the metadata schema typelists.xsd: it references ")
    assert message.endswith("/outside/typecode.xsd, outside the imported schemas")
    assert "OUTSIDE-ONLY-VALUE" not in message


def test_a_removed_included_schema_is_noticed_in_the_same_process(schemas_dir):
    # Given
    assert validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")["valid"] is True
    (schemas_dir / "typecode.xsd").unlink()

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")

    # Then
    assert str(raised.value).startswith("cannot compile the metadata schema typelists.xsd: ")


def test_a_changed_included_schema_is_compiled_again(schemas_dir):
    # Given
    assert validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")["valid"] is True
    (schemas_dir / "typecode.xsd").write_text(OUTSIDE_XSD, encoding="utf-8")

    # When
    result = validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")

    # Then
    assert result["valid"] is False
    assert [error["line"] for error in result["errors"]] == [2]


def test_a_relative_schema_directory_still_validates(schemas_dir, monkeypatch):
    # Given
    monkeypatch.chdir(schemas_dir.parent)

    # When
    result = validate_metadata(Path(schemas_dir.name), VALID_TYPELIST, "typelist")

    # Then
    assert result == {"schema": "typelists.xsd", "valid": True, "errors": []}


def test_a_percent_escape_in_the_schema_path_is_kept_literally(tmp_path):
    # Given
    directory = tmp_path / "lib%41" / "schemas"
    directory.mkdir(parents=True)
    for name, text in SCHEMAS.items():
        (directory / name).write_text(text, encoding="utf-8")

    # When
    result = validate_metadata(directory, VALID_TYPELIST, "typelist")

    # Then
    assert result == {"schema": "typelists.xsd", "valid": True, "errors": []}


def test_an_included_schema_edit_that_keeps_size_and_time_is_noticed(schemas_dir):
    # Given
    included = schemas_dir / "typecode.xsd"
    initial = OUTSIDE_XSD.replace("OUTSIDE-ONLY-VALUE", "a")
    included.write_text(initial, encoding="utf-8")
    assert validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")["valid"] is True
    before = included.stat()
    included.write_text(initial.replace('value="a"', 'value="b"'), encoding="utf-8")
    os.utime(included, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = included.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)

    # When
    result = validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")

    # Then
    assert result["valid"] is False
    assert [error["line"] for error in result["errors"]] == [2]


def test_a_cached_include_does_not_follow_a_retargeted_junction(schemas_dir):
    # Given
    winapi = pytest.importorskip("_winapi")
    alias, outside = schemas_dir.parent / "alias", schemas_dir.parent / "outside"
    outside.mkdir()
    (outside / "typecode.xsd").write_text(OUTSIDE_XSD, encoding="utf-8")
    schema = schemas_dir / "typelists.xsd"
    schema.write_text(schema.read_text(encoding="utf-8").replace('schemaLocation="typecode.xsd"', 'schemaLocation="../alias/typecode.xsd"'), encoding="utf-8")
    winapi.CreateJunction(str(schemas_dir), str(alias))
    try:
        assert validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")["valid"] is True
        alias.rmdir()
        winapi.CreateJunction(str(outside), str(alias))

        # When
        with pytest.raises(RulesError) as raised:
            validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")
    finally:
        alias.rmdir()

    # Then
    assert str(raised.value).endswith("/alias/typecode.xsd, outside the imported schemas")


def test_a_removed_included_schema_keeps_the_load_error_and_can_be_restored(schemas_dir):
    # Given
    included = schemas_dir / "typecode.xsd"
    text = included.read_text(encoding="utf-8")
    expected = validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")
    included.unlink()

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")
    included.write_text(text, encoding="utf-8")
    restored = validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")

    # Then
    message = str(raised.value)
    assert message.startswith("cannot compile the metadata schema typelists.xsd: Element '{http://www.w3.org/2001/XMLSchema}include': Failed to load the document ")
    assert message.endswith("/typecode.xsd' for inclusion., line 2")
    assert restored == expected == {"schema": "typelists.xsd", "valid": True, "errors": []}


IMPORTED_XSD = """\
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:example:imported">
  <xs:simpleType name="Flag"><xs:restriction base="xs:string"/></xs:simpleType>
  <xs:element name="imported" type="xs:string"/>
</xs:schema>
"""
IMPORTING_XSD = """\
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:f="urn:example:imported">
  <xs:import namespace="urn:example:imported" schemaLocation="imported.xsd"/>
  <xs:element name="entity" type="{type}"/>
</xs:schema>
"""


@pytest.mark.parametrize("type_name", ["xs:string", "f:Flag"])
@pytest.mark.parametrize("warm", [False, True])
def test_a_missing_imported_schema_is_an_error_until_it_is_restored(tmp_path, type_name, warm):
    # Given
    (tmp_path / "datamodel.xsd").write_text(IMPORTING_XSD.format(type=type_name), encoding="utf-8")
    imported = tmp_path / "imported.xsd"
    if warm:
        imported.write_text(IMPORTED_XSD, encoding="utf-8")
        assert validate_metadata(tmp_path, "<entity>a</entity>", "entity")["valid"] is True
        imported.unlink()

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(tmp_path, "<entity>a</entity>", "entity")
    imported.write_text(IMPORTED_XSD, encoding="utf-8")
    restored = validate_metadata(tmp_path, '<imported xmlns="urn:example:imported"/>', "entity")

    # Then
    message = str(raised.value)
    assert message.startswith("cannot compile the metadata schema datamodel.xsd: Failed to locate a schema at location '")
    assert message.endswith("/imported.xsd'")
    assert restored == {"schema": "datamodel.xsd", "valid": True, "errors": []}


HAND_EDITED_ENTITY_XSD = ENTITY_XSD.replace('<xs:element name="column"', '<xs:element name="OUTSIDE-ONLY-VALUE" minOccurs="0"/>\n        <xs:element name="column"')
NOT_THE_RECORDED = "metadata schema {name} in {directory} is not the one the import recorded"
IMPORT_AGAIN = "; import the application directory again with `gwdocs rules import <application directory>`"


def recorded_in(directory: Path, *names: str) -> dict[str, str]:
    return {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in names or SCHEMAS}


def include_unrecorded(directory: Path, name: str, find: str, replace: str) -> None:
    (directory / "extra.xsd").write_text(OUTSIDE_XSD, encoding="utf-8")
    schema = directory / name
    schema.write_text(schema.read_text(encoding="utf-8").replace(find, replace), encoding="utf-8")


def test_a_schema_never_loads_a_file_the_import_did_not_record(schemas_dir):
    # Given
    include_unrecorded(schemas_dir, "typelists.xsd", 'schemaLocation="typecode.xsd"', 'schemaLocation="extra.xsd"')
    recorded = recorded_in(schemas_dir)

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded)

    # Then
    message = str(raised.value)
    assert message.startswith("cannot compile the metadata schema typelists.xsd: it references ")
    assert message.endswith("/extra.xsd, not recorded in the imported ruleset")
    assert "OUTSIDE-ONLY-VALUE" not in message


def test_an_included_schema_whose_content_the_import_did_not_record_is_refused(schemas_dir):
    # Given
    recorded = recorded_in(schemas_dir)
    assert validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded)["valid"] is True
    (schemas_dir / "typecode.xsd").write_text(OUTSIDE_XSD, encoding="utf-8")

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded)

    # Then
    message = str(raised.value)
    assert type(raised.value) is RulesError
    assert message.startswith("cannot compile the metadata schema typelists.xsd: it references ")
    assert message.endswith("/typecode.xsd, not recorded in the imported ruleset")
    assert "OUTSIDE-ONLY-VALUE" not in message


def test_a_schema_compiled_without_the_record_is_not_reused_with_it(schemas_dir):
    # Given
    expected = {"schema": "typelists.xsd", "valid": True, "errors": []}
    unrestricted = validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded_in(schemas_dir, "typelists.xsd"))
    recorded = validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded_in(schemas_dir))

    # Then
    assert str(raised.value).endswith("/typecode.xsd, not recorded in the imported ruleset")
    assert unrestricted == recorded == expected


def test_a_schema_compiled_under_one_record_is_not_reused_under_another(schemas_dir):
    # Given
    assert validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded_in(schemas_dir))["valid"] is True

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded_in(schemas_dir, "typelists.xsd", "datamodel.xsd"))

    # Then
    assert str(raised.value).startswith("cannot compile the metadata schema typelists.xsd: it references ")
    assert str(raised.value).endswith("/typecode.xsd, not recorded in the imported ruleset")


def test_a_schema_the_import_did_not_record_is_missing(schemas_dir):
    # When
    with pytest.raises(metadata_module.MissingSchemaError) as raised:
        validate_metadata(schemas_dir, VALID_ENTITY, "entity", recorded=recorded_in(schemas_dir, "typecode.xsd", "typelists.xsd"))

    # Then
    assert str(raised.value) == NOT_THE_RECORDED.format(name="datamodel.xsd", directory=schemas_dir)


def test_a_hand_edited_recorded_schema_is_refused(schemas_dir):
    # Given
    recorded = recorded_in(schemas_dir)
    assert validate_metadata(schemas_dir, VALID_ENTITY, "entity", recorded=recorded)["valid"] is True
    (schemas_dir / "datamodel.xsd").write_text(HAND_EDITED_ENTITY_XSD, encoding="utf-8")

    # When
    with pytest.raises(metadata_module.MissingSchemaError) as raised:
        validate_metadata(schemas_dir, VALID_ENTITY, "entity", recorded=recorded)

    # Then
    assert str(raised.value) == NOT_THE_RECORDED.format(name="datamodel.xsd", directory=schemas_dir)
    assert "OUTSIDE-ONLY-VALUE" not in str(raised.value)


def test_without_a_record_every_file_of_the_directory_still_loads(schemas_dir):
    # Given
    (schemas_dir / "datamodel.xsd").write_text(HAND_EDITED_ENTITY_XSD, encoding="utf-8")
    include_unrecorded(schemas_dir, "typelists.xsd", 'schemaLocation="typecode.xsd"', 'schemaLocation="extra.xsd"')

    # When
    entity = validate_metadata(schemas_dir, '<entity name="a"><OUTSIDE-ONLY-VALUE/></entity>', "entity")
    typelist = validate_metadata(schemas_dir, VALID_TYPELIST, "typelist")

    # Then
    assert entity == {"schema": "datamodel.xsd", "valid": True, "errors": []}
    assert typelist["valid"] is False
    assert [error["line"] for error in typelist["errors"]] == [2]


@pytest.mark.parametrize("name, kind, content", [("datamodel.xsd", "entity", VALID_ENTITY), ("typecode.xsd", "typelist", VALID_TYPELIST)])
def test_an_unrecorded_hard_link_under_a_recorded_name_in_another_case_is_refused(schemas_dir, tmp_path, name, kind, content):
    # Given
    recorded = recorded_in(schemas_dir)
    elsewhere = tmp_path / "elsewhere.xsd"
    elsewhere.write_text(HAND_EDITED_ENTITY_XSD if kind == "entity" else OUTSIDE_XSD, encoding="utf-8")
    (schemas_dir / name).unlink()
    try:
        os.link(elsewhere, schemas_dir / name.upper())
    except OSError:
        pytest.skip("hard links are not available")
    if not (schemas_dir / name).is_file():
        pytest.skip("case-sensitive file system")

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, content, kind, recorded=recorded)

    # Then
    message = str(raised.value)
    if kind == "entity":
        assert type(raised.value) is metadata_module.MissingSchemaError
        assert message == NOT_THE_RECORDED.format(name=name, directory=schemas_dir)
    else:
        assert message.startswith("cannot compile the metadata schema typelists.xsd: it references ")
        assert message.endswith(f"/{name}, not recorded in the imported ruleset")
    assert "OUTSIDE-ONLY-VALUE" not in message


def test_rules_validate_refuses_a_hand_edited_studio_schema(studio_library, tmp_path, capsys):
    # Given
    directory = studio_library.resolve() / "rules" / "studio" / VERSION / "schemas"
    include_unrecorded(directory, "typelists.xsd", 'schemaLocation="typecode.xsd"', 'schemaLocation="extra.xsd"')
    (directory / "datamodel.xsd").write_text(HAND_EDITED_ENTITY_XSD, encoding="utf-8")
    typelist = metadata_file(tmp_path, "Example.tti", VALID_TYPELIST)
    entity = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)

    # When
    typelist_result = run(capsys, "rules", "validate", str(typelist))
    entity_result = run(capsys, "rules", "validate", str(entity), "--json")

    # Then
    assert typelist_result == (1, "", f"error: {NOT_THE_RECORDED.format(name='typelists.xsd', directory=directory)}{IMPORT_AGAIN}\n")
    assert entity_result == (1, "", f"error: {NOT_THE_RECORDED.format(name='datamodel.xsd', directory=directory)}{IMPORT_AGAIN}\n")
    assert "OUTSIDE-ONLY-VALUE" not in json.dumps([typelist_result, entity_result])


def test_rules_validate_refuses_an_included_studio_schema_whose_content_was_not_recorded(studio_library, tmp_path, capsys):
    # Given
    directory = studio_library / "rules" / "studio" / VERSION / "schemas"
    (directory / "typecode.xsd").write_text(OUTSIDE_XSD, encoding="utf-8")
    path = metadata_file(tmp_path, "Example.tti", VALID_TYPELIST)

    # When
    code, out, err = run(capsys, "rules", "validate", str(path))

    # Then
    assert (code, out) == (1, "")
    assert err.startswith("error: cannot compile the metadata schema typelists.xsd: it references ")
    assert err.endswith("/typecode.xsd, not recorded in the imported ruleset\n")
    assert "OUTSIDE-ONLY-VALUE" not in err


def test_rules_validate_refuses_a_hand_edited_pcf_schema(pcf_library, tmp_path, capsys):
    # Given
    directory = pcf_library.resolve() / "rules" / "pcf" / PCF_PRODUCT
    include_unrecorded(directory, "pcf.xsd", '<xs:element name="PCF">', '<xs:include schemaLocation="extra.xsd"/>\n  <xs:element name="PCF">')
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)

    # When
    code, out, err = run(capsys, "rules", "validate", str(path))

    # Then
    assert (code, out, err) == (1, "", f"error: {NOT_THE_RECORDED.format(name='pcf.xsd', directory=directory)}{IMPORT_AGAIN}\n")
    assert "OUTSIDE-ONLY-VALUE" not in err


@pytest.mark.parametrize("sha", [None, 42, "", "0" * 64, "absent"])
def test_rules_validate_refuses_a_pcf_schema_without_a_usable_recorded_sha256(pcf_library, tmp_path, capsys, sha):
    # Given
    directory = pcf_library.resolve() / "rules" / "pcf" / PCF_PRODUCT
    record = json.loads((directory / "schema.json").read_text(encoding="utf-8"))
    if sha == "absent":
        del record["sha256"]
    else:
        record["sha256"] = sha
    (directory / "schema.json").write_text(json.dumps(record), encoding="utf-8")
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)

    # When
    result = run(capsys, "rules", "validate", str(path))

    # Then
    assert result == (1, "", f"error: {NOT_THE_RECORDED.format(name='pcf.xsd', directory=directory)}{IMPORT_AGAIN}\n")


def tool_error(library: Path, content: str, kind: str) -> str:
    with pytest.raises(ToolError) as raised:
        RulesService(library).validate_metadata(content, kind)
    return str(raised.value)


def test_an_unreadable_studio_ruleset_is_an_error_in_the_cli_and_the_server(studio_library, tmp_path, capsys):
    # Given
    (studio_library / "rules" / "studio" / VERSION / "ruleset.json").write_text("not json", encoding="utf-8")
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)

    # When
    result = run(capsys, "rules", "validate", str(path))
    text = tool_error(studio_library, VALID_ENTITY, "entity")

    # Then
    assert result == (1, "", "error: Expecting value: line 1 column 1 (char 0)\n")
    assert text == "cannot read the Guidewire Studio rulesets: Expecting value: line 1 column 1 (char 0)"


def test_a_studio_ruleset_with_an_invalid_version_is_an_error_in_the_cli_and_the_server(studio_library, tmp_path, capsys):
    # Given
    ruleset_file = studio_library / "rules" / "studio" / VERSION / "ruleset.json"
    ruleset = json.loads(ruleset_file.read_text(encoding="utf-8"))
    ruleset["version"] = "../7.7.7"
    ruleset_file.write_text(json.dumps(ruleset), encoding="utf-8")
    path = metadata_file(tmp_path, "Example.eti", VALID_ENTITY)

    # When
    result = run(capsys, "rules", "validate", str(path))
    text = tool_error(studio_library, VALID_ENTITY, "entity")

    # Then
    assert result == (1, "", "error: invalid Guidewire Studio ruleset version '../7.7.7'\n")
    assert text == "invalid Guidewire Studio ruleset version '../7.7.7'"


def test_an_unknown_kind_is_an_error_in_the_server(studio_library):
    assert tool_error(studio_library, VALID_TYPELIST, "view") == "unknown metadata kind 'view'; expected entity, typelist or pcf"


@pytest.mark.parametrize("failure", ["value", "os"])
def test_an_unreadable_pcf_schema_record_is_an_error_in_the_cli_and_the_server(pcf_library, tmp_path, capsys, monkeypatch, failure):
    # Given
    record = pcf_library.resolve() / "rules" / "pcf" / PCF_PRODUCT / "schema.json"
    if failure == "value":
        record.write_text("not json", encoding="utf-8")
        message = "Expecting value: line 1 column 1 (char 0)"
    else:
        read_text = Path.read_text

        def unreadable(path, *args, **kwargs):
            if path.name == "schema.json":
                raise PermissionError(13, "Permission denied", str(path))
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", unreadable)
        message = f"[Errno 13] Permission denied: {str(record)!r}"
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)

    # When
    result = run(capsys, "rules", "validate", str(path))
    text = tool_error(pcf_library, VALID_PCF, "pcf")

    # Then
    assert result == (1, "", f"error: {message}\n")
    assert text == message


def test_a_pcf_schema_that_cannot_be_read_is_an_error_in_the_cli_and_the_server(pcf_library, tmp_path, capsys, monkeypatch):
    # Given
    target = (pcf_library / "rules" / "pcf" / PCF_PRODUCT / "pcf.xsd").resolve()
    read_bytes = Path.read_bytes

    def unreadable(path):
        if path == target:
            raise PermissionError(13, "Permission denied", str(path))
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", unreadable)
    path = metadata_file(tmp_path, "ExamplePage.pcf", VALID_PCF)
    message = f"cannot compile the metadata schema pcf.xsd: [Errno 13] Permission denied: {str(target)!r}"

    # When
    result = run(capsys, "rules", "validate", str(path))
    text = tool_error(pcf_library, VALID_PCF, "pcf")

    # Then
    assert result == (1, "", f"error: {message}\n")
    assert text == message


def test_a_recorded_schema_is_found_whatever_the_case_of_its_file_name(schemas_dir):
    # Given
    recorded = recorded_in(schemas_dir, "datamodel.xsd")
    (schemas_dir / "datamodel.xsd").rename(schemas_dir / "DataModel.xsd")
    if not (schemas_dir / "datamodel.xsd").is_file():
        pytest.skip("case-sensitive file system")

    # When
    result = validate_metadata(schemas_dir, VALID_ENTITY, "entity", recorded={"DataModel.xsd": recorded["datamodel.xsd"]})

    # Then
    assert result == {"schema": "datamodel.xsd", "valid": True, "errors": []}


@pytest.mark.parametrize("name, kind, content", [("datamodel.xsd", "entity", VALID_ENTITY), ("typecode.xsd", "typelist", VALID_TYPELIST)])
def test_a_recorded_schema_renamed_only_in_case_is_still_the_recorded_file(schemas_dir, name, kind, content):
    # Given
    recorded = recorded_in(schemas_dir)
    (schemas_dir / name).rename(schemas_dir / name.upper())
    if not (schemas_dir / name).is_file():
        pytest.skip("case-sensitive file system")

    # When
    result = validate_metadata(schemas_dir, content, kind, recorded=recorded)

    # Then
    assert result == {"schema": METADATA_SCHEMAS[kind], "valid": True, "errors": []}


def test_a_recorded_name_linked_to_unrecorded_content_is_refused(schemas_dir):
    # Given
    recorded = recorded_in(schemas_dir)
    target = schemas_dir / "OTHER.XSD"
    target.write_text(OUTSIDE_XSD, encoding="utf-8")
    (schemas_dir / "typecode.xsd").unlink()
    try:
        (schemas_dir / "typecode.xsd").symlink_to(target)
    except OSError:
        pytest.skip("symbolic links are not available")

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded)

    # Then
    assert str(raised.value).endswith("/typecode.xsd, not recorded in the imported ruleset")
    assert "OUTSIDE-ONLY-VALUE" not in str(raised.value)


def test_an_unreadable_included_schema_is_never_opened_by_the_parser(schemas_dir, monkeypatch):
    # Given
    from lxml import etree

    recorded = recorded_in(schemas_dir)
    dependency = (schemas_dir / "typecode.xsd").resolve()
    dependency.write_text(OUTSIDE_XSD, encoding="utf-8")
    read_bytes = Path.read_bytes
    opened = []

    def unreadable(path):
        if path == dependency:
            raise OSError("unreadable")
        return read_bytes(path)

    class Spy(etree.Resolver):
        def resolve_filename(self, filename, context):
            opened.append(filename)
            return self.resolve_string(b"", context)

    monkeypatch.setattr(Path, "read_bytes", unreadable)
    monkeypatch.setattr(etree, "Resolver", Spy)

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_TYPELIST, "typelist", recorded=recorded)

    # Then
    message = str(raised.value)
    assert message.startswith("cannot compile the metadata schema typelists.xsd: Failed to locate a schema at location '")
    assert message.endswith("/typecode.xsd'")
    assert opened == []


@pytest.mark.parametrize("pinned", [False, True])
def test_an_unreadable_schema_is_a_compile_error_not_a_missing_schema(schemas_dir, monkeypatch, pinned):
    # Given
    recorded = recorded_in(schemas_dir) if pinned else None
    target = (schemas_dir / "datamodel.xsd").resolve()
    read_bytes = Path.read_bytes

    def unreadable(path):
        if path == target:
            raise PermissionError(13, "Permission denied", str(path))
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", unreadable)

    # When
    with pytest.raises(RulesError) as raised:
        validate_metadata(schemas_dir, VALID_ENTITY, "entity", recorded=recorded)

    # Then
    assert not isinstance(raised.value, metadata_module.MissingSchemaError)
    assert str(raised.value) == f"cannot compile the metadata schema datamodel.xsd: [Errno 13] Permission denied: {str(target)!r}"
