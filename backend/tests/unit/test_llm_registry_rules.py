"""The registry's pure model-config rules (registry R3, #119; spec sec 5.2
and 10.2): a model config that cannot price its calls, or that names no
deployment, is not approvable -- so the spend cap never prices a call at 0."""

from decimal import Decimal

from fdi.modules.llmops.services.registry.resolver import validate_model_config
from fdi.platform.db.models import ModelConfigRow


def _row(**overrides: object) -> ModelConfigRow:
    values: dict[str, object] = {
        "operation": "ask.turn", "version": 2, "deployment": "gpt41", "model": "gpt-4.1",
        "temperature": 0.0, "input_usd_per_mtok": Decimal("2.0"),
        "output_usd_per_mtok": Decimal("8.0"),
    }
    values.update(overrides)
    return ModelConfigRow(**values)


def test_a_complete_model_config_has_no_problems() -> None:
    assert validate_model_config(_row()) == []
    assert validate_model_config(_row(temperature=2.0, input_usd_per_mtok=Decimal(0))) == []


def test_model_config_without_prices_cannot_be_approved() -> None:
    assert validate_model_config(_row(input_usd_per_mtok=None)) == ["prices are required"]
    assert validate_model_config(_row(output_usd_per_mtok=None)) == ["prices are required"]
    assert validate_model_config(
        _row(input_usd_per_mtok=None, output_usd_per_mtok=None)) == ["prices are required"]


def test_negative_prices_empty_names_and_wild_temperatures_are_problems() -> None:
    assert validate_model_config(_row(output_usd_per_mtok=Decimal("-0.01"))) == [
        "prices must not be negative"]
    assert validate_model_config(_row(deployment="  ")) == ["deployment is required"]
    assert validate_model_config(_row(model="")) == ["model is required"]
    assert validate_model_config(_row(temperature=2.01)) == [
        "temperature must be between 0 and 2"]
    assert validate_model_config(_row(temperature=-0.1)) == [
        "temperature must be between 0 and 2"]
    assert len(validate_model_config(
        _row(deployment="", model="", temperature=3.0, input_usd_per_mtok=None))) == 4


def test_live_model_prices_are_one_per_model_with_settings_for_the_rest() -> None:
    """What `fdi-agent setup-langfuse` gives Langfuse: each live model at its
    config's prices; an Operation with no live config runs on the settings
    model at the settings prices; a missing price is the settings one."""
    from fdi.modules.llmops.services.registry.resolver import live_model_prices
    from fdi.platform.config import Settings
    from fdi.shared.llm.call import Operation

    settings = Settings.model_construct(gpt_model="gpt-4o", llm_input_cost_per_mtok_usd=2.5,
                                        llm_output_cost_per_mtok_usd=10.0)
    ops = [op.value for op in Operation]
    live = {op: _row(operation=op, model="gpt-4.1-nano", input_usd_per_mtok=Decimal("0.1"),
                     output_usd_per_mtok=Decimal("0.4")) for op in ops}
    assert live_model_prices(live, settings) == {"gpt-4.1-nano": (0.1, 0.4)}
    live[ops[0]] = _row(operation=ops[0], model="gpt-4.1", output_usd_per_mtok=None)
    del live[ops[1]]
    assert live_model_prices(live, settings) == {
        "gpt-4.1-nano": (0.1, 0.4), "gpt-4.1": (2.0, 10.0), "gpt-4o": (2.5, 10.0)}
    assert live_model_prices({}, settings) == {"gpt-4o": (2.5, 10.0)}
