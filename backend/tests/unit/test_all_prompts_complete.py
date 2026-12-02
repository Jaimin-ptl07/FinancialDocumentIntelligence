"""Every module-level `Prompt` in fdi.core / fdi.pipeline is in ALL_PROMPTS, so
the prompt registry seeds it (R1, #117). A source scan: importing every module
would need Settings."""

import re
from pathlib import Path

import fdi
from fdi.pipeline.agent_prompts import ALL_PROMPTS

_DEF = re.compile(r'^[A-Z_][A-Z0-9_]*\s*(?::[^=]+)?=\s*Prompt\(\s*"([a-z_]+)"', re.M)


def test_every_module_level_prompt_is_registered() -> None:
    root = Path(fdi.__file__).parent
    found: set[str] = set()
    for pkg in ("core", "pipeline"):
        for path in (root / pkg).rglob("*.py"):
            found |= set(_DEF.findall(path.read_text(encoding="utf-8")))
    assert found, "the scan found no Prompt definitions"
    assert found == {p.name for p in ALL_PROMPTS}
