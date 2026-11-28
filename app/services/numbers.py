"""Find the numbers a piece of model-written text states, and check each is backed by data."""

import re
from collections.abc import Iterable

# Not part of a word or version (`p90`, `v2`, `1.65.1`'s tail) and not an ordinal (`90th`).
# A unit may follow (`48h`, `89%`), so that a suffix cannot hide an invented figure.
_NUMBER = re.compile(
    r"(?<![A-Za-z0-9_.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?!\d|(?:st|nd|rd|th)\b)"
)


# Every number written in the text.
def find_numbers(text: str) -> list[str]:
    return _NUMBER.findall(text)


def unsupported_numbers(text: str, values: Iterable[float]) -> list[str]:
    """Numbers in `text` that are no value in `values`, rounded as precisely as written."""
    known = [abs(value) for value in values]
    unsupported = []
    for written in find_numbers(text):
        digits = written.replace(",", "")
        decimals = len(digits.partition(".")[2])
        tolerance = 0.5 * 10**-decimals + 1e-9
        if not any(abs(value - float(digits)) <= tolerance for value in known):
            unsupported.append(written)
    return unsupported
