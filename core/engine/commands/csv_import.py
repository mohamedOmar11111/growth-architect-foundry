"""Parse an Ads Manager / Google Ads CSV export into campaign rows, loudly.

Real exports are messy: title lines above the header, `Amount spent (USD)` style headers, `--` for
empty cells, `Total:` rows, UTF-16 tab-separated files, Arabic column names. The rule here is that
a column we cannot recognise must produce a WARNING in the report, never a silent zero.

Number rules worth knowing:
- Counts (impressions, clicks): a dot-grouped value such as '100.000' or '2.500' is read as THOUSANDS
  (100000, 2500) and warned about as ambiguous; a non-integer count or a percent in a count column warns.
- Money: '1,234.50' / '1.234,50' / '12,5' are resolved by the last separator; '1,0E+05' is 100000.
- Statuses other than the paused words (e.g. 'Not delivering', 'Rejected', 'Learning limited') are kept as-is
  and count as not paused.
- Conversions above 10x clicks are zeroed only when clicks > 0 and the column is a real conversion/purchase
  count; click-to-message and lead-form 'Results' are kept with a warning.
- totals_trusted is False (with totals_reasons) when spend looks like micros, rows were excluded for invalid
  spend, the row cap truncated, or a probable total row was imported as a campaign.
"""

from __future__ import annotations

import csv
import io
import math
import re
import statistics
from pathlib import Path
from typing import Any

from utils import sanitize_text

HEADER_SCAN_ROWS = 15
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬−–—", "0123456789.,---")
ALLOWED_SUFFIXES = {".csv", ".txt"}
MAX_FILE_BYTES = 20_000_000
MAX_ROWS = 200_000
MAX_ROW_WARNINGS = 20
MAX_IMPRESSIONS = 1e12
MAX_CONVERSIONS = 1e7
MICROS_DIGITS = 9
MICROS_CPI = 1000.0          # cost per single impression above this is not money, it is micros
MICROS_MEDIAN_FACTOR = 1e6
MICROS_MIN_CPI = 100.0       # the 9-digit and median micros rules need at least this much spend per impression
TOTAL_ROW_TOLERANCE = 0.005
EMPTY_TOKENS = {"", "-", "--", "---", "n/a", "na", "null", "none", "—", "–", "−", "‒"}
NONFINITE = re.compile(r"^[+-]?\s*(nan|inf|infinity)$", re.I)
SCI = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)[eE][+-]?\d+$")
SCI_FRAGMENT = re.compile(r"\d[eE](?![A-Za-z])|(?<![A-Za-z])[eE][+-]?\d")   # looks like an exponent, so never guess
DOT_GROUPED = re.compile(r"^\d{1,3}(\.\d{3})+$")
ARABIC_LETTERS = re.compile(r"[ء-ي]+(\.[ء-ي]+)*\.?")
CURRENCY_SYMBOLS = {"$": "USD", "£": "GBP", "€": "EUR", "ر.س": "SAR", "د.إ": "AED", "ج.م": "EGP"}
KNOWN_CODES = {"USD", "EUR", "GBP", "SAR", "AED", "EGP", "KWD", "QAR", "BHD", "OMR", "JOD", "CAD", "AUD"}
CURRENCY_HEADERS = ("currency code", "currency", "العملة", "رمز العملة")

# field -> accepted normalised headers, best first (parentheses stripped, lower case).
ALIASES: dict[str, tuple[str, ...]] = {
    "name": ("campaign name", "campaign", "ad set name", "ad name", "name", "اسم الحملة", "الحملة",
             "الحملة الإعلانية", "اسم المجموعة الإعلانية"),
    "indicator": ("result indicator", "مؤشر النتيجة"),
    "status": ("campaign status", "campaign delivery", "ad set delivery", "ad delivery", "delivery", "primary status",
               "status", "التسليم", "حالة الحملة", "الحالة"),
    "budget": ("daily budget", "ad set budget", "budget", "الميزانية اليومية", "الميزانية"),
    "spend": ("amount spent", "cost", "total cost", "spend", "المبلغ المنفق", "التكلفة", "الإنفاق"),
    "impressions": ("impressions", "impr.", "impr", "مرات الظهور", "مرات الإظهار"),
    "clicks": ("clicks", "link clicks", "interactions", "swipe ups", "swipe-ups", "swipes", "النقرات",
               "نقرات الرابط", "النقرات على الرابط"),
    "conversions": ("conversions", "conv.", "all conv.", "purchases", "website purchases", "results",
                    "التحويلات", "المشتريات", "النتائج"),
    "revenue": ("purchase conversion value", "conv. value", "conversion value", "total complete payment value",
                "website purchase roas", "purchase roas"),
}
ROAS_FIELDS = ("website purchase roas", "purchase roas")   # a ratio: revenue = value * spend
KNOWN_HEADERS = {a for aliases in ALIASES.values() for a in aliases}   # only these are ever echoed back
REQUIRED_LOOKUPS = ("spend", "impressions", "clicks", "conversions")
NON_CONVERSION_RESULTS = {"link_click", "reach", "impressions", "post_engagement", "video_view", "landing_page_view"}
LEVELS = {"ad set name": "ad set", "ad name": "ad", "اسم المجموعة الإعلانية": "ad set"}
PAUSED_WORDS = {"paused", "inactive", "off", "removed", "ended", "completed", "archived", "deleted",
                "مؤقت", "متوقف", "غير نشط", "مكتمل", "متوقفة", "موقوفة", "غير نشطة"}
ACTIVE_WORDS = {"active", "نشط", "نشطة"}
SKIP_NAME = re.compile(r"^(total|totals|grand total|account total|all campaigns|(ال)?(إجمالي|اجمالي|مجموع)(\s+\S+)*)\s*(:.*)?$", re.I)
CURRENCY_IN_HEADER = re.compile(r"\(([A-Za-z]{3})\)")
NON_NUMERIC = re.compile(r"[^0-9.\-]")
NON_NUMERIC_KEEP_SEP = re.compile(r"[^0-9.,\-]")
THOUSANDS_ONLY = re.compile(r"^-?\d{1,3}(,\d{3})+$")


def _decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _split_rows(text: str) -> list[list[str]]:
    """Try each delimiter and keep the one that exposes the widest campaign header row."""
    best: list[list[str]] = []
    best_width = -1
    for delimiter in ",;\t":
        rows = [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
        start = _find_header(rows)
        width = len(rows[start]) if start is not None else 0
        if width > best_width:
            best, best_width = rows, width
    return best


def _norm(header: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", "", header)).strip().lower()


def _find_header(rows: list[list[str]]) -> int | None:
    names = set(ALIASES["name"])
    for i, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        if sum(1 for c in row if c) >= 3 and any(_norm(c) in names for c in row):
            return i
    return None


def to_number(cell: str) -> float | None:
    """'1,234.5', '12%', 'EGP 1,200', '(500)', '1.5E+03' -> finite number or None (never raises, never inf/nan)."""
    raw = cell.strip()
    if raw.count("(") != raw.count(")"):
        return None
    negative = raw.startswith("(") and raw.endswith(")")
    text = ARABIC_LETTERS.sub(" ", raw.translate(ARABIC_DIGITS))
    compact = text.replace(" ", "")
    sci = compact.replace(",", ".") if compact.count(",") == 1 and "." not in compact else compact
    if SCI.match(sci):
        try:
            value = float(sci)
        except (ValueError, OverflowError):
            return None
        return value if math.isfinite(value) else None
    if SCI_FRAGMENT.search(compact):
        return None
    text = NON_NUMERIC_KEEP_SEP.sub("", text)
    if "," in text and "." in text:      # the last separator is the decimal mark: 1.234,50 or 1,234.50
        decimal = "," if text.rfind(",") > text.rfind(".") else "."
        text = text.replace("," if decimal == "." else ".", "").replace(decimal, ".")
    elif "," in text:                    # 1,234 / 1,234,567 are thousands; 12,5 / 1234,50 are decimals
        text = text.replace(",", "") if THOUSANDS_ONLY.match(text) else text.replace(",", ".")
    cleaned = NON_NUMERIC.sub("", text)
    if cleaned in ("", "-", "."):
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return -abs(value) if negative else value


def _map_columns(headers: list[str]) -> dict[str, int]:
    """field -> column index, taking the best-ranked alias present."""
    normed = [_norm(h) for h in headers]
    mapping: dict[str, int] = {}
    for field, aliases in ALIASES.items():
        for alias in aliases:
            if alias in normed:
                mapping[field] = normed.index(alias)
                break
    return mapping


def _status(raw: str) -> str:
    text = raw.strip().lower().replace("_", " ")
    if not text:
        return "ENABLED"
    if text in PAUSED_WORDS:
        return "PAUSED"
    return "ACTIVE" if text in ACTIVE_WORDS else text.upper()


def _currency_from_cell(text: str) -> str | None:
    for symbol, code in CURRENCY_SYMBOLS.items():
        if symbol in text:
            return code
    found = next((c for c in re.findall(r"\x08[A-Z]{3}\x08", text) if c in KNOWN_CODES), None)
    return found


def _currencies(headers: list[str], body: list[list[str]], mapping: dict[str, int]) -> set[str]:
    if "spend" in mapping:
        found = CURRENCY_IN_HEADER.search(headers[mapping["spend"]])
        if found:
            return {found.group(1).upper()}
    for i, h in enumerate(headers):
        if _norm(h) in CURRENCY_HEADERS:   # only 3-letter codes count: '--' and blanks are not currencies
            return {v for r in body if i < len(r) and (v := r[i].strip().upper()) and re.fullmatch(r"[A-Z]{3}", v)}
    for field in ("spend", "budget"):      # TikTok / Snapchat put the symbol in the cell, not the header
        if field in mapping:
            seen = {c for r in body if mapping[field] < len(r) and (c := _currency_from_cell(r[mapping[field]]))}
            if seen:
                return seen
    return set()


def _aggregate(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Ad-set or ad level exports repeat the campaign name; sum them back to one row per campaign."""
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        into = merged.get(row["name"])
        if into is None:
            merged[row["name"]] = dict(row)
            continue
        for key in ("cost", "impressions", "clicks", "conversions", "revenue"):
            into[key] += row.get(key, 0.0)
        into["budget"] = max(into["budget"], row["budget"])   # CBO repeats the campaign budget per ad set
        if into["status"] == "PAUSED":
            into["status"] = row["status"]
    return list(merged.values()), len(merged) != len(rows)


def _unique_names(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ad set names repeat across campaigns; they are different rows, so number the repeats instead of merging."""
    seen: dict[str, int] = {}
    for row in rows:
        seen[row["name"]] = seen.get(row["name"], 0) + 1
        if seen[row["name"]] > 1:
            row["name"] = f"{row['name']} ({seen[row['name']]})"
    return rows


def _conversions_basis(headers: list[str], body: list[list[str]], mapping: dict[str, int]) -> str | None:
    """What 'Results' counts: the single result type, or 'mixed' / 'unknown' / 'non_conversion'. None if no Results column."""
    if "conversions" not in mapping or _norm(headers[mapping["conversions"]]) not in ("results", "النتائج"):
        return None
    if "indicator" not in mapping:
        return "unknown"
    kinds = {r[mapping["indicator"]].split(":")[-1].strip() for r in body
             if mapping["indicator"] < len(r) and r[mapping["indicator"]].strip()}
    kinds.discard("")
    if len(kinds) != 1:
        return "mixed" if kinds else "unknown"
    kind = next(iter(kinds))
    return "non_conversion" if kind in NON_CONVERSION_RESULTS else kind


def _period(headers: list[str], body: list[list[str]]) -> str | None:
    """'2026-09-27 to 2026-10-26' from Meta's Reporting starts / ends columns, when present."""
    cols = {_norm(h): i for i, h in enumerate(headers)}
    if "reporting starts" not in cols or "reporting ends" not in cols:
        return None
    starts = [r[cols["reporting starts"]] for r in body if cols["reporting starts"] < len(r) and r[cols["reporting starts"]]]
    ends = [r[cols["reporting ends"]] for r in body if cols["reporting ends"] < len(r) and r[cols["reporting ends"]]]
    return f"{min(starts)} to {max(ends)}" if starts and ends else None


def _finish(row: dict[str, Any]) -> dict[str, Any]:
    row["ctr"] = row["clicks"] / row["impressions"] * 100.0 if row["impressions"] > 0 else 0.0
    row["cpa"] = row["cost"] / row["conversions"] if row["conversions"] > 0 else None
    row["today_cost"] = 0.0
    return row


def _warnings(headers: list[str], mapping: dict[str, int], rows: list[dict[str, Any]], aggregated: bool,
              currencies: set[str], level: str, basis: str | None) -> list[str]:
    out: list[str] = []
    for field in REQUIRED_LOOKUPS:
        if field not in mapping:
            out.append(f"No {field} column recognised (looked for: {', '.join(ALIASES[field])}). "
                       f"{field.capitalize()} shows as 0 for every row, so do not trust totals or CPA.")
    if "spend" in mapping and rows and not any(r["cost"] for r in rows):
        out.append("The spend column is present but every value is empty or zero. Check the export date range.")
    if level != "campaign":
        out.append(f"This is an {level}-level export: each row is an {level}, not a campaign. "
                   "Calls and the score are per " + level + ".")
    if basis in ("mixed", "unknown", "non_conversion"):
        out.append("'Results' counts a different thing per objective (messages, leads, clicks, purchases"
                   + (", reach or clicks here" if basis == "non_conversion" else "")
                   + "). Roles never say Scale on it; export a purchase or lead column to unlock that.")
    if len(currencies) > 1:
        out.append(f"The file mixes currencies ({', '.join(sorted(currencies))}); totals add them together as if "
                   "they were one currency. Export one currency at a time.")
    if aggregated:
        out.append("The file has several rows per campaign (ad set or ad level); they were summed per campaign.")
    used = set(mapping.values())
    unknown = [h if _norm(h) in KNOWN_HEADERS else "<other column>" for i, h in enumerate(headers) if h and i not in used]
    if unknown:
        out.append("Columns ignored: " + ", ".join(unknown[:12]) + (" ..." if len(unknown) > 12 else ""))
    return out


def check_file(path: Path) -> None:
    """Gate the --file argument before reading a byte. Raises ValueError; never echoes file contents."""
    if path.name.startswith("."):
        raise ValueError("Refusing to read a dotfile (e.g. .env). Export a .csv from your ads platform instead.")
    if path.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError("Only .csv or .txt exports can be imported.")
    if path.is_symlink():
        raise ValueError("Refusing to follow a symlink. Pass the real file path.")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"File is larger than {MAX_FILE_BYTES:,} bytes. Export a shorter date range.")


def _no_name_column(rows_raw: list[list[str]]) -> ValueError:
    """Never echoes file cells: only the column count and the aliases we look for."""
    first = next((r for r in rows_raw if any(r)), [])
    return ValueError(f"Could not find a campaign-name column. Columns seen: {len([c for c in first if c])}. "
                      f"Expected one of: {', '.join(ALIASES['name'])}.")


def _read_field(raw: str) -> tuple[float, str | None]:
    """(value, problem). Empty cells ('', '--') are legitimately 0; garbage is a problem, never a silent zero."""
    text = raw.strip()
    if text.lower() in EMPTY_TOKENS:
        return 0.0, None
    if NONFINITE.match(text):
        return 0.0, "not a finite number"
    value = to_number(text)
    if value is None:
        return 0.0, "unreadable"
    return (value, "negative") if value < 0 else (value + 0.0, None)   # + 0.0 turns -0 into 0


class _RowWarnings:
    def __init__(self) -> None:
        self.items: list[str] = []
        self.suppressed = 0

    def add(self, message: str) -> None:
        if len(self.items) < MAX_ROW_WARNINGS:
            self.items.append(message)
        else:
            self.suppressed += 1

    def lines(self) -> list[str]:
        more = [f"{self.suppressed} more row warning(s) not shown."] if self.suppressed else []
        return self.items + more


def _count_value(raw: str, value: float) -> tuple[float, str | None]:
    """Counts only: '100.000' is thousands, a non-integer or a percent is suspicious. (value, warning tail)."""
    text = raw.strip().translate(ARABIC_DIGITS)
    if DOT_GROUPED.match(text):
        grouped = float(text.replace(".", ""))
        return grouped, f"ambiguous thousands separator: read as {grouped:.0f}"
    if "%" in text:
        return value, "is a percent, not a count"
    if value != int(value):
        return value, f"is not a whole number; read as {int(value)}"
    return value, None


def _parse_row(r: list[str], line: int, name: str, mapping: dict[str, int], headers: list[str],
               cell, warn: _RowWarnings, basis: str | None = None) -> dict[str, Any] | None:
    """One cleaned row, or None when its spend is invalid (excluded from totals, with a warning)."""
    where = f"Row {line} ('{sanitize_text(name, 40)}')"

    def col(field: str) -> str:
        return sanitize_text(headers[mapping[field]], 30) if field in mapping else field

    cost, problem = _read_field(cell(r, "spend"))
    if problem:
        warn.add(f"{where}: spend '{sanitize_text(cell(r, 'spend'), 30)}' in column '{col('spend')}' is {problem}; "
                 "row excluded from totals.")
        return None

    if mapping and len(r) <= max(mapping.values()):
        warn.add(f"{where}: only {len(r)} of {max(mapping.values()) + 1} columns present; "
                 "the missing fields are treated as 0.")

    def bounded(field: str, limit: float, count: bool = False) -> tuple[float, bool]:
        value, problem = _read_field(cell(r, field))
        if problem or value > limit:
            warn.add(f"{where}: {field} '{sanitize_text(cell(r, field), 30)}' in column '{col(field)}' is "
                     f"{problem or 'implausibly large'}; treated as 0.")
            return 0.0, False
        if count and cell(r, field).strip().lower() not in EMPTY_TOKENS:
            value, note = _count_value(cell(r, field), value)
            if note:
                warn.add(f"{where}: {field} '{sanitize_text(cell(r, field), 30)}' in column '{col(field)}': {note}.")
        return value, True

    impressions, imp_ok = bounded("impressions", MAX_IMPRESSIONS, count=True)
    clicks, clicks_ok = bounded("clicks", MAX_IMPRESSIONS, count=True)
    conversions, _ = bounded("conversions", MAX_CONVERSIONS)
    if imp_ok and "impressions" in mapping and clicks > impressions:
        warn.add(f"{where}: clicks ({clicks:.0f}) exceed impressions ({impressions:.0f}) in column '{col('clicks')}'; "
                 "clicks treated as 0.")
        clicks = 0.0
    if clicks_ok and "clicks" in mapping and conversions > clicks * 10:
        real_conversions = clicks > 0 and (basis is None or "purchase" in basis)
        warn.add(f"{where}: conversions ({conversions:g}) are more than 10x clicks ({clicks:.0f}) in column "
                 f"'{col('conversions')}'; " + ("conversions treated as 0." if real_conversions else
                 "kept as exported (messages or leads can exceed link clicks), but check the column."))
        if real_conversions:
            conversions = 0.0
    budget, budget_problem = _read_field(cell(r, "budget"))
    if budget_problem:
        warn.add(f"{where}: budget '{sanitize_text(cell(r, 'budget'), 30)}' in column '{col('budget')}' is "
                 f"{budget_problem}; treated as 0.")
        budget = 0.0
    revenue, revenue_problem = _read_field(cell(r, "revenue"))
    if revenue_problem:
        warn.add(f"{where}: revenue '{sanitize_text(cell(r, 'revenue'), 30)}' in column '{col('revenue')}' is "
                 f"{revenue_problem}; treated as 0.")
        revenue = 0.0
    if "revenue" in mapping and _norm(headers[mapping["revenue"]]) in ROAS_FIELDS:
        revenue *= cost
    return {"name": name, "status": _status(cell(r, "status")), "budget": budget, "cost": cost,
            "impressions": int(impressions), "clicks": int(clicks), "conversions": conversions, "revenue": revenue}


def _micros_warning(raws: list[tuple[str, float, float]]) -> str | None:
    """raws: (raw spend text, spend, impressions). Google's API / scripts export micros; flag it loudly."""
    positive = [c for _, c, _ in raws if c > 0]
    median = statistics.median(positive) if positive else 0.0
    for raw, cost, impressions in raws:
        digits = len(str(int(cost))) if cost >= 1 else 1
        huge_per_impression = impressions > 0 and cost / impressions > MICROS_CPI
        steep = impressions == 0 or cost / impressions > MICROS_MIN_CPI   # sane spend per impression is real money
        if huge_per_impression or (steep and (digits >= MICROS_DIGITS
                                              or (median > 0 and cost > MICROS_MEDIAN_FACTOR * median))):
            return (f"Cost looks like micros ({sanitize_text(raw, 30)}). Divide by 1,000,000 or re-export from the UI; "
                    "totals are NOT trustworthy.")
    return None


def _probable_total(rows: list[dict[str, Any]]) -> str | None:
    """Name of a row whose cost and impressions each equal the sum of all the other rows (within 0.5%)."""
    if len(rows) < 3:
        return None   # ponytail: two equal rows are indistinguishable from campaign + total
    cost, impressions = sum(r["cost"] for r in rows), sum(r["impressions"] for r in rows)

    def matches(own: float, total: float) -> bool:
        others = total - own
        return own > 0 and abs(own - others) <= TOTAL_ROW_TOLERANCE * others

    return next((r["name"] for r in rows if matches(r["cost"], cost) and matches(r["impressions"], impressions)), None)


def _guess_platform(headers: list[str]) -> str:
    normed = {_norm(h) for h in headers}
    if "reporting starts" in normed or "result indicator" in normed:
        return "Meta"
    if "swipe ups" in normed or "swipes" in normed:
        return "Snapchat"
    if "total cost" in normed or "primary status" in normed:
        return "TikTok"
    if normed & {"impr.", "campaign status", "currency code", "interactions"}:
        return "Google Ads"
    return "unknown"


def parse_export(path: Path) -> dict[str, Any]:
    """Returns {rows, warnings, notes, columns, currency, platform, has_revenue, totals_trusted, ...}.
    Each row carries 'revenue' (0.0 unless has_revenue). Raises ValueError with a helpful message."""
    check_file(path)
    try:
        rows_raw = _split_rows(_decode(path.read_bytes()))
    except csv.Error:
        raise ValueError("Could not parse the file as CSV. Columns seen: 0.") from None
    start = _find_header(rows_raw)
    if start is None:
        raise _no_name_column(rows_raw)
    headers = rows_raw[start]
    body = [(i + 1, r) for i, r in enumerate(rows_raw) if i > start and any(r)]
    mapping = _map_columns(headers)
    warn = _RowWarnings()
    extra: list[str] = []
    reasons: list[str] = []
    if len(body) > MAX_ROWS:
        body = body[:MAX_ROWS]
        extra.append(f"Imported first {MAX_ROWS:,} rows.")
        reasons.append(f"file truncated at {MAX_ROWS:,} rows")
    plain = [r for _, r in body]
    basis = _conversions_basis(headers, plain, mapping)

    def cell(row: list[str], field: str) -> str:
        return row[mapping[field]] if field in mapping and mapping[field] < len(row) else ""

    rows: list[dict[str, Any]] = []
    spend_raws: list[tuple[str, float, float]] = []
    totals = excluded = 0
    for line, r in body:
        name = sanitize_text(cell(r, "name"))
        if any(SKIP_NAME.match(c) for c in r[:3]):
            totals += 1
            continue  # a "Total: Account" row (Google puts it in the first column)
        if not re.search(r"\w", name):
            continue  # blank or "--"
        row = _parse_row(r, line, name, mapping, headers, cell, warn, basis)
        if row is None:
            excluded += 1
            continue
        spend_raws.append((cell(r, "spend"), row["cost"], row["impressions"]))
        rows.append(row)
    if not rows:
        raise ValueError("The file has a header but no campaign rows (only totals, blanks or rows with invalid spend).")
    level = LEVELS.get(_norm(headers[mapping["name"]]), "campaign")
    rows, aggregated = _aggregate(rows) if level == "campaign" else (_unique_names(rows), False)
    currencies = _currencies(headers, plain, mapping)
    warnings = _warnings(headers, mapping, rows, aggregated, currencies, level, basis) + warn.lines() + extra
    if totals:
        warnings.append(f"Skipped {totals} total row(s).")
    if excluded:
        warnings.append(f"{excluded} row(s) with invalid spend were excluded from totals.")
        reasons.append(f"{excluded} row(s) excluded for invalid spend")
    micros = _micros_warning(spend_raws)
    if micros:
        warnings.append(micros)
        reasons.append("cost looks like micros")
    probable = _probable_total(rows)
    if probable:
        warnings.append(f"Row '{sanitize_text(probable, 40)}' looks like a total row (its cost and impressions equal the "
                        "sum of all other rows); probable total row, so totals may be double-counted.")
        reasons.append("probable total row imported as a campaign")
    has_revenue = "revenue" in mapping
    return {
        "level": level, "conversions_basis": basis, "period": _period(headers, plain),
        "rows": [_finish(r) for r in rows], "warnings": warnings,
        "notes": ["Revenue column found"] if has_revenue else [],
        "has_revenue": has_revenue, "totals_trusted": not reasons, "totals_reasons": reasons, "platform": _guess_platform(headers),
        "columns": {f: headers[i] for f, i in mapping.items()},
        "currency": next(iter(currencies)) if len(currencies) == 1 else None,
    }


def explain_export(path: Path) -> str:
    """The `import --dry-run` mapping table: what was detected, nothing written. Raises ValueError like parse_export."""
    got = parse_export(path)
    lines = ["| Field | Column |", "|---|---|", *(f"| {f} | {sanitize_text(h, 40)} |" for f, h in got["columns"].items()),
             "", f"Platform guess: {got['platform']}", f"Currency: {got['currency'] or 'not stated'}",
             f"Level: {got['level']}", f"Period: {got['period'] or 'as exported'}", f"Rows: {len(got['rows'])}",
             "Warnings:", *([f"- {w}" for w in got["warnings"]] or ["- None."])]
    return "\n".join(lines)
