"""The taxonomy document, for the steps that make figures from it."""

from collections.abc import Mapping

from fdi.modules.documents import FailureKind, StageContext, StepFailure


def needed_taxonomy(ctx: StageContext) -> Mapping[str, object]:
    """`load_schema` gives {} for a file that is missing or damaged. With that a step would
    end well and have made no figures, or have dropped the composed sums without a word.
    The document was read before the step began, and may be there next time."""
    schema = ctx.services.get("schema")
    if not isinstance(schema, Mapping) or not schema:
        raise StepFailure(FailureKind.UNAVAILABLE, "the taxonomy document could not be read")
    return schema
