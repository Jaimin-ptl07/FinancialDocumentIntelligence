from collections.abc import Mapping
from typing import Protocol, runtime_checkable


@runtime_checkable
class OcrClient(Protocol):
    """Reading a PDF is two calls. `submit` is charged for, and returns the token with
    which `collect` can be called, again if need be. The errors that matter to a caller are
    in `fdi.infrastructure.ocr.errors`; any other from `submit` means that nothing was
    accepted, and any other from `collect` that it may be called again."""

    def submit(self, pdf: bytes) -> str: ...

    def collect(self, token: str, *, timeout_s: float) -> Mapping[str, object]: ...

    def analyze(self, pdf: bytes) -> Mapping[str, object]: ...


class FakeOcrClient:
    def __init__(self, result: Mapping[str, object]) -> None:
        self._result = result
        self.calls = 0
        self.last_pdf: bytes | None = None

    def submit(self, pdf: bytes) -> str:
        self.calls += 1
        self.last_pdf = pdf
        return "token"

    def collect(self, token: str, *, timeout_s: float) -> Mapping[str, object]:
        return self._result

    def analyze(self, pdf: bytes) -> Mapping[str, object]:
        return self.collect(self.submit(pdf), timeout_s=0)
