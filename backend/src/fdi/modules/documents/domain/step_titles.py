"""What each processing step does, in the words a person reads (E2 spec §9)."""

from collections.abc import Mapping
from typing import Final

STEP_TITLES: Final[Mapping[str, str]] = {
    "ocr": "Reading the PDF",
    "normalize": "Cleaning up the text",
    "structure": "Finding the tables",
    "linking": "Finding figures and footnotes",
    "ast": "Finding the sections",
    "graph": "Outlining the Report",
    "ontology": "Recognising the terms used",
    "semantic": "Reading sections",
    "graph_load": "Storing the outline",
    "provenance": "Tracing text to its pages",
    "quality": "Checking the quality",
    "basis": "Telling standalone from consolidated",
    "issuer": "Identifying the Company",
    "knowledge": "Summing up the Report",
    "chunks": "Splitting the text for search",
    "company_link": "Filing the Report under its Company",
    "note_index": "Listing the notes",
    "statement_index": "Finding the statements",
    "embedding": "Preparing the search",
    "fog_objects": "Reading the statements and notes",
    "fog_mapping": "Matching lines to Concepts",
    "index": "Making the Report searchable",
    "fog_reason": "Checking the figures",
    "facts": "Storing the figures",
}


def step_title(stage: str) -> str:
    return STEP_TITLES.get(stage, "Processing the Report")
