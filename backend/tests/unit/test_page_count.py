"""The page count of an uploaded PDF: a number or None, whatever the file holds."""

import io
import subprocess

import pytest
from pypdf import PdfWriter

from fdi.infrastructure.ocr import page_count
from fdi.infrastructure.ocr.page_count import count_pages
from tests.harness.processing.report import REPORT_PDF


def _pdf(pages: int, *, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(72, 72)
    if password is not None:
        writer.encrypt(password, algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_pages_are_counted() -> None:
    assert count_pages(REPORT_PDF) == 6
    assert count_pages(_pdf(3)) == 3


@pytest.mark.parametrize("pdf", [
    b"", b"%PDF-1.7\nnothing", b"\x00" * 1000, _pdf(2)[:200], _pdf(0),
    _pdf(2, password=""), _pdf(2, password="secret"),
    _pdf(2).replace(b"/Count 2", b"/Count 99999999"), _pdf(2).replace(b"/Count 2", b"/Count -2"),
], ids=["empty", "no body", "zeros", "cut off", "no pages", "empty password", "encrypted",
        "too many", "negative"])
def test_what_cannot_be_counted_is_none(pdf: bytes) -> None:
    assert count_pages(pdf) is None


def test_a_file_that_keeps_the_parser_busy_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    def busy(*args: object, **options: float) -> None:
        raise subprocess.TimeoutExpired("python", options["timeout"])

    monkeypatch.setattr(subprocess, "run", busy)
    assert page_count.count_pages(REPORT_PDF) is None
