"""Automated tests for Phase 6 analytics engine, heatmap, session history, and UI."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

from components.timer_state import TIMER_SESSION_KEY
from planner.database import (
    create_subject,
    init_db,
    save_schedule,
    save_settings,
    save_study_session,
)
from planner.models import (
    PlanEntry,
    StudySession,
    Subject,
    UserSettings,
    ValidationError,
)
from planner.pomodoro import TimerStatus
from planner.progress import (
    DateRangePreset,
    build_study_heatmap_grid,
    calculate_longest_streak,
    compute_progress_report,
    filter_and_paginate_sessions,
    generate_study_insights,
    resolve_date_range,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _local_dt(d: date, hour: int, minute: int = 0) -> datetime:
    tz = datetime.now().astimezone().tzinfo
    return datetime(d.year, d.month, d.day, hour, minute, 0, tzinfo=tz)


def _subj(
    sid: int,
    name: str,
    exam_date: date,
    *,
    color: str = "#4F46E5",
    difficulty: int = 3,
    total_topics: int = 0,
    completed_topics: int = 0,
) -> Subject:
    return Subject(
        id=sid,
        name=name,
        exam_date=exam_date.isoformat(),
        difficulty=difficulty,
        color=color,
        total_topics=total_topics,
        completed_topics=completed_topics,
    )


# ---------------------------------------------------------------------------
# Pure-Python analytics & edge-case tests
# ---------------------------------------------------------------------------


def test_empty_analytics_dataset_safe_zeros_and_na() -> None:
    today = date(2026, 12, 8)
    report = compute_progress_report(
        [],
        [],
        [],
        UserSettings(),
        preset=DateRangePreset.LAST_30_DAYS,
        reference_date=today,
    )
    assert report.total_actual_seconds == 0
    assert report.total_sessions == 0
    assert report.completed_sessions == 0
    assert report.early_finished_sessions == 0
    assert report.total_planned_seconds == 0
    assert report.adherence_pct is None
    assert report.average_session_seconds == 0.0
    assert report.streaks.current_streak == 0
    assert report.streaks.longest_streak == 0
    assert report.overall_syllabus_pct is None
    assert report.most_studied_subject is None
    assert report.largest_deficit_subject is None
    assert len(report.insights) >= 1
    assert "No focused study time" in report.insights[0]


def test_authoritative_seconds_legacy_compatibility_and_no_premature_rounding() -> None:
    today = date(2026, 12, 8)
    s1 = _subj(1, "Physics", today + timedelta(days=10))
    sessions = [
        # Two 45-second-plus partial/early sessions: 95s + 95s = 190s (not 1m + 1m = 120s)
        StudySession(
            id=1,
            subject_id=1,
            start_time=_local_dt(today, 9, 0).isoformat(),
            end_time=_local_dt(today, 9, 1, ).isoformat(),
            duration_minutes=1,
            actual_seconds=95,
            completion_type="finished_early",
        ),
        StudySession(
            id=2,
            subject_id=1,
            start_time=_local_dt(today, 10, 0).isoformat(),
            end_time=_local_dt(today, 10, 1).isoformat(),
            duration_minutes=1,
            actual_seconds=95,
            completion_type="finished_early",
        ),
        # Legacy row with actual_seconds=None -> 25 * 60 = 1500s
        StudySession(
            id=3,
            subject_id=1,
            start_time=_local_dt(today, 11, 0).isoformat(),
            duration_minutes=25,
            actual_seconds=None,
            completion_type="completed",
        ),
    ]

    report = compute_progress_report(
        [s1],
        sessions,
        [],
        UserSettings(),
        preset=DateRangePreset.TODAY,
        reference_date=today,
    )
    assert report.total_actual_seconds == 190 + 1500
    assert report.total_sessions == 3
    assert report.completed_sessions == 1
    assert report.early_finished_sessions == 2
    assert report.average_session_seconds == pytest.approx(1690 / 3.0)
    # Zero planned time -> adherence is None (Not Applicable), unplanned sessions still count
    assert report.total_planned_seconds == 0
    assert report.adherence_pct is None


def test_planned_vs_actual_overachievement_deficits_and_future_exclusion() -> None:
    today = date(2026, 12, 8)
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)

    s1 = _subj(1, "Algorithms", today + timedelta(days=5))
    s2 = _subj(2, "Biology", today + timedelta(days=7), color="#10B981")

    plans = [
        # Historical planned: s1 60m, s2 120m
        PlanEntry(id=1, subject_id=1, date=yesterday.isoformat(), planned_minutes=60),
        PlanEntry(id=2, subject_id=2, date=yesterday.isoformat(), planned_minutes=120),
        # Future plan must NOT enter historical adherence or deficits
        PlanEntry(id=3, subject_id=2, date=tomorrow.isoformat(), planned_minutes=240),
    ]
    sessions = [
        # s1 studied 90m -> exceeded 60m plan by 30m (150% adherence)
        StudySession(
            id=1,
            subject_id=1,
            start_time=_local_dt(yesterday, 18, 0).isoformat(),
            end_time=_local_dt(yesterday, 19, 30).isoformat(),
            duration_minutes=90,
            actual_seconds=5400,
        ),
        # s2 studied 30m -> 90m deficit (25% adherence)
        StudySession(
            id=2,
            subject_id=2,
            start_time=_local_dt(yesterday, 20, 0).isoformat(),
            end_time=_local_dt(yesterday, 20, 30).isoformat(),
            duration_minutes=30,
            actual_seconds=1800,
        ),
    ]

    report = compute_progress_report(
        [s1, s2],
        sessions,
        plans,
        UserSettings(daily_study_minutes=240),
        preset=DateRangePreset.CUSTOM,
        custom_start=yesterday,
        custom_end=tomorrow,
        reference_date=today,
    )
    assert report.total_planned_seconds == 180 * 60
    assert report.upcoming_planned_seconds == 240 * 60
    assert report.total_actual_seconds == 120 * 60
    assert report.adherence_pct == 66.7

    by_id = {r.subject_id: r for r in report.subject_rows}
    assert by_id[1].extra_seconds == 30 * 60
    assert by_id[1].deficit_seconds == 0
    assert by_id[1].adherence_pct == 150.0
    assert by_id[2].deficit_seconds == 90 * 60
    assert by_id[2].adherence_pct == 25.0
    assert report.most_studied_subject.subject_id == 1
    assert report.largest_deficit_subject.subject_id == 2


def test_date_range_presets_validation_and_granularity() -> None:
    today = date(2026, 12, 15)

    w_today = resolve_date_range(DateRangePreset.TODAY, reference_date=today)
    assert (w_today.start_date, w_today.end_date) == (today, today)

    w_7 = resolve_date_range(DateRangePreset.LAST_7_DAYS, reference_date=today)
    assert (w_7.end_date - w_7.start_date).days == 6

    w_30 = resolve_date_range(DateRangePreset.LAST_30_DAYS, reference_date=today)
    assert (w_30.end_date - w_30.start_date).days == 29

    w_month = resolve_date_range(DateRangePreset.THIS_MONTH, reference_date=today)
    assert w_month.start_date == date(2026, 12, 1)

    with pytest.raises(ValidationError, match="Start date cannot be later than end date"):
        resolve_date_range(
            DateRangePreset.CUSTOM,
            custom_start=date(2026, 12, 10),
            custom_end=date(2026, 12, 5),
            reference_date=today,
        )

    # Granularity checks: 7 days -> Daily, 45 days -> Weekly, 180 days -> Monthly
    r_daily = compute_progress_report(
        [], [], [], UserSettings(), preset=DateRangePreset.LAST_7_DAYS, reference_date=today
    )
    r_weekly = compute_progress_report(
        [], [], [], UserSettings(),
        preset=DateRangePreset.CUSTOM,
        custom_start=today - timedelta(days=44),
        custom_end=today,
        reference_date=today,
    )
    r_monthly = compute_progress_report(
        [], [], [], UserSettings(),
        preset=DateRangePreset.CUSTOM,
        custom_start=today - timedelta(days=179),
        custom_end=today,
        reference_date=today,
    )
    assert r_daily.activity_granularity == "Daily"
    assert r_weekly.activity_granularity == "Weekly"
    assert r_monthly.activity_granularity == "Monthly"


def test_goal_analytics_current_day_handling_and_subject_filtering() -> None:
    today = date(2026, 12, 10)  # Thursday
    d_tue = date(2026, 12, 8)
    d_wed = date(2026, 12, 9)

    s1 = _subj(1, "Math", today + timedelta(days=5))
    s2 = _subj(2, "History", today + timedelta(days=6))

    # Goal = 60 min/day, Wednesday is day off
    settings = UserSettings(daily_study_minutes=60, weekly_days_off=["Wednesday"])
    sessions = [
        # Tue: Math 60m (achieved)
        StudySession(
            id=1,
            subject_id=1,
            start_time=_local_dt(d_tue, 18, 0).isoformat(),
            duration_minutes=60,
            actual_seconds=3600,
        ),
        # Thu (today, unfinished): Math 20m -> NOT counted as missed!
        StudySession(
            id=2,
            subject_id=1,
            start_time=_local_dt(today, 9, 0).isoformat(),
            duration_minutes=20,
            actual_seconds=1200,
        ),
        # Tue: History 30m
        StudySession(
            id=3,
            subject_id=2,
            start_time=_local_dt(d_tue, 20, 0).isoformat(),
            duration_minutes=30,
            actual_seconds=1800,
        ),
    ]

    report = compute_progress_report(
        [s1, s2],
        sessions,
        [],
        settings,
        preset=DateRangePreset.CUSTOM,
        custom_start=d_tue,
        custom_end=today,
        reference_date=today,
    )
    ga = report.goal_analytics
    # Eligible completed days: Tue (achieved); Wed is rest day; Thu is unfinished in-progress
    assert ga.eligible_days_count == 1
    assert ga.achieved_days == 1
    assert ga.missed_days == 0
    assert ga.today_in_progress is True
    assert ga.goal_success_rate == 100.0

    # Subject filter isolates History only
    hist_report = compute_progress_report(
        [s1, s2],
        sessions,
        [],
        settings,
        preset=DateRangePreset.CUSTOM,
        custom_start=d_tue,
        custom_end=today,
        subject_id_filter=2,
        reference_date=today,
    )
    assert hist_report.total_actual_seconds == 1800
    assert hist_report.total_sessions == 1


def test_longest_streak_midnight_split_and_syllabus_aggregation() -> None:
    # Longest streak bridges scheduled Sunday off without inflating count
    active = {
        date(2026, 12, 4),  # Fri
        date(2026, 12, 5),  # Sat
        # Sun Dec 6 is Day Off
        date(2026, 12, 7),  # Mon
        # Gap on Tue Dec 8 breaks run -> run 1 = 3 days
        date(2026, 12, 10),
        date(2026, 12, 11),
    }
    assert calculate_longest_streak(active, weekly_days_off=["Sunday"]) == 3

    # Midnight-spanning session splits across Dec 7 & Dec 8 in analytics and counts in both
    today = date(2026, 12, 8)
    s1 = _subj(1, "CS", today + timedelta(days=4), total_topics=10, completed_topics=5)
    s2 = _subj(2, "Art", today + timedelta(days=8), total_topics=2, completed_topics=2)
    s3 = _subj(3, "EmptyTopics", today + timedelta(days=12), total_topics=0, completed_topics=0)

    tz = datetime.now().astimezone().tzinfo
    midnight_sess = StudySession(
        id=1,
        subject_id=1,
        start_time=datetime(2026, 12, 7, 23, 45, 0, tzinfo=tz).isoformat(),
        end_time=datetime(2026, 12, 8, 0, 15, 0, tzinfo=tz).isoformat(),
        duration_minutes=30,
        actual_seconds=1800,
    )
    report = compute_progress_report(
        [s1, s2, s3],
        [midnight_sess],
        [],
        UserSettings(),
        preset=DateRangePreset.TODAY,
        reference_date=today,
        local_tz=tz,
    )
    # Only the 15 minutes on Dec 8 count toward TODAY
    assert report.total_actual_seconds == 900
    # Current streak includes both Dec 7 and Dec 8 -> 2 days
    assert report.streaks.current_streak == 2
    assert report.streaks.longest_streak == 2
    # Overall syllabus completion = (5 + 2 + 0) / (10 + 2 + 0) = 7/12 = 58.3% (NOT average of 50% and 100%)
    assert report.overall_completed_topics == 7
    assert report.overall_total_topics == 12
    assert report.overall_syllabus_pct == 58.3
    assert any(r.subject_id == 3 and r.syllabus_pct is None for r in report.subject_rows)


def test_heatmap_grid_and_session_history_pagination() -> None:
    today = date(2026, 12, 9)  # Wednesday
    settings = UserSettings(weekly_days_off=["Sunday"])
    s1 = _subj(1, "Physics", today + timedelta(days=5))

    tz = datetime.now().astimezone().tzinfo
    sessions = [
        StudySession(
            id=i,
            subject_id=1,
            start_time=datetime(2026, 12, 8, 8 + i % 10, 0, 0, tzinfo=tz).isoformat(),
            end_time=datetime(2026, 12, 8, 8 + i % 10, 25, 0, tzinfo=tz).isoformat(),
            duration_minutes=25,
            actual_seconds=1500,
            completion_type="completed" if i % 2 == 0 else "finished_early",
        )
        for i in range(1, 13)
    ]

    grid = build_study_heatmap_grid(
        sessions, settings, weeks=12, reference_date=today, local_tz=tz
    )
    assert len(grid) == 12 * 7
    dec8_cell = next(c for c in grid if c.date == date(2026, 12, 8))
    assert dec8_cell.minutes == 300.0
    assert dec8_cell.session_count == 12
    future_cells = [c for c in grid if c.date > today]
    assert len(future_cells) == 4  # Thu-Sun in current week
    assert all(c.is_future and c.minutes == 0.0 for c in future_cells)

    # Pagination & filtering
    page1 = filter_and_paginate_sessions(
        sessions,
        {1: s1},
        completion_type="completed",
        page=1,
        page_size=4,
        local_tz=tz,
    )
    assert page1.total_count == 6
    assert page1.total_pages == 2
    assert len(page1.items) == 4


def test_insights_do_not_make_unsupported_exam_claims() -> None:
    today = date(2026, 12, 8)
    s1 = _subj(1, "Calculus", today + timedelta(days=3), total_topics=4, completed_topics=3)
    report = compute_progress_report(
        [s1], [], [], UserSettings(), preset=DateRangePreset.LAST_7_DAYS, reference_date=today
    )
    insights = generate_study_insights(report)
    joined = " ".join(insights).lower()
    assert "calculus" in joined
    assert "pass" not in joined
    assert "fail" not in joined


# ---------------------------------------------------------------------------
# Streamlit AppTest Progress & Dashboard Integration
# ---------------------------------------------------------------------------


def test_streamlit_progress_dashboard_consistency_and_timer_continuity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "ui_progress.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    s1 = create_subject(
        "Linear Algebra",
        today + timedelta(days=5),
        4,
        "#4F46E5",
        initial_topics=["Vectors", "Matrices"],
        db_path=db_path,
    )
    save_settings(UserSettings(daily_study_minutes=120), db_path=db_path)
    save_schedule(
        [PlanEntry(id=None, subject_id=s1.id, date=today.isoformat(), planned_minutes=60)],
        start_date=today,
        db_path=db_path,
    )
    now_dt = datetime.now().astimezone()
    save_study_session(
        StudySession(
            id=None,
            subject_id=s1.id,
            start_time=(now_dt - timedelta(minutes=30)).isoformat(),
            end_time=now_dt.isoformat(),
            duration_minutes=30,
            actual_seconds=1800,
            planned_duration_seconds=1800,
            completion_type="completed",
            planned_date=today.isoformat(),
            session_uuid="prog-ui-uuid-1",
        ),
        db_path=db_path,
    )

    # Start an active timer in Focus Zone, navigate to Progress, change filters, verify timer stays RUNNING
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"))
    at.run()
    at.switch_page("pages/focus_zone.py")
    at.run()
    at.button(key="timer_start_btn").click()
    at.run()
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING

    at.switch_page("pages/progress.py")
    at.run()
    assert not at.exception
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING

    prog_md = "\n".join(el.value for el in at.markdown)
    assert "0.5 hrs" in prog_md
    assert "Linear Algebra" in prog_md
    assert "1 day" in prog_md

    # Switch date preset and reset filters without breaking active timer
    at.selectbox(key="progress_date_preset").set_value("Today")
    at.run()
    assert not at.exception
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING

    at.button(key="progress_reset_filters_btn").click()
    at.run()
    assert not at.exception

    # Dashboard displays matching lifetime hours & streak + View Detailed Analytics button navigates to Progress
    at.switch_page("pages/dashboard.py")
    at.run()
    assert not at.exception
    dash_md = "\n".join(el.value for el in at.markdown)
    assert "0.5 hrs" in dash_md
    assert "1 day" in dash_md

    at.button(key="dashboard_view_analytics").click()
    at.run()
    assert not at.exception
    assert "Overview Metrics" in "\n".join(el.value for el in at.markdown)
