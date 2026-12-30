"""Local comparison keys for bilingual searches. Never use as authoritative IDs."""

from functools import cache
from importlib.resources import files
from unicodedata import normalize


@cache
def _character_table() -> dict[int, str]:
    # Use character folding for substring searches. Phrase-level conversions
    # can depend on words outside a query and break partial matches.
    data = files("opencc").joinpath("dictionary", "TSCharacters.txt").read_text(encoding="utf-8")
    table = {}
    for line in data.splitlines():
        source, replacement, *_ = line.split()
        table[ord(source)] = replacement
    return table


def search_key(text: str) -> str:
    """Fold width, case, whitespace and Traditional Chinese for search only."""
    folded = normalize("NFKC", text).casefold()
    return " ".join(folded.translate(_character_table()).split())
