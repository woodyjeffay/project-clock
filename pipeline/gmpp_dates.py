"""Parse GMPP date cells and schedule narratives.

End-date cells hold dd/mm/yyyy dates, but also ranges ("Low: …, Mid: …, High: …"),
FOI exemption text, "still at planning stage" statements, and older formats.
parse_end_date() returns a dict:
  kind    date | range | exempt | planning_stage | blank | unparsed
  date    ISO date used for delay maths (Mid of a range where available), else ""
  low/mid/high  ISO dates for ranges
  exempt_section  e.g. "43"
  note    data-quality notes (e.g. "mid_outside_low_high")
"""
from __future__ import annotations

import re
from datetime import date, timedelta

DMY = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2}|\d{4})\b")
MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug",
                                   "sep", "oct", "nov", "dec"], 1)}
MON_YR = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-/']*(\d{2}|\d{4})\b", re.I)
EXEMPT = re.compile(r"(?:\bexempt\b.*?\bsections?\s*(\d+)|^\s*sections?\s+(\d+)\s*[-–(:])", re.I | re.S)
NOT_PROVIDED = re.compile(r"no end date|not provided|data not provided|not in a position|not applicable|"
                          r"^#n/a$|^n/?a$|^tb[cd]$|^reset$|^none$", re.I)
PLANNING = re.compile(r"planning stage|early planning|pre-?soc|not yet passed soc|not yet (?:in|at)", re.I)
EXCEL_EPOCH = date(1899, 12, 30)


def _year(y: str) -> int:
    y_ = int(y)
    return y_ + 2000 if y_ < 100 else y_


def _end_of_month(y: int, m: int) -> date:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return nxt - timedelta(days=1)


def detect_mdy(cells: list[str]) -> bool:
    """True if a file's numeric dates are month-first (US). Decided per file: any
    'a/b/yyyy' with b > 12 proves month-first; with a > 12 proves day-first."""
    mdy = dmy = 0
    for c in cells:
        for m in DMY.finditer(c or ""):
            a, b = int(m.group(1)), int(m.group(2))
            mdy += b > 12
            dmy += a > 12
    return mdy > 0 and dmy == 0


def parse_one(s: str, mdy: bool = False) -> tuple[date | None, str]:
    """Single date from a short string. Returns (date, precision)."""
    s = s.strip()
    if m := DMY.search(s):
        a, b, y = int(m.group(1)), int(m.group(2)), _year(m.group(3))
        d, mo = (b, a) if mdy else (a, b)
        try:
            return date(y, mo, d), "day"
        except ValueError:
            return None, ""
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[ T]00:00:00)?", s):
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), "day"
    if m := MON_YR.search(s):
        y = _year(m.group(2))
        return _end_of_month(y, MON[m.group(1).lower()[:3]]), "month"
    if re.fullmatch(r"\d{5}(?:\.0)?", s):  # Excel serial
        n = int(float(s))
        if 30000 < n < 60000:
            return EXCEL_EPOCH + timedelta(days=n), "day"
    if m := re.fullmatch(r"(?:end of |by )?(20\d\d)", s, re.I):
        return date(int(m.group(1)), 12, 31), "year"
    return None, ""


def parse_end_date(raw: str, mdy: bool = False) -> dict:
    s = re.sub(r"\s+", " ", (raw or "")).strip()
    out = {"raw": s, "kind": "", "date": "", "precision": "", "low": "", "mid": "", "high": "",
           "exempt_section": "", "note": ""}
    if not s or s == "-":
        out["kind"] = "blank"
        return out
    if m := EXEMPT.search(s):
        out.update(kind="exempt", exempt_section=m.group(1) or m.group(2))
        return out
    if PLANNING.search(s):
        out["kind"] = "planning_stage"
        return out
    if NOT_PROVIDED.search(s):
        out["kind"] = "not_provided"
        return out
    if re.search(r"\b(low|mid|high)\b\s*:", s, re.I):
        parts = {}
        for k in ("low", "mid", "high"):
            if m := re.search(rf"\b{k}\b\s*:\s*([^,;]+)", s, re.I):
                d, _ = parse_one(m.group(1), mdy)
                if d:
                    parts[k] = d
        if parts:
            pick = parts.get("mid") or parts.get("high") or parts.get("low")
            out.update(kind="range", date=pick.isoformat(), precision="day",
                       **{k: v.isoformat() for k, v in parts.items()})
            if "mid" in parts and (("low" in parts and parts["mid"] < parts["low"])
                                   or ("high" in parts and parts["mid"] > parts["high"])):
                out["note"] = "mid_outside_low_high"
            return out
    d, prec = parse_one(s, mdy)
    if d:
        out.update(kind="date", date=d.isoformat(), precision=prec)
        if len(s) > 25:
            out["note"] = "date_extracted_from_text"
        return out
    out["kind"] = "unparsed"
    return out


# ------------------------------------------------------------ schedule narratives
_D = r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-/']*\d{2,4})"
CHANGE = re.compile(r"chang|increas|decreas|mov|delay|slip|revis|extend|defer|push|shift|lengthen|"
                    r"brought forward|amend|adjust|re-?baselin", re.I)
SLIP = re.compile(rf"(?:from|was)\s+{_D}\s+(?:to|is now|now)\s+{_D}", re.I)


def parse_narrative_slips(text: str, mdy: bool = False) -> list[dict]:
    """Extract 'changed from X to Y' statements. Returns [{from, to, days, quote}]."""
    out = []
    for m in SLIP.finditer(text or ""):
        # Require a change verb just before "from", so delivery periods
        # ("to be delivered from April 2025 to March 2028") are not read as slips.
        if not CHANGE.search(text[max(0, m.start() - 90): m.start() + 5]):
            continue
        a, _ = parse_one(m.group(1), mdy)
        b, _ = parse_one(m.group(2), mdy)
        if a and b and a != b:
            start = max(0, (text.rfind(".", 0, m.start()) + 1))
            end = text.find(".", m.end())
            quote = text[start:end + 1 if end != -1 else len(text)].strip()
            out.append({"from": a.isoformat(), "to": b.isoformat(), "days": (b - a).days, "quote": quote[:400]})
    return out
