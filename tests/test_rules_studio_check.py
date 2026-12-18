"""The Gosu text checks of the Guidewire Studio inspections, their merge with the Cloud Assurance checks and
`gwdocs rules check` over both rulesets.

Every rule id, title, message and non-JDK class here is invented: the repository holds no Guidewire data.
"""

import copy
import json
import re
import uuid
from pathlib import Path

import pytest
from test_rules_import import plugin_zip
from test_rules_studio_import import studio_dir

from gwdocs import cli
from gwdocs.rules import (
    LIMITS,
    MISSING_GOSU_RULESET,
    MISSING_RULESET,
    STUDIO_LIMITS,
    RulesError,
    check_all,
    check_code,
    import_plugin,
    import_studio,
    lookup_gosu_error,
    studio_findings,
    studio_rule_checked,
    studio_summary,
)


def rule(rule_id: str, check: str | None, message: str, level: str = "WARNING", classes=(), methods=()) -> dict:
    patterns = {key: list(value) for key, value in (("classes", classes), ("methods", methods)) if value}
    return {
        "id": rule_id,
        "short_name": f"Example{rule_id[-3:]}",
        "title": f"Example rule {rule_id}",
        "plugin": "Example Inspections",
        "group": "Example general",
        "language": "Gosu",
        "level": level,
        "enabled_by_default": True,
        "description": f"Reports example {rule_id}.",
        "message": message,
        "messages": {"error": message} if message else {},
        "standard": None,
        "applies_to": [],
        "check": check,
        "patterns": patterns,
    }


RULES = [
    rule("EX-101", "new_date", "Example: #ref ignores the clock #loc", classes=["java.util.Date", "com.example.util.DateHelper"]),
    rule("EX-102", "where_then_filter", "Example: filtered twice with #ref", "INFO", methods=["haselements", "firstwhere", "first", "where", "wheretypeis", "contains"]),
    rule("EX-103", "where_count", "Example: compare where(...).{0} with care", "INFO", methods=["where", "whereTypeIs", "count", "size", "length", "Count", "int", "byte"]),
    rule("EX-104", "select_then_filter", "Example: filter before select", methods=["firstwhere", "singlewhere", "where", "wheretypeis"]),
    rule("EX-105", "query_intersect", "Example: #ref is slow", classes=["com.example.db.IQuery"], methods=["intersect"]),
    rule("EX-106", "new_entity_bundle", "Example: avoid new #ref", classes=["com.example.bundle.BundleImpl"], methods=["Example"]),
    rule("EX-107", "explicit_commit", "Example: no explicit #ref here", "INFO", classes=["com.example.tx.Bundle"], methods=["commit"]),
    rule(
        "EX-108",
        "big_number",
        "Example: use a literal suffix instead of {0}",
        "INFO",
        classes=["java.math.BigDecimal", "java.math.BigInteger", "java.lang.String"],
        methods=["bd", "bi", "double"],
    ),
    rule("EX-109", "big_number_value_of", "Example: use a literal suffix instead of #ref", "INFO", classes=["java.math.BigDecimal", "java.math.BigInteger"], methods=["valueOf"]),
    rule("EX-110", "driver_manager", "Example call to DriverManager.#ref() #loc", classes=["java.sql.DriverManager"], methods=["ExampleNoiseName", "getconnection"]),
    rule("EX-111", None, "Example: not checked"),
]

STUDIO = {
    "language": "studio",
    "plugin_id": "guidewire-studio",
    "version": "7.7.7",
    "imported_at": "2026-01-01T00:00:00Z",
    "rules": RULES,
    "reference_rules": [],
    "internal_api": {},
    "settings": {},
    "conventions": {"code_style": {}, "live_templates": [], "file_templates": {}, "formatter_samples": {}},
}

STYLE_RULES = [
    rule("EX-121", "redundant_semicolon", None),
    rule("EX-122", "line_length", None, "INFO"),
    rule("EX-123", "private_var_name", "Example: prefix #ref with an underscore", "INFO"),
]
STYLED = {**STUDIO, "rules": RULES + STYLE_RULES}


def by_id(rule_id: str) -> dict:
    return next(item for item in RULES + STYLE_RULES if item["id"] == rule_id)


def hit(rule_id: str, line: int, match: str, message: str) -> dict:
    return {"rule_id": rule_id, "standard": None, "level": by_id(rule_id)["level"], "line": line, "match": match, "message": message}


def only(rule_id: str, **patterns) -> dict:
    """The Studio ruleset with just `rule_id`, its patterns replaced by `patterns` when given."""
    chosen = copy.deepcopy(by_id(rule_id))
    if patterns:
        chosen["patterns"] = patterns
    return {**STUDIO, "rules": [chosen]}


def found(code: str, ruleset: dict = STUDIO) -> list[dict]:
    return studio_findings(ruleset, code)


# --- the ten checks --------------------------------------------------------------------------------


def test_new_date_reports_new_date_without_arguments():
    code = """\
uses java.util.Date
var a = new Date()
var b = new  java.util.Date( )
var c = new Date(1000)
var d = new DateHelper()
var e = Date.now()
"""
    assert found(code) == [
        hit("EX-101", 2, "new Date()", "Example: Date ignores the clock"),
        hit("EX-101", 3, "new java.util.Date()", "Example: Date ignores the clock"),
    ]


def test_where_then_filter_ignores_a_chain_that_starts_at_where_type_is():
    code = "var a = items.whereTypeIs(Foo).single()\nvar b = items.whereTypeIs(Foo).firstWhere(\\ x -> x.Ok)\n"

    assert found(code, only("EX-102")) == []


def test_where_then_filter_reports_a_filtering_call_directly_after_where():
    code = """\
var a = items.where(\\ x -> x.Ok).first()
var b = items.where(\\ x -> x.Ok)
    .HasElements
var c = items.whereTypeIs(Foo).firstWhere(\\ x -> x.Ok)
var d = items.where(\\ x -> x.Ok).map(\\ x -> x.Name)
var e = items.where(\\ x -> x.Ok).toList().first()
var f = items.firstWhere(\\ x -> x.Ok).Name
var g = items.where(\\ x -> call(")")).first()
"""
    assert found(code, only("EX-102")) == [
        hit("EX-102", 1, ".first()", "Example: filtered twice with first"),
        hit("EX-102", 3, ".HasElements", "Example: filtered twice with HasElements"),
        hit("EX-102", 8, ".first()", "Example: filtered twice with first"),
    ]


def test_where_count_reports_a_count_compared_with_zero_or_one():
    code = """\
if (items.where(\\ x -> x.Ok).Count == 0) {}
if (items.where(\\ x -> x.Ok).count() > 1) {}
var n = items.whereTypeIs(Foo).size() != 0
var m = items.where(\\ x -> x.Ok).length <= 1
if (items.where(\\ x -> x.Ok).Count == 2) {}
if (items.where(\\ x -> x.Ok).Count == 10) {}
if (0 == items.where(\\ x -> x.Ok).Count) {}
var k = items.where(\\ x -> x.Ok).Count
var j = items.map(\\ x -> x).Count == 0
"""
    assert found(code, only("EX-103")) == [
        hit("EX-103", 1, ".Count", "Example: compare where(...).Count with care"),
        hit("EX-103", 2, ".count()", "Example: compare where(...).count with care"),
        hit("EX-103", 3, ".size()", "Example: compare where(...).size with care"),
        hit("EX-103", 4, ".length", "Example: compare where(...).length with care"),
    ]


def test_select_then_filter_reports_a_filtering_call_directly_after_select():
    code = """\
var a = query.select().where(\\ x -> x.Ok)
var b = query.select()
  .firstWhere(\\ x -> x.Ok)
var c = query.select().toList()
var d = query.select().first()
var e = items.where(\\ x -> x.Ok).where(\\ y -> y.Ok)
"""
    assert found(code, only("EX-104")) == [
        hit("EX-104", 1, ".where(", "Example: filter before select"),
        hit("EX-104", 3, ".firstWhere(", "Example: filter before select"),
    ]


def test_query_intersect_needs_a_reference_to_the_package_of_a_listed_class():
    calls = "var q = Query.make(Foo).intersect(other)\nvar s = setA.intersect(setB)\n"
    expected = [hit("EX-105", 2, ".intersect(", "Example: intersect is slow"), hit("EX-105", 3, ".intersect(", "Example: intersect is slow")]
    assert found("uses com.example.db.Query\n" + calls) == expected
    assert found("uses com.example.db.*\n" + calls) == expected
    assert found("// a comment\nvar q = com.example.db.Query.make(Foo).intersect(other)\n") == [expected[0]]
    assert found(calls) == []
    assert found('// uses com.example.db.Query\nvar p = "com.example.db."\n' + calls) == []


def test_new_entity_bundle_reports_new_of_a_listed_class_simple_or_qualified():
    code = """\
var a = new BundleImpl(db)
var b = new com.example.bundle.BundleImpl()
var c = new BundleImplFactory()
var d = BundleImpl.current()
"""
    assert found(code) == [
        hit("EX-106", 1, "new BundleImpl(", "Example: avoid new BundleImpl"),
        hit("EX-106", 2, "new com.example.bundle.BundleImpl()", "Example: avoid new BundleImpl"),
    ]


def test_explicit_commit_reports_commit_inside_the_run_with_new_bundle_block_only():
    code = """\
Transaction.runWithNewBundle(\\ bundle -> {
  var x = bundle.add(y)
  // bundle.commit()
  log(")")
  bundle.commit()
}, "user")
bundle.commit()
com.example.tx.Transaction.runWithNewBundle(\\ b -> b.commit())
"""
    assert found(code) == [
        hit("EX-107", 5, ".commit()", "Example: no explicit commit here"),
        hit("EX-107", 8, ".commit()", "Example: no explicit commit here"),
    ]


def test_big_number_reports_a_numeric_or_string_literal_argument_only():
    code = """\
var a = new BigDecimal(10)
var b = new BigDecimal("1.50")
var c = new java.math.BigInteger('7')
var d = new BigDecimal(amount)
var e = new BigDecimal(1, ctx)
var f = new BigDecimal(-2.5)
var g = new String("x")
var h = new BigDecimal("1" + x)
"""
    assert found(code, only("EX-108")) == [
        hit("EX-108", 1, "new BigDecimal(", "Example: use a literal suffix instead of BigDecimal"),
        hit("EX-108", 2, "new BigDecimal(", "Example: use a literal suffix instead of BigDecimal"),
        hit("EX-108", 3, "new java.math.BigInteger(", "Example: use a literal suffix instead of BigInteger"),
        hit("EX-108", 6, "new BigDecimal(", "Example: use a literal suffix instead of BigDecimal"),
    ]


def test_big_number_value_of_reports_a_numeric_literal_argument_only():
    code = """\
var a = BigDecimal.valueOf(10)
var b = java.math.BigInteger.valueOf(3L)
var c = BigDecimal.valueOf(amount)
var d = BigDecimal.valueOf("1")
var e = Integer.valueOf(1)
"""
    assert found(code, only("EX-109")) == [
        hit("EX-109", 1, "BigDecimal.valueOf(", "Example: use a literal suffix instead of valueOf"),
        hit("EX-109", 2, "java.math.BigInteger.valueOf(", "Example: use a literal suffix instead of valueOf"),
    ]


def test_driver_manager_reports_get_connection_on_the_listed_class():
    code = """\
uses java.sql.DriverManager
var c = DriverManager.getConnection(url)
var d = java.sql.DriverManager.getConnection(url, user, pw)
var e = DriverManager.getDrivers()
var f = pool.getConnection()
"""
    assert found(code) == [
        hit("EX-110", 2, "DriverManager.getConnection(", "Example call to DriverManager.getConnection()"),
        hit("EX-110", 3, "java.sql.DriverManager.getConnection(", "Example call to DriverManager.getConnection()"),
    ]


# --- the three style checks ------------------------------------------------------------------------


def test_redundant_semicolon_reports_a_semicolon_that_ends_a_line():
    code = """\
var a = 1;
var s = "x;"
var c = 'y;'
var t = 2 // note;
/* z; */
foo(); bar()
foo(); bar();
var u = 3;   \t
var w = 4; // trailing note
var block = \\ x -> { print(x); return x; }
var m = \"\"\"text;
;\"\"\"
"""
    message = "Example rule EX-121"
    assert found(code, only("EX-121")) == [
        hit("EX-121", 1, ";", message),
        hit("EX-121", 7, ";", message),
        hit("EX-121", 8, ";", message),
        hit("EX-121", 9, ";", message),
    ]


def test_redundant_semicolon_spares_the_last_uses_line_and_the_body_of_an_if_without_braces():
    code = """\
package com.example;
uses com.example.util.Helper;
uses com.example.util.Other;

if (ready) return;
  else if (late) stop();
if (ready) { stop(); return value; }
return value;
});
if (ready) {
  stop();
}
"""
    message = "Example rule EX-121"
    assert found(code, only("EX-121")) == [hit("EX-121", line, ";", message) for line in (1, 2, 8, 9, 11)]


def test_line_length_reports_a_line_longer_than_120_characters_with_its_length():
    lines = [
        "x" * 120,
        "y" * 121,
        "var a = 1" + " " * 115,
        "var b = " + "c" * 102 + " // notexyz",
        'var s = "' + "s" * 125 + '"',
        "/* " + "w" * 130 + " */",
        "  " + "z" * 119,
    ]
    assert [len(line) for line in lines] == [120, 121, 124, 121, 135, 136, 121]
    message = "Example rule EX-122"
    assert found("\r\n".join(lines) + "\r\n", only("EX-122")) == [
        hit("EX-122", 2, "121/120", message),
        hit("EX-122", 4, "121/120", message),
        hit("EX-122", 5, "135/120", message),
        hit("EX-122", 6, "136/120", message),
        hit("EX-122", 7, "121/120", message),
    ]


def test_private_var_name_reports_a_private_field_without_an_underscore():
    code = """\
class Example {
  private var _ok : int
  private var bad : int
  var plain : String
  public var Visible : String
  protected var shared : int
  internal var pkg : int
  private static var NAME = 1
  @Example("x")
  final private static var later = 3
  var _fine = 4
  // private var commented
  var s = "private var quoted"
  private function helper() {
    var local = 1
  }
  function run() {
    var visitor = new Visitor() {
      var seen = 0
    }
    var block = \\ -> { var inner = 1 }
  }
  static class Inner {
    var count : int
  }
}
"""

    def named(line: int, name: str) -> dict:
        return hit("EX-123", line, name, f"Example: prefix {name} with an underscore")

    assert found(code, only("EX-123")) == [
        named(3, "bad"),
        named(4, "plain"),
        named(8, "NAME"),
        named(10, "later"),
        named(13, "s"),
        named(19, "seen"),
        named(24, "count"),
    ]


def test_the_style_checks_need_no_patterns_and_are_listed_as_checked():
    assert all(studio_rule_checked(item) and item["patterns"] == {} for item in STYLE_RULES)
    assert [item["checked"] for item in studio_summary(STYLED)["rules"]] == [True] * 10 + [False] + [True] * 3


# --- details shared by the checks ------------------------------------------------------------------


def test_matches_inside_comments_and_string_literals_are_not_reported():
    code = """\
uses com.example.db.Query
// var a = new Date()
/* items.where(\\ x -> x).first() and items.where(\\ x -> x).Count == 0
   query.select().where(\\ x -> x) and q.intersect(o) */
var s = "new BundleImpl() new BigDecimal(1) BigDecimal.valueOf(1) DriverManager.getConnection(u)"
var t = \"\"\"runWithNewBundle(\\ b -> b.commit())\"\"\"
"""
    assert found(code) == []


def test_findings_are_ordered_by_line_then_rule_id():
    code = "var a = DriverManager.getConnection(new Date().toString())\nvar b = new Date()\n"
    assert found(code) == [
        hit("EX-101", 1, "new Date()", "Example: Date ignores the clock"),
        hit("EX-110", 1, "DriverManager.getConnection(", "Example call to DriverManager.getConnection()"),
        hit("EX-101", 2, "new Date()", "Example: Date ignores the clock"),
    ]


@pytest.mark.parametrize(
    ("rule_id", "patterns", "code"),
    [
        ("EX-101", {"classes": ["com.example.util.DateHelper"]}, "var a = new Date()\n"),
        ("EX-102", {"methods": ["first", "haselements"]}, "var a = items.where(\\ x -> x).first()\n"),
        ("EX-103", {"methods": ["where", "int"]}, "var a = items.where(\\ x -> x).Count == 0\n"),
        ("EX-104", {"methods": ["first"]}, "var a = q.select().where(\\ x -> x)\n"),
        ("EX-105", {"methods": ["intersect"]}, "uses com.example.db.Query\nvar a = q.intersect(o)\n"),
        ("EX-106", {"methods": ["Example"]}, "var a = new BundleImpl()\n"),
        ("EX-107", {"classes": ["com.example.tx.Bundle"]}, "runWithNewBundle(\\ b -> b.commit())\n"),
        ("EX-108", {"classes": ["java.lang.String"]}, "var a = new BigDecimal(1)\n"),
        ("EX-109", {"classes": ["java.math.BigDecimal"]}, "var a = BigDecimal.valueOf(1)\n"),
        ("EX-110", {"classes": ["java.sql.DriverManager"], "methods": ["ExampleNoiseName"]}, "var a = DriverManager.getConnection(u)\n"),
    ],
)
def test_a_rule_whose_needed_names_are_missing_is_not_checked(rule_id, patterns, code):
    assert studio_rule_checked(by_id(rule_id)) is True
    assert len(found(code, only(rule_id))) == 1
    ruleset = only(rule_id, **patterns)
    assert studio_rule_checked(ruleset["rules"][0]) is False
    assert found(code, ruleset) == []


def test_rules_without_a_known_check_are_not_checked():
    assert studio_rule_checked(by_id("EX-111")) is False
    assert studio_rule_checked({**by_id("EX-101"), "check": "unknown_check"}) is False


def test_studio_summary_lists_every_inspection_with_whether_it_is_checked():
    summary = studio_summary(STUDIO)
    assert set(summary) == {"version", "imported_at", "rules"}
    assert (summary["version"], summary["imported_at"]) == ("7.7.7", "2026-01-01T00:00:00Z")
    assert [item["id"] for item in summary["rules"]] == [item["id"] for item in RULES]
    assert summary["rules"][0] == {
        "id": "EX-101",
        "title": "Example rule EX-101",
        "group": "Example general",
        "language": "Gosu",
        "level": "WARNING",
        "enabled_by_default": True,
        "description": "Reports example EX-101.",
        "checked": True,
    }
    assert [item["checked"] for item in summary["rules"]] == [True] * 10 + [False]


# --- merge with the Cloud Assurance ruleset --------------------------------------------------------


@pytest.fixture(scope="module")
def assurance(tmp_path_factory) -> dict:
    root = tmp_path_factory.mktemp("assurance")
    return import_plugin(plugin_zip(root / "in"), root / "library")["ruleset"]


GOSU = "uses com.example.jdbc.Driver\n\nvar d = new Date()\nvar c = DriverManager.getConnection(new Driver())\n"
JDBC = {"rule_id": "JPD-001", "standard": "IS-EXM-0001", "level": "ERROR", "message": "JDBC is not allowed"}


def test_gosu_merges_the_findings_of_both_rulesets_by_line_then_rule_id(assurance):
    result = check_all(assurance, STUDIO, GOSU, "gosu")
    assert result == {
        "ruleset_version": "9.9.9",
        "studio_version": "7.7.7",
        "limits": f"{LIMITS} {STUDIO_LIMITS}",
        "findings": [
            {**JDBC, "line": 1, "match": "com.example.jdbc.Driver"},
            hit("EX-101", 3, "new Date()", "Example: Date ignores the clock"),
            hit("EX-110", 4, "DriverManager.getConnection(", "Example call to DriverManager.getConnection()"),
            {**JDBC, "line": 4, "match": "com.example.jdbc.Driver"},
        ],
    }
    assert "without type information" in STUDIO_LIMITS and "false positives" in STUDIO_LIMITS


def test_gosu_with_only_one_ruleset_runs_only_its_checks(assurance):
    assert check_all(None, STUDIO, GOSU, "gosu") == {
        "ruleset_version": None,
        "studio_version": "7.7.7",
        "limits": STUDIO_LIMITS,
        "findings": [
            hit("EX-101", 3, "new Date()", "Example: Date ignores the clock"),
            hit("EX-110", 4, "DriverManager.getConnection(", "Example call to DriverManager.getConnection()"),
        ],
    }
    assert check_all(assurance, None, GOSU, "gosu") == check_code(assurance, GOSU, "gosu")


def test_java_never_runs_the_studio_checks_and_needs_the_cloud_assurance_ruleset(assurance):
    code = "import com.example.jdbc.Driver;\n\nclass A {\n    Object d = new Date();\n    Driver x;\n}\n"
    assert check_all(assurance, STUDIO, code, "java") == check_code(assurance, code, "java")
    assert "studio_version" not in check_all(assurance, STUDIO, code, "java")
    with pytest.raises(RulesError) as error:
        check_all(None, STUDIO, code, "java")
    assert str(error.value) == MISSING_RULESET


def test_the_style_checks_leave_the_other_findings_and_java_unchanged(assurance):
    clean = 'uses com.example.db.Query\n// var a = 1;\nvar s = "x;"\nvar q = Query.make(Foo).intersect(other)\n'
    for code in (GOSU, clean):
        assert check_all(assurance, STYLED, code, "gosu") == check_all(assurance, STUDIO, code, "gosu")
    assert check_all(assurance, STYLED, GOSU, "gosu")["findings"] == [
        {**JDBC, "line": 1, "match": "com.example.jdbc.Driver"},
        hit("EX-101", 3, "new Date()", "Example: Date ignores the clock"),
        hit("EX-110", 4, "DriverManager.getConnection(", "Example call to DriverManager.getConnection()"),
        {**JDBC, "line": 4, "match": "com.example.jdbc.Driver"},
    ]
    java = "import com.example.jdbc.Driver;\n\nclass A {\n    private int count = 1;\n    Object d = new Date();\n" + "    // " + "x" * 130 + "\n}\n"
    assert check_all(assurance, STYLED, java, "java") == check_code(assurance, java, "java")
    assert [finding["rule_id"] for finding in check_code(assurance, java, "java")["findings"]] == ["JPD-001"]


STYLE_SAMPLE = "uses com.example.jdbc.Driver\n\nclass Example {\n  var count = new Date();\n  // " + "x" * 126 + "\n}\n"


def test_style_false_leaves_out_only_the_three_style_checks(assurance):
    jdbc = {**JDBC, "line": 1, "match": "com.example.jdbc.Driver"}
    new_date = hit("EX-101", 4, "new Date()", "Example: Date ignores the clock")
    assert check_all(assurance, STYLED, STYLE_SAMPLE, "gosu") == {
        "ruleset_version": "9.9.9",
        "studio_version": "7.7.7",
        "limits": f"{LIMITS} {STUDIO_LIMITS}",
        "findings": [
            jdbc,
            new_date,
            hit("EX-121", 4, ";", "Example rule EX-121"),
            hit("EX-123", 4, "count", "Example: prefix count with an underscore"),
            hit("EX-122", 5, "131/120", "Example rule EX-122"),
        ],
    }
    assert check_all(assurance, STYLED, STYLE_SAMPLE, "gosu", style=False) == {
        "ruleset_version": "9.9.9",
        "studio_version": "7.7.7",
        "limits": f"{LIMITS} {STUDIO_LIMITS}",
        "findings": [jdbc, new_date],
    }
    assert check_all(None, STYLED, STYLE_SAMPLE, "gosu", style=False) == {
        "ruleset_version": None,
        "studio_version": "7.7.7",
        "limits": STUDIO_LIMITS,
        "findings": [new_date],
    }
    assert check_all(assurance, STYLED, STYLE_SAMPLE, "gosu", style=True) == check_all(assurance, STYLED, STYLE_SAMPLE, "gosu")
    assert studio_findings(STYLED, STYLE_SAMPLE, style=False) == studio_findings(STUDIO, STYLE_SAMPLE) == [new_date]
    assert check_all(assurance, STYLED, GOSU, "gosu", style=False) == check_all(assurance, STUDIO, GOSU, "gosu")
    with pytest.raises(TypeError):
        check_all(assurance, STYLED, STYLE_SAMPLE, "gosu", None, None, False)
    with pytest.raises(TypeError):
        studio_findings(STYLED, STYLE_SAMPLE, False)


def test_style_false_leaves_java_unchanged(assurance):
    java = "import com.example.jdbc.Driver;\n\nclass A {\n    private int count = 1;\n    Object d = new Date();\n" + "    // " + "x" * 130 + "\n}\n"
    assert check_all(assurance, STYLED, java, "java", style=False) == check_all(assurance, STYLED, java, "java") == check_code(assurance, java, "java")


def test_studio_summary_marks_only_the_style_checks_with_style():
    rules = studio_summary(STYLED)["rules"]
    assert [item["id"] for item in rules if "style" in item] == ["EX-121", "EX-122", "EX-123"]
    assert rules[-3] == {
        "id": "EX-121",
        "title": "Example rule EX-121",
        "group": "Example general",
        "language": "Gosu",
        "level": "WARNING",
        "enabled_by_default": True,
        "description": "Reports example EX-121.",
        "checked": True,
        "style": True,
    }
    assert all(item["style"] is True for item in rules[-3:])
    assert rules[0] == studio_summary(STUDIO)["rules"][0] and "style" not in rules[0]


def test_gosu_without_either_ruleset_names_both_imports():
    with pytest.raises(RulesError) as error:
        check_all(None, None, GOSU, "gosu")
    assert str(error.value) == MISSING_GOSU_RULESET
    assert "`gwdocs rules import <zip>`" in MISSING_GOSU_RULESET and "`gwdocs rules import <application directory>`" in MISSING_GOSU_RULESET
    with pytest.raises(RulesError, match="unknown language 'kotlin'; expected java or gosu"):
        check_all(None, STUDIO, GOSU, "kotlin")


# --- command line ----------------------------------------------------------------------------------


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


def source(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


SAMPLE = "uses com.example.jdbc.Driver\n\nvar d = new Date()\nvar e = new Date(1)\nvar q = Query.make(X).intersect(o)\n"


def test_rules_check_on_gosu_with_only_the_studio_ruleset(library, tmp_path, capsys):
    import_studio(studio_dir(tmp_path / "app"), library)
    path = source(tmp_path / "src", "Sample.gs", SAMPLE)

    assert run(capsys, "rules", "check", str(path)) == (1, f"{path}:3  WARNING  XT-026  Use the example date utility\n", "")
    code, out, err = run(capsys, "rules", "check", str(path), "--json")
    assert (code, err) == (1, "")
    assert json.loads(out) == {
        "ruleset_version": None,
        "studio_version": "7.7.7",
        "limits": STUDIO_LIMITS,
        "findings": [
            {"rule_id": "XT-026", "standard": None, "level": "WARNING", "line": 3, "match": "new Date()", "message": "Use the example date utility"},
        ],
    }
    clean = source(tmp_path / "src", "Clean.gs", "var d = new Date(1)\n")
    assert run(capsys, "rules", "check", str(clean)) == (0, "no findings\n", "")


def test_rules_check_reports_a_redundant_semicolon_and_an_older_studio_ruleset_needs_a_new_import(library, tmp_path, capsys):
    app = studio_dir(tmp_path / "app")
    import_studio(app, library)
    path = source(tmp_path / "src", "Semi.gs", "var d = new Date();\nvar e = 1\n")
    reported = (1, f"{path}:1  INFO  XT-009  Example semicolon\n{path}:1  WARNING  XT-026  Use the example date utility\n", "")
    assert run(capsys, "rules", "check", str(path)) == reported

    stored = library / "rules" / "studio" / "7.7.7" / "ruleset.json"
    older = json.loads(stored.read_text(encoding="utf-8"))
    next(item for item in older["rules"] if item["id"] == "XT-009")["check"] = None
    stored.write_text(json.dumps(older), encoding="utf-8")
    assert run(capsys, "rules", "check", str(path)) == (1, f"{path}:1  WARNING  XT-026  Use the example date utility\n", "")

    assert run(capsys, "rules", "import", str(app))[0] == 0
    assert run(capsys, "rules", "check", str(path)) == reported


def test_rules_check_on_gosu_merges_both_rulesets(library, tmp_path, capsys):
    import_plugin(plugin_zip(tmp_path / "zip"), library)
    import_studio(studio_dir(tmp_path / "app"), library)
    path = source(tmp_path / "src", "Sample.gs", SAMPLE)

    assert run(capsys, "rules", "check", str(path)) == (1, (f"{path}:1  ERROR  JPD-001  JDBC is not allowed\n{path}:3  WARNING  XT-026  Use the example date utility\n"), "")


def test_rules_check_on_java_is_unchanged_by_a_studio_ruleset(library, tmp_path, capsys):
    import_plugin(plugin_zip(tmp_path / "zip"), library)
    path = source(tmp_path / "src", "Repo.java", "import com.example.jdbc.Driver;\n\nclass Repo {\n    Object d = new Date();\n}\n")
    before = (run(capsys, "rules", "check", str(path)), run(capsys, "rules", "check", str(path), "--json"))

    import_studio(studio_dir(tmp_path / "app"), library)

    assert (run(capsys, "rules", "check", str(path)), run(capsys, "rules", "check", str(path), "--json")) == before
    assert before[0] == (1, f"{path}:1  ERROR  JPD-001  JDBC is not allowed\n", "")


def test_rules_check_java_with_only_the_studio_ruleset_still_needs_the_plugin(library, tmp_path, capsys):
    import_studio(studio_dir(tmp_path / "app"), library)
    path = source(tmp_path / "src", "Repo.java", "class Repo {}\n")
    assert run(capsys, "rules", "check", str(path)) == (1, "", f"error: {MISSING_RULESET}\n")


def test_rules_check_on_gosu_without_rulesets_names_both_imports(library, tmp_path, capsys):
    path = source(tmp_path / "src", "Sample.gs", SAMPLE)
    assert run(capsys, "rules", "check", str(path)) == (1, "", f"error: {MISSING_GOSU_RULESET}\n")
    assert not library.exists()


def test_rules_check_help_names_the_studio_checks(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "check", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert exit_info.value.code == 0
    assert "Check a Java or Gosu file" in out and "Studio" in out


def test_rules_check_help_describes_no_style(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rules", "check", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert exit_info.value.code == 0
    assert ("--no-style leave out the Guidewire Studio style checks (XT-009 redundant semicolon, XT-005 line length, XT-019 private field name), which are on by default") in out


STYLED_GOSU = "var d = new Date();\nvar e = 1;\n"
SEMICOLON = "INFO  XT-009  Example semicolon"
NEW_DATE_LINE = "WARNING  XT-026  Use the example date utility"
NEW_DATE_FINDING = {"rule_id": "XT-026", "standard": None, "level": "WARNING", "line": 1, "match": "new Date()", "message": "Use the example date utility"}


def semicolon_finding(line: int) -> dict:
    return {"rule_id": "XT-009", "standard": None, "level": "INFO", "line": line, "match": ";", "message": "Example semicolon"}


def as_json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def test_rules_check_no_style_leaves_out_the_style_findings(library, tmp_path, capsys):
    import_studio(studio_dir(tmp_path / "app"), library)
    path = source(tmp_path / "src", "Styled.gs", STYLED_GOSU)

    assert run(capsys, "rules", "check", str(path)) == (1, f"{path}:1  {SEMICOLON}\n{path}:1  {NEW_DATE_LINE}\n{path}:2  {SEMICOLON}\n", "")
    assert run(capsys, "rules", "check", str(path), "--no-style") == (1, f"{path}:1  {NEW_DATE_LINE}\n", "")
    result = {"ruleset_version": None, "studio_version": "7.7.7", "findings": [], "limits": STUDIO_LIMITS}
    assert run(capsys, "rules", "check", str(path), "--json") == (1, as_json({**result, "findings": [semicolon_finding(1), NEW_DATE_FINDING, semicolon_finding(2)]}), "")
    assert run(capsys, "rules", "check", str(path), "--json", "--no-style") == (1, as_json({**result, "findings": [NEW_DATE_FINDING]}), "")


def test_rules_check_no_style_on_only_style_findings_prints_what_a_clean_file_prints(library, tmp_path, capsys):
    import_studio(studio_dir(tmp_path / "app"), library)
    path = source(tmp_path / "src", "Semi.gs", "var e = 1;\n")
    clean = source(tmp_path / "src", "Clean.gs", "var e = 1\n")

    assert run(capsys, "rules", "check", str(path)) == (1, f"{path}:1  {SEMICOLON}\n", "")
    assert run(capsys, "rules", "check", str(path), "--no-style") == run(capsys, "rules", "check", str(clean)) == (0, "no findings\n", "")
    clean_json = run(capsys, "rules", "check", str(clean), "--json")
    assert run(capsys, "rules", "check", str(path), "--json", "--no-style") == clean_json
    assert clean_json == (0, as_json({"ruleset_version": None, "studio_version": "7.7.7", "findings": [], "limits": STUDIO_LIMITS}), "")


def test_rules_check_default_output_is_unchanged_and_java_ignores_no_style(library, tmp_path, capsys):
    import_plugin(plugin_zip(tmp_path / "zip"), library)
    import_studio(studio_dir(tmp_path / "app"), library)
    gosu = source(tmp_path / "src", "Styled.gs", "uses com.example.jdbc.Driver\n" + STYLED_GOSU)
    java = source(tmp_path / "src", "Repo.java", "import com.example.jdbc.Driver;\n\nclass Repo {\n    private int count = 1;\n}\n")

    assert run(capsys, "rules", "check", str(gosu)) == (
        1,
        (f"{gosu}:1  ERROR  JPD-001  JDBC is not allowed\n{gosu}:2  {SEMICOLON}\n{gosu}:2  {NEW_DATE_LINE}\n{gosu}:3  {SEMICOLON}\n"),
        "",
    )
    jdbc = {"rule_id": "JPD-001", "standard": "IS-EXM-0001", "level": "ERROR", "line": 1, "match": "com.example.jdbc.Driver", "message": "JDBC is not allowed"}
    assert run(capsys, "rules", "check", str(gosu), "--json") == (
        1,
        as_json(
            {
                "ruleset_version": "9.9.9",
                "studio_version": "7.7.7",
                "findings": [jdbc, semicolon_finding(2), {**NEW_DATE_FINDING, "line": 2}, semicolon_finding(3)],
                "limits": f"{LIMITS} {STUDIO_LIMITS}",
            }
        ),
        "",
    )

    java_text = (1, f"{java}:1  ERROR  JPD-001  JDBC is not allowed\n", "")
    assert run(capsys, "rules", "check", str(java)) == run(capsys, "rules", "check", str(java), "--no-style") == java_text
    java_json = run(capsys, "rules", "check", str(java), "--json")
    assert run(capsys, "rules", "check", str(java), "--json", "--no-style") == java_json
    assert java_json == (1, as_json({"ruleset_version": "9.9.9", "findings": [jdbc], "limits": LIMITS}), "")


# --- Gosu compiler messages ------------------------------------------------------------------------

CATALOG = {
    "EX_CODE_7": "Example code seven",
    "EX_PREFIXED": "ex_code{0}",
    "MSG_EX_UNKNOWN_SYMBOL": "Example symbol {0} is not known",
    "MSG_EX_UNKNOWN": "Example {0} is not known",
    "MSG_EX_ARGUMENTS": "Expected {0} example arguments but found {1,number,integer}",
    "MSG_EX_QUOTED": "Cannot use ''{0}'' as an example value",
    "MSG_EX_CALL": "Example.call() needs {0}",
    "MSG_EX_TWELVE": "Twelve {0} x",
    "MSG_EX_ELEVEN": "Eleven {0}.",
    "MSG_EX_SHORT": "Late {0}",
}
ERRORS = {**STUDIO, "gosu_errors": CATALOG}


def keys(text: str, **options) -> list[str]:
    return [match["key"] for match in lookup_gosu_error(ERRORS, text, **options)["matches"]]


def test_lookup_gosu_error_returns_the_version_text_matches_and_truncated():
    assert lookup_gosu_error(ERRORS, "EX_CODE_7") == {
        "version": "7.7.7",
        "text": "EX_CODE_7",
        "matches": [{"key": "EX_CODE_7", "message": "Example code seven"}, {"key": "EX_PREFIXED", "message": "ex_code{0}"}],
        "truncated": False,
    }


def test_lookup_gosu_error_puts_the_exact_key_first():
    assert keys("  EX_CODE_7 ") == ["EX_CODE_7", "EX_PREFIXED"]
    assert keys("MSG_EX_SHORT") == ["MSG_EX_SHORT"]


def test_lookup_gosu_error_matches_templates_with_placeholders_longest_first():
    assert keys("Example symbol fooBar is not known") == ["MSG_EX_UNKNOWN_SYMBOL", "MSG_EX_UNKNOWN"]
    assert keys("  EXAMPLE SYMBOL fooBar IS NOT KNOWN \n") == ["MSG_EX_UNKNOWN_SYMBOL", "MSG_EX_UNKNOWN"]
    assert keys("Expected 2 example arguments but found 3") == ["MSG_EX_ARGUMENTS"]
    assert keys("Cannot use 'x' as an example value") == ["MSG_EX_QUOTED"]
    assert keys("Example.call() needs y") == ["MSG_EX_CALL"]
    assert keys("Examplexcall() needs y") == []
    assert keys("Late thing") == ["MSG_EX_SHORT"]


def test_lookup_gosu_error_accepts_a_message_inside_build_output_only_for_templates_of_twelve_characters():
    assert keys("Foo.gs:12: error: Example symbol fooBar is not known") == ["MSG_EX_UNKNOWN_SYMBOL", "MSG_EX_UNKNOWN"]
    assert keys("Foo.gs:1: error: Twelve abc x") == ["MSG_EX_TWELVE"]
    assert keys("Foo.gs:1: error: Eleven abc.") == []
    assert keys("Foo.gs:3: error: Late thing") == []


def test_lookup_gosu_error_falls_back_to_shared_words_only_without_a_key_or_template_match():
    assert keys("this symbol was never known anywhere") == ["MSG_EX_UNKNOWN_SYMBOL"]
    assert keys("example symbol known arguments") == ["MSG_EX_UNKNOWN_SYMBOL", "MSG_EX_UNKNOWN", "MSG_EX_ARGUMENTS"]
    assert keys("Cannot use 'example arguments' as an example value") == ["MSG_EX_QUOTED"]


def test_lookup_gosu_error_ignores_placeholders_and_needs_two_shared_words():
    assert keys("number integer") == []
    assert keys("nothing in common here") == []
    assert lookup_gosu_error(ERRORS, "symbol only")["matches"] == []


def test_lookup_gosu_error_marks_truncated_beyond_the_limit():
    data = lookup_gosu_error(ERRORS, "Example symbol fooBar is not known", limit=1)
    assert (data["matches"], data["truncated"]) == ([{"key": "MSG_EX_UNKNOWN_SYMBOL", "message": "Example symbol {0} is not known"}], True)
    assert lookup_gosu_error(ERRORS, "Example symbol fooBar is not known", limit=2)["truncated"] is False


def test_lookup_gosu_error_compiles_each_template_once_over_repeated_lookups(monkeypatch):
    # Given
    marker = uuid.uuid4().hex
    catalog = {f"MSG_EX_{index}": f"Example {marker} template {index} with {{0}}" for index in range(600)}
    ruleset = {**STUDIO, "gosu_errors": catalog}
    compiled = []
    compile_regex = re.compile

    def counting(pattern, flags=0):
        compiled.append(pattern)
        return compile_regex(pattern, flags)

    monkeypatch.setattr(re, "compile", counting)

    # When
    first = lookup_gosu_error(ruleset, f"Example {marker} template 7 with thing")
    second = lookup_gosu_error(ruleset, f"Example {marker} template 7 with thing")

    # Then
    assert first == second
    assert first["matches"] == [{"key": "MSG_EX_7", "message": catalog["MSG_EX_7"]}]
    assert len(compiled) == len(set(compiled)) == len(catalog)
