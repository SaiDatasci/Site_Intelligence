"""Parse registry date strings into PartialDate, keeping their real precision."""
from __future__ import annotations

import re
from datetime import date, datetime

from ..models.enums import DatePrecision
from ..models.values import PartialDate

_ISO = re.compile(r"^\s*(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?\s*$")
_TEXT_FORMATS: tuple[tuple[str, DatePrecision], ...] = (
    ("%d %b %Y", DatePrecision.DAY),     # 25 Apr 2022 (CTIS portal)
    ("%d/%m/%Y", DatePrecision.DAY),     # 25/04/2022 (CTIS search results)
    ("%B %d, %Y", DatePrecision.DAY),    # April 25, 2022 (legacy CT.gov)
    ("%B %Y", DatePrecision.MONTH),      # April 2022
    ("%b %Y", DatePrecision.MONTH),      # Apr 2022
)


def parse_partial_date(raw: str | None) -> PartialDate | None:
    """'2022-04-13' → DAY, '2005-04' → MONTH, '2010' → YEAR; None if absent or unparseable."""
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    match = _ISO.match(text)
    try:
        if match:
            year, month, day = match.groups()
            if day is not None:
                return PartialDate(value=date(int(year), int(month), int(day)), precision=DatePrecision.DAY, raw=text)
            if month is not None:
                return PartialDate(value=date(int(year), int(month), 1), precision=DatePrecision.MONTH, raw=text)
            return PartialDate(value=date(int(year), 1, 1), precision=DatePrecision.YEAR, raw=text)
        if "T" in text:  # ISO timestamp (CTIS retrieve payloads)
            return PartialDate(value=datetime.fromisoformat(text.replace("Z", "+00:00")).date(),
                               precision=DatePrecision.DAY, raw=text)
    except ValueError:
        return None
    for fmt, precision in _TEXT_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        return PartialDate(value=parsed, precision=precision, raw=text)
    return None
