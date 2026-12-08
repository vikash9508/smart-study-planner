"""Reusable Plotly chart visualizations and Pomodoro timer ring (theme-aware)."""

from __future__ import annotations

from html import escape
import re
from typing import Sequence
import plotly.graph_objects as go
import streamlit as st

from components.layout import get_theme_tokens, render_html_block
from planner.progress import HeatmapDayCell, format_duration_compact

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _safe_hex(color: str | None, fallback: str | None = None) -> str:
    if color and HEX_COLOR_RE.match(color):
        return color
    return fallback or str(get_theme_tokens()["accent"])


def _apply_chart_theme(fig: go.Figure, height: int = 260) -> go.Figure:
    """Apply active light or dark theme tokens to a Plotly figure with transparent background."""
    tokens = get_theme_tokens()
    fig.update_layout(
        height=height,
        margin=dict(l=16, r=16, t=28, b=32),
        paper_bgcolor="rgba(0, 0, 0, 0)",
        plot_bgcolor="rgba(0, 0, 0, 0)",
        font=dict(
            family="system-ui, -apple-system, Segoe UI, sans-serif",
            color=tokens["text_primary"],
            size=12,
        ),
        xaxis=dict(
            showgrid=False,
            linecolor=tokens["border"],
            tickfont=dict(color=tokens["text_secondary"]),
            automargin=True,
        ),
        yaxis=dict(
            showgrid=True,
            gridcolor=tokens["grid"],
            zerolinecolor=tokens["border"],
            tickfont=dict(color=tokens["text_secondary"]),
            automargin=True,
        ),
        showlegend=True,
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(color=tokens["text_secondary"], size=11),
        ),
    )
    return fig


def render_weekly_activity_chart(
    days: list[str] | None = None,
    hours: list[float] | None = None,
    height: int = 250,
    key: str | None = None,
) -> None:
    """Render a weekly study hours bar chart (Dashboard & backward-compatible)."""
    render_study_activity_chart(
        labels=days or WEEKDAYS,
        actual_hours=hours or [0.0] * len(days or WEEKDAYS),
        granularity="Weekly",
        height=height,
        key=key,
    )


def render_study_activity_chart(
    labels: Sequence[str],
    actual_hours: Sequence[float],
    *,
    granularity: str = "Daily",
    height: int = 260,
    key: str | None = None,
) -> None:
    """Render actual study hours grouped by day, week, or month."""
    tokens = get_theme_tokens()
    x_labels = list(labels)
    y_hours = list(actual_hours)
    has_data = any(val > 0 for val in y_hours)

    fig = go.Figure(
        data=[
            go.Bar(
                x=x_labels,
                y=y_hours,
                name="Actual Hours",
                marker_color=tokens["chart_actual"] if has_data else tokens["chart_empty"],
                marker_line_width=0,
                hovertemplate="%{x}: %{y:.2f} hrs<extra></extra>",
            )
        ]
    )
    _apply_chart_theme(fig, height=height)
    max_y = max(y_hours) if y_hours else 0.0
    fig.update_yaxes(range=[0, max(2.0, max_y * 1.2)], title_text="Hours")
    fig.update_layout(showlegend=False)

    if not has_data:
        fig.add_annotation(
            text=f"No {granularity.lower()} study sessions logged (0.0 hrs)",
            xref="paper",
            yref="paper",
            x=0.5,
            y=0.55,
            showarrow=False,
            font=dict(size=12, color=tokens["text_secondary"]),
        )

    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key=key)


def render_planned_vs_actual_chart(
    labels: Sequence[str] | None = None,
    planned_hours: Sequence[float] | None = None,
    actual_hours: Sequence[float] | None = None,
    *,
    height: int = 270,
    key: str | None = None,
) -> None:
    """Render a Planned vs. Actual grouped bar chart."""
    tokens = get_theme_tokens()
    x_labels = list(labels) if labels is not None else WEEKDAYS
    p_vals = list(planned_hours) if planned_hours is not None else [0.0] * len(x_labels)
    a_vals = list(actual_hours) if actual_hours is not None else [0.0] * len(x_labels)
    has_any = any(v > 0 for v in p_vals) or any(v > 0 for v in a_vals)

    fig = go.Figure(
        data=[
            go.Bar(
                x=x_labels,
                y=p_vals,
                name="Planned Hours",
                marker_color=tokens["chart_planned"],
                hovertemplate="%{x} Planned: %{y:.2f} hrs<extra></extra>",
            ),
            go.Bar(
                x=x_labels,
                y=a_vals,
                name="Actual Hours",
                marker_color=tokens["chart_actual"],
                hovertemplate="%{x} Actual: %{y:.2f} hrs<extra></extra>",
            ),
        ]
    )
    _apply_chart_theme(fig, height=height)
    fig.update_layout(barmode="group")
    max_y = max(max(p_vals, default=0.0), max(a_vals, default=0.0))
    fig.update_yaxes(range=[0, max(2.0, max_y * 1.2)], title_text="Hours")

    if not has_any:
        fig.add_annotation(
            text="No planned or logged hours in selected period",
            xref="paper",
            yref="paper",
            x=0.5,
            y=0.55,
            showarrow=False,
            font=dict(size=12, color=tokens["text_secondary"]),
        )

    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key=key)


def render_study_trend_chart(
    labels: Sequence[str],
    actual_hours: Sequence[float],
    *,
    height: int = 250,
    key: str | None = None,
) -> None:
    """Render an actual focused study trend line chart."""
    tokens = get_theme_tokens()
    x_labels = list(labels)
    y_vals = list(actual_hours)
    has_data = any(v > 0 for v in y_vals)

    fig = go.Figure(
        data=[
            go.Scatter(
                x=x_labels,
                y=y_vals,
                mode="lines+markers",
                name="Study Trend",
                line=dict(color=tokens["chart_actual"], width=2.5),
                marker=dict(color=tokens["chart_line"], size=6),
                fill="tozeroy",
                fillcolor=tokens["chart_fill"],
                hovertemplate="%{x}: %{y:.2f} hrs<extra></extra>",
            )
        ]
    )
    _apply_chart_theme(fig, height=height)
    max_y = max(y_vals) if y_vals else 0.0
    fig.update_yaxes(range=[0, max(2.0, max_y * 1.25)], title_text="Hours")
    fig.update_layout(showlegend=False)

    if not has_data:
        fig.add_annotation(
            text="Trend line activates as sessions are logged",
            xref="paper",
            yref="paper",
            x=0.5,
            y=0.55,
            showarrow=False,
            font=dict(size=12, color=tokens["text_secondary"]),
        )

    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key=key)


def render_subject_distribution_chart(
    names: Sequence[str],
    hours: Sequence[float],
    colors: Sequence[str],
    *,
    height: int = 280,
    key: str | None = None,
) -> None:
    """Render a donut chart showing subject-wise focused study share."""
    tokens = get_theme_tokens()
    filtered = [
        (n, h, _safe_hex(c))
        for n, h, c in zip(names, hours, colors)
        if h > 0
    ]
    if not filtered:
        fig = go.Figure(
            data=[
                go.Pie(
                    labels=["No study time"],
                    values=[1],
                    hole=0.62,
                    marker=dict(colors=[tokens["chart_empty"]]),
                    textinfo="none",
                    hoverinfo="skip",
                )
            ]
        )
        _apply_chart_theme(fig, height=height)
        fig.update_layout(showlegend=False)
        fig.add_annotation(
            text="0.0 hrs<br>logged",
            x=0.5,
            y=0.5,
            showarrow=False,
            font=dict(size=13, color=tokens["text_secondary"]),
        )
        st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key=key)
        return

    f_names, f_hours, f_colors = zip(*filtered)
    total_hrs = sum(f_hours)
    fig = go.Figure(
        data=[
            go.Pie(
                labels=list(f_names),
                values=list(f_hours),
                hole=0.58,
                marker=dict(
                    colors=list(f_colors),
                    line=dict(color=tokens["chart_pie_border"], width=2),
                ),
                textinfo="percent",
                hovertemplate="%{label}: %{value:.2f} hrs (%{percent})<extra></extra>",
            )
        ]
    )
    _apply_chart_theme(fig, height=height)
    fig.update_layout(
        legend=dict(
            orientation="h",
            yanchor="top",
            y=-0.05,
            xanchor="center",
            x=0.5,
            font=dict(color=tokens["text_secondary"], size=11),
        )
    )
    fig.add_annotation(
        text=f"{total_hrs:.1f} hrs",
        x=0.5,
        y=0.5,
        showarrow=False,
        font=dict(size=15, color=tokens["text_primary"]),
    )
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key=key)


def render_subject_performance_chart(
    names: Sequence[str],
    planned_hours: Sequence[float],
    actual_hours: Sequence[float],
    *,
    height: int = 280,
    key: str | None = None,
) -> None:
    """Render Planned vs. Actual hours per subject."""
    render_planned_vs_actual_chart(
        labels=names,
        planned_hours=planned_hours,
        actual_hours=actual_hours,
        height=height,
        key=key,
    )


def _heatmap_bucket(cell: HeatmapDayCell) -> int:
    if cell.is_future:
        return -1
    if cell.minutes <= 0:
        return 0
    if cell.minutes < 30:
        return 1
    if cell.minutes < 90:
        return 2
    if cell.minutes < 180:
        return 3
    return 4


def render_study_heatmap(
    cells: Sequence[HeatmapDayCell],
    *,
    height: int = 235,
    key: str | None = None,
) -> None:
    """Render a GitHub-style study consistency heatmap across weeks (Mon-Sun)."""
    if not cells:
        return

    tokens = get_theme_tokens()
    hm_colors = tokens["heatmap_colors"]

    num_weeks = max(c.week_index for c in cells) + 1
    z_grid = [[-1 for _ in range(num_weeks)] for _ in range(7)]
    hover_grid = [["" for _ in range(num_weeks)] for _ in range(7)]
    week_labels = ["" for _ in range(num_weeks)]

    for cell in cells:
        r = cell.weekday_index
        col = cell.week_index
        if r == 0:
            week_labels[col] = cell.date.strftime("%b %d")
        z_grid[r][col] = _heatmap_bucket(cell)

        if cell.is_future:
            hover_grid[r][col] = f"{cell.date_iso} ({cell.date.strftime('%a')})<br>Future date"
        elif cell.minutes <= 0:
            note = "Scheduled rest day · 0m" if cell.is_day_off else "No study recorded · 0m"
            hover_grid[r][col] = f"{cell.date_iso} ({cell.date.strftime('%a')})<br>{note}"
        else:
            dur_lbl = format_duration_compact(cell.minutes * 60)
            rest_tag = " (studied on rest day)" if cell.is_day_off else ""
            hover_grid[r][col] = (
                f"{cell.date_iso} ({cell.date.strftime('%a')}){rest_tag}<br>"
                f"{dur_lbl} · {cell.session_count} session(s)"
            )

    colorscale = [
        [0.0, hm_colors[0]],
        [0.19, hm_colors[0]],
        [0.20, hm_colors[1]],
        [0.39, hm_colors[1]],
        [0.40, hm_colors[2]],
        [0.59, hm_colors[2]],
        [0.60, hm_colors[3]],
        [0.79, hm_colors[3]],
        [0.80, hm_colors[4]],
        [0.94, hm_colors[4]],
        [0.95, hm_colors[5]],
        [1.0, hm_colors[5]],
    ]

    step = 1 if num_weeks <= 12 else (2 if num_weeks <= 26 else 4)
    tickvals = [i for i in range(0, num_weeks, step)]
    ticktext = [week_labels[i] for i in tickvals]

    fig = go.Figure(
        data=[
            go.Heatmap(
                z=z_grid,
                x=list(range(num_weeks)),
                y=WEEKDAYS,
                customdata=hover_grid,
                hovertemplate="%{customdata}<extra></extra>",
                colorscale=colorscale,
                zmin=-1,
                zmax=4,
                showscale=False,
                xgap=3,
                ygap=3,
            )
        ]
    )
    _apply_chart_theme(fig, height=height)
    fig.update_layout(
        margin=dict(l=38, r=12, t=10, b=32),
        showlegend=False,
        xaxis=dict(
            tickmode="array",
            tickvals=tickvals,
            ticktext=ticktext,
            showgrid=False,
            zeroline=False,
            linecolor=tokens["border"],
            tickfont=dict(color=tokens["text_secondary"]),
        ),
        yaxis=dict(
            autorange="reversed",
            showgrid=False,
            zeroline=False,
            linecolor=tokens["border"],
            tickfont=dict(color=tokens["text_secondary"]),
        ),
    )

    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key=key)
    render_html_block(
        f"""
        <div class="ssp-heatmap-legend">
            <span><span style="display:inline-block;width:11px;height:11px;background:{hm_colors[0]};border:1px solid var(--ssp-border);border-radius:3px;vertical-align:middle;margin-right:4px;"></span>Future</span>
            <span><span style="display:inline-block;width:11px;height:11px;background:{hm_colors[1]};border:1px solid var(--ssp-border);border-radius:3px;vertical-align:middle;margin-right:4px;"></span>0m</span>
            <span><span style="display:inline-block;width:11px;height:11px;background:{hm_colors[2]};border-radius:3px;vertical-align:middle;margin-right:4px;"></span>1-29m</span>
            <span><span style="display:inline-block;width:11px;height:11px;background:{hm_colors[3]};border-radius:3px;vertical-align:middle;margin-right:4px;"></span>30-89m</span>
            <span><span style="display:inline-block;width:11px;height:11px;background:{hm_colors[4]};border-radius:3px;vertical-align:middle;margin-right:4px;"></span>90-179m</span>
            <span><span style="display:inline-block;width:11px;height:11px;background:{hm_colors[5]};border-radius:3px;vertical-align:middle;margin-right:4px;"></span>180m+</span>
        </div>
        """
    )


def render_pomodoro_ring(
    time_display: str = "25:00",
    mode_label: str = "Focus Session",
    progress_ratio: float = 1.0,
    accent_color: str | None = None,
) -> None:
    """Render a crisp circular Pomodoro timer visualization using inline SVG."""
    clamped = max(0.0, min(1.0, progress_ratio))
    radius = 96
    circumference = 2 * 3.14159265 * radius
    dash_offset = circumference * (1.0 - clamped)
    safe_accent = _safe_hex(accent_color)

    render_html_block(
        f"""
        <div class="ssp-timer-shell">
            <svg class="ssp-timer-svg" viewBox="0 0 240 240" role="img" aria-label="{escape(mode_label)} timer at {escape(time_display)}">
                <circle cx="120" cy="120" r="{radius}" fill="none" stroke="var(--ssp-border)" stroke-width="12" />
                <circle cx="120" cy="120" r="{radius}" fill="none" stroke="{safe_accent}" stroke-width="12" stroke-linecap="round" stroke-dasharray="{circumference:.2f}" stroke-dashoffset="{dash_offset:.2f}" transform="rotate(-90 120 120)" />
                <text x="120" y="118" text-anchor="middle" dominant-baseline="middle" font-family="system-ui, -apple-system, Segoe UI, sans-serif" font-size="44" font-weight="700" fill="var(--ssp-text-primary)" style="font-variant-numeric: tabular-nums;">{escape(time_display)}</text>
                <text x="120" y="154" text-anchor="middle" font-family="system-ui, -apple-system, Segoe UI, sans-serif" font-size="13" font-weight="600" fill="var(--ssp-text-secondary)">{escape(mode_label.upper())}</text>
            </svg>
        </div>
        """
    )
