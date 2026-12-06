"""Guidewire Cloud Assurance rules: import each plugin release as a versioned, data-only ruleset.

Kept free of Docling, torch and SQLite so the CLI and the MCP server load it cheaply.
"""
from gwdocs.rules.classfile import read_class_strings
from gwdocs.rules.plugin import RulesError, check_of, classify, html_to_text, parse_plugin, read_properties
from gwdocs.rules.store import (
    RULESET_SCHEMA,
    current_ruleset,
    import_plugin,
    list_rulesets,
    read_ruleset,
    rules_dir,
    ruleset_dirs,
)

__all__ = [
    "RULESET_SCHEMA",
    "RulesError",
    "check_of",
    "classify",
    "current_ruleset",
    "html_to_text",
    "import_plugin",
    "list_rulesets",
    "parse_plugin",
    "read_class_strings",
    "read_properties",
    "read_ruleset",
    "rules_dir",
    "ruleset_dirs",
]
