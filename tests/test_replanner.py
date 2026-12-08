"""Automated tests for Phase 7 Adaptive Session-Aware Replanning and UI workflows."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

from components.timer_state import TIMER_SESSION_KEY
from planner.database import (
    apply_adaptive_replan,
    create_subject,
    get_plan_entries_in_range,
    init_db,
    list_study_sessions,
    list_subjects,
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
from planner.replanner import (
    build_adaptive_replan_preview,
    compute_historical_deficits,
    compute_replan_fingerprint,
)
from planner.scheduler import allocate_day_minutes, generate_schedule

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _local_dt(d: date, hour: int, minute: int = 0) -> datetime:
    tz = datetime.now().astimezone().tzinfo
    return datetime(d.year, d.month, d.day, hour, minute, 0, tzinfo=tz)


def _subj(
    sid: int,
    name: str,
    exam_date: date,
    *,
    difficulty: int = 3,
    color: str = "#4F46E5",
) -> Subject:
    return Subject(
        id=sid,
        name=name,
        exam_date=exam_date.isoformat(),
        difficulty=difficulty,
        color=color,
    )


def _plan(day: date, subject_id: int, planned_minutes: int) -> PlanEntry:
    return PlanEntry(
        id=None,
        subject_id=subject_id,
        date=day.isoformat(),
        planned_minutes=planned_minutes,
    )


def _session(
    subject_id: int,
    start_dt: datetime,
    minutes: int,
    *,
    sid: int | None = None,
    completion_type: str = "completed",
) -> StudySession:
    end_dt = start_dt + timedelta(minutes=minutes)
    return StudySession(
        id=sid,
        subject_id=subject_id,
        start_time=start_dt.isoformat(),
        end_time=end_dt.isoformat(),
        duration_minutes=minutes,
        actual_seconds=minutes * 60,
        planned_duration_seconds=minutes * 60,
        completion_type=completion_type,
    )


# ---------------------------------------------------------------------------
# Pure-Python Adaptive Replanning Tests
# ---------------------------------------------------------------------------


def test_missed_session_boosts_adaptive_allocation_within_budget() -> None:
    today = date(2026, 12, 8)
    tomorrow = today + timedelta(days=1)
    exam_day = today + timedelta(days=10)
    settings = UserSettings(daily_study_minutes=180, focus_duration=30, weekly_days_off=[])

    math = _subj(1, "Mathematics", exam_day, difficulty=3, color="#4F46E5")
    physics = _subj(2, "Physics", exam_day, difficulty=3, color="#10B981")
    subjects = [math, physics]

    yesterday = today - timedelta(days=1)
    existing_plans = [
        _plan(yesterday, 1, 90),
        _plan(yesterday, 2, 90),
        _plan(tomorrow, 1, 90),
        _plan(tomorrow, 2, 90),
    ]
    sessions = [_session(2, _local_dt(yesterday, 9, 0), 90, sid=1)]

    preview = build_adaptive_replan_preview(
        subjects,
        existing_plans,
        sessions,
        settings,
        replan_start_date=tomorrow,
        reference_date=today,
    )

    assert preview.has_meaningful_deficit is True
    by_id = {d.subject_id: d for d in preview.deficit_summaries}
    assert by_id[1].missed_minutes == 90
    assert by_id[1].deficit_ratio == pytest.approx(1.0)
    assert by_id[1].priority_multiplier == pytest.approx(2.0)
    assert by_id[2].missed_minutes == 0
    assert by_id[2].priority_multiplier == pytest.approx(1.0)

    tomorrow_entries = [e for e in preview.proposed_entries if e.date == tomorrow.isoformat()]
    tomorrow_map = {e.subject_id: e.planned_minutes for e in tomorrow_entries}
    # 2:1 ratio with 60% single-subject cap => Math capped at 108 (60% of 180), Physics gets 72.
    assert tomorrow_map[1] == 108
    assert tomorrow_map[2] == 72
    assert sum(tomorrow_map.values()) == 180


def test_zero_deficit_matches_baseline_generate_schedule() -> None:
    today = date(2026, 12, 8)
    tomorrow = today + timedelta(days=1)
    settings = UserSettings(daily_study_minutes=120, weekly_days_off=["Sunday"])
    subjects = [
        _subj(1, "Biology", today + timedelta(days=5), difficulty=4),
        _subj(2, "Chemistry", today + timedelta(days=7), difficulty=2),
    ]

    baseline = generate_schedule(subjects, settings, start_date=tomorrow)
    preview = build_adaptive_replan_preview(
        subjects,
        [],
        [],
        settings,
        replan_start_date=tomorrow,
        reference_date=today,
    )

    assert preview.has_meaningful_deficit is False
    assert [(e.date, e.subject_id, e.planned_minutes) for e in preview.proposed_entries] == [
        (e.date, e.subject_id, e.planned_minutes) for e in baseline.entries
    ]


def test_surplus_logged_study_clamps_multiplier_at_one() -> None:
    today = date(2026, 12, 8)
    yesterday = today - timedelta(days=1)
    exam_day = today + timedelta(days=6)
    subj = _subj(1, "Algorithms", exam_day, difficulty=4)
    plans = [_plan(yesterday, 1, 60)]
    sessions = [_session(1, _local_dt(yesterday, 10, 0), 120, sid=1)]

    _, _, summaries = compute_historical_deficits(
        [subj],
        plans,
        sessions,
        reference_date=today,
    )
    assert len(summaries) == 1
    assert summaries[0].missed_minutes == 0
    assert summaries[0].deficit_ratio == 0.0
    assert summaries[0].priority_multiplier == 1.0


def test_revision_multiplier_and_weekly_day_off_and_cap_preserved() -> None:
    today = date(2026, 12, 8)  # Tuesday
    tomorrow = today + timedelta(days=1)  # Wednesday
    settings = UserSettings(
        daily_study_minutes=150,
        weekly_days_off=["Thursday"],
    )
    s1 = _subj(1, "Urgent", today + timedelta(days=2), difficulty=5)
    s2 = _subj(2, "Later", today + timedelta(days=8), difficulty=1)
    s3 = _subj(3, "Mid", today + timedelta(days=8), difficulty=2)

    day_off_iso = (today + timedelta(days=2)).isoformat()  # Thursday

    preview = build_adaptive_replan_preview(
        [s1, s2, s3],
        [],
        [],
        settings,
        replan_start_date=tomorrow,
        reference_date=today,
    )

    assert all(e.date != day_off_iso for e in preview.proposed_entries)
    assert (s1.id, tomorrow.isoformat()) in preview.revision_keys
    day_tomorrow = {
        e.subject_id: e.planned_minutes
        for e in preview.proposed_entries
        if e.date == tomorrow.isoformat()
    }
    assert day_tomorrow[1] <= 90  # 60% of 150
    assert sum(day_tomorrow.values()) == 150


def test_single_subject_day_receives_full_budget_and_remainder_rounding() -> None:
    today = date(2026, 12, 8)
    s1_exam = today + timedelta(days=3)
    s1 = _subj(1, "Solo", s1_exam, difficulty=5)
    allocated, _, _ = allocate_day_minutes(
        [(s1, s1_exam)],
        today,
        100,
        priority_multipliers={1: 1.8},
    )
    assert allocated == {1: 100}


def test_replan_today_subtracts_completed_minutes_from_today_budget() -> None:
    today = date(2026, 12, 8)
    settings = UserSettings(daily_study_minutes=120, weekly_days_off=[])
    subjects = [
        _subj(1, "Bio", today + timedelta(days=4), difficulty=3),
        _subj(2, "Chem", today + timedelta(days=5), difficulty=3),
    ]
    sessions = [_session(1, _local_dt(today, 9, 0), 90, sid=1)]

    preview = build_adaptive_replan_preview(
        subjects,
        [],
        sessions,
        settings,
        replan_start_date=today,
        reference_date=today,
    )
    assert preview.today_completed_minutes == 90
    assert preview.today_remaining_budget_minutes == 30
    # Combined today plan preserves 90 logged min + 30 remaining allocated min = 120 total
    today_sum = sum(
        e.planned_minutes for e in preview.proposed_entries if e.date == today.isoformat()
    )
    today_remaining_diffs = sum(
        d.remaining_today_minutes for d in preview.day_diffs if d.date == today.isoformat()
    )
    tomorrow_sum = sum(
        e.planned_minutes
        for e in preview.proposed_entries
        if e.date == (today + timedelta(days=1)).isoformat()
    )
    assert today_sum == 120
    assert today_remaining_diffs == 30
    assert tomorrow_sum == 120


def test_replan_today_exhausted_leaves_today_empty_with_warning() -> None:
    today = date(2026, 12, 8)
    settings = UserSettings(daily_study_minutes=60, weekly_days_off=[])
    subjects = [_subj(1, "History", today + timedelta(days=3), difficulty=3)]
    sessions = [_session(1, _local_dt(today, 8, 0), 75, sid=1)]

    preview = build_adaptive_replan_preview(
        subjects,
        [],
        sessions,
        settings,
        replan_start_date=today,
        reference_date=today,
    )
    assert preview.today_remaining_budget_minutes == 0
    assert all(
        d.remaining_today_minutes == 0
        for d in preview.day_diffs
        if d.date == today.isoformat()
    )
    assert any("reached or exceeded" in w.lower() for w in preview.warnings)


def test_empty_subjects_or_past_exams_produce_safe_preview() -> None:
    today = date(2026, 12, 8)
    settings = UserSettings()
    past_subject = _subj(1, "Old Exam", today - timedelta(days=1), difficulty=4)

    p_empty = build_adaptive_replan_preview([], [], [], settings, reference_date=today)
    assert p_empty.proposed_entries == []
    assert p_empty.message

    p_past = build_adaptive_replan_preview([past_subject], [], [], settings, reference_date=today)
    assert p_past.proposed_entries == []
    assert p_past.warnings or p_past.message


def test_fingerprint_changes_on_subject_or_session_mutation() -> None:
    today = date(2026, 12, 8)
    tomorrow = today + timedelta(days=1)
    settings = UserSettings(daily_study_minutes=120)
    s1 = _subj(1, "Math", today + timedelta(days=6), difficulty=3)
    fp1 = compute_replan_fingerprint([s1], settings, [], [], tomorrow)

    s1_changed = _subj(1, "Math", today + timedelta(days=6), difficulty=5)
    fp2 = compute_replan_fingerprint([s1_changed], settings, [], [], tomorrow)
    assert fp1 != fp2


# ---------------------------------------------------------------------------
# SQLite Persistence & Guard Tests
# ---------------------------------------------------------------------------


def test_apply_adaptive_replan_preserves_history_and_guards_stale_and_timer(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "replan.db"
    init_db(db_path)

    today = date.today()
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)

    s1 = create_subject("Calculus", today + timedelta(days=5), 4, "#4F46E5", db_path=db_path)
    s2 = create_subject("Physics", today + timedelta(days=5), 3, "#10B981", db_path=db_path)
    assert s1.id is not None and s2.id is not None

    settings = UserSettings(daily_study_minutes=120, weekly_days_off=[])
    save_settings(settings, db_path=db_path)

    historical_entries = [
        _plan(yesterday, s1.id, 60),
        _plan(yesterday, s2.id, 60),
        _plan(today, s1.id, 60),
        _plan(today, s2.id, 60),
        _plan(tomorrow, s1.id, 60),
        _plan(tomorrow, s2.id, 60),
    ]
    save_schedule(historical_entries, start_date=yesterday, replace_future=False, db_path=db_path)
    save_study_session(_session(s2.id, _local_dt(yesterday, 9, 0), 60), db_path=db_path)

    subjects = list_subjects(db_path=db_path)
    sessions = list_study_sessions(db_path=db_path)
    existing_all = get_plan_entries_in_range("1900-01-01", "2999-12-31", db_path=db_path)

    preview_today = build_adaptive_replan_preview(
        subjects,
        existing_all,
        sessions,
        settings,
        replan_start_date=today,
        reference_date=today,
    )
    with pytest.raises(ValidationError):
        apply_adaptive_replan(
            preview_today, is_timer_active=True, reference_date=today, db_path=db_path
        )

    preview = build_adaptive_replan_preview(
        subjects,
        existing_all,
        sessions,
        settings,
        replan_start_date=tomorrow,
        reference_date=today,
    )

    saved = apply_adaptive_replan(
        preview, is_timer_active=False, reference_date=today, db_path=db_path
    )
    assert saved > 0

    past_rows = get_plan_entries_in_range(yesterday, today, db_path=db_path)
    assert len(past_rows) == 4

    with pytest.raises(ValidationError):
        apply_adaptive_replan(preview, is_timer_active=False, reference_date=today, db_path=db_path)


# ---------------------------------------------------------------------------
# Streamlit AppTest Integration Workflows
# ---------------------------------------------------------------------------


def test_streamlit_adaptive_replan_preview_cancel_and_apply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "replan_ui.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)

    s1 = create_subject("Neuro", today + timedelta(days=4), 3, "#4F46E5", db_path=db_path)
    s2 = create_subject("Stats", today + timedelta(days=4), 3, "#10B981", db_path=db_path)
    assert s1.id is not None and s2.id is not None

    settings = UserSettings(daily_study_minutes=120, weekly_days_off=[])
    save_settings(settings, db_path=db_path)
    save_schedule(
        [
            _plan(yesterday, s1.id, 60),
            _plan(yesterday, s2.id, 60),
            _plan(tomorrow, s1.id, 60),
            _plan(tomorrow, s2.id, 60),
        ],
        start_date=yesterday,
        replace_future=False,
        db_path=db_path,
    )
    save_study_session(_session(s2.id, _local_dt(yesterday, 8, 0), 60), db_path=db_path)

    at = AppTest.from_file(str(PROJECT_ROOT / "pages" / "schedule.py"))
    at.run()
    assert not at.exception

    at.button(key="replan_preview_btn").click().run()
    assert not at.exception
    assert "schedule_replan_preview" in at.session_state

    at.button(key="replan_cancel_btn").click().run()
    assert not at.exception
    assert "schedule_replan_preview" not in at.session_state
    before_apply = {
        e.subject_id: e.planned_minutes
        for e in get_plan_entries_in_range(tomorrow, tomorrow, db_path=db_path)
    }
    assert before_apply == {s1.id: 60, s2.id: 60}

    at.button(key="replan_preview_btn").click().run()
    assert not at.exception
    at.button(key="replan_apply_btn").click().run()
    assert not at.exception

    after_apply = {
        e.subject_id: e.planned_minutes
        for e in get_plan_entries_in_range(tomorrow, tomorrow, db_path=db_path)
    }
    assert after_apply[s1.id] == 72
    assert after_apply[s2.id] == 48


def test_streamlit_dashboard_deficit_insight_and_active_timer_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "replan_dash_timer.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    yesterday = today - timedelta(days=1)
    subj = create_subject("Organic Chem", today + timedelta(days=4), 4, "#F59E0B", db_path=db_path)
    assert subj.id is not None
    settings = UserSettings(daily_study_minutes=120, weekly_days_off=[])
    save_settings(settings, db_path=db_path)
    save_schedule(
        [_plan(yesterday, subj.id, 90)],
        start_date=yesterday,
        replace_future=False,
        db_path=db_path,
    )

    dash = AppTest.from_file(str(PROJECT_ROOT / "pages" / "dashboard.py"))
    dash.run()
    assert not dash.exception
    info_texts = "\n".join(el.value for el in dash.info)
    assert "Adaptive insight" in info_texts
    assert len(get_plan_entries_in_range(today, today + timedelta(days=10), db_path=db_path)) == 0

    # Launch real active timer via Focus Zone, switch to Schedule, confirm Apply stays blocked
    app = AppTest.from_file(str(PROJECT_ROOT / "app.py"))
    app.run()
    app.switch_page("pages/focus_zone.py")
    app.run()
    app.button(key="timer_start_btn").click()
    app.run()
    assert app.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING

    app.switch_page("pages/schedule.py")
    app.run()
    assert not app.exception
    # Choose today as replan start date so the active-timer same-day apply guard engages
    app.date_input(key="replan_start_date_input").set_value(today).run()
    app.button(key="replan_preview_btn").click().run()
    assert not app.exception
    assert app.button(key="replan_apply_btn").disabled is True
    assert app.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING
