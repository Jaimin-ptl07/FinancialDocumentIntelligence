"""Counting the pages of a PDF somebody uploaded (`count_pages`).

Such a file can be made to keep a parser busy for ever or to fill the memory. So it is
read in a process of its own, which is this file run as a script: it is ended after some
seconds, and may use only so much memory where the system can limit that. There it also ends
by itself, should the worker that waits for it be gone."""

import contextlib
import io
import subprocess
import sys
from typing import Final

COUNT_SECONDS: Final = 20
COUNT_MEMORY_BYTES: Final = 1024**3
# No annual report comes near. A file may claim any number.
MOST_PAGES: Final = 20_000


def count_pages(pdf: bytes) -> int | None:
    """How many pages the file says it has: an estimate of what reading it costs, as
    nothing checks it. None if it is encrypted or cannot be read. Never raises."""
    try:
        done = subprocess.run(
            [sys.executable, "-I", __file__], input=pdf, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=COUNT_SECONDS, check=True)
        pages = int(done.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return pages if 1 <= pages <= MOST_PAGES else None


def _read(pdf: bytes) -> int:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf))
    if reader.is_encrypted:
        raise ValueError("encrypted")
    # What the root of the page tree says. Walking the tree would find the same number,
    # slowly.
    return int(reader.root_object["/Pages"]["/Count"])  # type: ignore[index]


def _limit_itself() -> None:
    with contextlib.suppress(ImportError, ValueError, OSError):
        import resource

        resource.setrlimit(  # type: ignore[attr-defined,unused-ignore]
            resource.RLIMIT_AS,  # type: ignore[attr-defined,unused-ignore]
            (COUNT_MEMORY_BYTES, COUNT_MEMORY_BYTES))
        resource.setrlimit(  # type: ignore[attr-defined,unused-ignore]
            resource.RLIMIT_CPU,  # type: ignore[attr-defined,unused-ignore]
            (COUNT_SECONDS, COUNT_SECONDS))


if __name__ == "__main__":
    _limit_itself()
    print(_read(sys.stdin.buffer.read()))
