"""`gwdocs rules import <dir>` over a synthetic Guidewire Studio plugins directory.

Every name, message and description here is invented: the repository holds no Guidewire data.
"""

import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from test_rules_import import class_file, plugin_zip

from gwdocs import cli
from gwdocs.rules import current_ruleset, import_studio, list_pcf_schemas, list_rulesets

VERSION = "7.7.7"

EXTRAS_XML = f"""\
<idea-plugin>
  <name>Example Inspections</name>
  <version>{VERSION}</version>
  <id>com.example.studio-inspections</id>
  <extensions defaultExtensionNs="com.intellij">
    <localInspection implementationClass="com.example.inspections.language.UseOfNewDateInspection" language="Gosu"
                     bundle="com.ex.ExtrasBundle" groupKey="general.group.name" key="svc.gosu.newdate"
                     enabledByDefault="true" level="WARNING" />
    <localInspection implementationClass="com.example.style.RedundantSemicolonInspection" language="Gosu"
                     bundle="com.ex.ExtrasBundle" groupKey="style.group.name" key="layout.name.semicolon"
                     shortName="SemiColonCheck" enabledByDefault="false" level="INFO" />
    <localInspection implementationClass="com.example.inspections.query.QueryWithIntersectInspection" language="Gosu"
                     bundle="com.ex.ExtrasBundle" groupKey="general.group.name" key="svc.gosu.query.intersect"
                     enabledByDefault="true" level="WARNING" />
  </extensions>
</idea-plugin>
"""

EXTRAS_BUNDLE = """\
general.group.name=Example general
style.group.name=Example style
svc.gosu.newdate=XT-026\\: Example use of new Date
svc.gosu.newdate.error=Use the example date utility
svc.gosu.newdate.quickfix=Replace with the utility
svc.gosu.newdateother=Unrelated
layout.name.semicolon=Example semicolon
svc.gosu.query.intersect=XT-030\\: Example intersect
svc.gosu.query.intersect.error=Call to <code>#ref</code> is slow
"""

GOSU_XML = f"""\
<idea-plugin>
  <name>Example Gosu</name>
  <version>{VERSION}</version>
  <extensions defaultExtensionNs="com.intellij">
    <localInspection language="Gosu" shortName="GosuRedundantExplicitType" bundle="ex.gosu.messages.InspectionBundle"
                     key="redundant.variable.type" groupKey="group.general" enabledByDefault="true" level="WARNING"
                     implementationClass="ex.gosu.RedundantVariableTypeInspection"/>
  </extensions>
</idea-plugin>
"""

GOSU_BUNDLE = """\
group.general=Example Gosu general
redundant.variable.type=GS-002\\: The example type can be omitted
"""

LIVE_TEMPLATES = """\
<templateSet group="Gosu">
  <template name="exif" value="if ($VAR$ == null) {&#10;  $END$&#10;}" description="Example if null" toReformat="true">
    <variable name="VAR" expression="" defaultValue="var" alwaysStopAt="true" />
    <context><option name="GOSU_STATEMENT" value="true" /></context>
  </template>
</templateSet>
"""

CODE_STYLE = """\
<component name="ProjectCodeStyleConfiguration">
  <code_scheme name="Project" version="173">
    <JavaCodeStyleSettings>
      <option name="FIELD_NAME_PREFIX" value="_" />
      <option name="IMPORT_LAYOUT_TABLE">
        <value>
          <package name="com.example" withSubpackages="true" static="false" />
          <emptyLine />
          <package name="" withSubpackages="true" static="true" />
        </value>
      </option>
    </JavaCodeStyleSettings>
    <gosu-code-style-settings>
      <option name="CLASS_COUNT_TO_USE_IMPORT_ON_DEMAND" value="1000" />
      <option name="IMPORT_LAYOUT_TABLE">
        <value>
          <package name="com.example" withSubpackages="true" static="false" />
          <package name="" withSubpackages="true" static="false" />
        </value>
      </option>
    </gosu-code-style-settings>
    <codeStyleSettings language="JAVA">
      <option name="IF_BRACE_FORCE" value="3" />
      <indentOptions>
        <option name="INDENT_SIZE" value="2" />
      </indentOptions>
    </codeStyleSettings>
    <codeStyleSettings language="XML">
      <option name="IGNORED" value="1" />
    </codeStyleSettings>
  </code_scheme>
</component>
"""

GOSU_ERRORS_ENTRY = "gw/gosu/ij/messages/GosuErrorMessages.properties"
GOSU_ERRORS = """\
# Example compiler messages
! another comment line
MSG_EX_UNKNOWN_SYMBOL = Example symbol {0} is not known
MSG_EX_ARGUMENTS=Expected {0} example arguments but found {1}
MSG_EX_QUOTED=Cannot use ''{0}'' as an example \\
  value
"""

ENHANCEMENT_TEMPLATE = "enhancement ${NAME} : ${ENHANCED_CLASS} {\n\n}\n"
SPACING_SAMPLE = "class Example {\n  var _x : int\n}\n"

METADATA = "com/guidewire/studio/metadata"
ENTITY_XSD = """\
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
  <xs:element name="entity">
    <xs:complexType>
      <xs:sequence>
        <xs:element name="column" minOccurs="0" maxOccurs="unbounded">
          <xs:complexType><xs:attribute name="name" type="xs:string" use="required"/></xs:complexType>
        </xs:element>
      </xs:sequence>
      <xs:attribute name="name" type="xs:string" use="required"/>
    </xs:complexType>
  </xs:element>
</xs:schema>
"""
TYPELIST_XSD = """\
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
  <xs:include schemaLocation="typecode.xsd"/>
  <xs:element name="typelist">
    <xs:complexType>
      <xs:sequence><xs:element ref="typecode" minOccurs="0" maxOccurs="unbounded"/></xs:sequence>
      <xs:attribute name="name" type="xs:string" use="required"/>
    </xs:complexType>
  </xs:element>
</xs:schema>
"""
TYPECODE_XSD = """\
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
  <xs:element name="typecode">
    <xs:complexType><xs:attribute name="code" type="xs:string" use="required"/></xs:complexType>
  </xs:element>
</xs:schema>
"""
SCHEMAS = {"datamodel.xsd": ENTITY_XSD, "typelists.xsd": TYPELIST_XSD, "typecode.xsd": TYPECODE_XSD}
STRAY_SCHEMAS = {f"{METADATA}/readme.txt": "not a schema", f"{METADATA}/nested/deep.xsd": "<xs:schema/>", "com/guidewire/studio/other/stray.xsd": "<xs:schema/>"}


def jar(entries: dict[str, bytes | str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(zipfile.ZipInfo(name), data)
    return buffer.getvalue()


def studio_dir(root: Path, *, omit: tuple[str, ...] = (), gosu_errors: str | None = GOSU_ERRORS_ENTRY, schemas: dict[str, str] | None = SCHEMAS) -> Path:
    """An application directory with `studio/plugins/...`; `omit` drops plugin directories, `gosu_errors` is the
    entry of the compiler messages in the OS Gosu resources jar (None: no such file) and `schemas` the metadata
    schemas of the Guidewire Studio resources jar by file name (None: none, only stray files)."""
    plugins = root / "studio" / "plugins"
    messages = {gosu_errors: GOSU_ERRORS} if gosu_errors else {}
    metadata = {f"{METADATA}/{name}": text for name, text in (schemas or {}).items()}
    files = {
        f"ij-studio-extras/lib/ij-studio-extras-{VERSION}.jar": jar(
            {
                "META-INF/plugin.xml": EXTRAS_XML,
                "com/ex/ExtrasBundle.properties": EXTRAS_BUNDLE,
                "com/ex/ExtrasBundle_ja.properties": "svc.gosu.newdate=other language\n",
                "inspectionDescriptions/UseOfNewDate.html": "<html><body>Reports <code>new Date()</code>.</body></html>",
                "inspectionDescriptions/SemiColonCheck.html": "<html><body>Reports a semicolon.</body></html>",
                "com/example/ExtrasInspectionID.class": class_file(
                    [
                        "UseOfNewDateInspection",
                        "XT-026",
                        "RedundantSemicolonInspection",
                        "XT-009",
                        "QueryWithIntersectInspection",
                        "XT-030",
                    ]
                ),
                "com/example/inspections/language/UseOfNewDateInspection$1.class": class_file(["java.util.Date", "Replace it"]),
                "com/example/inspections/query/QueryWithIntersectInspection.class": class_file(
                    [
                        "gw.api.database.IQuery",
                        "intersect",
                        "svc.gosu.query.intersect.error",
                    ]
                ),
            }
        ),
        f"ij-gosu/lib/ij-gosu-{VERSION}.jar": jar({"META-INF/plugin.xml": GOSU_XML, "liveTemplates/Gosu.xml": LIVE_TEMPLATES}),
        f"ij-gosu/lib/gosu-resources-{VERSION}.jar": jar(
            {
                "ex/gosu/messages/InspectionBundle.properties": GOSU_BUNDLE,
                "inspectionDescriptions/GosuRedundantExplicitType.html": "<html><body>Reports a redundant type.</body></html>",
                "fileTemplates/internal/GosuEnhancement.gsx.ft": ENHANCEMENT_TEMPLATE,
                "gw/gosu/ij/psi/formatter/samples/SpacingSample.txt": SPACING_SAMPLE,
                **messages,
                "gw/gosu/ij/messages/GosuErrorMessages_xx.properties": "MSG_EX_UNKNOWN_SYMBOL=other language {0}\nMSG_EX_ONLY_XX=other\n",
            }
        ),
        f"ij-studio/lib/ij-studio-{VERSION}.jar": jar({"META-INF/plugin.xml": f"<idea-plugin><name>Example Studio</name><version>{VERSION}</version></idea-plugin>"}),
        "ij-studio/lib/studio-resources.jar": jar({**metadata, **STRAY_SCHEMAS}),
        "gradle-plugins/ij-studio-gradle-plugins.jar": jar({"idea/codeStyles/Project.xml": CODE_STYLE}),
    }
    for name, data in files.items():
        if name.split("/")[0] in omit:
            continue
        path = plugins / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


@pytest.fixture
def library(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "library"
    monkeypatch.setenv("GWDOCS_HOME", str(root))
    monkeypatch.setenv("GWDOCS_INDEX", str(tmp_path / "index.sqlite"))
    return root


def run(capsys, *argv) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def tree(root: Path) -> list[str] | None:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) if root.exists() else None


def rule_of(ruleset: dict, rule_id: str) -> dict:
    return next(rule for rule in ruleset["rules"] if rule["id"] == rule_id)


def test_import_builds_the_studio_ruleset_from_the_application_directory(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app")

    code, out, err = run(capsys, "rules", "import", str(app))

    assert (code, err) == (0, "")
    assert out == f"studio/{VERSION}  imported  rules=4 reference_rules=0 internal_api=0 warnings=0\n"
    assert tree(library / "rules") == [
        "studio",
        f"studio/{VERSION}",
        f"studio/{VERSION}/ruleset.json",
        f"studio/{VERSION}/schemas",
        f"studio/{VERSION}/schemas/datamodel.xsd",
        f"studio/{VERSION}/schemas/typecode.xsd",
        f"studio/{VERSION}/schemas/typelists.xsd",
    ]
    ruleset = json.loads((library / "rules" / "studio" / VERSION / "ruleset.json").read_text(encoding="utf-8"))
    assert (ruleset["language"], ruleset["plugin_id"], ruleset["version"], ruleset["warnings"]) == ("studio", "guidewire-studio", VERSION, [])
    assert sorted(ruleset["sources"]) == [
        "gradle-plugins/ij-studio-gradle-plugins.jar",
        f"ij-gosu/lib/gosu-resources-{VERSION}.jar",
        f"ij-gosu/lib/ij-gosu-{VERSION}.jar",
        f"ij-studio-extras/lib/ij-studio-extras-{VERSION}.jar",
        f"ij-studio/lib/ij-studio-{VERSION}.jar",
        "ij-studio/lib/studio-resources.jar",
    ]
    assert all(len(digest) == 64 for digest in ruleset["sources"].values()) and len(ruleset["source_sha256"]) == 64
    assert [rule["id"] for rule in ruleset["rules"]] == ["XT-026", "XT-009", "XT-030", "GS-002"]
    assert rule_of(ruleset, "XT-026") == {
        "id": "XT-026",
        "short_name": "UseOfNewDate",
        "title": "Example use of new Date",
        "plugin": "Example Inspections",
        "group": "Example general",
        "language": "Gosu",
        "level": "WARNING",
        "enabled_by_default": True,
        "description": "Reports new Date().",
        "message": "Use the example date utility",
        "messages": {"error": "Use the example date utility", "quickfix": "Replace with the utility"},
        "standard": None,
        "applies_to": [],
        "check": "new_date",
        "patterns": {"classes": ["java.util.Date"]},
    }


def test_a_rule_without_an_id_in_its_title_takes_it_from_the_id_class(library, tmp_path):
    ruleset = import_studio(studio_dir(tmp_path / "app"), library)["ruleset"]

    rule = rule_of(ruleset, "XT-009")
    assert (rule["short_name"], rule["title"], rule["group"], rule["level"], rule["enabled_by_default"]) == ("SemiColonCheck", "Example semicolon", "Example style", "INFO", False)
    assert (rule["description"], rule["message"], rule["messages"], rule["check"], rule["patterns"]) == ("Reports a semicolon.", None, {}, "redundant_semicolon", {})


STYLE_INSPECTIONS = """\
    <localInspection implementationClass="com.example.layout.LineLengthInspection" language="Gosu"
                     displayName="Example line length" shortName="LineLength" enabledByDefault="false" level="INFO" />
    <localInspection implementationClass="com.example.naming.PrivateVarNameFormatInspection" language="Gosu"
                     displayName="Example private var" enabledByDefault="false" level="INFO" />
  </extensions>
"""


def test_the_style_inspections_map_to_their_text_checks_by_implementation_class(library, tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "EXTRAS_XML", EXTRAS_XML.replace("  </extensions>\n", STYLE_INSPECTIONS))

    ruleset = import_studio(studio_dir(tmp_path / "app"), library)["ruleset"]

    checks = {rule["short_name"]: (rule["title"], rule["check"], rule["patterns"]) for rule in ruleset["rules"]}
    assert checks["SemiColonCheck"] == ("Example semicolon", "redundant_semicolon", {})
    assert checks["LineLength"] == ("Example line length", "line_length", {})
    assert checks["PrivateVarNameFormat"] == ("Example private var", "private_var_name", {})


def test_patterns_keep_qualified_names_and_method_names_but_never_bundle_keys(library, tmp_path):
    ruleset = import_studio(studio_dir(tmp_path / "app"), library)["ruleset"]

    rule = rule_of(ruleset, "XT-030")
    assert (rule["check"], rule["patterns"]) == ("query_intersect", {"classes": ["gw.api.database.IQuery"], "methods": ["intersect"]})
    assert rule["message"] == "Call to #ref is slow"


def test_a_rule_of_another_plugin_reads_its_own_bundle_and_description(library, tmp_path):
    ruleset = import_studio(studio_dir(tmp_path / "app"), library)["ruleset"]

    rule = rule_of(ruleset, "GS-002")
    assert (rule["short_name"], rule["title"], rule["plugin"], rule["group"], rule["description"]) == (
        "GosuRedundantExplicitType",
        "The example type can be omitted",
        "Example Gosu",
        "Example Gosu general",
        "Reports a redundant type.",
    )


def test_conventions_hold_code_style_live_templates_file_templates_and_samples(library, tmp_path):
    ruleset = import_studio(studio_dir(tmp_path / "app"), library)["ruleset"]

    assert ruleset["conventions"] == {
        "code_style": {
            "gosu": {
                "options": {"CLASS_COUNT_TO_USE_IMPORT_ON_DEMAND": "1000"},
                "import_layout": ["com.example.*", "*"],
            },
            "java": {
                "options": {"FIELD_NAME_PREFIX": "_", "IF_BRACE_FORCE": "3"},
                "indent": {"INDENT_SIZE": "2"},
                "import_layout": ["com.example.*", "", "static *"],
            },
        },
        "live_templates": [
            {"name": "exif", "description": "Example if null", "text": "if ($VAR$ == null) {\n  $END$\n}", "variables": ["VAR"]},
        ],
        "file_templates": {"GosuEnhancement.gsx": ENHANCEMENT_TEMPLATE},
        "formatter_samples": {"SpacingSample": SPACING_SAMPLE},
    }


@pytest.mark.parametrize("inner", ["studio", "studio/plugins"])
def test_the_studio_and_plugins_directories_are_accepted_too(library, tmp_path, capsys, inner):
    app = studio_dir(tmp_path / "app")

    code, out, err = run(capsys, "rules", "import", str(app / inner))

    assert (code, err) == (0, "") and out.startswith(f"studio/{VERSION}  imported  rules=4 ")


def test_missing_optional_plugins_are_warnings(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app", omit=("ij-gosu", "gradle-plugins"))

    code, out, err = run(capsys, "rules", "import", str(app))

    assert code == 0 and out == f"studio/{VERSION}  imported  rules=3 reference_rules=0 internal_api=0 warnings=2\n"
    assert err == "warning: plugin ij-gosu not found\nwarning: code style (gradle-plugins/ij-studio-gradle-plugins.jar) not found\n"
    conventions = current_ruleset(library, "studio")["conventions"]
    assert conventions == {"code_style": {}, "live_templates": [], "file_templates": {}, "formatter_samples": {}}


def test_a_directory_without_the_inspections_plugin_is_rejected_and_writes_nothing(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app", omit=("ij-studio-extras",))

    code, out, err = run(capsys, "rules", "import", str(app))

    assert (code, out) == (1, "")
    assert err == f"error: {app}: not a Guidewire Studio directory (no plugins/ij-studio-extras/lib/*.jar with a plugin.xml)\n"
    assert tree(library) is None


def test_reimporting_the_same_directory_replaces_the_version_and_keeps_its_import_time(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app")
    assert run(capsys, "rules", "import", str(app))[0] == 0
    first = current_ruleset(library, "studio")["imported_at"]

    code, out, err = run(capsys, "rules", "import", str(app))

    assert (code, err) == (0, "") and out.startswith(f"studio/{VERSION}  reimported  ")
    assert current_ruleset(library, "studio")["imported_at"] == first


def test_rules_list_shows_the_studio_ruleset_beside_the_cloud_assurance_one(library, tmp_path, capsys):
    run(capsys, "rules", "import", str(plugin_zip(tmp_path / "zip", "9.9.9")))
    run(capsys, "rules", "import", str(studio_dir(tmp_path / "app")))

    code, out, err = run(capsys, "rules", "list")

    lines = out.splitlines()
    assert (code, err) == (0, "") and len(lines) == 3
    assert lines[1].split()[:3] == ["java", "9.9.9", "current"] and lines[1].split()[4:] == ["7", "2", "8", "0"]
    assert lines[2].split()[:3] == ["studio", VERSION, "current"] and lines[2].split()[4:] == ["4", "0", "0", "0"]


EXPECTED_GOSU_ERRORS = {
    "MSG_EX_UNKNOWN_SYMBOL": "Example symbol {0} is not known",
    "MSG_EX_ARGUMENTS": "Expected {0} example arguments but found {1}",
    "MSG_EX_QUOTED": "Cannot use ''{0}'' as an example value",
}


@pytest.mark.parametrize("entry", [GOSU_ERRORS_ENTRY, "elsewhere/GosuErrorMessages.properties"])
def test_the_gosu_compiler_messages_of_the_default_locale_are_imported(library, tmp_path, entry):
    ruleset = import_studio(studio_dir(tmp_path / "app", gosu_errors=entry), library)["ruleset"]

    assert ruleset["warnings"] == []
    assert ruleset["gosu_errors"] == EXPECTED_GOSU_ERRORS
    assert list(ruleset["gosu_errors"]) == list(EXPECTED_GOSU_ERRORS)
    assert current_ruleset(library, "studio")["gosu_errors"] == EXPECTED_GOSU_ERRORS


def test_missing_gosu_compiler_messages_are_a_warning_and_an_empty_map(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app", gosu_errors=None)

    code, out, err = run(capsys, "rules", "import", str(app))

    assert code == 0 and out == f"studio/{VERSION}  imported  rules=4 reference_rules=0 internal_api=0 warnings=1\n"
    assert err == "warning: Gosu compiler messages (GosuErrorMessages.properties) not found\n"
    ruleset = current_ruleset(library, "studio")
    assert ruleset["gosu_errors"] == {}
    assert ruleset["warnings"] == ["Gosu compiler messages (GosuErrorMessages.properties) not found"]


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_metadata_schemas_of_the_studio_plugin_are_copied_beside_the_ruleset(library, tmp_path):
    ruleset = import_studio(studio_dir(tmp_path / "app"), library)["ruleset"]

    schemas = library / "rules" / "studio" / VERSION / "schemas"
    assert ruleset["warnings"] == []
    assert ruleset["schemas"] == {name: sha256(SCHEMAS[name]) for name in ("datamodel.xsd", "typecode.xsd", "typelists.xsd")}
    assert list(ruleset["schemas"]) == ["datamodel.xsd", "typecode.xsd", "typelists.xsd"]
    assert current_ruleset(library, "studio")["schemas"] == ruleset["schemas"]
    assert tree(schemas) == ["datamodel.xsd", "typecode.xsd", "typelists.xsd"]
    assert all((schemas / name).read_bytes() == text.encode("utf-8") for name, text in SCHEMAS.items())


def test_the_schemas_take_part_in_the_source_digest_only_through_the_jars(library, tmp_path):
    first = import_studio(studio_dir(tmp_path / "one"), library)["ruleset"]
    second = import_studio(studio_dir(tmp_path / "two", schemas={"datamodel.xsd": ENTITY_XSD}), library)["ruleset"]

    for ruleset in (first, second):
        listed = "\n".join(f"{name}:{digest}" for name, digest in sorted(ruleset["sources"].items()))
        assert ruleset["source_sha256"] == hashlib.sha256(listed.encode("utf-8")).hexdigest()
    assert first["source_sha256"] != second["source_sha256"]
    changed = [name for name in first["sources"] if first["sources"][name] != second["sources"][name]]
    assert changed == ["ij-studio/lib/studio-resources.jar"]


def test_reimporting_replaces_the_schemas_directory(library, tmp_path, capsys):
    assert run(capsys, "rules", "import", str(studio_dir(tmp_path / "one")))[0] == 0

    code, out, err = run(capsys, "rules", "import", str(studio_dir(tmp_path / "two", schemas={"datamodel.xsd": ENTITY_XSD})))

    assert (code, err) == (0, "") and out.startswith(f"studio/{VERSION}  reimported  ")
    assert tree(library / "rules") == [
        "studio",
        f"studio/{VERSION}",
        f"studio/{VERSION}/ruleset.json",
        f"studio/{VERSION}/schemas",
        f"studio/{VERSION}/schemas/datamodel.xsd",
    ]
    assert current_ruleset(library, "studio")["schemas"] == {"datamodel.xsd": sha256(ENTITY_XSD)}


def test_missing_metadata_schemas_are_a_warning_and_an_empty_map(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app", schemas=None)

    code, out, err = run(capsys, "rules", "import", str(app))

    assert code == 0 and out == f"studio/{VERSION}  imported  rules=4 reference_rules=0 internal_api=0 warnings=1\n"
    assert err == "warning: metadata schemas (com/guidewire/studio/metadata/*.xsd) not found\n"
    ruleset = current_ruleset(library, "studio")
    assert ruleset["schemas"] == {}
    assert ruleset["warnings"] == ["metadata schemas (com/guidewire/studio/metadata/*.xsd) not found"]
    assert tree(library / "rules") == ["studio", f"studio/{VERSION}", f"studio/{VERSION}/ruleset.json"]


def test_a_missing_studio_plugin_is_only_the_plugin_warning(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app", omit=("ij-studio",))

    code, out, err = run(capsys, "rules", "import", str(app))

    assert code == 0 and out == f"studio/{VERSION}  imported  rules=4 reference_rules=0 internal_api=0 warnings=1\n"
    assert err == "warning: plugin ij-studio not found\n"
    assert current_ruleset(library, "studio")["schemas"] == {}
    assert tree(library / "rules") == ["studio", f"studio/{VERSION}", f"studio/{VERSION}/ruleset.json"]


def test_rules_import_help_names_both_sources(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "import", "--help"])

    out = " ".join(capsys.readouterr().out.split())
    assert exit_info.value.code == 0
    assert "Cloud Assurances plugin zip" in out and "Guidewire Studio directory" in out


def test_a_metadata_schema_with_an_unusable_file_name_is_a_warning(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app", schemas={**SCHEMAS, "common types.xsd": ENTITY_XSD})

    code, out, err = run(capsys, "rules", "import", str(app))

    assert code == 0 and out.endswith(" warnings=1\n")
    assert err == "warning: metadata schema 'common types.xsd' skipped: unsupported file name\n"
    assert sorted(current_ruleset(library, "studio")["schemas"]) == sorted(SCHEMAS)


# --- PCF schema per product ----------------------------------------------------------------------

PCF_PRODUCT, PCF_CODE, APP_VERSION = "ExampleCenter", "ex", "1.2.3.4"
PCF_XSD = """\
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
  <xs:element name="PCF">
    <xs:complexType>
      <xs:sequence>
        <xs:element name="Page" minOccurs="0" maxOccurs="unbounded">
          <xs:complexType><xs:attribute name="id" type="xs:string" use="required"/></xs:complexType>
        </xs:element>
      </xs:sequence>
    </xs:complexType>
  </xs:element>
</xs:schema>
"""
OTHER_PCF_XSD = PCF_XSD.replace('name="Page"', 'name="Popup"')
PCF_LINE = f"pcf/{PCF_PRODUCT}  imported  schema=pcf.xsd\n"
STUDIO_LINE = f"studio/{VERSION}  imported  rules=4 reference_rules=0 internal_api=0 warnings=0\n"
PCF_NOT_STORED = "warning: PCF schema modules/pcf.xsd not stored: no valid product.name in modules/configuration/product.properties\n"
DEFAULT = object()


def pcf_app(
    root: Path, *, product: str = PCF_PRODUCT, code: str = PCF_CODE, app_version: str | None = APP_VERSION, xsd: str | None = PCF_XSD, properties=DEFAULT, **studio
) -> Path:
    """An application directory with Studio plugins, `modules/pcf.xsd` (None: none), the product of
    `modules/configuration/product.properties` (`properties` replaces its whole text; None: no file) and the
    `project-version` of `project-version.properties` (None: no file)."""
    studio_dir(root, **studio)
    configuration = root / "modules" / "configuration"
    configuration.mkdir(parents=True, exist_ok=True)
    if xsd is not None:
        (root / "modules" / "pcf.xsd").write_bytes(xsd.encode("utf-8"))
    if properties is DEFAULT:
        properties = f"# Example\nproduct.name={product}\nproduct.code={code}\nproduct.majorversion=1\n"
    if properties is not None:
        (configuration / "product.properties").write_bytes(properties.encode("utf-8"))
    if app_version is not None:
        (root / "project-version.properties").write_bytes(f"commit=abc\nproject-version={app_version}\nother=1\n".encode())
    return root


def pcf_dir(library: Path, product: str = PCF_PRODUCT) -> Path:
    return library / "rules" / "pcf" / product


def test_importing_an_application_directory_stores_its_pcf_schema_per_product(library, tmp_path, capsys):
    app = pcf_app(tmp_path / "app")

    code, out, err = run(capsys, "rules", "import", str(app))

    assert (code, err) == (0, "")
    assert out == STUDIO_LINE + PCF_LINE
    assert tree(library / "rules" / "pcf") == ["ExampleCenter", "ExampleCenter/pcf.xsd", "ExampleCenter/schema.json"]
    assert (pcf_dir(library) / "pcf.xsd").read_bytes() == PCF_XSD.encode("utf-8")
    schema = json.loads((pcf_dir(library) / "schema.json").read_text(encoding="utf-8"))
    assert set(schema) == {"schema", "product", "product_code", "app_version", "sha256", "imported_at"}
    assert (schema["schema"], schema["product"], schema["product_code"], schema["app_version"], schema["sha256"]) == (1, PCF_PRODUCT, PCF_CODE, APP_VERSION, sha256(PCF_XSD))
    assert schema["imported_at"]
    assert tree(library / "rules" / "studio") == [
        VERSION,
        f"{VERSION}/ruleset.json",
        f"{VERSION}/schemas",
        f"{VERSION}/schemas/datamodel.xsd",
        f"{VERSION}/schemas/typecode.xsd",
        f"{VERSION}/schemas/typelists.xsd",
    ]


def test_reimporting_an_application_replaces_its_pcf_schema_and_keeps_the_time_while_unchanged(library, tmp_path, capsys):
    app = pcf_app(tmp_path / "app")
    import_studio(app, library, now="2001-01-01T00:00:00+00:00")

    code, out, err = run(capsys, "rules", "import", str(app))

    assert (code, err) == (0, "") and out.endswith(f"pcf/{PCF_PRODUCT}  reimported  schema=pcf.xsd\n")
    assert json.loads((pcf_dir(library) / "schema.json").read_text(encoding="utf-8"))["imported_at"] == "2001-01-01T00:00:00+00:00"
    changed = pcf_app(tmp_path / "changed", xsd=OTHER_PCF_XSD, app_version="1.2.3.5")
    result = import_studio(changed, library, now="2002-02-02T00:00:00+00:00")
    assert (result["pcf"]["status"], result["pcf_warnings"]) == ("reimported", [])
    schema = json.loads((pcf_dir(library) / "schema.json").read_text(encoding="utf-8"))
    assert (schema["imported_at"], schema["app_version"], schema["sha256"]) == ("2002-02-02T00:00:00+00:00", "1.2.3.5", sha256(OTHER_PCF_XSD))
    assert (pcf_dir(library) / "pcf.xsd").read_bytes() == OTHER_PCF_XSD.encode("utf-8")
    assert tree(library / "rules" / "pcf") == ["ExampleCenter", "ExampleCenter/pcf.xsd", "ExampleCenter/schema.json"]


def test_each_application_keeps_its_own_pcf_schema(library, tmp_path, capsys):
    run(capsys, "rules", "import", str(pcf_app(tmp_path / "one")))

    code, out, err = run(capsys, "rules", "import", str(pcf_app(tmp_path / "two", product="OtherCenter", code="ot", xsd=OTHER_PCF_XSD)))

    assert (code, err) == (0, "")
    assert out == f"studio/{VERSION}  reimported  rules=4 reference_rules=0 internal_api=0 warnings=0\npcf/OtherCenter  imported  schema=pcf.xsd\n"
    assert tree(library / "rules" / "pcf") == [
        "ExampleCenter",
        "ExampleCenter/pcf.xsd",
        "ExampleCenter/schema.json",
        "OtherCenter",
        "OtherCenter/pcf.xsd",
        "OtherCenter/schema.json",
    ]
    assert (pcf_dir(library, "ExampleCenter") / "pcf.xsd").read_bytes() == PCF_XSD.encode("utf-8")
    assert (pcf_dir(library, "OtherCenter") / "pcf.xsd").read_bytes() == OTHER_PCF_XSD.encode("utf-8")
    assert [(item["product"], item["product_code"]) for item in list_pcf_schemas(library)] == [("ExampleCenter", "ex"), ("OtherCenter", "ot")]


@pytest.mark.parametrize("inner", ["studio", "studio/plugins"])
def test_the_studio_and_plugins_directories_import_no_pcf_schema(library, tmp_path, capsys, inner):
    app = pcf_app(tmp_path / "app")

    assert run(capsys, "rules", "import", str(app / inner)) == (0, STUDIO_LINE, "")
    assert not (library / "rules" / "pcf").exists()


def test_an_application_without_pcf_xsd_imports_as_before(library, tmp_path, capsys):
    plain = run(capsys, "rules", "import", str(studio_dir(tmp_path / "plain")))
    plain_tree = tree(library)
    with_product = run(capsys, "rules", "import", str(pcf_app(tmp_path / "app", xsd=None)))

    assert plain == (0, STUDIO_LINE, "")
    assert with_product == (0, STUDIO_LINE.replace("  imported  ", "  reimported  "), "")
    assert tree(library) == plain_tree and not (library / "rules" / "pcf").exists()


@pytest.mark.parametrize(
    "properties",
    [
        None,
        "product.code=ex\n",
        "product.name=\n",
        "product.name=Example Center\n",
        "product.name=../Escape\n",
        "product.name=a/b\n",
        "product.name=a\\\\b\n",
        "product.name=..\n",
        "product.name=Café\n",
    ],
)
def test_a_pcf_schema_without_a_usable_product_name_is_a_warning_and_not_stored(library, tmp_path, capsys, properties):
    app = pcf_app(tmp_path / "app", properties=properties)

    code, out, err = run(capsys, "rules", "import", str(app))

    assert (code, out, err) == (0, STUDIO_LINE, PCF_NOT_STORED)
    assert not (library / "rules" / "pcf").exists() and not (library / "Escape").exists()
    assert current_ruleset(library, "studio")["warnings"] == []


def test_a_pcf_schema_without_project_version_has_no_app_version(library, tmp_path, capsys):
    result = import_studio(pcf_app(tmp_path / "app", app_version=None), library)

    assert result["pcf"]["status"] == "imported" and result["pcf"]["path"] == pcf_dir(library).resolve()
    assert json.loads((pcf_dir(library) / "schema.json").read_text(encoding="utf-8"))["app_version"] is None


def test_a_directory_without_the_inspections_plugin_stores_no_pcf_schema(library, tmp_path, capsys):
    app = pcf_app(tmp_path / "app", omit=("ij-studio-extras",))

    code, out, err = run(capsys, "rules", "import", str(app))

    assert (code, out) == (1, "") and err.startswith(f"error: {app}: not a Guidewire Studio directory")
    assert tree(library) is None


def test_rules_list_shows_the_pcf_schemas_after_the_rulesets_and_json_is_unchanged(library, tmp_path, capsys):
    run(capsys, "rules", "import", str(plugin_zip(tmp_path / "zip", "9.9.9")))
    run(capsys, "rules", "import", str(studio_dir(tmp_path / "plain")))
    before_json = run(capsys, "rules", "list", "--json")
    before = run(capsys, "rules", "list")[1].splitlines()
    import_studio(pcf_app(tmp_path / "one"), library, now="2001-01-01T00:00:00+00:00")
    import_studio(pcf_app(tmp_path / "two", product="OtherCenter", code="ot", app_version=None), library, now="2002-02-02T00:00:00+00:00")

    code, out, err = run(capsys, "rules", "list")

    assert (code, err) == (0, "")
    assert out.splitlines() == before + [
        "PCF schemas:",
        "PRODUCT        CODE  APP_VERSION  IMPORTED",
        "ExampleCenter  ex    1.2.3.4      2001-01-01T00:00:00+00:00",
        "OtherCenter    ot    -            2002-02-02T00:00:00+00:00",
    ]
    assert run(capsys, "rules", "list", "--json") == before_json
    assert [item["language"] for item in list_rulesets(library)] == ["java", "studio"]
