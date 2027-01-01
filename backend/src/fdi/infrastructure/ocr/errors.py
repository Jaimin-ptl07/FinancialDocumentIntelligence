"""What can become of a PDF that was sent to Azure, other than a result. Without the SDK,
so that whoever handles these need not load it. None of them carries the token."""


class OcrUncertain(Exception):
    """The PDF was sent and no usable reply came: Azure may be reading it, and charge.
    `azure_away`: because Azure was away or in trouble, and not for an odd reply."""

    def __init__(self, message: str, *, azure_away: bool = False) -> None:
        super().__init__(message)
        self.azure_away = azure_away


class OcrResultLost(Exception):
    """Azure accepted the PDF, and its result will never come: it was deleted, the reading
    failed at Azure, or the token cannot be read any more."""


class OcrUnreadable(Exception):
    """Azure accepted the PDF and then could not read it: no page was analysed."""
