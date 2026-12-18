"""`gwdocs rules import/list` and the `gwdocs.rules` importer over synthetic Cloud Assurances plugin zips.

Every name, message and description here is invented: the repository holds no Guidewire rule data.
"""

import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from gwdocs import cli
from gwdocs.rules import check_of, classify, current_ruleset, import_plugin, list_rulesets, read_class_strings

VERSION = "9.9.9"
JAR = f"lib/cloud-assurances-plugin-java-{VERSION}.jar"
BASE = "com/example/assurances"

INSPECTIONS = [
    ("JPD-001", "jpd001", f"{BASE.replace('/', '.')}.inspections.api.ExampleJdbcUsageInspection"),
    ("JPD-002", "jpd002", f"{BASE.replace('/', '.')}.inspections.api.ExampleFileSystemUsageInspection"),
    ("JPD-003", "jpd003", f"{BASE.replace('/', '.')}.inspections.api.ExampleKeyStoreUsageInspection"),
    ("JPD-004", "jpd004", f"{BASE.replace('/', '.')}.inspections.language.ExampleMultithreadingInspection"),
    ("JPD-005", "jpd005", f"{BASE.replace('/', '.')}.inspections.language.JavaGwLoggerInspection"),
    ("JPD-006", "jpd006", f"{BASE.replace('/', '.')}.inspections.disallowed.ExampleCryptographyUsageInspection"),
    ("JPD-007", "jpd007", f"{BASE.replace('/', '.')}.inspections.api.ExampleHiddenPackageMustFixInspection"),
]

CLASS_STRINGS = {
    "api/service/util/JDBCUsageValidator": ["com.example.jdbc.Driver", "com.example.sql.", "Direct database access is not allowed", "com.example.jdbc.Connection"],
    "api/service/util/FileSystemUsageValidator": [
        "com.example.io.Disk",
        "file",
        "com.example.io.Store",
        r"^(remove|rename)\w*$",
        "gw.example.util.Files",
        r"(?:copy|move)\w*",
        "stream",
        "com.example.io.Channel",
        r"open(Read|Write)\w*",
        "com.example.io.Pipe",
        "mkdir",
        "File access is checked",
    ],
    "api/service/util/KeyStoreUsageValidator": ["com.example.security.Vault", "com.example.keys."],
    "api/service/util/LocalEnvGuardValidator": [
        r"isLocalEnv\(\)",
        "||",
        r"!isLocalEnv\(\)",
        r"(isLocalHost|isLocalDev)\(\)",
        r"notLocal\w+",
        "guard",
        r"isProd\w*",
    ],
    "inspections/language/JavaMultithreadingInspection": ["com.example.thread.Worker", "com.example.thread.Task", "threads"],
    "inspections/language/JavaMultithreadingVisitor": ["parallel()", "jpd004.error", "Parallel streams are not allowed"],
    "inspections/language/JavaGwLoggerInspection": [
        "gw.example.logging.ExampleLogger",
        "com.guidewire.connect.example.ExampleGeneralLogger",
        "com.guidewire.example.OtherLogger",
        "org.example.log.Logger",
        "System.out.print",
        "printStackTrace",
        "jpd005.error",
        "Use an approved logger",
    ],
    "inspections/disallowed/JavaCryptographyUsageVisitor": ['("crypto:encrypt', "cpd090.fix.with.WARN", ".pgp(", "Encryption must use the platform"],
}

BUNDLE = """\
inspection.group=Example group
jpd001.name=Example JDBC usage
jpd001.error=JDBC is not allowed
jpd002.name=Example file system usage
jpd002.error=File system access is not allowed
jpd003.name=Example keystore usage
jpd003.error=Keystores are \\
    not allowed
jpd004.name=Example multithreading
jpd004.error=Threads are not allowed
jpd005.name=Example logger usage
jpd005.error=Use the approved logger
jpd006.name=Example cryptography usage
jpd006.error=Cryptography is not allowed
jpd007.name=Example internal API usage
jpd007.fix.with=Replace it with {1}
jpd007.remove=Remove the call
jpd007.no.fix=No replacement exists
jpd007.notexist=The member does not exist
cpd010.name=Example Gosu rule
cpd010.error=Example Gosu message
cpd010.fix=Example fix
jpd050.name=Caf\\u00e9 reference rule
"""

INTERNAL_API = """\
# internal API replacements
com.example.internal.Thing=com.example.api.Thing
com.example.internal.Thing.firstVersion=2020.1
com.example.internal.Util.compute()=none
com.example.internal.Danger=NONE:ERROR
com.example.internal.Old.call()=Remove
com.example.internal.Gone=remove:ERROR
com.example.internal.Strict=com.example.api.Strict:ERROR
com.example.internal.Lower=com.example.api.Lower:error
entity.ExampleEntity.Secret=Use ExampleEntity.Public
#above here are Guidewire internal packages
pipe.delimited.crypto.classes.1=com.example.crypto.Cipher|com.example.crypto.Key
pipe.delimited.crypto.classes.2=com.example.crypto.Signer| com.example.crypto.Cipher
pipe.delimited.crypto.package.1=com.example.crypto.spi|com.example.secure.
"""

SETTINGS = """\
pipe.delimited.mock.packages.1=com.example.mock|com.example.fake
pipe.delimited.mock.packages.2=com.example.stub| com.example.mock
pipe.delimited.mock.classes=com.example.MockThing
pipe.delimited.mock.annotations.1=com.example.MockMe
pipe.delimited.mock.disallowed.packages=com.example.realmock
pipe.delimited.mock.disallowed.classes=com.example.RealMock|com.example.OtherMock
restapihandler.disallowed.import=com.example.http.Raw|com.example.http.Client
valid.camel.logger=ExampleLogger
valid.camel.router.class=com.example.camel.ExampleRouter
"""

NAME_VALUE = INTERNAL_API + SETTINGS

JDBC_DESCRIPTION = (
    "<html><body><p>Follow standard <b>IS-EXM-0001</b>: never open database connections directly.</p>"
    "<ul><li>Use the data access API.</li><li>Ask &amp; review.</li></ul></body></html>"
)

PROFILE = """\
<profile version="1.0">
  <option name="myName" value="Example"/>
  <inspection_tool class="ExampleJdbcUsage" enabled="true" level="ERROR" enabled_by_default="true"/>
  <inspection_tool class="JavaGwLogger" enabled="true" level="WARNING" enabled_by_default="true"/>
  <inspection_tool class="ExampleKeyStoreUsage" enabled="true" level="ERROR" enabled_by_default="true"/>
</profile>
"""


def utf8_entry(text: str) -> bytes:
    data = text.encode("utf-8")
    return b"\x01" + len(data).to_bytes(2, "big") + data


def class_file(strings: list[str]) -> bytes:
    """A class file header and constant pool: String entries (some referencing later Utf8 entries) between
    other constants, including the two-slot Long and Double."""
    entries: list[bytes] = []
    slot = 1

    def add(data: bytes, width: int = 1) -> int:
        nonlocal slot
        entries.append(data)
        index, slot = slot, slot + width
        return index

    name = add(utf8_entry("com/example/Fabricated"))
    add(b"\x07" + name.to_bytes(2, "big"))
    add(b"\x03" + struct.pack(">i", 42))
    for position, text in enumerate(strings):
        if position == 1:
            add(b"\x05" + struct.pack(">q", 2**40), 2)
            add(b"\x06" + struct.pack(">d", 2.5), 2)
        if position == 2:
            # A String may reference a Utf8 entry that comes after it.
            add(b"\x08" + (slot + 1).to_bytes(2, "big"))
            add(utf8_entry(text))
            continue
        add(b"\x08" + add(utf8_entry(text)).to_bytes(2, "big"))
    add(b"\x0c" + name.to_bytes(2, "big") + name.to_bytes(2, "big"))
    header = b"\xca\xfe\xba\xbe" + (0).to_bytes(2, "big") + (65).to_bytes(2, "big") + slot.to_bytes(2, "big")
    return header + b"".join(entries) + b"\x00\x21" + b"\x00" * 10


def short_name(impl: str) -> str:
    return impl.rsplit(".", 1)[1].removesuffix("Inspection")


def plugin_xml() -> str:
    inspections = "".join(
        f'    <!-- {rule_id} -->\n    <localInspection implementationClass="{impl}" key="{key}.name" language="JAVA" '
        f'groupKey="inspection.group" bundle="{BASE.replace("/", ".")}.inspections.InspectionsBundle" enabledByDefault="true"/>\n'
        for rule_id, key, impl in INSPECTIONS
    )
    return (
        "<idea-plugin>\n  <id>com.example.assurances</id>\n  <version>PLACEHOLDER</version>\n"
        f'  <extensions defaultExtensionNs="com.intellij">\n{inspections}  </extensions>\n</idea-plugin>\n'
    )


def plugin_jar(omit: tuple[str, ...] = (), with_plugin_xml: bool = True, name_value: str = NAME_VALUE) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as jar:
        if with_plugin_xml:
            jar.writestr("META-INF/plugin.xml", plugin_xml())
        for _, _, impl in INSPECTIONS:
            name = short_name(impl)
            body = JDBC_DESCRIPTION if name == "ExampleJdbcUsage" else f"<html><body>Example description for {name}.</body></html>"
            jar.writestr(f"inspectionDescriptions/{name}.html", body)
        jar.writestr(f"{BASE}/inspections/InspectionsBundle.properties", BUNDLE)
        jar.writestr("nameValue/nameValue.properties", name_value)
        for path, strings in CLASS_STRINGS.items():
            if f"{path.rsplit('/', 1)[1]}.class" not in omit:
                jar.writestr(f"{BASE}/{path}.class", class_file(strings))
    return buffer.getvalue()


def plugin_zip(
    folder: Path,
    version: str = VERSION,
    *,
    omit: tuple[str, ...] = (),
    with_plugin_xml: bool = True,
    with_jar: bool = True,
    extra: dict[str, bytes] | None = None,
    marker: str = "",
    name_value: str = NAME_VALUE,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"CloudAssurancesPlugin-Java-{version}{marker}.zip"
    with zipfile.ZipFile(path, "w") as archive:
        if with_jar:
            archive.writestr(f"lib/cloud-assurances-plugin-java-{version}.jar", plugin_jar(omit, with_plugin_xml, name_value))
        archive.writestr("lib/other-library-1.0.jar", b"not used")
        archive.writestr("profiles/x.xml", PROFILE)
        if marker:
            archive.writestr("README.txt", marker)
        for name, data in (extra or {}).items():
            archive.writestr(zipfile.ZipInfo(name), data)
    return path


SUITE_STUDIO_VERSION = "8.8.8"
SUITE_VERSION = "2030.01.2.345"
SUITE_JAR = f"lib/cloud-assurances-plugin-{SUITE_STUDIO_VERSION}-{SUITE_VERSION}.jar"
SUITE_PACKAGE = f"{BASE.replace('/', '.')}.inspections"

SUITE_INSPECTIONS = [
    ("cpd011", f"{SUITE_PACKAGE}.gosu.ExampleGosuJdbcUsageInspection", "Gosu"),
    ("cpd020", f"{SUITE_PACKAGE}.gosu.ExampleGosuQueryInspection", "Gosu"),
    ("cpd020", f"{SUITE_PACKAGE}.json.ExampleJsonQueryInspection", "JSON"),
    ("cpd020", f"{SUITE_PACKAGE}.yaml.ExampleYamlQueryInspection", "yaml"),
    ("cpd030", f"{SUITE_PACKAGE}.xml.ExampleXmlTypelistInspection", "XML"),
    ("jpd001", f"{SUITE_PACKAGE}.api.ExampleJdbcUsageInspection", "JAVA"),
    ("cpd040", f"{SUITE_PACKAGE}.any.ExampleAnyFileInspection", None),
]

SUITE_BUNDLE = """\
inspection.group=Example group
cpd011.name=Example Gosu JDBC usage
cpd011.error=JDBC is not allowed in Gosu
cpd020.name=Example query usage
cpd020.error=Queries must be bounded
cpd030.name=Example typelist file
cpd030.error=Typelist codes must be unique
cpd030.warn=Typelist code is long
jpd001.name=Example JDBC usage
jpd001.error=JDBC is not allowed
cpd040.name=Example file rule
cpd050.name=Example reference rule
"""

SUITE_PROFILES = {
    "profiles/Example-Inspection-Profile.xml": """\
<profile version="1.0">
  <inspection_tool class="ExampleGosuJdbcUsage" enabled="true" level="ERROR" enabled_by_default="true"/>
  <inspection_tool class="ExampleJdbcUsage" enabled="true" level="ERROR" enabled_by_default="true"/>
</profile>
""",
    "profiles/Example-Inspection-Profile-Test.xml": """\
<profile version="1.0">
  <inspection_tool class="ExampleXmlTypelist" enabled="true" level="INFO" enabled_by_default="true"/>
</profile>
""",
}


def suite_plugin_xml() -> str:
    inspections = "".join(
        f'    <localInspection implementationClass="{impl}" key="{key}.name"'
        + (f' language="{language}"' if language else "")
        + f' groupKey="inspection.group" bundle="{SUITE_PACKAGE}.InspectionsBundle" enabledByDefault="true"/>\n'
        for key, impl, language in SUITE_INSPECTIONS
    )
    return (
        "<idea-plugin>\n  <id>com.example.assurances.suite</id>\n  <version>PLACEHOLDER</version>\n"
        "  <depends>com.example.gosu</depends>\n  <depends>com.example.studio</depends>\n"
        f'  <extensions defaultExtensionNs="com.intellij">\n{inspections}  </extensions>\n</idea-plugin>\n'
    )


def suite_jar() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as jar:
        jar.writestr("META-INF/plugin.xml", suite_plugin_xml())
        for _, impl, _ in SUITE_INSPECTIONS:
            name = short_name(impl)
            body = JDBC_DESCRIPTION if name == "ExampleJdbcUsage" else f"<html><body>Example description for {name}.</body></html>"
            jar.writestr(f"inspectionDescriptions/{name}.html", body)
        jar.writestr(f"{BASE}/inspections/InspectionsBundle.properties", SUITE_BUNDLE)
        jar.writestr("nameValue/nameValue.properties", NAME_VALUE)
        for path, strings in CLASS_STRINGS.items():
            jar.writestr(f"{BASE}/{path}.class", class_file(strings))
    return buffer.getvalue()


def suite_zip(folder: Path, version: str = SUITE_VERSION, studio_version: str = SUITE_STUDIO_VERSION) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"CloudAssurancesPlugin-{studio_version}-{version}.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"lib/cloud-assurances-plugin-{studio_version}-{version}.jar", suite_jar())
        for name, text in SUITE_PROFILES.items():
            archive.writestr(name, text)
    return path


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


def ruleset_file(library: Path, version: str = VERSION) -> Path:
    return library / "rules" / "java" / version / "ruleset.json"


def suite_ruleset_file(library: Path, version: str = SUITE_VERSION) -> Path:
    return library / "rules" / "insurancesuite" / version / "ruleset.json"


JDBC_TEXT = "Follow standard IS-EXM-0001: never open database connections directly.\n- Use the data access API.\n- Ask & review."
JDBC_PATTERNS = {"classes": ["com.example.jdbc.Driver", "com.example.jdbc.Connection"], "packages": ["com.example.sql."]}


def expected_rules() -> list[dict]:
    def rule(index, title, message, patterns, *, level="WARNING", standard=None, applies_to=(), check, messages=None):
        rule_id, _, impl = INSPECTIONS[index]
        name = short_name(impl)
        description = JDBC_TEXT if name == "ExampleJdbcUsage" else f"Example description for {name}."
        return {
            "id": rule_id,
            "short_name": name,
            "title": title,
            "message": message,
            "messages": {"error": message} if messages is None else messages,
            "standard": standard,
            "level": level,
            "description": description,
            "applies_to": list(applies_to),
            "check": check,
            "patterns": patterns,
        }

    return [
        rule(
            0,
            "Example JDBC usage",
            "JDBC is not allowed",
            {"classes": ["com.example.jdbc.Driver", "com.example.jdbc.Connection"], "packages": ["com.example.sql."]},
            level="ERROR",
            standard="IS-EXM-0001",
            check="jdbc",
        ),
        rule(
            1,
            "Example file system usage",
            "File system access is not allowed",
            {
                "classes": ["com.example.io.Disk", "com.example.io.Store", "gw.example.util.Files", "com.example.io.Channel", "com.example.io.Pipe"],
                "method_regex": {"com.example.io.Store": r"^(remove|rename)\w*$", "gw.example.util.Files": r"(?:copy|move)\w*", "com.example.io.Channel": r"open(Read|Write)\w*"},
                "guard_regexes": [r"isLocalEnv\(\)", r"(isLocalHost|isLocalDev)\(\)"],
            },
            check="file_system",
        ),
        rule(
            2,
            "Example keystore usage",
            "Keystores are not allowed",
            {"classes": ["com.example.security.Vault"], "packages": ["com.example.keys."]},
            level="ERROR",
            check="keystore",
        ),
        rule(
            3,
            "Example multithreading",
            "Threads are not allowed",
            {"classes": ["com.example.thread.Worker", "com.example.thread.Task"], "markers": ["parallel()"]},
            check="multithreading",
        ),
        rule(
            4,
            "Example logger usage",
            "Use the approved logger",
            {
                "classes": ["com.guidewire.example.OtherLogger", "org.example.log.Logger"],
                "allowed": ["gw.example.logging.ExampleLogger", "com.guidewire.connect.example.ExampleGeneralLogger"],
                "markers": ["System.out.print", "printStackTrace"],
            },
            applies_to=["IntegrationGateway"],
            check="logger",
        ),
        rule(
            5,
            "Example cryptography usage",
            "Cryptography is not allowed",
            {
                "classes": ["com.example.crypto.Cipher", "com.example.crypto.Key", "com.example.crypto.Signer"],
                "packages": ["com.example.crypto.spi.", "com.example.secure."],
                "markers": ['("crypto:encrypt', ".pgp("],
            },
            check="cryptography",
        ),
        rule(
            6,
            "Example internal API usage",
            "",
            {},
            check="internal_api",
            messages={
                "fix.with": "Replace it with {1}",
                "remove": "Remove the call",
                "no.fix": "No replacement exists",
                "notexist": "The member does not exist",
            },
        ),
    ]


def expected_suite_rules() -> list[dict]:
    def rule(index, rule_id, title, message, *, messages=None, level="WARNING", standard=None, check=None, patterns=None):
        _, impl, language = SUITE_INSPECTIONS[index]
        name = short_name(impl)
        return {
            "id": rule_id,
            "short_name": name,
            "language": language,
            "title": title,
            "message": message,
            "messages": {"error": message} if messages is None else messages,
            "standard": standard,
            "level": level,
            "description": JDBC_TEXT if name == "ExampleJdbcUsage" else f"Example description for {name}.",
            "applies_to": [],
            "check": check,
            "patterns": patterns or {},
        }

    return [
        rule(0, "CPD-011", "Example Gosu JDBC usage", "JDBC is not allowed in Gosu", level="ERROR", check="jdbc", patterns=JDBC_PATTERNS),
        rule(1, "CPD-020", "Example query usage", "Queries must be bounded"),
        rule(2, "CPD-020", "Example query usage", "Queries must be bounded"),
        rule(3, "CPD-020", "Example query usage", "Queries must be bounded"),
        rule(
            4,
            "CPD-030",
            "Example typelist file",
            "Typelist codes must be unique",
            level="INFO",
            messages={"error": "Typelist codes must be unique", "warn": "Typelist code is long"},
        ),
        rule(5, "JPD-001", "Example JDBC usage", "JDBC is not allowed", level="ERROR", standard="IS-EXM-0001", check="jdbc", patterns=JDBC_PATTERNS),
        rule(6, "CPD-040", "Example file rule", "", messages={}),
    ]


EXPECTED_INTERNAL_API = {
    "com.example.internal.Thing": {"replacement": "com.example.api.Thing", "level": "WARNING"},
    "com.example.internal.Util.compute()": {"replacement": None, "level": "WARNING"},
    "com.example.internal.Danger": {"replacement": None, "level": "ERROR"},
    "com.example.internal.Old.call()": {"replacement": None, "level": "WARNING", "remove": True},
    "com.example.internal.Gone": {"replacement": None, "level": "ERROR", "remove": True},
    "com.example.internal.Strict": {"replacement": "com.example.api.Strict", "level": "ERROR"},
    "com.example.internal.Lower": {"replacement": "com.example.api.Lower:error", "level": "WARNING"},
    "entity.ExampleEntity.Secret": {"replacement": "Use ExampleEntity.Public", "level": "WARNING"},
}

EXPECTED_SETTINGS = {
    "valid_camel_logger": "ExampleLogger",
    "valid_camel_router_class": "com.example.camel.ExampleRouter",
    "rest_handler_disallowed_imports": ["com.example.http.Raw", "com.example.http.Client"],
    "mock_packages": ["com.example.mock", "com.example.fake", "com.example.stub"],
    "mock_classes": ["com.example.MockThing"],
    "mock_annotations": ["com.example.MockMe"],
    "mock_disallowed_packages": ["com.example.realmock"],
    "mock_disallowed_classes": ["com.example.RealMock", "com.example.OtherMock"],
}


def imported(library: Path, folder: Path, **options) -> dict:
    return import_plugin(plugin_zip(folder, **options), library)["ruleset"]


def rule_of(ruleset: dict, rule_id: str) -> dict:
    return next(rule for rule in ruleset["rules"] if rule["id"] == rule_id)


# --- import ----------------------------------------------------------------------------------------


def test_import_builds_the_ruleset_from_the_plugin_zip(library, tmp_path, capsys):
    source = plugin_zip(tmp_path / "in")
    code, out, err = run(capsys, "rules", "import", str(source))
    assert (code, err) == (0, "")
    assert out == "java/9.9.9  imported  rules=7 reference_rules=2 internal_api=8 warnings=0\n"
    assert tree(library) == ["rules", "rules/java", "rules/java/9.9.9", "rules/java/9.9.9/ruleset.json", "rules/java/9.9.9/source.zip"]
    assert (library / "rules/java/9.9.9/source.zip").read_bytes() == source.read_bytes()

    ruleset = json.loads(ruleset_file(library).read_text(encoding="utf-8"))
    assert list(ruleset) == ["schema", "plugin_id", "language", "version", "imported_at", "source_sha256", "rules", "reference_rules", "internal_api", "settings", "warnings"]
    assert (ruleset["schema"], ruleset["plugin_id"], ruleset["language"], ruleset["version"]) == (1, "com.example.assurances", "java", VERSION)
    assert ruleset["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert ruleset["rules"] == expected_rules()
    assert ruleset["reference_rules"] == [
        {"id": "CPD-010", "title": "Example Gosu rule", "messages": {"error": "Example Gosu message", "fix": "Example fix"}, "checked": False},
        {"id": "JPD-050", "title": "Caf\u00e9 reference rule", "messages": {}, "checked": False},
    ]
    assert ruleset["internal_api"] == EXPECTED_INTERNAL_API
    assert ruleset["settings"] == EXPECTED_SETTINGS
    assert ruleset["warnings"] == []
    assert current_ruleset(library, "java") == ruleset


def test_import_plugin_returns_the_status_path_and_ruleset(library, tmp_path):
    result = import_plugin(plugin_zip(tmp_path / "in"), library)
    assert result["status"] == "imported"
    assert result["path"] == ruleset_file(library).parent.resolve()
    assert result["ruleset"] == json.loads(ruleset_file(library).read_text(encoding="utf-8"))


def test_class_constant_reader_skips_wide_constants_and_keeps_only_strings():
    strings = ["com.example.jdbc.Driver", "caf\u00e9 \u00fcnicode", "com.example.sql.", "com.example.jdbc.Driver", "last"]
    assert read_class_strings(class_file(strings)) == ["com.example.jdbc.Driver", "caf\u00e9 \u00fcnicode", "com.example.sql.", "last"]
    with pytest.raises(ValueError, match="not a class file"):
        read_class_strings(b"\x00\x01\x02\x03" + class_file(strings)[4:])
    with pytest.raises(ValueError, match="truncated class file"):
        read_class_strings(class_file(strings)[:40])


def test_a_missing_validator_class_keeps_the_rule_with_its_description(library, tmp_path, capsys):
    source = plugin_zip(tmp_path / "in", omit=("KeyStoreUsageValidator.class",))
    code, out, err = run(capsys, "rules", "import", str(source))
    warning = f"JPD-003: KeyStoreUsageValidator.class not found in {JAR}; the rule has no patterns from it"
    assert code == 0
    assert out == "java/9.9.9  imported  rules=7 reference_rules=2 internal_api=8 warnings=1\n"
    assert err == f"warning: {warning}\n"
    ruleset = json.loads(ruleset_file(library).read_text(encoding="utf-8"))
    assert ruleset["warnings"] == [warning]
    keystore = expected_rules()[2] | {"patterns": {}}
    assert ruleset["rules"] == [*expected_rules()[:2], keystore, *expected_rules()[3:]]
    assert keystore["description"] == "Example description for ExampleKeyStoreUsage."


def test_reimporting_the_same_zip_replaces_its_version(library, tmp_path, capsys):
    source = plugin_zip(tmp_path / "in")
    assert run(capsys, "rules", "import", str(source))[0] == 0
    first = json.loads(ruleset_file(library).read_text(encoding="utf-8"))
    code, out, err = run(capsys, "rules", "import", str(source))
    assert (code, err) == (0, "")
    assert out == "java/9.9.9  reimported  rules=7 reference_rules=2 internal_api=8 warnings=0\n"
    assert tree(library) == ["rules", "rules/java", "rules/java/9.9.9", "rules/java/9.9.9/ruleset.json", "rules/java/9.9.9/source.zip"]
    assert json.loads(ruleset_file(library).read_text(encoding="utf-8")) == first  # the same zip keeps its import time


def test_the_last_imported_version_is_current(library, tmp_path, capsys):
    newer_release = plugin_zip(tmp_path / "a", "9.9.9")
    assert run(capsys, "rules", "import", str(newer_release))[0] == 0
    code, out, _ = run(capsys, "rules", "import", str(plugin_zip(tmp_path / "b", "9.9.8")))
    assert code == 0 and out.startswith("java/9.9.8  imported")
    assert current_ruleset(library, "java")["version"] == "9.9.8"
    assert [(s["version"], s["status"]) for s in list_rulesets(library)] == [("9.9.8", "current"), ("9.9.9", "superseded")]

    # Re-importing the same zip keeps its place; a changed zip of the same version is a new import.
    assert run(capsys, "rules", "import", str(newer_release))[0] == 0
    assert current_ruleset(library, "java")["version"] == "9.9.8"
    changed = plugin_zip(tmp_path / "c", "9.9.9", marker="-rebuilt")
    code, out, _ = run(capsys, "rules", "import", str(changed))
    assert code == 0 and out.startswith("java/9.9.9  reimported")
    assert current_ruleset(library, "java")["version"] == "9.9.9"
    assert current_ruleset(library, "gosu") is None
    assert tree(library / "rules") == ["java", "java/9.9.8", "java/9.9.8/ruleset.json", "java/9.9.8/source.zip", "java/9.9.9", "java/9.9.9/ruleset.json", "java/9.9.9/source.zip"]


# --- InsuranceSuite Cloud Assurances plugin ------------------------------------------------------


def test_the_insurancesuite_zip_is_imported_as_its_own_ruleset(library, tmp_path, capsys):
    # Given
    source = suite_zip(tmp_path / "in")

    # When
    code, out, err = run(capsys, "rules", "import", str(source))

    # Then
    assert (code, err) == (0, "")
    assert out == "insurancesuite/2030.01.2.345  imported  rules=7 reference_rules=1 internal_api=8 warnings=0\n"
    assert tree(library) == [
        "rules",
        "rules/insurancesuite",
        "rules/insurancesuite/2030.01.2.345",
        "rules/insurancesuite/2030.01.2.345/ruleset.json",
        "rules/insurancesuite/2030.01.2.345/source.zip",
    ]
    assert (library / "rules/insurancesuite/2030.01.2.345/source.zip").read_bytes() == source.read_bytes()
    ruleset = json.loads(suite_ruleset_file(library).read_text(encoding="utf-8"))
    assert list(ruleset) == [
        "schema",
        "plugin_id",
        "language",
        "version",
        "studio_version",
        "imported_at",
        "source_sha256",
        "rules",
        "reference_rules",
        "internal_api",
        "settings",
        "warnings",
    ]
    assert (ruleset["schema"], ruleset["plugin_id"], ruleset["language"], ruleset["version"], ruleset["studio_version"]) == (
        1,
        "com.example.assurances.suite",
        "insurancesuite",
        SUITE_VERSION,
        SUITE_STUDIO_VERSION,
    )
    assert ruleset["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert ruleset["rules"] == expected_suite_rules()
    assert ruleset["reference_rules"] == [{"id": "CPD-050", "title": "Example reference rule", "messages": {}, "checked": False}]
    assert ruleset["internal_api"] == EXPECTED_INTERNAL_API
    assert ruleset["settings"] == EXPECTED_SETTINGS
    assert ruleset["warnings"] == []
    assert current_ruleset(library, "insurancesuite") == ruleset
    assert current_ruleset(library, "java") is None


def test_duplicate_ids_across_languages_are_all_kept(library, tmp_path):
    # Given
    source = suite_zip(tmp_path / "in")

    # When
    ruleset = import_plugin(source, library)["ruleset"]

    # Then
    assert [(rule["id"], rule["language"]) for rule in ruleset["rules"]] == [
        ("CPD-011", "Gosu"),
        ("CPD-020", "Gosu"),
        ("CPD-020", "JSON"),
        ("CPD-020", "yaml"),
        ("CPD-030", "XML"),
        ("JPD-001", "JAVA"),
        ("CPD-040", None),
    ]
    assert ruleset["warnings"] == []


def test_the_java_zip_imports_byte_for_byte_beside_the_insurancesuite_ruleset(library, tmp_path, capsys):
    # Given
    alone = tmp_path / "alone"
    import_plugin(plugin_zip(tmp_path / "a"), alone, now="2030-01-01T00:00:00+00:00")
    import_plugin(suite_zip(tmp_path / "s"), library, now="2030-01-01T00:00:00+00:00")

    # When
    result = import_plugin(plugin_zip(tmp_path / "b"), library, now="2030-01-01T00:00:00+00:00")

    # Then
    assert result["status"] == "imported" and result["path"] == ruleset_file(library).parent.resolve()
    assert ruleset_file(library).read_bytes() == ruleset_file(alone).read_bytes()
    assert "studio_version" not in result["ruleset"] and not [rule for rule in result["ruleset"]["rules"] if "language" in rule]
    assert tree(library / "rules") == [
        "insurancesuite",
        "insurancesuite/2030.01.2.345",
        "insurancesuite/2030.01.2.345/ruleset.json",
        "insurancesuite/2030.01.2.345/source.zip",
        "java",
        "java/9.9.9",
        "java/9.9.9/ruleset.json",
        "java/9.9.9/source.zip",
    ]
    assert current_ruleset(library, "java")["version"] == VERSION
    assert current_ruleset(library, "insurancesuite")["version"] == SUITE_VERSION


def test_rules_list_shows_the_insurancesuite_ruleset(library, tmp_path, capsys):
    # Given
    run(capsys, "rules", "import", str(plugin_zip(tmp_path / "a")))
    run(capsys, "rules", "import", str(suite_zip(tmp_path / "s")))
    java = json.loads(ruleset_file(library).read_text(encoding="utf-8"))
    suite = json.loads(suite_ruleset_file(library).read_text(encoding="utf-8"))

    # When
    listed = run(capsys, "rules", "list", "--json")
    table = run(capsys, "rules", "list")

    # Then
    assert (listed[0], listed[2]) == (0, "")
    assert json.loads(listed[1]) == [
        {
            "language": "insurancesuite",
            "version": SUITE_VERSION,
            "status": "current",
            "imported_at": suite["imported_at"],
            "plugin_id": "com.example.assurances.suite",
            "rules": 7,
            "reference_rules": 1,
            "internal_api": 8,
            "warnings": 0,
            "path": str(suite_ruleset_file(library).parent.resolve()),
        },
        {
            "language": "java",
            "version": VERSION,
            "status": "current",
            "imported_at": java["imported_at"],
            "plugin_id": "com.example.assurances",
            "rules": 7,
            "reference_rules": 2,
            "internal_api": 8,
            "warnings": 0,
            "path": str(ruleset_file(library).parent.resolve()),
        },
    ]
    width = len(suite["imported_at"])
    assert table == (
        0,
        "\n".join(
            [
                f"LANGUAGE        VERSION        STATUS   {'IMPORTED'.ljust(width)}  RULES  REFERENCE  INTERNAL_API  WARNINGS",
                f"insurancesuite  2030.01.2.345  current  {suite['imported_at']}  7      1          8             0",
                f"java            9.9.9          current  {java['imported_at']}  7      2          8             0",
            ]
        )
        + "\n",
        "",
    )


def test_rules_import_help_names_the_insurancesuite_plugin(capsys):
    # Given
    argv = ["rules", "import", "--help"]

    # When
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)

    # Then
    out = " ".join(capsys.readouterr().out.split())
    assert exit_info.value.code == 0
    assert "InsuranceSuite Cloud Assurances plugin zip" in out and "insurancesuite ruleset" in out


# --- corrections found with the real plugin --------------------------------------------------------


def test_item1_hidden_package_inspection_is_the_internal_api_check(library, tmp_path):
    ruleset = imported(library, tmp_path / "in")
    hidden = rule_of(ruleset, "JPD-007")
    assert (hidden["short_name"], hidden["check"], hidden["patterns"]) == ("ExampleHiddenPackageMustFix", "internal_api", {})
    assert (hidden["message"], hidden["messages"]) == (
        "",
        {
            "fix.with": "Replace it with {1}",
            "remove": "Remove the call",
            "no.fix": "No replacement exists",
            "notexist": "The member does not exist",
        },
    )
    assert rule_of(ruleset, "JPD-001")["messages"] == {"error": "JDBC is not allowed"}
    assert all("messages" in rule for rule in ruleset["rules"])
    assert not [warning for warning in ruleset["warnings"] if "JPD-007" in warning]
    assert check_of("ExampleInternalApiUsage") == check_of("ExampleHiddenPackageMustFix") == "internal_api"


def test_item2_bundle_keys_are_never_patterns(library, tmp_path):
    assert classify("jpd078.error") is None and classify("cpd090.fix.with.WARN") is None
    ruleset = imported(library, tmp_path / "in")
    values = [
        value
        for rule in ruleset["rules"]
        for pattern in rule["patterns"].values()
        for value in (pattern if isinstance(pattern, list) else [pattern] if isinstance(pattern, str) else [*pattern, *pattern.values()])
    ]
    assert values and not [value for value in values if value.startswith(("jpd", "cpd"))]
    assert rule_of(ruleset, "JPD-004")["patterns"]["markers"] == ["parallel()"]
    assert rule_of(ruleset, "JPD-006")["patterns"]["markers"] == ['("crypto:encrypt', ".pgp("]


def test_item3_file_system_method_regexes_follow_their_class(library, tmp_path):
    patterns = rule_of(imported(library, tmp_path / "in"), "JPD-002")["patterns"]
    assert patterns["classes"] == ["com.example.io.Disk", "com.example.io.Store", "gw.example.util.Files", "com.example.io.Channel", "com.example.io.Pipe"]
    assert patterns["method_regex"] == {
        "com.example.io.Store": r"^(remove|rename)\w*$",
        "gw.example.util.Files": r"(?:copy|move)\w*",
        "com.example.io.Channel": r"open(Read|Write)\w*",
    }


def test_item4_guard_regexes_keep_positive_local_checks_only(library, tmp_path):
    patterns = rule_of(imported(library, tmp_path / "in"), "JPD-002")["patterns"]
    assert patterns["guard_regexes"] == [r"isLocalEnv\(\)", r"(isLocalHost|isLocalDev)\(\)"]
    assert "guard_regex" not in patterns


def test_item5_allowed_loggers_come_from_valid_camel_logger(library, tmp_path):
    patterns = rule_of(imported(library, tmp_path / "in"), "JPD-005")["patterns"]
    assert patterns["allowed"] == ["gw.example.logging.ExampleLogger", "com.guidewire.connect.example.ExampleGeneralLogger"]
    assert patterns["classes"] == ["com.guidewire.example.OtherLogger", "org.example.log.Logger"]


def test_item5_without_valid_camel_logger_nothing_is_allowed(library, tmp_path, capsys):
    source = plugin_zip(tmp_path / "in", name_value=INTERNAL_API)
    code, out, err = run(capsys, "rules", "import", str(source))
    warning = "JPD-005: nameValue.properties has no valid.camel.logger; no logger class is allowed"
    assert (code, out, err) == (0, "java/9.9.9  imported  rules=7 reference_rules=2 internal_api=8 warnings=1\n", f"warning: {warning}\n")
    ruleset = json.loads(ruleset_file(library).read_text(encoding="utf-8"))
    assert ruleset["warnings"] == [warning]
    patterns = rule_of(ruleset, "JPD-005")["patterns"]
    assert "allowed" not in patterns
    assert patterns["classes"] == [
        "gw.example.logging.ExampleLogger",
        "com.guidewire.connect.example.ExampleGeneralLogger",
        "com.guidewire.example.OtherLogger",
        "org.example.log.Logger",
    ]


def test_item6_internal_api_entries_carry_replacement_and_level(library, tmp_path):
    assert imported(library, tmp_path / "in")["internal_api"] == EXPECTED_INTERNAL_API


def test_item7_settings_keep_the_other_name_value_lists(library, tmp_path):
    assert imported(library, tmp_path / "in")["settings"] == EXPECTED_SETTINGS
    assert imported(library, tmp_path / "bare", version="9.9.8", name_value=INTERNAL_API)["settings"] == {}


# --- list ------------------------------------------------------------------------------------------


def test_rules_list_prints_a_table_and_json(library, tmp_path, capsys):
    assert run(capsys, "rules", "list") == (0, "no rulesets imported\n", "")
    assert run(capsys, "rules", "list", "--json") == (0, "[]\n", "")

    run(capsys, "rules", "import", str(plugin_zip(tmp_path / "a", "9.9.9")))
    run(capsys, "rules", "import", str(plugin_zip(tmp_path / "b", "9.9.10", omit=("KeyStoreUsageValidator.class",))))
    capsys.readouterr()
    newest = json.loads(ruleset_file(library, "9.9.10").read_text(encoding="utf-8"))
    oldest = json.loads(ruleset_file(library, "9.9.9").read_text(encoding="utf-8"))

    code, out, err = run(capsys, "rules", "list", "--json")
    assert (code, err) == (0, "")
    assert json.loads(out) == [
        {
            "language": "java",
            "version": "9.9.10",
            "status": "current",
            "imported_at": newest["imported_at"],
            "plugin_id": "com.example.assurances",
            "rules": 7,
            "reference_rules": 2,
            "internal_api": 8,
            "warnings": 1,
            "path": str(ruleset_file(library, "9.9.10").parent.resolve()),
        },
        {
            "language": "java",
            "version": "9.9.9",
            "status": "superseded",
            "imported_at": oldest["imported_at"],
            "plugin_id": "com.example.assurances",
            "rules": 7,
            "reference_rules": 2,
            "internal_api": 8,
            "warnings": 0,
            "path": str(ruleset_file(library, "9.9.9").parent.resolve()),
        },
    ]

    code, out, err = run(capsys, "rules", "list", "--library", str(library))
    assert (code, err) == (0, "")
    width = len(newest["imported_at"])
    assert out.splitlines() == [
        f"LANGUAGE  VERSION  STATUS      {'IMPORTED'.ljust(width)}  RULES  REFERENCE  INTERNAL_API  WARNINGS",
        f"java      9.9.10   current     {newest['imported_at']}  7      2          8             1",
        f"java      9.9.9    superseded  {oldest['imported_at']}  7      2          8             0",
    ]


# --- invalid input ---------------------------------------------------------------------------------


def not_a_zip(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "plugin.zip"
    path.write_bytes(b"this is not a zip archive")
    return path


def plugin_jar_not_a_zip(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "broken-jar.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(JAR, b"not a jar")
    return path


def two_jars(folder: Path) -> Path:
    path = plugin_zip(folder)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("lib/cloud-assurances-plugin-java-9.9.8.jar", plugin_jar())
    return path


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda folder: folder / "missing.zip", "{path}: not found"),
        (not_a_zip, "{path}: not a zip file"),
        (lambda folder: plugin_zip(folder, with_jar=False), "{path}: no lib/cloud-assurances-plugin-<language>-<version>.jar in the zip"),
        (lambda folder: plugin_zip(folder, with_plugin_xml=False), "{path}: " + JAR + " has no META-INF/plugin.xml"),
        (plugin_jar_not_a_zip, "{path}: " + JAR + " is not a zip file"),
        (two_jars, "{path}: more than one plugin jar: lib/cloud-assurances-plugin-java-9.9.8.jar, " + JAR),
    ],
)
def test_an_invalid_plugin_zip_is_rejected_and_writes_nothing(library, tmp_path, capsys, make, message):
    assert run(capsys, "rules", "import", str(plugin_zip(tmp_path / "good", "9.9.1")))[0] == 0
    before = tree(library)
    previous = ruleset_file(library, "9.9.1").read_bytes()
    path = make(tmp_path / "bad")
    code, out, err = run(capsys, "rules", "import", str(path))
    assert (code, out) == (1, "")
    assert err == "error: " + message.format(path=path) + "\n"
    assert tree(library) == before
    assert ruleset_file(library, "9.9.1").read_bytes() == previous


def test_an_invalid_plugin_zip_in_an_empty_library_creates_nothing(library, tmp_path, capsys):
    code, out, err = run(capsys, "rules", "import", str(not_a_zip(tmp_path / "bad")))
    assert (code, out, err) == (1, "", f"error: {tmp_path / 'bad' / 'plugin.zip'}: not a zip file\n")
    assert not library.exists()


def test_unsafe_zip_entries_are_never_extracted(library, tmp_path, capsys):
    work = tmp_path / "work" / "deep"
    work.mkdir(parents=True)
    unsafe = {"../evil.txt": b"x", "../../evil-two.txt": b"x", "/abs-evil.txt": b"x", "C:/drive-evil.txt": b"x", "../lib/cloud-assurances-plugin-java-1.0.0.jar": plugin_jar()}
    source = plugin_zip(tmp_path / "in", extra=unsafe)
    with zipfile.ZipFile(source) as archive:
        assert set(unsafe) <= set(archive.namelist())
    previous = Path.cwd()
    os.chdir(work)
    try:
        code, out, err = run(capsys, "rules", "import", str(source))
    finally:
        os.chdir(previous)
    assert code == 0
    assert out == "java/9.9.9  imported  rules=7 reference_rules=2 internal_api=8 warnings=5\n"
    warnings = [f"skipped unsafe zip entry {name!r}" for name in unsafe]
    assert err == "".join(f"warning: {warning}\n" for warning in warnings)
    assert json.loads(ruleset_file(library).read_text(encoding="utf-8"))["warnings"] == warnings
    assert tree(library) == ["rules", "rules/java", "rules/java/9.9.9", "rules/java/9.9.9/ruleset.json", "rules/java/9.9.9/source.zip"]
    assert [p for p in tmp_path.rglob("*evil*")] == []
    assert tree(work) == []


# --- command line ----------------------------------------------------------------------------------


def test_rules_help_names_the_import_and_list_commands(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "--help"])
    out = capsys.readouterr().out
    assert exit_info.value.code == 0
    assert "import" in out and "Import a Cloud Assurances plugin zip" in out
    assert "list" in out and "List imported rulesets" in out
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--help"])
    assert exit_info.value.code == 0 and "Cloud Assurance rules" in capsys.readouterr().out


def test_the_rules_package_stays_light(tmp_path):
    script = (
        "import sys\n"
        "import gwdocs.rules\n"
        "heavy = [m for m in ('docling', 'torch', 'sentence_transformers', 'sqlite3', 'gwdocs.index', 'lxml') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
        "print('ok')\n"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
