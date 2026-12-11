import datetime as dt
import io

import pytest
from openpyxl import load_workbook

from services.report_service import ReportError, ReportRequest, ReportType

NOV = (dt.date(2026, 11, 1), dt.date(2026, 11, 30))


@pytest.mark.parametrize("rtype", list(ReportType))
def test_every_report_generates_and_exports(container, rtype):
    start, end = (dt.date(2026, 12, 10),) * 2 if rtype == ReportType.DAILY else NOV
    req = ReportRequest(rtype, start, end, employee_id="EMP010" if rtype == ReportType.EMPLOYEE else None)
    report = container.reports.generate(req)
    assert report.row_count > 0
    assert report.filename.endswith(".xlsx")
    content = container.reports.to_excel(report)
    wb = load_workbook(io.BytesIO(content))
    ws = wb.active
    assert rtype.value in ws["A1"].value
    assert "DEMONSTRATION DATA" in ws["A3"].value
    header_row = next(r for r in range(1, 40) if ws.cell(r, 1).value == str(report.data.columns[0])
                      and ws.cell(r, 1).font.bold and ws.cell(r, 1).fill.fgColor.rgb.endswith("1F3A5F"))
    assert ws.max_row == header_row + report.row_count
    assert ws.freeze_panes == f"A{header_row + 1}"


def test_daily_report_matches_summary(container):
    day = dt.date(2026, 12, 10)
    report = container.reports.generate(ReportRequest(ReportType.DAILY, day, day))
    s = container.attendance.daily_summary(day)
    assert report.row_count == s.scheduled
    assert (report.data["Status"] == "Late").sum() == s.late
    assert report.summary["Attendance rate"] == f"{s.rate:.1f}%"


def test_department_filter(container):
    report = container.reports.generate(ReportRequest(ReportType.MONTHLY, *NOV, department="Finance"))
    assert set(report.data["Department"]) == {"Finance"}


def test_percent_columns_written_as_excel_percent(container):
    report = container.reports.generate(ReportRequest(ReportType.DEPARTMENT, *NOV))
    ws = load_workbook(io.BytesIO(container.reports.to_excel(report))).active
    col = list(report.data.columns).index("Attendance %") + 1
    cells = [c for c in ws.iter_cols(min_col=col, max_col=col) for c in c if isinstance(c.value, float)]
    assert cells and all(c.number_format == "0.0%" and 0 <= c.value <= 1 for c in cells)


def test_weekend_daily_report_has_note(container):
    day = dt.date(2026, 11, 1)
    report = container.reports.generate(ReportRequest(ReportType.DAILY, day, day))
    assert report.row_count == 0 and report.notes
    assert container.reports.to_excel(report)  # still exports


def test_invalid_requests(container):
    with pytest.raises(ReportError, match="end date"):
        container.reports.generate(ReportRequest(ReportType.MONTHLY, NOV[1], NOV[0]))
    with pytest.raises(ReportError, match="Select an employee"):
        container.reports.generate(ReportRequest(ReportType.EMPLOYEE, *NOV))
    with pytest.raises(ReportError, match="not found"):
        container.reports.generate(ReportRequest(ReportType.EMPLOYEE, *NOV, employee_id="EMP999"))
    with pytest.raises(ReportError, match="Unknown department"):
        container.reports.generate(ReportRequest(ReportType.DAILY, NOV[0], NOV[0], department="Space"))


def test_save_to_exports(container, tmp_path):
    report = container.reports.generate(ReportRequest(ReportType.LEAVE, *NOV))
    path = container.reports.save(report, tmp_path / "out")
    assert path.exists() and path.stat().st_size > 0
