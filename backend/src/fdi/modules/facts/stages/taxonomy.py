"""The taxonomy document, for the steps that make figures from it."""

from collections.abc import Mapping

from fdi.modules.documents import FailureKind, StageContext, StepFailure


def needed_taxonomy(ctx: StageContext) -> Mapping[str, object]:
    """`load_schema` gives {} for a file that is missing or damaged. With that a step would
    end well and have made no figures, or have dropped the composed sums without a word.
    The document was read before the step began, and may be there next time.
    `schema_failure` is why it could not be read, if that is known."""
    schema = ctx.services.get("schema")
    if not isinstance(schema, Mapping) or not schema:
        failure = ctx.services.get("schema_failure")
        if isinstance(failure, StepFailure):
            raise failure
        raise StepFailure(FailureKind.UNAVAILABLE, "the taxonomy document could not be read")
    return schema
