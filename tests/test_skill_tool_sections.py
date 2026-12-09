"""Parity test: every operation in a tool_catalog.json fragment must have a
matching `### <op_name>` subsection in the skill markdown that the op's
`skill` field points at.

This is a permanent drift guard. It catches:
- tool_catalog ops missing from skill markdown
- skill markdown subsections whose op has been deleted from the catalog
- typos in op_name between the two sources

The test does NOT validate the prose content — it only validates structural
parity (presence of headings). Prose quality is a human-review concern.
"""
from __future__ import annotations

import json
import unittest
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR_PREFIX = "skills/"


def _collect_ops_by_skill() -> dict[str, set[str]]:
    """Group every op_name by the skill doc it declares in `skill` field."""
    by_skill: dict[str, set[str]] = defaultdict(set)
    for catalog_path in sorted(REPO_ROOT.glob("src/genomi/**/tool_catalog.json")):
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        for op_name, op in (catalog.get("operations") or {}).items():
            skill = (op or {}).get("skill", "")
            if not isinstance(skill, str) or not skill.startswith(SKILL_DIR_PREFIX):
                continue
            by_skill[skill].add(op_name)
    return by_skill


def _collect_operation_mutability() -> dict[str, bool]:
    operations: dict[str, bool] = {}
    for catalog_path in sorted(REPO_ROOT.glob("src/genomi/**/tool_catalog.json")):
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        for op_name, op in (catalog.get("operations") or {}).items():
            operations[op_name] = bool((op or {}).get("mutating"))
    return operations


def _skill_frontmatter(skill_path: Path) -> dict[str, object]:
    lines = skill_path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    metadata: dict[str, object] = {}
    tools: list[str] = []
    in_tools = False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("tools:"):
            in_tools = True
            continue
        if in_tools and line.startswith("  - "):
            tools.append(line[4:].strip())
            continue
        if line and not line.startswith(" ") and ":" in line:
            in_tools = False
            key, value = line.split(":", 1)
            metadata[key.strip()] = value.strip()
    metadata["tools"] = tools
    return metadata


def _skill_subsection_op_names(skill_path: Path) -> set[str]:
    """Return all `### <op_name>` subsection headings in a skill markdown file."""
    headings: set[str] = set()
    if not skill_path.exists():
        return headings
    for line in skill_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("### "):
            heading = line[4:].strip()
            # Op names look like `namespace.action`; ignore narrative headings
            # that happen to start with `### ` but have no dot.
            if "." in heading:
                headings.add(heading)
    return headings


def _load_skill_params_builder():
    """Load scripts/build_skill_params.py by path (scripts is not a package)."""
    import importlib.util

    module_path = REPO_ROOT / "scripts" / "build_skill_params.py"
    spec = importlib.util.spec_from_file_location("_genomi_build_skill_params_under_test", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SkillToolSectionParityTests(unittest.TestCase):
    """For each capability, the skill doc must have a `### <op_name>` per op."""

    def test_every_catalog_op_has_a_skill_doc_subsection(self) -> None:
        by_skill = _collect_ops_by_skill()
        self.assertGreater(len(by_skill), 0, "no skill-doc-targeted ops found")
        problems: list[str] = []
        for skill_rel, expected_ops in sorted(by_skill.items()):
            skill_path = REPO_ROOT / skill_rel
            if not skill_path.exists():
                problems.append(f"missing skill doc: {skill_rel}")
                continue
            present = _skill_subsection_op_names(skill_path)
            missing = expected_ops - present
            if missing:
                problems.append(
                    f"{skill_rel} is missing `### <op>` subsection for: "
                    + ", ".join(sorted(missing))
                )
        self.assertEqual(problems, [], msg="\n  ".join(["skill/catalog drift:", *problems]))

    def test_no_orphan_op_subsections_in_skill_docs(self) -> None:
        """A skill doc must not carry `### <op_name>` for an op that no
        tool_catalog.json declares — those are stale rows from a deleted op.
        """
        all_known_ops: set[str] = set()
        for catalog_path in sorted(REPO_ROOT.glob("src/genomi/**/tool_catalog.json")):
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            all_known_ops.update((catalog.get("operations") or {}).keys())

        problems: list[str] = []
        for skill_path in sorted(REPO_ROOT.glob("skills/**/SKILL.md")):
            for heading in _skill_subsection_op_names(skill_path):
                if heading not in all_known_ops:
                    problems.append(
                        f"{skill_path.relative_to(REPO_ROOT)} has orphan "
                        f"`### {heading}` — no tool_catalog.json declares it"
                    )
        self.assertEqual(problems, [], msg="\n  ".join(["orphan op subsections:", *problems]))

    def test_tool_sections_state_the_parameters_of_the_tool_schema(self) -> None:
        """Capability tools are dispatched through genomi.invoke, so the skill
        document is where a host reads their parameter names. Each section's
        Params line is generated by scripts/build_skill_params.py.
        """
        builder = _load_skill_params_builder()
        stale = [
            str(skill_path.relative_to(REPO_ROOT))
            for skill_path in builder.skill_documents()
            if builder.with_params_lines(skill_path.read_text(encoding="utf-8"))
            != skill_path.read_text(encoding="utf-8")
        ]
        self.assertEqual(stale, [], msg="run `python scripts/build_skill_params.py`")
        genotype_support = builder.params_line("active_genome_index.classify_genotype_support")
        self.assertTrue(
            genotype_support.startswith(
                "**Params**: `chrom` (string, required); `pos` (integer, required); "
                "`ref` (string, required); `alt` (string, required); "
            ),
            genotype_support,
        )
        self.assertIn("`min_depth` (integer, default 10)", genotype_support)
        self.assertIn("`agi_path` (path, taken from the session when omitted)", genotype_support)
        self.assertIn(genotype_support, (REPO_ROOT / "skills/variant-evidence/SKILL.md").read_text(encoding="utf-8"))

    def test_skill_frontmatter_mutating_matches_exposed_operations(self) -> None:
        by_skill = _collect_ops_by_skill()
        operation_mutating = _collect_operation_mutability()
        problems: list[str] = []
        for skill_path in sorted(REPO_ROOT.glob("skills/**/SKILL.md")):
            frontmatter = _skill_frontmatter(skill_path)
            if "mutating" not in frontmatter:
                continue
            exposed_ops = set(by_skill.get(skill_path.relative_to(REPO_ROOT).as_posix(), set()))
            exposed_ops.update(
                tool
                for tool in frontmatter.get("tools", [])
                if isinstance(tool, str) and tool in operation_mutating
            )
            if not exposed_ops:
                continue
            expected = any(operation_mutating[op] for op in exposed_ops)
            actual = str(frontmatter["mutating"]).lower() == "true"
            if actual != expected:
                problems.append(
                    f"{skill_path.relative_to(REPO_ROOT)} has mutating={actual} "
                    f"but exposed operations require mutating={expected}: "
                    + ", ".join(sorted(exposed_ops))
                )
        self.assertEqual(problems, [], msg="\n  ".join(["skill mutating drift:", *problems]))


if __name__ == "__main__":
    unittest.main()
