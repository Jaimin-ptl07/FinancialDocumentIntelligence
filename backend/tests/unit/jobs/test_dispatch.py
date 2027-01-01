"""The publishing seam of the Financial facts task: what it sends."""

from fdi.modules.jobs import FactProjectionDispatcher


def test_the_facts_dispatcher_publishes_args_and_correlation_kwarg() -> None:
    """args=[doc_id], correlation_id as a kwarg -- nothing carries a contextvar across
    the broker."""
    calls = []

    class _Rec:
        def apply_async(self, args, kwargs):  # type: ignore[no-untyped-def]
            calls.append((args, kwargs))
            return object()

    FactProjectionDispatcher(_Rec()).dispatch("doc1", "cid-9")
    assert calls == [(["doc1"], {"correlation_id": "cid-9"})]
