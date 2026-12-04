"""The Issuance Report (the Issuance & Consumption Report until 30 Oct 2026;
real consumption will come from the user departments' own DB): every issue
from the store, what came
back and what each department really used, cut the way the store asks, on
screen and as Excel / PDF — the one place for it ("wahi mil jaaye app me,
wahan select kare kis part ki kab se kab tak consumption ya month wise ya year
wise consumption mil jaaye, alag se report me aane ki jarurat nhi, wahi se
excel / pdf download ho jaaye" — the store, 14 Oct 2026). The six consumption
downloads the Reports page had moved here; issuance joined on 17 Oct 2026 as
downloads only, never a mail ("issuance and consumption ka bna de but mail nhi
karenge bas excel/pdf download ka option"). The same day it became two reports
("alag alag chahiye"), and on 18 Oct one again, when the store saw the two side
by side: "issuance and consumption report same dikh rhi h dono me differance
nhi to ye kaam merge me bhi ho sakta h" — the issuance one even named the
store as the taker: "issuance me store dikha rha h jabki store to issue karta
h".

What it counts:
  * every ISSUE ledger row in the range, cancelled ones aside (the Issue list
    shows them grey and no figure counts them);
  * Qty Issued / Value = what left the store; what came back against an issue
    counts against the issue — its day, week, month, year, part —
    whenever it came back (_returned_qty_map), so Net Qty / Net Value is what
    was really used;
  * Department = the department that owns the part's section (consumers():
    Maintenance, Tool Room) in every view, column, filter and title — never
    the department typed on the issue, so never the store, which only hands
    parts out ("consumption maintenance and tool room karega store nhi",
    "store to material issue karta h" — the store, 14 Oct 2026). Who took the
    part is Issued To;
  * figures: Issues, Parts, Qty Issued, Value, Qty Returned, Net Qty, Net Value.

Views (REPORTS, in the View dropdown's order): list (every issue line, oldest
first, a subtotal after each day, month or year — picked from the range's
length, auto_group() — the screen's first view: "kis date ko kitna part and kon
kon sa issue hua" — 14 Oct 2026), day, week, month, year, fy, part, department
(each consuming department, one with nothing used too unless the table is
narrowed to a part, a section or a type), person (issued to: the person, code
and mobile), category (sub_category). No Line / Machine: the store does not
ask them on an issue (18 Nov 2026 — the Maintenance / Tool Room users fill
them in their own apps).

The period views: Date ("10.03.2026", only days with issues), Week (Monday to
Sunday, cut at the range's ends), Month ("Oct 2026"), Year (the calendar year)
and Financial Year ("FY 2026-27": 1 April to 31 March), one row per period
(the Department split is Department-wise's). Money is at each part's CURRENT
rate: the ledger keeps no rate per issue. Every view ends with a Total row over
every counted issue in it. The Full pack (pack()) is one workbook of the range:
a Summary and the report's sheets, all from one read, so every sheet's Total is
the same.

What the figures cannot say is said beside them — on screen (`window`,
`unrated_issues`) and as note lines in the Excel / PDF:
  * days before the app's ledger (ledger_since) were never recorded: a range
    reaching back past it is counted in part, not a measured zero there;
  * an issue whose part has no rate adds nothing to Value / Net Value, so the
    money covers rated issues only, and how many are not is counted;
  * a cancelled issue on the Issue list is listed, not counted.

The filters are the screen's — part, section, the consuming department, part
type — and the range is the screen's too (ConsumptionAnalyticsService._window:
the last 30 days by default, the end cut at today, at most MAX_DAYS = 5 years
so a year-wise table has room), counted in plant-clock days (window()). The
screen's Yesterday / Last month / financial-year presets are cut here, on the
plant clock (preset_window()), and handed to it with the filter lists.

Links from before the merge name report=issuance, or no report at all: they
get this report (_report()).
"""
import io
import re
from collections import namedtuple
from datetime import date, datetime, time, timedelta
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from app.extensions import db
from app.models.base import utcnow
from app.models.part import Part
from app.models.spare_stock import SpareStockLedger
from app.models.store import Store
from app.services.consumption_analytics_service import (
    ConsumptionAnalyticsService, _coverage, _utc_naive, consumer_clause, consumer_of, consumers, type_clause,
)
from app.services.reorder_mail_service import _file_safe
from app.services.report_service import FORMATS
from app.services.spare_report_service import (
    SpareReportService, _cells, _in, _issue_status, _money, _stamp, plant_today, window,
)
from app.services.spare_stock_service import SpareStockService
from app.utils import pdf_io
from app.utils.excel_io import _append_safe_row, format_table
from app.utils.exceptions import BadRequestError

# One issue as the views read it: its ledger row (ISSUE_COLUMNS), its part, the
# department that consumes it (the owner of the part's section), the part's
# section, its plant day, qty issued, qty returned against it, and whether it
# was cancelled (listed on the Issue list only).
Use = namedtuple("Use", "issue part dept section day qty back cancelled")
# What the views read of an ISSUE row. Columns, not ORM rows: five years of
# issues (40,000 in the timing run) are read in half a second instead of three.
# The second line is what the Issue list and Person-wise show of each issue, in
# the Issue Register's words.
_L = SpareStockLedger
ISSUE_COLUMNS = (_L.id, _L.part_id, _L.qty_delta, _L.created_at, _L.status, _L.actual_qty, _L.reference, _L.department, _L.issued_to, _L.issued_to_mobile,
                 _L.issued_to_code, _L.employee_id, _L.remarks, _L.issue_no,
                 _L.created_by)
# The screen's filters: the Part and Section rows picked, the consuming
# department and the part type typed (None = all).
Filters = namedtuple("Filters", "part section department type")
View = namedtuple("View", "key label columns build")
# A view built: its rows (the Total last), the Total's _Tally, and on the Issue
# list the rows that are a group's subtotal and the cancelled issues.
Built = namedtuple("Built", "rows total subtotals cancelled", defaults=((), ()))
# Everything one read of the range gives every view: the report, the counted
# issues, every issue listed (cancelled ones too), the consuming departments in
# master order and the sort key they give, the range, whether its end was cut
# at today, the filters, the Issue list's grouping and the app ledger's first
# day.
Ctx = namedtuple("Ctx", "report uses listed depts order win clamped f group since")
# An Issue list grouping: period(plant day) -> (sort key, label).
Group = namedtuple("Group", "key label period")
# A report: its key, its name (the head of every title and file name), its
# views in the View dropdown's order, its Full pack's sheets, the "how it is
# counted" lines it carries (BASIS keys) and what its Department is called on
# the Full pack's Summary.
Report = namedtuple("Report", "key title views pack basis department")

# The figures: what left the store, then what came back and so what was really
# used.
ISSUED = ("Issues", "Parts", "Qty Issued", "Value")
CONSUMED = ISSUED + ("Qty Returned", "Net Qty", "Net Value")

# The period views' own cells: one row per period, its figures beside it — the
# department split is Department-wise's (_by_period).
DATE, WEEK, MONTH, YEAR, FY = ("Date", "Day"), ("Week",), ("Month",), ("Year",), ("Financial Year",)

# Every view's columns. Department = the consuming department.
BY_DEPARTMENT_COLUMNS = ("Department", "Section") + CONSUMED
BY_DATE_COLUMNS = DATE + CONSUMED
BY_WEEK_COLUMNS = WEEK + CONSUMED
BY_MONTH_COLUMNS = MONTH + CONSUMED
BY_YEAR_COLUMNS = YEAR + CONSUMED
BY_FY_COLUMNS = FY + CONSUMED
BY_PART_COLUMNS = ("Part No", "Item Description", "Section", "Department", "UOM", "Issues", "Qty Issued",
                   "Qty Returned", "Net Qty", "Rate", "Value", "Net Value", "First Issued",
                   "Last Issued")
BY_CATEGORY_COLUMNS = ("Department", "Category") + CONSUMED

BY_PERSON_COLUMNS = ("Issued To", "Emp Code", "Department") + CONSUMED
# Issued to Dept = the department written on the issue: who the part was handed
# to (Press Shop, Weld Shop ...), not the consuming one — "kis kis depart ko
# issue kiya", "part k according bhi" (the store, 27 Oct 2026).
BY_ISSUED_TO_COLUMNS = ("Issued to Dept",) + CONSUMED
BY_DEPT_PART_COLUMNS = ("Issued to Dept", "Part No", "Item Description", "UOM", "Issues", "Qty Issued",
                        "Qty Returned", "Net Qty", "Rate", "Value", "Net Value")
# The Issue list, in the Issue Register's words — Issued To = the person and the
# mobile — with what came back against each issue beside what went out.
# 4 Dec 2026: "section, department, issue to department same same se and issue
# by nhi h" - Department left out (the Section names it already; Department-wise
# keeps it) and Issued By added: the store login that gave the part out.
LIST_COLUMNS = ("Date", "Time", "Issue No", "Reference", "Part No", "Item Description", "Section",
                "Issued to Dept", "Issued To", "Issued By", "Qty Issued", "Qty Returned", "Net Qty", "Rate", "Value", "Net Value",
                "Status", "Remarks")

# Remarks (15 Nov 2026: "m/c no. sayaad remarks me daali thi wo nhi dikha rha"):
# what the store wrote on the issue. A label issue starts with the app's own
# note ("Packet TB… (unit, receipt …)" / "2 labels of TB… (…)") — that part is
# the Reference already, so only what follows " · " and a FIFO skip are shown.
_LABEL_NOTE = re.compile(r"^(?:Packet TB\S+ \([^)]*\)|\d+ labels? of .*? \([^)]*\))")


def _issue_remark(text):
    text = (text or "").strip()
    m = _LABEL_NOTE.match(text)
    if not m:
        return text or None
    rest = text[m.end():].strip()
    skip, _, mine = rest.partition(" · ")
    if not skip.startswith("—"):
        skip, mine = "", rest.lstrip("· ").strip()
    parts = [x for x in (skip.lstrip("— ").strip(), mine.strip()) if x]
    return " · ".join(parts) or None


UNCATEGORISED = "Uncategorised"
# An issue with no person written on it.
NOT_WRITTEN = "Not recorded"
# The last row of every view, named in its first column.
TOTAL = "Total"
# The first cell of an Issue list group's subtotal row: "Subtotal 10.03.2026".
SUBTOTAL = "Subtotal {}"

# The downloads the screen offers: format -> (file extension, mimetype).
TABLE_FORMATS = {fmt: FORMATS[fmt] for fmt in ("excel", "pdf")}

# The Issue list's subtotals follow the range's length (auto_group): a day
# each up to two months, a month each up to two years, a year each past that.
LIST_BY_DAY_DAYS = 62
LIST_BY_MONTH_DAYS = 731

# "How it is counted": the lines the report carries (Report.basis).
BASIS = {
    "consumption": "Every issue in the range, cancelled ones aside. Qty Issued / Value = what left the "
                   "store; Net Qty / Net Value = what was really used after returns. Department = the "
                   "department that owns the part's section, never the department written on the issue "
                   "(the store only hands parts out); who took the part is Issued To.",
    "returns": "What came back against an issue counts against that issue (its day, week, month, year "
               "and part) whenever it came back. Net Qty = Qty Issued - Qty Returned: what was "
               "really consumed.",
    "value": "Qty x each part's current rate (valued at today's rate). An issue whose part has no rate "
             "adds nothing, so Value covers rated issues only (how many are not is said under the table); "
             "a row whose issues all lack a rate shows no value, not 0.",
    "period": "Plant-clock days. Weeks run Monday to Sunday, cut at the range's ends; Year-wise is the "
              "calendar year (January to December) and Financial year-wise the financial year (1 April to "
              "31 March, 'FY 2026-27'). Days before the app's ledger started were never recorded, so they "
              "are not a measured zero.",
    "list": "Issue list: every issue in the range, oldest first, with a subtotal after each day (a range "
            f"up to {LIST_BY_DAY_DAYS} days), month (up to 2 years) or year (longer). A cancelled issue is "
            "listed, marked Cancelled, with its quantity but no value, and is left out of every subtotal "
            "and total.",
    "person": "Person-wise: the person written on the issue, with the employee code and mobile kept at "
              f"issue time; one employee is one row. '{NOT_WRITTEN}' = no person written.",
    "issued_to": "Issued to Dept: the department written on the issue — who the part was handed to "
                 f"(e.g. Press Shop); '{NOT_WRITTEN}' = none written. Issued to Dept & Part-wise lists each "
                 "department's parts with a subtotal after the department.",
}

# The notes under the downloaded table: grey italics in the Excel, small grey
# lines under the title in the PDF.
NOTE_FONT = Font(italic=True, color="475569")
NOTE_STYLE = ParagraphStyle("ConsumptionNote", fontName="Helvetica", fontSize=8, leading=10,
                            textColor=colors.HexColor("#475569"))
# A group's subtotal and the Total, bold on a light tint; a cancelled issue grey.
SUBTOTAL_FILL = PatternFill("solid", fgColor="F1F5F9")
TOTAL_FILL = PatternFill("solid", fgColor="E2E8F0")
BOLD_FONT = Font(bold=True)
MUTED_FONT = Font(italic=True, color="94A3B8")
PDF_SUBTOTAL = colors.HexColor("#f1f5f9")
PDF_TOTAL = colors.HexColor("#e2e8f0")
PDF_MUTED = colors.HexColor("#94a3b8")

# The screen's ranges cut on the plant clock (the store, 17 Oct 2026: daily =
# yesterday, monthly = last month, yearly = the financial year, April - March).
PRESETS = ("yesterday", "last_month", "this_fy", "last_fy")
# The Full pack's sheets after its Summary, in order: (sheet name, view);
# Year-wise is decided by the range (_year_view).
PACK_SHEETS = (("Issue list", "list"), ("Date-wise", "day"), ("Month-wise", "month"), ("Year-wise", None),
               ("Part-wise", "part"), ("Department-wise", "department"),
               ("Issued to Dept-wise", "issued_to"), ("Issued to Dept & Part-wise", "dept_part"), ("Person-wise", "person"),
               ("Category-wise", "category"))
PACK = "Full pack"


def fy_start(day):
    """1 April of the financial year (1 April - 31 March) a day falls in."""
    return date(day.year if day.month >= 4 else day.year - 1, 4, 1)


def fy_label(day):
    """The financial year a day falls in, as the store writes it: FY 2026-27."""
    first = fy_start(day).year
    return f"FY {first}-{(first + 1) % 100:02d}"


def preset_window(key, today):
    """(first, last) plant day of one of the screen's presets, `today` being the
    plant's: yesterday; the whole previous calendar month; this financial year
    to today; the whole previous financial year (1 April - 31 March)."""
    if key == "yesterday":
        day = today - timedelta(days=1)
        return day, day
    if key == "last_month":
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    if key == "this_fy":
        return fy_start(today), today
    if key == "last_fy":
        start = fy_start(today)
        return start.replace(year=start.year - 1), start - timedelta(days=1)
    raise BadRequestError(f"range must be one of {', '.join(PRESETS)}")


def presets(today=None):
    """{preset: {"from", "to"}} for the screen's filter bar, on the plant clock."""
    today = today or plant_today()
    out = {}
    for key in PRESETS:
        first, last = preset_window(key, today)
        out[key] = {"from": first.isoformat(), "to": last.isoformat()}
    return out


# The Issue list's groupings.
GROUPS = (
    Group("day", "Day", lambda d: (d, f"{d:%d.%m.%Y}")),
    Group("month", "Month", lambda d: ((d.year, d.month), f"{d:%b %Y}")),
    Group("year", "Year", lambda d: (d.year, f"{d.year}")),
    Group("fy", "Financial year", lambda d: (fy_start(d), fy_label(d))),
)


def auto_group(win):
    """The Issue list's subtotals for a range, in place of a toggle (the store,
    17 Oct 2026: "thoda simple ho"): by day up to LIST_BY_DAY_DAYS days, by
    month up to two years, by calendar year past that."""
    days = (win.last - win.first).days + 1
    return "day" if days <= LIST_BY_DAY_DAYS else "month" if days <= LIST_BY_MONTH_DAYS else "year"


def _year_view(win):
    """The Full pack's Year-wise view: financial years when the range holds a 1
    April (it reaches into a new financial year, or starts one), else calendar
    years."""
    april = date(win.first.year, 4, 1)
    if april < win.first:
        april = april.replace(year=april.year + 1)
    return "fy" if april <= win.last else "year"


def _dept_order(names, last=()):
    """Sort key for a department name: `names` in master order, then any other
    department (a section no department owns, parts with no section, a name
    no longer in the master) by name, then the `last` ones ("Not recorded")."""
    rank = {name.lower(): i for i, name in enumerate(names)}
    end = {name.lower() for name in last}
    return lambda name: (len(rank) + 1 if name.lower() in end else rank.get(name.lower(), len(rank)),
                         name.lower())


def _window(date_from, date_to):
    """(the range as a plant-clock Window, whether its end was cut at today):
    the screen's rules on the reports' plant clock."""
    first, last, clamped = ConsumptionAnalyticsService._window(date_from, date_to, plant_today())
    return window(first, last), clamped


def _parts(ids):
    """{id: Part} of these parts, a chunk at a time (SQLite's bound-parameter limit)."""
    ids, out = sorted(ids), {}
    for start in range(0, len(ids), 500):
        out.update((p.id, p) for p in Part.query.filter(Part.id.in_(ids[start:start + 500])))
    return out


def _dates(win):
    if win.first == win.last:
        return f"{win.first:%d.%m.%Y}"
    return f"{win.first:%d.%m.%Y} to {win.last:%d.%m.%Y}"


def _offset(win):
    """The plant clock the range was cut on (its UTC offset)."""
    return datetime.combine(win.first, time.min) - win.lo


def _plural(n, word):
    # Comma-grouped: the Indian and the western grouping agree below 1,00,000.
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _count(issues, cancelled):
    """An Issue list subtotal's count, in its Issue No cell: "3 issues", and
    "+ 1 cancelled" when the group lists one (not counted)."""
    return _plural(issues, "issue") + (f" + {cancelled} cancelled" if cancelled else "")


def _clean(v):
    return (v or "").strip() or None


def _dept_taken(i):
    """The department written on the issue (who it was handed to), or None."""
    return _clean(i.department)


def _login_names():
    """Login ID -> the person's name, for Issued By (the store login that gave
    the part out); a login with no name shows its ID."""
    from app.models.user import User
    return {u.username: u.full_name for u in User.query.with_entities(User.username, User.full_name)
            if u.full_name and u.full_name.strip()}


def _issued_to(i):
    """Who the issue was handed to — the Issue Register's Issued To. No mobile
    number anywhere (the store, 27 Oct 2026)."""
    return _clean(i.issued_to)


def _notes(out):
    """The lines a downloaded table carries under it — what its figures cannot
    say: the days before the app's ledger, never recorded, the issues left out
    of the money for want of a rate, and the cancelled issues the Issue list
    shows but does not count."""
    since, unrated = out["window"]["ledger_since"], out["unrated_issues"]
    gone = len(out.get("cancelled_rows") or ())
    notes = []
    if since is None:
        notes.append("The app's ledger has no rows yet; nothing in this range was recorded")
    elif out["window"]["from"] < since:
        notes.append(f"The app's ledger starts {datetime.fromisoformat(since):%d.%m.%Y}; "
                     "days before it were not recorded")
    if unrated:
        notes.append(f"Value covers rated issues only; {unrated} issue{'s have' if unrated != 1 else ' has'} "
                     "no rate")
    if gone:
        notes.append(f"{_plural(gone, 'cancelled issue')} listed in grey, left out of every subtotal and "
                     "the Total")
    return notes


def _marks(out):
    """(the rows drawn bold — each subtotal, then the Total —, the rows drawn
    grey: the cancelled issues), as indexes into out["rows"]."""
    return [*out.get("subtotal_rows", ()), len(out["rows"]) - 1], list(out.get("cancelled_rows", ()))


def _sheet(ws, columns, rows, notes, bold=(), muted=()):
    """The table on `ws` as excel_io.build_export lays every export out —
    header in row 1, frozen and filterable, each text through the formula
    guard — with the notes under the Total after a blank row: outside the
    filtered range, and written after the columns are sized, so a long note
    never widens column A. The `bold` rows (subtotals, the Total last) are bold
    on a tint, the `muted` ones grey."""
    ws.append(list(columns))
    for r in rows:
        _append_safe_row(ws, [r[c] for c in columns])
    format_table(ws)
    last = len(rows) - 1
    for i in bold:
        for cell in ws[i + 2]:
            cell.font, cell.fill = BOLD_FONT, TOTAL_FILL if i == last else SUBTOTAL_FILL
    for i in muted:
        for cell in ws[i + 2]:
            cell.font = MUTED_FONT
    for at, note in enumerate(notes, start=ws.max_row + 2):
        ws.cell(row=at, column=1, value=note).font = NOTE_FONT


def _save(wb):
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _excel(columns, rows, notes, bold=(), muted=()):
    """The table as one formatted sheet (_sheet)."""
    wb = Workbook()
    _sheet(wb.active, columns, rows, notes, bold, muted)
    return _save(wb)


def _pdf(title, columns, rows, notes, bold=(), muted=()):
    """The table as pdf_io.build_pdf_table draws every report — same look, on
    narrow margins when wide, fitted when wider still — with the notes under
    the title, ahead of the figures they qualify: the shared builder draws a
    title and a table only. The `bold` rows (subtotals, the Total last) are
    bold on a tint and measured so, the `muted` ones grey. Text is escaped: a
    "&" in a part no or a section name is a character, not markup."""
    buf = io.BytesIO()
    data = [list(columns)] + [["" if r[c] is None else str(r[c]) for c in columns] for r in rows]
    strong = [i + 1 for i in bold]                    # table rows: the header is row 0
    last = len(rows)
    look = TableStyle(
        [("FONTNAME", (0, r), (-1, r), pdf_io.BOLD) for r in strong]
        + [("BACKGROUND", (0, r), (-1, r), PDF_TOTAL if r == last else PDF_SUBTOTAL) for r in strong]
        + [("TEXTCOLOR", (0, i + 1), (-1, i + 1), PDF_MUTED) for i in muted])
    doc = pdf_io._document(buf, inch)
    table = Table(data, repeatRows=1)
    table.setStyle(pdf_io.STYLE)
    table.setStyle(look)
    width = table.wrap(pdf_io._room(doc), doc.height)[0]
    if width > pdf_io._room(doc):
        doc = pdf_io._document(buf, pdf_io.FIT_MARGIN)
        if width > pdf_io._room(doc):
            table = pdf_io._fitted_table(data, pdf_io._room(doc), bold=strong)
            table.setStyle(look)
    story = [Paragraph(escape(title), getSampleStyleSheet()["Heading2"])]
    story += [Paragraph(escape(note), NOTE_STYLE) for note in notes]
    doc.build(story + [Spacer(1, 8), table])
    buf.seek(0)
    return buf



def _with_part_ids(rows):
    """Every row that names one part (the Issue list, Part-wise, Department +
    Part ...) carries its "_part_id", so a click opens the part's panel on
    screen (3 Dec 2026: "issue register me part par click nhi ho rha"). Not a
    column: never in an Excel / PDF. Subtotal / total rows name no part."""
    want = {str(r.get("Part No")).strip() for r in rows
            if r.get("Part No") and "_part_id" not in r}
    if not want:
        return rows
    ids = {}
    want = sorted(want)
    for start in range(0, len(want), 500):
        for pid, no in db.session.query(Part.id, Part.part_no).filter(Part.part_no.in_(want[start:start + 500])):
            ids[str(no).strip()] = pid
    for r in rows:
        if "_part_id" not in r and r.get("Part No"):
            pid = ids.get(str(r["Part No"]).strip())
            if pid is not None:
                r["_part_id"] = pid
    return rows

class _Tally:
    """The figures of one group of counted issues. Money is at each part's
    CURRENT rate (the ledger keeps no rate per issue). An issue with no rate
    adds no money — counted in `unrated`, so the screen and the files can say
    the money covers rated issues only — and a group whose issues all lack a
    rate has Value / Net Value unknown (None), never 0; a group with no issue at
    all has 0. What came back against an issue is counted against the issue —
    its day, month, part — whenever it came back, so Net Qty is what
    it really used."""

    def __init__(self, cells):
        self.cells, self.issues, self.parts = cells, 0, set()
        self.qty = self.back = 0.0
        self.value = self.net_value = None
        self.unrated = 0
        self.first = self.last = None

    @property
    def net(self):
        return round(self.qty - self.back, 2)

    def add(self, use):
        self.issues += 1
        self.parts.add(use.part.id)
        # Every sum kept to the 2 places its cell shows, so a view's order
        # compares what the reader sees: 0.1 + 0.2 ties with 0.3 (and falls
        # back to the name) instead of sorting ahead as 0.30000000000000004.
        self.qty = round(self.qty + use.qty, 2)
        self.back = round(self.back + use.back, 2)
        value = _money(use.qty, use.part.unit_price)
        if value is None:
            self.unrated += 1
        else:
            self.value = round((self.value or 0.0) + value, 2)
            # Net Qty x the same rate: 0 for an issue that all came back, not unknown.
            net_value = round((use.qty - use.back) * float(use.part.unit_price), 2)
            self.net_value = round((self.net_value or 0.0) + net_value, 2)
        self.first = min(self.first or use.day, use.day)
        self.last = max(self.last or use.day, use.day)

    def row(self, columns):
        """The group as a table row: its own cells, then its figures."""
        figures = {
            "Issues": self.issues, "Parts": len(self.parts), "Qty Issued": self.qty,
            "Value": self.value if self.issues else 0.0, "Qty Returned": self.back,
            "Net Qty": self.net, "Net Value": self.net_value if self.issues else 0.0,
            "First Issued": f"{self.first:%d.%m.%Y}" if self.first else None,
            "Last Issued": f"{self.last:%d.%m.%Y}" if self.last else None,
        }
        merged = {**figures, **self.cells}
        return {column: merged.get(column) for column in columns}


def _with_total(tallies, total, columns):
    """The groups' rows, then the Total row named in the first column, and the
    Total's _Tally, which the table reads its unrated count from."""
    total.cells = {columns[0]: TOTAL}
    return Built([t.row(columns) for t in tallies] + [total.row(columns)], total)


def _by_money(t):
    """Where the money went: Net Value first, unrated groups after every rated
    one by quantity."""
    return t.net_value is None, -(t.net_value or 0), -t.net


class ConsumptionTableService:

    def table(self, store_code, view, date_from=None, date_to=None, part_id=None, section_id=None,
              department=None, part_type=None, group=None, report=None):
        """One view of the report over the range, rows keyed by column
        heading, the Total last. `report`: consumption, or issuance / none from
        a link made before the merge (_report()) — the same report.

        `window` also says how much of the range the app's ledger covers: its
        first day (ledger_since, the charts' own figure) and the coverage —
        "none" (the range ends before it, or there is no ledger yet), "partial"
        (it starts inside the range) or "full". Days before it were never
        recorded, so an empty one there is not a measured zero.
        `unrated_issues`: the issues whose part has no rate, left out of Value
        and Net Value. On the Issue list (`group`: day, month, year or fy;
        none = from the range's length, auto_group()), `subtotal_rows` and
        `cancelled_rows` index the rows that are a group's subtotal and the
        cancelled issues it lists but does not count."""
        rep = self._report(report)
        chosen = self._view(rep, view)
        c = self._read(store_code, rep, date_from, date_to, part_id, section_id, department, part_type, group)
        return self._out(chosen, c, chosen.build(self, c, chosen.columns))

    def export(self, store_code, fmt, view, **filters):
        """(file, download name, mimetype) of the view on screen as Excel or
        PDF, named and titled by the report, the view, the filters and the
        dates, with the notes the screen shows beside it (_notes) — a file
        passed on has no screen around it to say them. Subtotals and the Total
        are bold, cancelled issues grey."""
        if fmt not in TABLE_FORMATS:
            raise BadRequestError(f"format must be one of {', '.join(TABLE_FORMATS)}")
        out = self.table(store_code, view, **filters)
        ext, mime = TABLE_FORMATS[fmt]
        notes, (bold, muted) = _notes(out), _marks(out)
        if fmt == "excel":
            buf = _excel(out["columns"], out["rows"], notes, bold, muted)
        else:
            buf = _pdf(out["title"], out["columns"], out["rows"], notes, bold, muted)
        return buf, f"{_file_safe(out['title'])}.{ext}", mime

    def pack(self, store_code, date_from=None, date_to=None, part_id=None, section_id=None, department=None,
             part_type=None, report=None):
        """(file, download name, mimetype) of the report's Full pack: ONE
        workbook of the range and filters — a Summary, then the report's sheets
        (Report.pack; Year-wise in financial years when the range holds a 1
        April, _year_view; the Issue list subtotalled as on screen) — every
        sheet from the same read, so their Totals agree. Named like "Issuance
        & Consumption Report Full pack 01.04.2026 to 31.03.2027.xlsx", with the
        filters before the dates as the other files are."""
        rep = self._report(report)
        c = self._read(store_code, rep, date_from, date_to, part_id, section_id, department, part_type, None)
        year = _year_view(c.win)
        sheets = []
        for name, key in rep.pack:
            chosen = self._view(rep, key or year)
            sheets.append((name, self._out(chosen, c, chosen.build(self, c, chosen.columns))))
        wb = Workbook()
        self._summary(wb.active, store_code, c, sheets, year)
        for name, out in sheets:
            _sheet(wb.create_sheet(name), out["columns"], out["rows"], _notes(out), *_marks(out))
        title = self._named(f"{rep.title} {PACK}", c.f, c.win)
        return _save(wb), f"{_file_safe(title)}.xlsx", TABLE_FORMATS["excel"][1]

    # ---- what the screen picked ----

    @classmethod
    def _report(cls, key):
        """The report. Links from the two-report days (17 - 18 Oct 2026) name
        report=issuance, older ones none: both are this report now."""
        key = (key or "").strip() or "consumption"
        key = cls.MERGED.get(key, key)
        if key not in cls.REPORTS:
            raise BadRequestError(f"report must be one of {', '.join(cls.REPORTS)}")
        return cls.REPORTS[key]

    @staticmethod
    def _view(rep, key):
        chosen = next((v for v in rep.views if v.key == key), None)
        if chosen is None:
            raise BadRequestError(f"view must be one of {', '.join(v.key for v in rep.views)}")
        return chosen

    @staticmethod
    def _group(key, win):
        """The Issue list's grouping: the one asked for (links from before 17
        Oct 2026 carry it), else the range's own (auto_group)."""
        key = (key or "").strip() or auto_group(win)
        chosen = next((g for g in GROUPS if g.key == key), None)
        if chosen is None:
            raise BadRequestError(f"group must be one of {', '.join(g.key for g in GROUPS)}")
        return chosen

    @staticmethod
    def _filters(store_code, part_id, section_id, department, part_type):
        # A part or section of another store is a 404, as on the charts.
        return Filters(
            ConsumptionAnalyticsService._part(store_code, part_id) if part_id is not None else None,
            ConsumptionAnalyticsService._section(store_code, section_id) if section_id is not None else None,
            (department or "").strip() or None,
            (part_type or "").strip() or None,
        )

    @staticmethod
    def _named(head, f, win):
        """A title, also a file's name: its head, then every filter that narrows
        it — so a file never passes for more than it holds — and the dates."""
        picked = [f.part.part_no if f.part else None, f.section.name if f.section else None, f.department, f.type]
        return " ".join([head, *(p for p in picked if p), _dates(win)])

    def _title(self, view, c):
        """E.g. Issue Register Month-wise CNTR3200 01.04.2026 to 14.10.2026;
        Issue Register Issue list 16.10.2026 (Issuance Report until 14 Nov 2026)."""
        return self._named(f"{c.report.title} {view.label}", c.f, c.win)

    def _out(self, chosen, c, built):
        """A built view as the screen and the files read it."""
        f, win, rep = c.f, c.win, c.report
        return {
            "report": rep.key,
            "report_title": rep.title,
            "view": chosen.key,
            "label": chosen.label,
            "title": self._title(chosen, c),
            "columns": list(chosen.columns),
            "rows": _with_part_ids([_cells(r) for r in built.rows]),
            "window": {"from": win.first.isoformat(), "to": win.last.isoformat(),
                       "days": (win.last - win.first).days + 1, "clamped_to_today": c.clamped,
                       "ledger_since": c.since.isoformat() if c.since else None,
                       "coverage": _coverage(win.first, win.last, c.since)},
            "unrated_issues": built.total.unrated,
            # The issues counted (the Issue list's cancelled ones aside).
            "issues": built.total.issues,
            "filters": {
                "part_id": f.part.id if f.part else None,
                "part_no": f.part.part_no if f.part else None,
                "part_name": f.part.part_name if f.part else None,
                "section_id": f.section.id if f.section else None,
                "section_name": f.section.name if f.section else None,
                "department": f.department,
                "type": f.type,
            },
            "basis": {k: BASIS[k] for k in rep.basis},
            "views": [{"key": v.key, "label": v.label} for v in rep.views],
            "group": c.group.key if chosen.key == "list" else None,
            "groups": [{"key": g.key, "label": g.label} for g in GROUPS],
            "subtotal_rows": list(built.subtotals),
            "cancelled_rows": list(built.cancelled),
            # The Full pack of the same report, range and filters, named as it downloads.
            "pack_title": self._named(f"{rep.title} {PACK}", f, win),
        }

    def _summary(self, ws, store_code, c, sheets, year):
        """The Full pack's first sheet: the report, the range, the filters and
        the totals — the Total row every other sheet ends on —, which years
        Year-wise is cut in, when it was prepared; then the notes and how it is
        counted."""
        f, win, rep = c.f, c.win, c.report
        total = sheets[0][1]["rows"][-1]
        # The Issue list's notes say the cancelled issues it lists, too.
        listed = dict(sheets).get("Issue list", sheets[0][1])
        store = Store.query.filter_by(code=store_code).first()
        days = (win.last - win.first).days + 1
        part = f"{f.part.part_no} - {f.part.part_name}" if f.part and f.part.part_name else (
            f.part.part_no if f.part else "All parts")
        rows = [
            ("Store", f"{store.name} ({store_code})" if store else store_code),
            ("Report", rep.title),
            ("From", f"{win.first:%d.%m.%Y}"), ("To", f"{win.last:%d.%m.%Y}"), ("Days", days),
            ("Part", part),
            ("Section", f.section.name if f.section else "All sections"),
            (rep.department, f.department or "All departments"),
            ("Category", f.type or "All categories"),
            ("Issues", len(c.uses)),
            ("Cancelled issues (listed, not counted)", len(c.listed) - len(c.uses)),
            ("Parts", len({u.part.id for u in c.uses})),
            ("Qty Issued", total["Qty Issued"]),
            ("Value (today's rate)", total["Value"]),
            ("Qty Returned", total["Qty Returned"]), ("Net Qty", total["Net Qty"]),
            ("Net Value (today's rate)", total["Net Value"]),
            ("Year-wise sheet", "Financial years, 1 April to 31 March" if year == "fy"
             else "Calendar years, January to December"),
            ("Issue list subtotals", f"By {c.group.label.lower()}"),
            ("Prepared", _stamp(utcnow())),
        ]
        notes = _notes(listed) + ["How it is counted:"] + [BASIS[k] for k in rep.basis]
        _sheet(ws, ("Item", "Value"), [{"Item": k, "Value": v} for k, v in rows], notes)
        ws.title = "Summary"

    # ---- one read, every view ----

    def _read(self, store_code, rep, date_from, date_to, part_id, section_id, department, part_type, group):
        """The range read once for every view of the report (Ctx): its issues
        under the filters — cancelled ones listed, only the others counted —,
        the consuming departments, the ledger's first day."""
        win, clamped = _window(date_from, date_to)
        grouping = self._group(group, win)
        f = self._filters(store_code, part_id, section_id, department, part_type)
        listed, depts = self._issues(store_code, win, f)
        since = ConsumptionAnalyticsService._ledger_since(store_code, _offset(win))
        order = _dept_order(depts)
        return Ctx(rep, [u for u in listed if not u.cancelled], listed, depts, order, win, clamped, f, grouping,
                   since)

    @staticmethod
    def _issues(store_code, win, f):
        """(the range's issues under the filters, oldest first, each marked
        cancelled or not; the consuming departments in master order). Each
        issue counts for the department that owns its part's section, and what
        came back is every return raised against the issue
        (_returned_qty_map), whenever. A cancelled issue was neither issued nor
        consumed: the Issue list shows it, no figure counts it."""
        L = SpareStockLedger
        where = [Part.store_code == store_code, L.txn_type == "ISSUE", *_in(L.created_at, win)]
        if f.part is not None:
            where.append(L.part_id == f.part.id)
        if f.section is not None:
            where.append(Part.section_id == f.section.id)
        owner, depts = consumers(store_code)
        if f.department:
            where.append(consumer_clause(owner, f.department))
        if f.type:
            where.append(type_clause(f.type))
        rows = (db.session.query(*ISSUE_COLUMNS).join(Part, Part.id == L.part_id)
                .filter(*where).order_by(L.created_at, L.id).all())
        parts = _parts({r.part_id for r in rows})
        sections = SpareReportService._sections(store_code)
        # A job work return was used, then brought back for repair: consumed.
        returned = SpareStockService._returned_qty_map([r.id for r in rows], job_work=False)
        # The plant clock the range was cut on, read once rather than per issue.
        offset = _offset(win)
        uses = []
        for r in rows:
            part = parts[r.part_id]
            uses.append(Use(r, part, consumer_of(owner, part.section_id),
                            sections.get(part.section_id), (_utc_naive(r.created_at) + offset).date(),
                            abs(float(r.qty_delta)), returned.get(r.id, 0.0), r.status == "CANCELLED"))
        return uses, depts

    @staticmethod
    def _groups(c, key_fn):
        """The range's counted issues tallied in groups, key_fn(use) -> (group
        key, the group's own cells). Returns ({key: _Tally}, the Total's _Tally
        — of every counted issue, so its Parts are the distinct parts overall).
        Every view is this with its own grouping and order, so all of them add
        up the same way."""
        groups, total = {}, _Tally({})
        for use in c.uses:
            key, cells = key_fn(use)
            if key not in groups:
                groups[key] = _Tally(cells)
            groups[key].add(use)
            total.add(use)
        return groups, total

    def _by_period(self, c, columns, period):
        """A period view: period(plant day) -> (the period's sort key, its
        cells). ONE row per period, oldest first, only periods with issues
        listed. Not split by department: "how much on 07.10" or "in May" is
        read off one row, not added up from three (the store, 17 Oct 2026:
        "thoda simple ho jisme dropdown me date wise, month wise, year wise").
        Who took it or used it is Department-wise's, or the Department filter's."""
        groups, total = self._groups(c, lambda u: period(u.day))
        return _with_total([groups[k] for k in sorted(groups)], total, columns)

    def _by_date(self, c, columns):
        # The plant day of the issue: an issue at 01:30 is that morning's, not
        # the previous UTC day's.
        return self._by_period(c, columns, lambda d: (d, {"Date": f"{d:%d.%m.%Y}", "Day": f"{d:%a}"}))

    def _by_week(self, c, columns):
        def week(d):
            # Monday to Sunday; the range's first and last week only show the
            # days the range holds, so the label never claims days not counted.
            monday = d - timedelta(days=d.weekday())
            first, last = max(monday, c.win.first), min(monday + timedelta(days=6), c.win.last)
            return monday, {"Week": f"{first:%d.%m.%Y} - {last:%d.%m.%Y}"}

        return self._by_period(c, columns, week)

    def _by_month(self, c, columns):
        return self._by_period(c, columns, lambda d: (d.replace(day=1), {"Month": f"{d:%b %Y}"}))

    def _by_year(self, c, columns):
        # The calendar year, January to December; the financial year is its own view.
        return self._by_period(c, columns, lambda d: (d.year, {"Year": f"{d.year}"}))

    def _by_fy(self, c, columns):
        # The financial year, 1 April to 31 March, as the store writes it: FY 2026-27.
        return self._by_period(c, columns, lambda d: (fy_start(d), {"Financial Year": fy_label(d)}))

    def _by_part(self, c, columns):
        groups, total = self._groups(c, lambda u: (u.part.id, {
            "Part No": u.part.part_no, "Item Description": u.part.part_name, "Section": u.section,
            "Department": u.dept, "UOM": u.part.uom,
            "Rate": u.part.unit_price or None}))  # a rate of 0 is a missing rate
        ordered = sorted(groups.values(), key=lambda t: (*_by_money(t), t.cells["Part No"] or ""))
        return _with_total(ordered, total, columns)

    def _by_department(self, c, columns):
        """Department-wise: per consuming department and section."""
        f = c.f
        groups, total = self._groups(c, lambda u: (
            (u.dept.lower(), (u.section or "").lower()), {"Department": u.dept, "Section": u.section}))
        # Each consuming department is listed even with nothing consumed — the
        # store sees who used nothing — unless a part, section or type narrows
        # the table: then a zero says nothing, and only who used it is listed.
        if not (f.part or f.section or f.type):
            seen = {dept for dept, _ in groups}
            for name in c.depts:
                if name.lower() not in seen and (not f.department or name.lower() == f.department.lower()):
                    groups[(name.lower(), "")] = _Tally({"Department": name, "Section": None})
        # The consuming departments in master order, then any other consumer
        # (a section no department owns, parts with no section) by name.
        ordered = sorted(groups.items(), key=lambda kv: (c.order(kv[1].cells["Department"]), kv[0][1]))
        return _with_total([t for _, t in ordered], total, columns)

    def _by_person(self, c, columns):
        """Who the issues were handed to: one row per employee (one person
        picked from the Employee master is one row, whatever was typed), else
        per name and mobile as written, case and spaces aside. The latest
        name, code and mobile are shown, and every department the parts went
        to (the consuming one). Most money first; "Not recorded" (no person written)
        last."""
        groups, total = {}, _Tally({})
        for u in c.uses:
            i = u.issue
            name, mobile, code = _clean(i.issued_to), _clean(i.issued_to_mobile), _clean(i.issued_to_code)
            key = ("employee", i.employee_id) if i.employee_id else ("written", (name or "").lower(), mobile)
            t = groups.get(key)
            if t is None:
                t = groups[key] = _Tally({"Issued To": NOT_WRITTEN, "Emp Code": None, "Department": []})
            # Issues are read oldest first, so the last word on the person stands.
            for column, v in (("Issued To", name), ("Emp Code", code)):
                if v:
                    t.cells[column] = v
            if u.dept not in t.cells["Department"]:
                t.cells["Department"].append(u.dept)
            t.add(u)
            total.add(u)
        for t in groups.values():
            t.cells["Department"] = ", ".join(t.cells["Department"])
        ordered = sorted(groups.values(), key=lambda t: (
            t.cells["Issued To"] == NOT_WRITTEN, *_by_money(t), t.cells["Issued To"].lower()))
        return _with_total(ordered, total, columns)

    def _by_issued_to(self, c, columns):
        """Issued to Dept-wise: per department written on the issue (who the
        part was handed to), case and spaces aside; most money first, "Not
        recorded" last."""
        groups, total = self._groups(c, lambda u: (
            (_dept_taken(u.issue) or "").lower(), {"Issued to Dept": _dept_taken(u.issue) or NOT_WRITTEN}))
        ordered = sorted(groups.values(), key=lambda t: (
            t.cells["Issued to Dept"] == NOT_WRITTEN, *_by_money(t), t.cells["Issued to Dept"].lower()))
        return _with_total(ordered, total, columns)

    def _by_dept_part(self, c, columns):
        """Issued to Dept & Part-wise: what each department was handed, part
        by part (most money first), a subtotal after each department — the
        departments in Issued to Dept-wise's order."""
        depts, total = {}, _Tally({})
        for u in c.uses:
            name = _dept_taken(u.issue) or NOT_WRITTEN
            dept = depts.setdefault(name.lower(), (_Tally({"Issued to Dept": name}), {}))
            t = dept[1].get(u.part.id)
            if t is None:
                t = dept[1][u.part.id] = _Tally({
                    "Issued to Dept": dept[0].cells["Issued to Dept"], "Part No": u.part.part_no,
                    "Item Description": u.part.part_name, "UOM": u.part.uom,
                    "Rate": u.part.unit_price or None})            # a rate of 0 is a missing rate
            t.add(u)
            dept[0].add(u)
            total.add(u)
        rows, subtotals = [], []
        for tally, parts in sorted(depts.values(), key=lambda d: (
                d[0].cells["Issued to Dept"] == NOT_WRITTEN, *_by_money(d[0]), d[0].cells["Issued to Dept"].lower())):
            rows += [t.row(columns) for t in sorted(parts.values(),
                                                    key=lambda t: (*_by_money(t), t.cells["Part No"] or ""))]
            tally.cells = {"Issued to Dept": SUBTOTAL.format(tally.cells["Issued to Dept"]),
                           "Part No": _plural(len(tally.parts), "part")}
            subtotals.append(len(rows))
            rows.append(tally.row(columns))
        total.cells = {"Issued to Dept": TOTAL, "Part No": _plural(len(total.parts), "part")}
        rows.append(total.row(columns))
        return Built(rows, total, subtotals)


    def _by_category(self, c, columns):
        def kind(u):
            # The part's type (sub_category), as the Category column of Current Stock.
            category = (u.part.sub_category or "").strip() or UNCATEGORISED
            return (u.dept.lower(), category.lower()), {"Department": u.dept, "Category": category}

        groups, total = self._groups(c, kind)
        ordered = sorted(groups.items(), key=lambda kv: (c.order(kv[1].cells["Department"]), -kv[1].net,
                                                         kv[0][1]))
        return _with_total([t for _, t in ordered], total, columns)

    def _issue_list(self, c, columns):
        """Every issue in the range, oldest first, in the Issue Register's
        words; a subtotal row after each day / month / year (c.group), the
        Total last. Each issue's figures are a _Tally of that one issue, so its
        Value follows the same rules as every view's. A cancelled issue is
        listed with its quantity and nothing else, and no subtotal or total
        counts it."""
        rows, subtotals, cancelled = [], [], []
        total, struck = _Tally({}), 0
        names = _login_names() if "Issued By" in columns else {}
        open_ = None                                  # [key, label, _Tally, cancelled count]

        def close():
            if open_ is not None:
                _, label, tally, gone = open_
                tally.cells = {"Date": SUBTOTAL.format(label), "Issue No": _count(tally.issues, gone)}
                subtotals.append(len(rows))
                rows.append(tally.row(columns))

        for u in c.listed:
            key, label = c.group.period(u.day)
            if open_ is None or key != open_[0]:
                close()
                open_ = [key, label, _Tally({}), 0]
            if u.cancelled:
                open_[3] += 1
                struck += 1
                cancelled.append(len(rows))
            else:
                open_[2].add(u)
                total.add(u)
            rows.append(self._issue_row(u, columns, names))
        close()
        total.cells = {"Date": TOTAL, "Issue No": _count(total.issues, struck)}
        rows.append(total.row(columns))
        return Built(rows, total, subtotals, cancelled)

    @staticmethod
    def _issue_row(u, columns, names=None):
        i, part = u.issue, u.part
        on, at = _stamp(i.created_at).split(" ")
        cells = {
            "Date": on, "Time": at, "Issue No": i.issue_no or i.id, "Reference": i.reference, "Part No": part.part_no,
            "Item Description": part.part_name, "Section": u.section, "Department": u.dept,
            "Issued to Dept": _dept_taken(i), "Issued To": _issued_to(i),
            "Issued By": (names or {}).get(i.created_by) or i.created_by, "Rate": part.unit_price or None,   # a rate of 0 is a missing rate
            "Status": _issue_status(i), "Remarks": _issue_remark(i.remarks),
        }
        # "_part_id": the part behind the line, for its panel on screen
        # (2 Dec 2026) - not a column, so never in an Excel / PDF.
        if u.cancelled:
            return {column: cells.get(column) for column in columns} | {"Qty Issued": u.qty, "_part_id": part.id}
        one = _Tally(cells)
        one.add(u)
        return one.row(columns) | {"_part_id": part.id}

    # The one report (merged back on 18 Oct 2026: "issuance and consumption
    # report same dikh rhi h ... ye kaam merge me bhi ho sakta h"), its View
    # dropdown in order: the Issue list first — "kis date ko kitna part and kon
    # kon sa issue hua" (14 Oct 2026).
    REPORTS = {
        "consumption": Report("consumption", "Issue Register", (
            View("list", "Issue list", LIST_COLUMNS, _issue_list),
            View("day", "Date-wise", BY_DATE_COLUMNS, _by_date),
            View("week", "Week-wise", BY_WEEK_COLUMNS, _by_week),
            View("month", "Month-wise", BY_MONTH_COLUMNS, _by_month),
            View("year", "Year-wise", BY_YEAR_COLUMNS, _by_year),
            View("fy", "Financial year-wise", BY_FY_COLUMNS, _by_fy),
            View("part", "Part-wise", BY_PART_COLUMNS, _by_part),
            View("department", "Department-wise", BY_DEPARTMENT_COLUMNS, _by_department),
            View("issued_to", "Issued to Dept-wise", BY_ISSUED_TO_COLUMNS, _by_issued_to),
            View("dept_part", "Issued to Dept & Part-wise", BY_DEPT_PART_COLUMNS, _by_dept_part),
            View("person", "Person-wise", BY_PERSON_COLUMNS, _by_person),
            View("category", "Category-wise", BY_CATEGORY_COLUMNS, _by_category),
        ), PACK_SHEETS, ("consumption", "returns", "value", "period", "list", "person", "issued_to"),
            "Consuming department"),
    }
    # The report's name in links made while there were two (17 - 18 Oct 2026).
    MERGED = {"issuance": "consumption"}
