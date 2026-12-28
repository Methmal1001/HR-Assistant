"""Plotly chart builders with a consistent, theme-aware style.

Conventions: thin marks, hairline grid, one y-axis, fixed status colours with a
legend (status never relies on colour alone), categorical hues in fixed order.
"""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from config.constants import ATTENDANCE_STATUS_ORDER, DEPARTMENT_SHORT, LATE_AFTER, NOT_CHECKED_IN
from frontend.theme import chart_palette, current_theme

PLOTLY_CONFIG = {"displayModeBar": False, "responsive": True}
FONT = '"Segoe UI", system-ui, -apple-system, sans-serif'


def style(fig: go.Figure, height: int = 320, legend: bool = True) -> go.Figure:
    pal = chart_palette()
    fig.update_layout(
        template="none",
        height=height,
        margin=dict(l=4, r=12, t=8 if not legend else 36, b=4),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT, size=12, color=pal["text2"]),
        showlegend=legend,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0,
                    font=dict(size=12, color=pal["text2"]), bgcolor="rgba(0,0,0,0)", title_text=""),
        hoverlabel=dict(bgcolor=pal["surface"], bordercolor=pal["axis"], font=dict(family=FONT, color=pal["text"])),
        bargap=0.32,
        barcornerradius=4,
    )
    fig.update_xaxes(showgrid=False, linecolor=pal["axis"], ticks="", zeroline=False, automargin=True,
                     tickfont=dict(color=pal["text2"]), title_font=dict(color=pal["text2"]))
    fig.update_yaxes(gridcolor=pal["grid"], gridwidth=1, linecolor=pal["axis"], zeroline=False, automargin=True,
                     tickfont=dict(color=pal["text2"]), title_font=dict(color=pal["text2"]))
    return fig


WEEKENDS = [dict(bounds=["sat", "mon"])]


def show(fig: go.Figure, key: str | None = None) -> None:
    st.plotly_chart(fig, width="stretch", config=PLOTLY_CONFIG, theme=None, key=f"{key}_{current_theme()}" if key else None)


def attendance_stacked(trend: pd.DataFrame, height: int = 330) -> go.Figure:
    """Daily attendance status counts (stacked columns)."""
    pal = chart_palette()
    fig = go.Figure()
    for status in ATTENDANCE_STATUS_ORDER:
        if status == NOT_CHECKED_IN and not trend[status].any():
            continue  # only shown while today's attendance is still coming in
        fig.add_bar(
            x=trend["date"], y=trend[status], name=status,
            marker=dict(color=pal["status"][status], line=dict(width=1, color=pal["surface"])),
            hovertemplate=f"{status}: %{{y}}<extra></extra>",
        )
    fig.update_layout(barmode="stack", hovermode="x unified", barcornerradius=2, bargap=0.25)
    fig.update_xaxes(tickformat="%a %d %b" if len(trend) <= 12 else "%d %b", rangebreaks=WEEKENDS)
    fig.update_yaxes(title_text="Employees")
    return style(fig, height)


def rate_line(trend: pd.DataFrame, height: int = 300, name: str = "Attendance rate", daily: bool = True) -> go.Figure:
    pal = chart_palette()
    fig = go.Figure(go.Scatter(
        x=trend["date"], y=trend["Attendance %"], mode="lines+markers", name=name,
        line=dict(color=pal["series"][0], width=2), marker=dict(size=8, color=pal["series"][0],
                                                               line=dict(width=2, color=pal["surface"])),
        hovertemplate="%{x|%a %d %b}: %{y:.1f}%<extra></extra>",
    ))
    if len(trend):
        last = trend.iloc[-1]
        fig.add_annotation(x=last["date"], y=last["Attendance %"], text=f"{last['Attendance %']:.1f}%",
                           showarrow=False, yshift=14, font=dict(color=pal["text"], size=12))
    lo = max(0, (trend["Attendance %"].min() if len(trend) else 80) - 5)
    fig.update_yaxes(range=[lo, 101], ticksuffix="%", title_text="")
    if daily:
        fig.update_xaxes(tickformat="%d %b", rangebreaks=WEEKENDS)
    else:
        fig.update_xaxes(tickformat="%b %Y", dtick="M1")
        fig.update_traces(hovertemplate="%{x|%B %Y}: %{y:.1f}%<extra></extra>")
    fig.update_layout(hovermode="x")
    return style(fig, height, legend=False)


def status_bars(counts: dict[str, int], height: int = 230) -> go.Figure:
    """Horizontal bars for attendance status counts (ranked list, not a donut)."""
    pal = chart_palette()
    statuses = [s for s in ATTENDANCE_STATUS_ORDER if s != NOT_CHECKED_IN or counts.get(s, 0)]
    values = [counts.get(s, 0) for s in statuses]
    total = sum(values) or 1
    fig = go.Figure(go.Bar(
        y=statuses, x=values, orientation="h",
        marker=dict(color=[pal["status"][s] for s in statuses]),
        text=[f"{v}  ({v / total:.0%})" for v in values], textposition="outside", cliponaxis=False,
        textfont=dict(color=pal["text"]),
        hovertemplate="%{y}: %{x}<extra></extra>",
    ))
    fig.update_yaxes(autorange="reversed", gridcolor="rgba(0,0,0,0)")
    fig.update_xaxes(showgrid=True, gridcolor=pal["grid"], range=[0, max(values + [1]) * 1.3], showticklabels=False)
    fig.update_layout(bargap=0.38)
    return style(fig, height, legend=False)


def department_bars(dist: pd.DataFrame, value_col: str = "employees", height: int = 300,
                    suffix: str = "") -> go.Figure:
    pal = chart_palette()
    d = dist.sort_values(value_col, ascending=True)
    fig = go.Figure(go.Bar(
        y=d["department"], x=d[value_col], orientation="h",
        marker=dict(color=pal["series"][0]),
        text=[f"{v:g}{suffix}" for v in d[value_col]], textposition="outside", cliponaxis=False,
        textfont=dict(color=pal["text"]),
        hovertemplate="%{y}: %{x}" + suffix + "<extra></extra>",
    ))
    fig.update_xaxes(showticklabels=False, showgrid=False, range=[0, d[value_col].max() * 1.18 if len(d) else 1])
    fig.update_yaxes(gridcolor="rgba(0,0,0,0)")
    fig.update_layout(bargap=0.35)
    return style(fig, height, legend=False)


def leave_monthly(df: pd.DataFrame, types: list[str], height: int = 300) -> go.Figure:
    """Leave days per month, stacked by leave type (categorical slots in fixed order)."""
    pal = chart_palette()
    fig = go.Figure()
    for i, ltype in enumerate(types):
        sub = df[df["leave_type"] == ltype]
        if sub.empty:
            continue
        fig.add_bar(x=sub["month"], y=sub["days"], name=ltype,
                    marker=dict(color=pal["series"][i % 8], line=dict(width=1, color=pal["surface"])),
                    hovertemplate=f"{ltype}: %{{y}} days<extra></extra>")
    fig.update_layout(barmode="stack", hovermode="x unified", barcornerradius=2)
    fig.update_xaxes(tickformat="%b %Y", dtick="M1")
    fig.update_yaxes(title_text="Leave days")
    return style(fig, height)


def leave_type_bars(dist: pd.DataFrame, height: int = 260) -> go.Figure:
    pal = chart_palette()
    d = dist.sort_values("requests")
    fig = go.Figure(go.Bar(
        y=d["leave_type"], x=d["requests"], orientation="h", marker=dict(color=pal["series"][0]),
        text=[f"{r} req · {dd:g} d" for r, dd in zip(d["requests"], d["days"])], textposition="outside",
        cliponaxis=False, textfont=dict(color=pal["text"]),
        hovertemplate="%{y}: %{x} requests<extra></extra>",
    ))
    fig.update_xaxes(showticklabels=False, showgrid=False, range=[0, (d["requests"].max() if len(d) else 1) * 1.35])
    fig.update_yaxes(gridcolor="rgba(0,0,0,0)")
    return style(fig, height, legend=False)


def leave_status_by_department(df: pd.DataFrame, height: int = 300) -> go.Figure:
    pal = chart_palette()
    fig = go.Figure()
    labels = df["department"].map(lambda d: DEPARTMENT_SHORT.get(d, d))
    for status in ["Approved", "Pending", "Rejected"]:
        fig.add_bar(x=labels, y=df[status], name=status,
                    marker=dict(color=pal["status"][status], line=dict(width=1, color=pal["surface"])),
                    hovertemplate=f"{status}: %{{y}}<extra></extra>")
    fig.update_layout(barmode="stack", hovermode="x unified", barcornerradius=2)
    fig.update_yaxes(title_text="Requests")
    return style(fig, height)


def department_rate_bars(ds: pd.DataFrame, height: int = 300) -> go.Figure:
    pal = chart_palette()
    d = ds.sort_values("Attendance %")
    fig = go.Figure(go.Bar(
        y=d["department"], x=d["Attendance %"], orientation="h", marker=dict(color=pal["series"][0]),
        text=[f"{v:.1f}%" for v in d["Attendance %"]], textposition="outside", cliponaxis=False,
        textfont=dict(color=pal["text"]), hovertemplate="%{y}: %{x:.1f}%<extra></extra>",
    ))
    lo = max(0, (d["Attendance %"].min() if len(d) else 80) - 10)
    fig.update_xaxes(range=[lo, 100 + (100 - lo) * 0.18], showticklabels=False, showgrid=False)
    fig.update_yaxes(gridcolor="rgba(0,0,0,0)")
    return style(fig, height, legend=False)


def checkin_scatter(history: pd.DataFrame, height: int = 280) -> go.Figure:
    """Check-in time per day for one employee, with the late threshold as a reference line."""
    pal = chart_palette()
    h = history[history["check_in"].notna()].copy()
    h["minutes"] = h["check_in"].map(lambda t: t.hour * 60 + t.minute)
    fig = go.Figure()
    for status in ["Present", "Late"]:
        sub = h[h["status"] == status]
        fig.add_scatter(
            x=sub["date"], y=sub["minutes"], mode="markers", name=status,
            marker=dict(size=9, color=pal["status"][status], line=dict(width=2, color=pal["surface"])),
            customdata=sub["check_in"].map(lambda t: t.strftime("%H:%M")),
            hovertemplate="%{x|%a %d %b}: %{customdata}<extra>" + status + "</extra>",
        )
    late_min = LATE_AFTER.hour * 60 + LATE_AFTER.minute
    fig.add_hline(y=late_min, line=dict(color=pal["axis"], width=1),
                  annotation_text=f"Late after {LATE_AFTER:%H:%M}", annotation_position="top left",
                  annotation_font=dict(color=pal["text2"], size=11))
    ticks = list(range(7 * 60 + 30, 10 * 60 + 31, 30))
    fig.update_yaxes(tickvals=ticks, ticktext=[f"{t // 60:02d}:{t % 60:02d}" for t in ticks],
                     range=[7 * 60 + 30, max(10 * 60 + 15, (h["minutes"].max() if len(h) else 0) + 10)])
    fig.update_xaxes(tickformat="%d %b", rangebreaks=WEEKENDS)
    return style(fig, height)


# --- Workflow automation -------------------------------------------------------------------------------
RUN_STATUS_ORDER = ["Success", "Failed", "Running", "Queued", "Skipped"]


def _run_colors(pal: dict) -> dict:
    return {"Success": pal["status"]["Present"], "Failed": pal["status"]["Absent"], "Running": pal["series"][0],
            "Queued": pal["status"]["Late"], "Skipped": pal["status"]["Not Checked In"]}


def execution_trend(df: pd.DataFrame, days: int = 14, height: int = 280) -> go.Figure:
    """Workflow executions per day, stacked by status (last ``days`` days)."""
    pal = chart_palette()
    colors = _run_colors(pal)
    end = pd.Timestamp.now().normalize()
    index = pd.date_range(end - pd.Timedelta(days=days - 1), end, freq="D")
    recent = df[df["Started"] >= index[0]] if len(df) else df
    counts = (recent.assign(day=recent["Started"].dt.normalize()).pivot_table(
        index="day", columns="Status", values="Request ID", aggfunc="count", fill_value=0)
        if len(recent) else pd.DataFrame(index=index))
    counts = counts.reindex(index, fill_value=0)
    fig = go.Figure()
    for status in RUN_STATUS_ORDER:
        if status not in counts.columns or not counts[status].any():
            continue
        fig.add_bar(x=counts.index, y=counts[status], name=status,
                    marker=dict(color=colors[status], line=dict(width=1, color=pal["surface"])),
                    hovertemplate=f"{status}: %{{y}}<extra></extra>")
    fig.update_layout(barmode="stack", hovermode="x unified", barcornerradius=2, bargap=0.3)
    fig.update_xaxes(tickformat="%d %b", range=[index[0] - pd.Timedelta(hours=12), index[-1] + pd.Timedelta(hours=12)])
    fig.update_yaxes(title_text="Executions", rangemode="tozero", dtick=1 if counts.to_numpy().sum() < 8 else None)
    return style(fig, height)


def executions_by_workflow(df: pd.DataFrame, height: int = 280) -> go.Figure:
    """Executions per workflow (horizontal bars, stacked by status)."""
    pal = chart_palette()
    colors = _run_colors(pal)
    pivot = df.pivot_table(index="Workflow", columns="Status", values="Request ID", aggfunc="count", fill_value=0)
    pivot = pivot.loc[pivot.sum(axis=1).sort_values().index]
    fig = go.Figure()
    for status in RUN_STATUS_ORDER:
        if status in pivot.columns and pivot[status].any():
            fig.add_bar(y=pivot.index, x=pivot[status], name=status, orientation="h",
                        marker=dict(color=colors[status], line=dict(width=1, color=pal["surface"])),
                        hovertemplate=f"%{{y}} - {status}: %{{x}}<extra></extra>")
    fig.update_layout(barmode="stack", hovermode="y unified", bargap=0.35)
    fig.update_xaxes(title_text="Executions", showgrid=True, gridcolor=pal["grid"], rangemode="tozero")
    return style(fig, height)
