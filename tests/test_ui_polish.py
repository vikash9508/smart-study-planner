"""Automated tests for Phase 8 theming, UI polish, accessibility, and release readiness."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import tomllib
import pytest
import plotly.graph_objects as go
from streamlit.testing.v1 import AppTest

from components.charts import (
    _apply_chart_theme,
    render_pomodoro_ring,
    render_study_heatmap,
    render_weekly_activity_chart,
)
from components.empty_state import EMPTY_ICONS
from components.layout import (
    APP_TAGLINE,
    APP_TITLE,
    build_theme_css_vars,
    get_theme_tokens,
)
from components.timer_state import TIMER_SESSION_KEY
from planner.database import (
    create_subject,
    get_settings,
    init_db,
    save_settings,
    save_study_session,
)
from planner.models import StudySession, UserSettings
from planner.pomodoro import TimerStatus
from planner.progress import build_study_heatmap_grid

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _all_rendered_text(at: AppTest) -> str:
    parts: list[str] = []
    for attr in ("markdown", "caption", "info", "warning", "success", "error", "text"):
        parts.extend(str(getattr(el, "value", "")) for el in getattr(at, attr))
    for btn in at.button:
        parts.append(str(btn.proto.label))
    for dl in at.get("download_button"):
        parts.append(str(dl.proto.label))
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Theme Configuration, Design System & Token Tests
# ---------------------------------------------------------------------------


def test_streamlit_config_defines_synchronized_light_and_dark_themes() -> None:
    cfg_path = PROJECT_ROOT / ".streamlit" / "config.toml"
    cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))

    theme = cfg["theme"]
    assert theme["light"]["backgroundColor"] == "#FAF9F6"
    assert theme["light"]["secondaryBackgroundColor"] == "#FFFFFF"
    assert theme["light"]["primaryColor"] == "#4F46E5"
    assert theme["light"]["textColor"] == "#1E1B4B"
    assert theme["light"]["borderColor"] == "#E5E7EB"
    assert theme["light"]["sidebar"]["backgroundColor"] == "#F3F1EC"

    assert theme["dark"]["backgroundColor"] == "#0F172A"
    assert theme["dark"]["secondaryBackgroundColor"] == "#1E293B"
    assert theme["dark"]["primaryColor"] == "#818CF8"
    assert theme["dark"]["textColor"] == "#F8FAFC"
    assert theme["dark"]["borderColor"] == "#334155"
    assert theme["dark"]["sidebar"]["backgroundColor"] == "#111827"


def test_design_tokens_and_css_support_light_dark_and_reduced_motion() -> None:
    light = get_theme_tokens("light")
    dark = get_theme_tokens("dark")
    assert light["bg_main"] == "#FAF9F6"
    assert dark["bg_main"] == "#0F172A"

    dark_vars = build_theme_css_vars("dark")
    assert "--ssp-bg-main: #0F172A;" in dark_vars
    assert "--ssp-bg-card: #1E293B;" in dark_vars
    assert "--ssp-accent: #818CF8;" in dark_vars

    css_text = (PROJECT_ROOT / "assets" / "styles.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion: reduce" in css_text
    assert ":focus-visible" in css_text
    assert "@media (max-width: 768px)" in css_text
    assert "@media (max-width: 420px)" in css_text

    # Empty state icons use vector SVG paths rather than decorative emojis
    for svg_markup in EMPTY_ICONS.values():
        assert "<svg " in svg_markup
        assert 'aria-hidden="true"' in svg_markup


def test_plotly_charts_and_timer_ring_adapt_to_light_and_dark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import components.charts as charts_mod

    for mode in ("light", "dark"):
        monkeypatch.setattr(
            charts_mod,
            "get_theme_tokens",
            lambda _m=None, forced=mode: get_theme_tokens(forced),
        )
        fig = _apply_chart_theme(go.Figure(), height=260)
        assert fig.layout.paper_bgcolor == "rgba(0, 0, 0, 0)"
        assert fig.layout.plot_bgcolor == "rgba(0, 0, 0, 0)"
        expected_text = get_theme_tokens(mode)["text_primary"]
        assert fig.layout.font.color == expected_text


def test_chart_components_render_in_dark_mode_without_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import components.layout as layout_mod

    monkeypatch.setattr(layout_mod, "get_active_theme_mode", lambda: "dark")

    def _chart_app() -> None:
        from datetime import date
        from components.charts import (
            render_pomodoro_ring,
            render_study_heatmap,
            render_weekly_activity_chart,
        )
        from planner.models import UserSettings
        from planner.progress import build_study_heatmap_grid

        cells = build_study_heatmap_grid([], UserSettings(), weeks=12, reference_date=date.today())
        render_weekly_activity_chart(days=["Mon", "Tue"], hours=[1.0, 0.5])
        render_study_heatmap(cells)
        render_pomodoro_ring("20:00", "Focus Session", 0.8)

    _ = (render_weekly_activity_chart, render_study_heatmap, render_pomodoro_ring, build_study_heatmap_grid)
    at = AppTest.from_function(_chart_app)
    at.run()
    assert not at.exception
    md_text = "\n".join(el.value for el in at.markdown)
    assert "var(--ssp-text-primary)" in md_text
    assert "ssp-fade-in" not in md_text.split("ssp-timer-shell")[1]


# ---------------------------------------------------------------------------
# All-Page Release Branding, Placeholder Removal & Theme Continuity Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "page_path",
    [
        "pages/dashboard.py",
        "pages/subjects.py",
        "pages/schedule.py",
        "pages/focus_zone.py",
        "pages/progress.py",
        "pages/settings.py",
    ],
)
def test_all_pages_clean_of_phase_placeholders_and_raw_html_leaks(
    page_path: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "polish_clean.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    at = AppTest.from_file(str(PROJECT_ROOT / page_path))
    at.run()
    assert not at.exception

    rendered = _all_rendered_text(at)
    assert "Phase " not in rendered
    assert "later phase" not in rendered.lower()
    assert "```" not in "\n".join(el.value for el in at.markdown)


def test_app_branding_theme_continuity_and_settings_appearance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import components.layout as layout_mod

    db_path = tmp_path / "theme_continuity.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    subj = create_subject("Operating Systems", today + timedelta(days=5), 4, "#4F46E5", db_path=db_path)
    assert subj.id is not None
    now_dt = datetime.now().astimezone()
    save_study_session(
        StudySession(
            id=None,
            subject_id=subj.id,
            start_time=(now_dt - timedelta(minutes=25)).isoformat(),
            end_time=now_dt.isoformat(),
            duration_minutes=25,
            actual_seconds=1500,
            completion_type="completed",
            session_uuid="phase8-theme-sess-1",
        ),
        db_path=db_path,
    )
    saved_before = save_settings(UserSettings(daily_study_minutes=180), db_path=db_path)

    # Start timer in light mode
    monkeypatch.setattr(layout_mod, "get_active_theme_mode", lambda: "light")
    app = AppTest.from_file(str(PROJECT_ROOT / "app.py"))
    app.run()
    assert not app.exception
    sb_md = "\n".join(el.value for el in app.sidebar.markdown)
    assert APP_TITLE in sb_md
    assert APP_TAGLINE in sb_md
    assert "Phase " not in sb_md

    app.switch_page("pages/focus_zone.py")
    app.run()
    app.button(key="timer_start_btn").click()
    app.run()
    assert app.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING

    # Simulate switching native theme to dark while timer is active
    monkeypatch.setattr(layout_mod, "get_active_theme_mode", lambda: "dark")
    app.switch_page("pages/settings.py")
    app.run()
    assert not app.exception
    assert app.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING

    settings_md = "\n".join(el.value for el in app.markdown)
    assert "Active Theme: Dark Slate &amp; Indigo" in settings_md or "Dark Slate" in settings_md
    assert "Choose app theme" in settings_md

    # Existing SQLite settings & session data remain untouched
    assert get_settings(db_path=db_path).daily_study_minutes == saved_before.daily_study_minutes


def test_streamlit_schedule_date_navigation_buttons_advance_selected_date(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "sched_nav_sync.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    at = AppTest.from_file(str(PROJECT_ROOT / "pages" / "schedule.py"))
    at.run()
    assert not at.exception
    assert at.session_state["schedule_selected_date"] == today

    at.button(key="schedule_next_day").click().run()
    assert not at.exception
    assert at.session_state["schedule_selected_date"] == today + timedelta(days=1)

    at.button(key="schedule_prev_day").click().run()
    assert not at.exception
    assert at.session_state["schedule_selected_date"] == today

    at.button(key="schedule_next_week").click().run()
    assert not at.exception
    assert at.session_state["schedule_selected_date"] == today + timedelta(days=7)

    at.button(key="schedule_jump_today").click().run()
    assert not at.exception
    assert at.session_state["schedule_selected_date"] == today


def test_xss_escaping_on_focus_zone_and_schedule_logged_totals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from planner.database import save_schedule
    from planner.models import PlanEntry

    db_path = tmp_path / "xss_sched.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    payload_name = "<img src=x onerror=alert(1)>"
    subj = create_subject(payload_name, today + timedelta(days=3), 4, "#4F46E5", db_path=db_path)
    assert subj.id is not None

    now_dt = datetime.now().astimezone()
    save_schedule(
        [PlanEntry(id=None, subject_id=subj.id, date=today.isoformat(), planned_minutes=60)],
        start_date=today,
        replace_future=False,
        db_path=db_path,
    )
    save_study_session(
        StudySession(
            id=None,
            subject_id=subj.id,
            start_time=(now_dt - timedelta(minutes=25)).isoformat(),
            end_time=now_dt.isoformat(),
            duration_minutes=25,
            actual_seconds=1500,
            completion_type="completed",
            session_uuid="xss-test-1",
        ),
        db_path=db_path,
    )

    fz = AppTest.from_file(str(PROJECT_ROOT / "pages" / "focus_zone.py"))
    fz.run()
    assert not fz.exception
    fz_md = "\n".join(el.value for el in fz.markdown)
    assert "<img " not in fz_md
    assert "&lt;img src=x onerror=alert(1)&gt;" in fz_md

    sched = AppTest.from_file(str(PROJECT_ROOT / "pages" / "schedule.py"))
    sched.run()
    assert not sched.exception
    sched_md = "\n".join(el.value for el in sched.markdown)
    assert "Actual logged: 25m" in sched_md
    assert "<img " not in sched_md
