"""`fdi-agent seed-registry` records the code revision (registry R1, #117):
the option, else the build's git sha (FDI_RELEASE)."""

from fdi.modules.llmops.services.registry.resolver import resolve_code_revision
from fdi.platform.config import Settings


def _settings(release: str | None) -> Settings:
    return Settings.model_construct(release=release)


def test_option_wins_over_release() -> None:
    assert resolve_code_revision("abc", _settings("sha1")) == "abc"


def test_falls_back_to_release() -> None:
    assert resolve_code_revision(None, _settings("sha1")) == "sha1"


def test_none_without_either() -> None:
    assert resolve_code_revision(None, _settings(None)) is None


def test_long_release_is_clamped_to_the_column() -> None:
    assert resolve_code_revision(None, _settings("a" * 64)) == "a" * 40
