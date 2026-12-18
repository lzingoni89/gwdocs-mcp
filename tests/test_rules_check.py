"""The text-based Cloud Assurance checker and `gwdocs rules check`, over rulesets imported from synthetic plugin zips.

Every class, rule and message here is invented: the repository holds no Guidewire rule data.
"""

import copy
import json
from pathlib import Path

import pytest
from test_rules_import import plugin_zip, suite_zip

from gwdocs import cli
from gwdocs.rules import LIMITS, RulesError, check_code, import_plugin

JDBC = {"rule_id": "JPD-001", "standard": "IS-EXM-0001", "level": "ERROR", "message": "JDBC is not allowed"}
FILES = {"rule_id": "JPD-002", "standard": None, "level": "WARNING", "message": "File system access is not allowed"}
KEYSTORE = {"rule_id": "JPD-003", "standard": None, "level": "ERROR", "message": "Keystores are not allowed"}
THREADS = {"rule_id": "JPD-004", "standard": None, "level": "WARNING", "message": "Threads are not allowed"}
LOGGER = {"rule_id": "JPD-005", "standard": None, "level": "WARNING", "message": "Use the approved logger"}
CRYPTO = {"rule_id": "JPD-006", "standard": None, "level": "WARNING", "message": "Cryptography is not allowed"}
INTERNAL = {"rule_id": "JPD-007", "standard": None}


def hit(rule: dict, line: int, match: str, **fields) -> dict:
    return {**rule, "line": line, "match": match, **fields}


def internal(line: int, match: str, message: str, level: str = "WARNING", replacement: str | None = None) -> dict:
    found = hit(INTERNAL, line, match, level=level, message=message)
    return found if replacement is None else {**found, "replacement": replacement}


@pytest.fixture(scope="module")
def ruleset(tmp_path_factory) -> dict:
    root = tmp_path_factory.mktemp("rules")
    return import_plugin(plugin_zip(root / "in"), root / "library")["ruleset"]


def edited(ruleset: dict, change) -> dict:
    copied = copy.deepcopy(ruleset)
    change(copied)
    return copied


def rule_of(ruleset: dict, rule_id: str) -> dict:
    return next(rule for rule in ruleset["rules"] if rule["id"] == rule_id)


def findings(ruleset: dict, code: str, language: str = "java", **options) -> list[dict]:
    result = check_code(ruleset, code, language, **options)
    assert set(result) == {"ruleset_version", "findings", "limits"}
    return result["findings"]


# --- checker ---------------------------------------------------------------------------------------


def test_comments_are_removed_and_lines_refer_to_the_original_text(ruleset):
    code = """\
/* Header mentioning com.example.jdbc.Driver
 * and import com.example.sql.Rows;
 */
package com.example.app;
// import com.example.jdbc.Driver;
import com.example.jdbc.Connection; // com.example.jdbc.Driver here too

class Repo {
    String url = "http://host/a"; Object d = com.example.jdbc.Driver.load(); /* com.example.sql.Gone */
    /** {@link com.example.jdbc.Driver} */
    Object c = Connection.open(); // printStackTrace
}
"""
    assert findings(ruleset, code) == [
        hit(JDBC, 6, "com.example.jdbc.Connection"),
        hit(JDBC, 9, "com.example.jdbc.Driver"),
        hit(JDBC, 11, "com.example.jdbc.Connection"),
    ]


def test_references_are_imports_qualified_names_and_simple_names_of_imported_classes(ruleset):
    code = """\
package com.example.app;

import com.example.jdbc.Driver;
import com.example.sql.*;
import static com.example.sql.Rows.first;
import com.example.jdbc.*;

class Repo {
    Driver driver = new Driver();
    Object c = com.example.jdbc.Connection.open();
    String s = "com.example.jdbc.Driver";
    Object r = first();
    Connection other = null;
    Object own = Drivers.list();
}
"""
    assert findings(ruleset, code) == [
        hit(JDBC, 3, "com.example.jdbc.Driver"),
        hit(JDBC, 4, "com.example.sql.*"),
        hit(JDBC, 5, "com.example.sql.Rows"),
        hit(JDBC, 9, "com.example.jdbc.Driver"),
        hit(JDBC, 10, "com.example.jdbc.Connection"),
        hit(JDBC, 12, "com.example.sql.Rows"),
        hit(JDBC, 13, "com.example.jdbc.Connection"),
    ]


def test_keystore_cryptography_and_multithreading_flag_classes_packages_and_markers(ruleset):
    with_runnable = edited(ruleset, lambda r: rule_of(r, "JPD-004")["patterns"]["classes"].append("java.lang.Runnable"))
    code = """\
import com.example.security.Vault;
import com.example.keys.Material;
import com.example.crypto.Cipher;
import com.example.thread.Worker;

class Jobs extends RouteBuilder {
    Runnable task = () -> {};
    Object spi = com.example.crypto.spi.Provider.get();
    void configure() {
        from("direct:in").to("crypto:encrypt:key").marshal().pgp("k");
        items.stream().parallel().forEach(Worker::run);
        items.parallelism();
        String note = ".parallel() and .pgp( are only words here";
        Task t = new Task();
    }
}
"""
    assert findings(with_runnable, code) == [
        hit(KEYSTORE, 1, "com.example.security.Vault"),
        hit(KEYSTORE, 2, "com.example.keys.Material"),
        hit(CRYPTO, 3, "com.example.crypto.Cipher"),
        hit(THREADS, 4, "com.example.thread.Worker"),
        hit(THREADS, 7, "java.lang.Runnable"),
        hit(CRYPTO, 8, "com.example.crypto.spi.Provider"),
        hit(CRYPTO, 10, '("crypto:encrypt'),
        hit(CRYPTO, 10, ".pgp("),
        hit(THREADS, 11, ".parallel()"),
        hit(THREADS, 11, "com.example.thread.Worker"),
    ]
    assert findings(ruleset, "class Jobs {\n    Runnable task;\n}\n") == []


def test_file_system_flags_uses_and_matching_static_calls_but_not_imports(ruleset):
    code = """\
import com.example.io.Disk;
import com.example.io.Store;
import com.example.io.Channel;
import gw.example.util.Files;

class Io {
    void run(Store store) {
        Disk disk = new Disk("a");
        Store.removeAll(path);
        Store.read(path);
        store.removeAll(path);
        com.example.io.Store.renameTo(path);
        Files.copyTree(a, b);
        Files.list(a);
        gw.example.util.Files.moveAll(a);
        Channel.openRead(x);
        Channel.close(x);
        Object p = com.example.io.Pipe.create();
        Object q = Store.removed;
    }
}
"""
    assert findings(ruleset, code) == [
        hit(FILES, 8, "com.example.io.Disk"),
        hit(FILES, 9, "com.example.io.Store.removeAll"),
        hit(FILES, 12, "com.example.io.Store.renameTo"),
        hit(FILES, 13, "gw.example.util.Files.copyTree"),
        hit(FILES, 15, "gw.example.util.Files.moveAll"),
        hit(FILES, 16, "com.example.io.Channel.openRead"),
        hit(FILES, 18, "com.example.io.Pipe"),
    ]


def test_file_system_guard_blocks_suppress_findings_unless_negated_or_alternative(ruleset):
    code = """\
import com.example.io.Disk;

class Io {
    void run() {
        if (Env.isLocalEnv()) {
            new Disk("guarded");
            if (other) { new Disk("nested"); }
        } else {
            new Disk("else");
        }
        if (!Env.isLocalEnv()) { new Disk("negated"); }
        if (Env.isLocalEnv() || force) { new Disk("either"); }
        if (Env.isLocalDev())
            new Disk("single");
        new Disk("after");
        if (Env.isProduction()) { new Disk("unguarded"); }
    }
}
"""
    assert findings(ruleset, code) == [hit(FILES, line, "com.example.io.Disk") for line in (9, 11, 12, 15, 16)]

    gosu = """\
uses com.example.io.Disk

class Io {
  function run() {
    if (Env.isLocalHost()) {
      new Disk("guarded")
    }
    if (not Env.isLocalHost()) {
      new Disk("negated")
    }
    if (Env.isLocalHost() or force) {
      new Disk("either")
    }
  }
}
"""
    assert findings(ruleset, gosu, "gosu") == [hit(FILES, line, "com.example.io.Disk") for line in (9, 12)]


@pytest.mark.parametrize("path", ["/work/app/src/test/java/T.java", "C:\\work\\app\\src\\test\\java\\T.java"])
def test_file_system_is_not_checked_under_src_test(ruleset, path):
    code = "import com.example.io.Disk;\nimport com.example.jdbc.Driver;\n\nclass T {\n    Disk d = new Disk();\n    Driver x;\n}\n"
    jdbc = [hit(JDBC, 2, "com.example.jdbc.Driver"), hit(JDBC, 6, "com.example.jdbc.Driver")]
    assert findings(ruleset, code, path=path) == jdbc
    assert findings(ruleset, code, path="/work/app/src/main/java/T.java") == [*jdbc[:1], hit(FILES, 5, "com.example.io.Disk"), *jdbc[1:]]


def test_internal_api_reports_each_entry_with_its_wording_and_level(ruleset):
    boxed = edited(ruleset, lambda r: r["internal_api"].update({"com.guidewire.hidden.Box.open()": {"replacement": "gw.api.Box.open()", "level": "WARNING"}}))
    code = """\
package com.guidewire.custom.app;

import com.example.internal.Thing;
import com.example.internal.Danger;
import com.example.internal.Util;
import com.example.internal.Old;
import entity.ExampleEntity;
import gw.internal.hidden.Tool;
import com.guidewire.connect.example.ExampleGeneralLogger;
import com.guidewire.hidden.Box;

class Uses {
    Thing thing = new Thing();
    Object value = Util.compute(1);
    void run(Old old) {
        old.call();
        com.example.internal.Gone.run();
        com.example.internal.Strict.check();
        Object secret = entity.ExampleEntity.Secret;
        Object aliased = ExampleEntity.Secret;
        com.guidewire.hidden.Widget.make();
        Box.open();
        ExampleGeneralLogger.info("x");
        helper.compute(2);
    }
}
"""
    thing = ("com.example.internal.Thing", "Replace it with com.example.api.Thing")
    assert findings(boxed, code) == [
        internal(3, *thing, replacement="com.example.api.Thing"),
        internal(4, "com.example.internal.Danger", "No replacement exists", level="ERROR"),
        internal(8, "gw.internal.hidden.Tool", "The member does not exist"),
        internal(13, *thing, replacement="com.example.api.Thing"),
        internal(14, "com.example.internal.Util.compute()", "No replacement exists"),
        internal(16, "com.example.internal.Old.call()", "Remove the call"),
        internal(17, "com.example.internal.Gone", "Remove the call", level="ERROR"),
        internal(18, "com.example.internal.Strict", "Replace it with com.example.api.Strict", level="ERROR", replacement="com.example.api.Strict"),
        internal(19, "entity.ExampleEntity.Secret", "Replace it with Use ExampleEntity.Public", replacement="Use ExampleEntity.Public"),
        internal(21, "com.guidewire.hidden.Widget", "The member does not exist"),
        internal(22, "com.guidewire.hidden.Box.open()", "Replace it with gw.api.Box.open()", replacement="gw.api.Box.open()"),
        internal(24, "com.example.internal.Util.compute()", "No replacement exists"),
    ]


def test_internal_api_falls_back_to_default_wording(ruleset):
    bare = edited(ruleset, lambda r: rule_of(r, "JPD-007").update(messages={}))
    code = "import com.example.internal.Thing;\nimport com.example.internal.Gone;\nimport com.example.internal.Danger;\nimport com.guidewire.hidden.Widget;\n"
    assert findings(bare, code) == [
        internal(1, "com.example.internal.Thing", "use com.example.api.Thing instead", replacement="com.example.api.Thing"),
        internal(2, "com.example.internal.Gone", "must be removed", level="ERROR"),
        internal(3, "com.example.internal.Danger", "no replacement yet", level="ERROR"),
        internal(4, "com.guidewire.hidden.Widget", "internal package without a known replacement"),
    ]


LOGGING = """\
import org.example.log.Logger;
import gw.example.logging.ExampleLogger;
import com.guidewire.example.OtherLogger;

class Route {
    void run(Exception e) {
        System.out.println("start");
        e.printStackTrace();
        String tip = "never call printStackTrace";
        ExampleLogger.info(tip);
    }
}
"""


def test_logger_rule_applies_to_integration_gateway_or_no_product(ruleset):
    other_logger = internal(3, "com.guidewire.example.OtherLogger", "The member does not exist")
    expected = [
        hit(LOGGER, 1, "org.example.log.Logger"),
        hit(LOGGER, 3, "com.guidewire.example.OtherLogger"),
        other_logger,
        hit(LOGGER, 7, "System.out.print"),
        hit(LOGGER, 8, "printStackTrace"),
    ]
    assert findings(ruleset, LOGGING) == expected
    assert findings(ruleset, LOGGING, product="IntegrationGateway") == expected
    assert findings(ruleset, LOGGING, product="PolicyCenter") == [other_logger]


def test_gosu_uses_lines_are_imports(ruleset):
    code = """\
uses com.example.jdbc.Driver
uses com.example.internal.Thing;
uses com.example.sql.*

class Repo {
  var _driver = new Driver()
  var _thing : Thing
}
"""
    thing = internal(2, "com.example.internal.Thing", "Replace it with com.example.api.Thing", replacement="com.example.api.Thing")
    assert findings(ruleset, code, "gosu") == [
        hit(JDBC, 1, "com.example.jdbc.Driver"),
        thing,
        hit(JDBC, 3, "com.example.sql.*"),
        hit(JDBC, 6, "com.example.jdbc.Driver"),
        {**thing, "line": 7},
    ]


def test_rules_without_a_check_or_patterns_produce_nothing(ruleset):
    def disable(r):
        rule_of(r, "JPD-001")["check"] = None
        rule_of(r, "JPD-003")["patterns"] = {}
        r["internal_api"] = {}

    code = "import com.example.jdbc.Driver;\nimport com.example.security.Vault;\nimport com.example.internal.Thing;\nimport com.guidewire.hidden.Widget;\n"
    assert findings(edited(ruleset, disable), code) == []
    assert [f["rule_id"] for f in findings(ruleset, code)] == ["JPD-001", "JPD-003", "JPD-007", "JPD-007"]


def test_clean_code_returns_no_findings_with_the_version_and_limits(ruleset):
    code = "import gw.api.util.DateUtil;\n\nclass Clean {\n    Object now = DateUtil.currentDate();\n}\n"
    assert check_code(ruleset, code, "java") == {"ruleset_version": "9.9.9", "findings": [], "limits": LIMITS}
    assert "imports and qualified names" in LIMITS and "IntelliJ" in LIMITS and "does not replace" in LIMITS
    with pytest.raises(RulesError, match="unknown language 'kotlin'; expected java or gosu"):
        check_code(ruleset, code, "kotlin")


# --- command line ----------------------------------------------------------------------------------


@pytest.fixture
def library(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "library"
    monkeypatch.setenv("GWDOCS_HOME", str(root))
    monkeypatch.setenv("GWDOCS_INDEX", str(tmp_path / "index.sqlite"))
    return root


@pytest.fixture
def imported(library, tmp_path) -> Path:
    import_plugin(plugin_zip(tmp_path / "in"), library)
    return library


def run(capsys, *argv) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def source(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


VIOLATIONS = "import com.example.jdbc.Driver;\nimport com.example.internal.Thing;\n\nclass Repo {\n    Driver d;\n}\n"


def test_rules_check_prints_one_line_per_finding(imported, tmp_path, capsys):
    path = source(tmp_path / "src", "Repo.java", VIOLATIONS)
    assert run(capsys, "rules", "check", str(path)) == (
        1,
        (
            f"{path}:1  ERROR  JPD-001  JDBC is not allowed\n"
            f"{path}:2  WARNING  JPD-007  Replace it with com.example.api.Thing  -> com.example.api.Thing\n"
            f"{path}:5  ERROR  JPD-001  JDBC is not allowed\n"
        ),
        "",
    )


def test_rules_check_json_prints_the_result(imported, tmp_path, capsys):
    path = source(tmp_path / "src", "Repo.java", VIOLATIONS)
    code, out, err = run(capsys, "rules", "check", str(path), "--json")
    assert (code, err) == (1, "")
    assert json.loads(out) == {
        "ruleset_version": "9.9.9",
        "limits": LIMITS,
        "findings": [
            hit(JDBC, 1, "com.example.jdbc.Driver"),
            internal(2, "com.example.internal.Thing", "Replace it with com.example.api.Thing", replacement="com.example.api.Thing"),
            hit(JDBC, 5, "com.example.jdbc.Driver"),
        ],
    }


def test_rules_check_without_findings_exits_zero(imported, tmp_path, capsys):
    path = source(tmp_path / "src", "Clean.java", "class Clean {}\n")
    assert run(capsys, "rules", "check", str(path)) == (0, "no findings\n", "")
    code, out, _ = run(capsys, "rules", "check", str(path), "--json")
    assert (code, json.loads(out)) == (0, {"ruleset_version": "9.9.9", "findings": [], "limits": LIMITS})


@pytest.mark.parametrize("suffix", [".gs", ".gsx", ".gst"])
def test_rules_check_reads_gosu_by_extension(imported, tmp_path, capsys, suffix):
    path = source(tmp_path / "src", f"Repo{suffix}", "uses com.example.jdbc.Driver\n\nvar d = new Driver()\n")
    assert run(capsys, "rules", "check", str(path)) == (1, f"{path}:1  ERROR  JPD-001  JDBC is not allowed\n{path}:3  ERROR  JPD-001  JDBC is not allowed\n", "")


def test_rules_check_findings_do_not_change_with_the_insurancesuite_ruleset(imported, tmp_path, capsys):
    path = source(tmp_path / "src", "Repo.gs", "uses com.example.jdbc.Driver\nuses com.example.internal.Thing\n\nvar d = new Driver()\n")
    before = [run(capsys, "rules", "check", str(path)), run(capsys, "rules", "check", str(path), "--json")]
    import_plugin(suite_zip(tmp_path / "suite"), imported)
    after = [run(capsys, "rules", "check", str(path)), run(capsys, "rules", "check", str(path), "--json")]
    assert after == before
    assert before[0] == (
        1,
        (
            f"{path}:1  ERROR  JPD-001  JDBC is not allowed\n"
            f"{path}:2  WARNING  JPD-007  Replace it with com.example.api.Thing  -> com.example.api.Thing\n"
            f"{path}:4  ERROR  JPD-001  JDBC is not allowed\n"
        ),
        "",
    )


def test_rules_check_needs_a_language_for_other_extensions(imported, tmp_path, capsys):
    path = source(tmp_path / "src", "Repo.txt", "uses com.example.jdbc.Driver\n\nvar d = new Driver()\n")
    assert run(capsys, "rules", "check", str(path)) == (1, "", f"error: {path}: cannot tell the language from the extension; pass --language java or --language gosu\n")
    assert run(capsys, "rules", "check", str(path), "--language", "gosu")[:2] == (
        1,
        f"{path}:1  ERROR  JPD-001  JDBC is not allowed\n{path}:3  ERROR  JPD-001  JDBC is not allowed\n",
    )
    java = source(tmp_path / "src", "Uses.java", "uses com.example.jdbc.Driver\n\nvar d = new Driver()\n")
    assert run(capsys, "rules", "check", str(java)) == (1, f"{java}:1  ERROR  JPD-001  JDBC is not allowed\n", "")


def test_rules_check_without_a_ruleset_asks_for_an_import(library, tmp_path, capsys):
    path = source(tmp_path / "src", "Repo.java", VIOLATIONS)
    assert run(capsys, "rules", "check", str(path)) == (1, "", "error: no Cloud Assurance ruleset imported; run `gwdocs rules import <zip>` with the Cloud Assurances plugin zip\n")
    assert not library.exists()


def test_rules_check_reports_a_missing_file(imported, tmp_path, capsys):
    path = tmp_path / "src" / "Missing.java"
    assert run(capsys, "rules", "check", str(path)) == (1, "", f"error: {path}: not found\n")


def test_rules_check_product_and_test_path(imported, tmp_path, capsys):
    path = source(tmp_path / "src", "Route.java", LOGGING)
    lines = run(capsys, "rules", "check", str(path))[1].splitlines()
    assert [line.split("  ")[2] for line in lines] == ["JPD-005", "JPD-005", "JPD-007", "JPD-005", "JPD-005"]
    assert run(capsys, "rules", "check", str(path), "--product", "integration gateway")[1].splitlines() == lines
    assert run(capsys, "rules", "check", str(path), "--product", "PolicyCenter") == (1, f"{path}:3  WARNING  JPD-007  The member does not exist\n", "")

    disk = "import com.example.io.Disk;\n\nclass T {\n    Disk d = new Disk();\n}\n"
    main = source(tmp_path / "app" / "src" / "main" / "java", "T.java", disk)
    test = source(tmp_path / "app" / "src" / "test" / "java", "T.java", disk)
    assert run(capsys, "rules", "check", str(main)) == (1, f"{main}:4  WARNING  JPD-002  File system access is not allowed\n", "")
    assert run(capsys, "rules", "check", str(test)) == (0, "no findings\n", "")


def test_rules_help_names_the_check_command(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "--help"])
    out = capsys.readouterr().out
    assert exit_info.value.code == 0
    assert "Import a Cloud Assurances plugin zip" in out and "List imported rulesets" in out
    assert "check" in out and "Check a Java or Gosu file" in out
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "check", "--help"])
    out = capsys.readouterr().out
    assert exit_info.value.code == 0
    assert all(option in out for option in ("--language", "--product", "--json", "java,gosu"))
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--help"])
    assert exit_info.value.code == 0 and "Cloud Assurance rules" in capsys.readouterr().out


def test_message_placeholders_take_the_match_and_the_replacement():
    ruleset = {
        "version": "1",
        "settings": {},
        "rules": [
            {
                "id": "JPD-001",
                "check": "jdbc",
                "level": "ERROR",
                "standard": None,
                "message": "Not allowed: {0}",
                "messages": {},
                "applies_to": [],
                "patterns": {"classes": ["com.example.db.Conn"]},
            },
            {
                "id": "JPD-007",
                "check": "internal_api",
                "level": "WARNING",
                "standard": None,
                "message": "",
                "messages": {"fix.with": "Element {0}: use {1}", "notexist": "{0} has no replacement"},
                "applies_to": [],
                "patterns": {},
            },
        ],
        "internal_api": {"com.example.internal.Thing": {"replacement": "com.example.api.Thing", "level": "WARNING"}},
    }
    code = "import com.example.db.Conn;\nimport com.example.internal.Thing;\nimport com.guidewire.hidden.Other;\n"
    assert [(f["line"], f["message"]) for f in findings(ruleset, code)] == [
        (1, "Not allowed: com.example.db.Conn"),
        (2, "Element com.example.internal.Thing: use com.example.api.Thing"),
        (3, "com.guidewire.hidden.Other has no replacement"),
    ]
