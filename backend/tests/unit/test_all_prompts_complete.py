"""Every module-level `Prompt` in fdi.core / fdi.pipeline / fdi.modules is in ALL_PROMPTS, so
the prompt registry seeds it (R1, #117). A source scan: importing every module
would need Settings.

ALL_PROMPTS is composed from each module's `PROMPTS` (R3.3); the composition
keeps the order the registry always seeded in."""

import re
from pathlib import Path

import fdi
from fdi.workers.composition import ALL_PROMPTS

_DEF = re.compile(r'^[A-Z_][A-Z0-9_]*\s*(?::[^=]+)?=\s*Prompt\(\s*"([a-z_]+)"', re.M)


def test_every_module_level_prompt_is_registered() -> None:
    root = Path(fdi.__file__).parent
    found: set[str] = set()
    for pkg in ("core", "pipeline", "modules"):
        for path in (root / pkg).rglob("*.py"):
            found |= set(_DEF.findall(path.read_text(encoding="utf-8")))
    assert found, "the scan found no Prompt definitions"
    assert found == {p.name for p in ALL_PROMPTS}


def test_the_composed_catalogue_keeps_the_seed_order() -> None:
    assert [p.name for p in ALL_PROMPTS] == [
        "understand", "plan", "research", "verify_qualitative", "synthesize",
        "extraction", "analytics", "comparison", "research_report",
        "extract_field", "extract_unit", "fog_mapping", "eval_judge",
        "semantic_classify", "ask",
    ]
