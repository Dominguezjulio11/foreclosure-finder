"""Turn the borrower line on a foreclosure notice into names."""
from __future__ import annotations

import re

from .parse import text

# Legal wording that deeds append to a name.
_BOILERPLATE = [re.compile(p, re.IGNORECASE) for p in (
    r",?\s*\b(?:as\s+)?(?:an?\s+)?(?:single|married|unmarried)\s+(?:woman|man|person|couple)\b",
    r",?\s*\b(?:husband\s+and\s+wife|wife\s+and\s+husband)\b",
    r",?\s*\bas\s+(?:joint\s+tenants|tenants\s+in\s+common)\b",
    r",?\s*\bwith\s+(?:the\s+)?rights?\s+of\s+survivorship\b",
    r",?\s*\bas\s+(?:his|her|their)\s+(?:sole\s+and\s+)?separate\s+(?:property|estate)\b",
    r",?\s*\bsole\s+ownership\b",
    r",?\s*\bet\s+al\b\.?",
)]
_ENTITY = re.compile(
    r"(?<![A-Z0-9])(?:LLC|L\.L\.C|INC|LTD|LP|LLP|CORP|CORPORATION|COMPANY|TRUST|TRUSTEES?|TRS?|"
    r"BANK|N\.A\.|FSB|CREDIT\s+UNION|MORTGAGE|HOA|ASSOCIATION|PROPERTIES|HOLDINGS|INVESTMENTS|"
    r"PARTNERS|VENTURES|GROUP|ESTATE|HEIRS|CITY\s+OF|COUNTY\s+OF)(?![A-Z0-9])",
    re.IGNORECASE,
)
_NOBODY = {"", "NA", "N/A", "NONE", "UNKNOWN"}
# Some names arrive with the spaces stripped: "JaneSample". Surname prefixes
# such as Mc and De are one word and are left alone.
_SEAM = re.compile(
    r"(?<=[a-z])(?<!Mc)(?<!Mac)(?<!\bDe)(?<!\bLa)(?<!\bDi)(?<!\bLe)(?<!\bDu)(?=[A-Z])"
)
_REPEATED = re.compile(r"\b(\w+ \w+)(?: \1\b)+", re.IGNORECASE)


def is_entity(name, words=None) -> bool:
    """True for a company, trust, bank or estate rather than a person. The
    filter passes its own word list from the settings."""
    pattern = _ENTITY if words is None else re.compile(
        r"(?<![A-Z0-9])(?:%s)(?![A-Z0-9])" % "|".join(map(re.escape, words)), re.IGNORECASE)
    return bool((words is None or words) and pattern.search(str(name or "")))


def split_owners(raw) -> list[str]:
    line = text(raw)
    for pattern in _BOILERPLATE:
        line = pattern.sub(" ", line)
    line = _tidy(line)
    if ";" in line:
        parts = line.split(";")
    else:
        parts = re.split(r"\s*,?\s*(?:\band\b|&)\s*", line, flags=re.IGNORECASE)
        # "A Smith and B Smith" is two people; "Estate of A and B" is one owner.
        if len(parts) != 2 or is_entity(line) or not all(len(p.split()) >= 2 for p in parts):
            parts = [line]
    names = []
    for name in map(_tidy, parts):
        if name.upper() not in _NOBODY and name not in names:
            names.append(name)
    return names


def _tidy(name) -> str:
    name = _REPEATED.sub(r"\1", _SEAM.sub(" ", text(name)))
    name = re.sub(r"\s+([.,;])", r"\1", name)
    return name.strip(" ,;")
