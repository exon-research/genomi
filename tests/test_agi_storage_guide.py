"""Keep the recovery instructions usable against the shipping CLI and schema."""

import re
import shlex
from pathlib import Path

import pytest

from genomi.active_genome_index._agi_schema import MIGRATABLE_SCHEMA_VERSIONS, SCHEMA_VERSION
from genomi.interfaces.cli import build_parser


@pytest.mark.parametrize("name", ["agi-storage.md", "agi-storage.zh-CN.md"])
def test_storage_guide_migration_range_and_maintenance_command(name):
    text = (Path(__file__).parents[1] / "docs" / name).read_text(encoding="utf-8")
    versions = re.search(r"AGI (\d+)–(\d+).*?AGI (\d+)", text)
    assert versions
    oldest, previous, current = map(int, versions.groups())
    assert current == SCHEMA_VERSION
    assert set(range(oldest, previous + 1)) == MIGRATABLE_SCHEMA_VERSIONS - {current}

    commands = re.findall(r"`(genomi [a-z-]+)`", text)
    assert commands
    for command in commands:
        arguments = build_parser().parse_args(shlex.split(command)[1:])
        assert arguments.area == "install"
        assert arguments.libraries == "everything"
        assert not arguments.force
