"""Normalization helpers for license plate text."""

import unicodedata


def normalize_plate_text(value: str | None) -> str:
    """Normalize OCR plate text for validation, clustering, and storage.

    NFKC converts full-width characters to their half-width equivalents,
    uppercasing makes Latin letters consistent, and filtering to alphanumeric
    characters removes plate separators, whitespace, and OCR punctuation.
    Chinese characters are alphanumeric in Python, so province abbreviations
    are preserved.
    """
    if not value:
        return ""

    normalized = unicodedata.normalize("NFKC", value).upper()
    return "".join(char for char in normalized if char.isalnum())
