"""Automated tests for pure Python scheduling, Pomodoro blocks, persistence, and UI."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

from planner.database import (
    clear_future_schedule,
    count_planned_days,
    create_subject,
    delete_subject,
    get_plan_entries_by_date,
    get_plan_entries_by_subject,
    get_plan_entries_in_range,
    get_schedule_consistency_status,
    get_total_planned_minutes,
    init_db,
    list_subjects,
    save_schedule,
    save_settings,
    update_subject,
)
from planner.models import DuplicateError, NotFoundError, PlanEntry, Subject, UserSettings, ValidationError
from planner.scheduler import (
    MAX_PLANNING_HORIZON_DAYS,
    build_daily_timeline,
    convert_minutes_to_focus_blocks,
    generate_schedule,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _subj(
    sid: int,
    name: str,
    exam_date: date,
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


# ---------------------------------------------------------------------------
# Pure Python scheduling engine tests
# ---------------------------------------------------------------------------


def test_empty_subject_list_returns_friendly_message() -> None:
    result = generate_schedule([], UserSettings(), start_date=date(2026, 12, 8))
    assert result.entries == []
    assert result.message is not None
    assert "No subjects" in result.message


def test_single_subject_receives_full_daily_availability() -> None:
    start = date(2026, 12, 8)
    s1 = _subj(1, "Math", start + timedelta(days=3), difficulty=4)
    settings = UserSettings(daily_study_minutes=240)

    result = generate_schedule([s1], settings, start_date=start)
    # Days: Dec 8, Dec 9, Dec 10 (day before Dec 11 exam)
    assert len(result.entries) == 3
    assert [e.date for e in result.entries] == ["2026-12-08", "2026-12-09", "2026-12-10"]
    assert all(e.planned_minutes == 240 for e in result.entries)
    assert (1, "2026-12-10") in result.revision_keys


def test_closer_exam_receives_higher_priority() -> None:
    start = date(2026, 12, 8)
    near = _subj(1, "Near", start + timedelta(days=3), difficulty=3)
    far = _subj(2, "Far", start + timedelta(days=10), difficulty=3)
    result = generate_schedule([near, far], UserSettings(daily_study_minutes=240), start_date=start)

    day1 = {e.subject_id: e.planned_minutes for e in result.entries if e.date == start.isoformat()}
    assert day1[1] > day1[2]
    assert sum(day1.values()) == 240


def test_harder_subject_receives_higher_priority_under_equal_exam_dates() -> None:
    start = date(2026, 12, 8)
    easy = _subj(1, "Easy", start + timedelta(days=5), difficulty=1)
    hard = _subj(2, "Hard", start + timedelta(days=5), difficulty=5)
    result = generate_schedule([easy, hard], UserSettings(daily_study_minutes=240), start_date=start)

    day1 = {e.subject_id: e.planned_minutes for e in result.entries if e.date == start.isoformat()}
    assert day1[2] > day1[1]
    assert sum(day1.values()) == 240


def test_exact_minute_allocation_deterministic_tie_breaking_and_many_subjects() -> None:
    start = date(2026, 12, 8)
    # 3 identical subjects competing for 100 minutes -> 33.333 each -> remainder 1 goes to lowest subject_id
    subjects = [
        _subj(30, "C", start + timedelta(days=4), difficulty=3),
        _subj(10, "A", start + timedelta(days=4), difficulty=3),
        _subj(20, "B", start + timedelta(days=4), difficulty=3),
    ]
    result = generate_schedule(subjects, UserSettings(daily_study_minutes=100), start_date=start)
    day1 = {e.subject_id: e.planned_minutes for e in result.entries if e.date == start.isoformat()}
    assert day1 == {10: 34, 20: 33, 30: 33}
    assert sum(day1.values()) == 100

    # Large number of subjects (20) with minimal daily budget (15 min) -> no zero-minute entries, exact sum 15
    many = [_subj(i, f"Subj {i}", start + timedelta(days=5), difficulty=3) for i in range(1, 21)]
    res_many = generate_schedule(many, UserSettings(daily_study_minutes=15), start_date=start)
    day_many = [e for e in res_many.entries if e.date == start.isoformat()]
    assert len(day_many) == 15
    assert all(e.planned_minutes == 1 for e in day_many)
    assert sum(e.planned_minutes for e in day_many) == 15


def test_weekly_days_off_and_all_days_off_handling() -> None:
    # Dec 8, 2026 is Tuesday; mark Wednesday and Thursday off
    start = date(2026, 12, 8)
    s1 = _subj(1, "Physics", date(2026, 12, 12), difficulty=4)  # Exam Saturday
    settings = UserSettings(
        daily_study_minutes=180,
        weekly_days_off=["Wednesday", "Thursday"],
    )
    result = generate_schedule([s1], settings, start_date=start)
    dates = [e.date for e in result.entries]
    # Tue Dec 8, Fri Dec 11 only (Wed/Thu skipped; Sat Dec 12 is exam day)
    assert dates == ["2026-12-08", "2026-12-11"]

    all_off = UserSettings(
        daily_study_minutes=180,
        weekly_days_off=[
            "Monday",
            "Tuesday",
            "Wednesday",
            "Thursday",
            "Friday",
            "Saturday",
            "Sunday",
        ],
    )
    res_all_off = generate_schedule([s1], all_off, start_date=start)
    assert res_all_off.entries == []
    assert res_all_off.message is not None
    assert "days off" in res_all_off.message.lower()


def test_past_exam_today_exam_tomorrow_exam_and_same_day_multiple_exams() -> None:
    start = date(2026, 12, 8)
    past = _subj(1, "Past", start - timedelta(days=2), difficulty=5)
    today_ex = _subj(2, "Today", start, difficulty=5)
    tomorrow_a = _subj(3, "Tomorrow A", start + timedelta(days=1), difficulty=4)
    tomorrow_b = _subj(4, "Tomorrow B", start + timedelta(days=1), difficulty=2)

    # Past and today-only produce empty plan
    res_none = generate_schedule([past, today_ex], UserSettings(), start_date=start)
    assert res_none.entries == []
    assert res_none.message is not None

    # Tomorrow exams: scheduled ONLY on start date (Dec 8), not on exam day (Dec 9)
    res = generate_schedule(
        [past, today_ex, tomorrow_a, tomorrow_b],
        UserSettings(daily_study_minutes=240),
        start_date=start,
    )
    assert res.end_date == start.isoformat()
    assert {e.subject_id for e in res.entries} == {3, 4}
    assert all(e.date == start.isoformat() for e in res.entries)
    assert (3, start.isoformat()) in res.revision_keys
    assert (4, start.isoformat()) in res.revision_keys


def test_subject_allocation_cap_and_iterative_redistribution() -> None:
    start = date(2026, 12, 8)
    # Subject 1 has exam tomorrow (revision 1.5x) + diff 5 -> weight 7.5
    # Subject 2 has exam in 10 days + diff 1 -> weight 0.1
    # Subject 3 has exam in 10 days + diff 2 -> weight 0.2
    s1 = _subj(1, "Urgent", start + timedelta(days=1), difficulty=5)
    s2 = _subj(2, "Light", start + timedelta(days=10), difficulty=1)
    s3 = _subj(3, "Medium", start + timedelta(days=10), difficulty=2)

    result = generate_schedule([s1, s2, s3], UserSettings(daily_study_minutes=240), start_date=start)
    day1 = {e.subject_id: e.planned_minutes for e in result.entries if e.date == start.isoformat()}

    # 60% of 240 = 144 min cap; remaining 96 min redistributed 1:2 -> 32 and 64
    assert day1[1] == 144
    assert day1[2] == 32
    assert day1[3] == 64
    assert sum(day1.values()) == 240
    assert (1, start.isoformat()) in result.capped_keys
    assert (1, start.isoformat()) in result.revision_keys


def test_revision_priority_boosts_day_before_exam() -> None:
    start = date(2026, 12, 8)
    # Without revision multiplier (1.0), equal diff & tomorrow vs 2 days -> 2:1 ratio (160 vs 80 -> capped 144 vs 96).
    # Test with subtle weights where 1.5x clearly changes day-before share below cap:
    # On Dec 8: s1 exam Dec 9 (days=1 -> diff 2 * 1.0 * 1.5 = 3.0), s2 exam Dec 10 (days=2 -> diff 4 * 0.5 = 2.0) -> s1 > s2!
    s1 = _subj(1, "Tomorrow", start + timedelta(days=1), difficulty=2)
    s2 = _subj(2, "DayAfter", start + timedelta(days=2), difficulty=4)

    res_with_rev = generate_schedule([s1, s2], UserSettings(daily_study_minutes=200), start_date=start)
    day1_with = {e.subject_id: e.planned_minutes for e in res_with_rev.entries if e.date == start.isoformat()}
    assert day1_with[1] == 120  # 3 / 5 * 200 = 120 (at 60% cap)
    assert day1_with[2] == 80


def test_long_planning_horizon_raises_validation_error() -> None:
    start = date(2026, 12, 8)
    too_far = _subj(1, "Distant", start + timedelta(days=MAX_PLANNING_HORIZON_DAYS + 5), difficulty=3)
    with pytest.raises(ValidationError, match="exceeds the maximum allowed"):
        generate_schedule([too_far], UserSettings(), start_date=start)


def test_pomodoro_block_conversion_and_timeline_midnight_warning() -> None:
    b1 = convert_minutes_to_focus_blocks(100, 25, subject_id=1)
    assert (b1.full_blocks, b1.partial_block_minutes, b1.total_blocks) == (4, 0, 4)

    b2 = convert_minutes_to_focus_blocks(65, 25, subject_id=2)
    assert (b2.full_blocks, b2.partial_block_minutes, b2.total_blocks) == (2, 15, 3)

    entries = [
        PlanEntry(id=None, subject_id=1, date="2026-12-08", planned_minutes=100),
        PlanEntry(id=None, subject_id=2, date="2026-12-08", planned_minutes=65),
    ]
    # 7 focus blocks (165 focus min) starting 18:00:
    # Breaks between 7 blocks = 6 breaks: blocks 1..3 short(5), block 4 long(15), blocks 5..6 short(5) = 40 break min
    settings_ok = UserSettings(
        daily_study_minutes=240,
        focus_duration=25,
        short_break_duration=5,
        long_break_duration=15,
        long_break_interval=4,
        preferred_start_time="18:00",
    )
    tl = build_daily_timeline(entries, settings_ok)
    assert tl.total_focus_minutes == 165
    assert tl.total_break_minutes == 40
    assert tl.total_elapsed_minutes == 205
    assert tl.total_focus_blocks == 7
    assert tl.crosses_midnight is False
    assert tl.warning_message is None

    # Starting at 22:00 with 205 elapsed minutes crosses midnight
    settings_late = UserSettings(
        daily_study_minutes=240,
        focus_duration=25,
        short_break_duration=5,
        long_break_duration=15,
        long_break_interval=4,
        preferred_start_time="22:00",
    )
    tl_late = build_daily_timeline(entries, settings_late)
    assert tl_late.crosses_midnight is True
    assert tl_late.warning_message is not None
    assert "midnight" in tl_late.warning_message.lower()


# ---------------------------------------------------------------------------
# Database schedule persistence, rollback, history, and stale-plan detection
# ---------------------------------------------------------------------------


def test_schedule_persistence_history_and_atomic_rollback(tmp_path: Path) -> None:
    db_path = tmp_path / "sched.db"
    init_db(db_path)

    today = date.today()
    s1 = create_subject("Calculus", today + timedelta(days=5), 4, "#4F46E5", db_path=db_path)
    s2 = create_subject("Chemistry", today + timedelta(days=8), 3, "#10B981", db_path=db_path)

    # Insert a historical plan entry before today
    yesterday = today - timedelta(days=1)
    hist_entry = PlanEntry(id=None, subject_id=s1.id, date=yesterday.isoformat(), planned_minutes=120)
    save_schedule([hist_entry], start_date=yesterday, replace_future=True, db_path=db_path)

    settings = UserSettings(daily_study_minutes=240)
    res = generate_schedule([s1, s2], settings, start_date=today)
    saved_n = save_schedule(res.entries, start_date=today, replace_future=True, db_path=db_path)
    assert saved_n == len(res.entries)

    # Historical entry preserved, future entries stored
    assert len(get_plan_entries_by_date(yesterday, db_path=db_path)) == 1
    assert len(get_plan_entries_by_date(today, db_path=db_path)) == 2
    assert len(get_plan_entries_by_subject(s1.id, db_path=db_path)) >= 2
    assert count_planned_days(db_path=db_path) == 1 + count_planned_days(start_date=today, db_path=db_path)
    assert get_total_planned_minutes(start_date=today, db_path=db_path) == 240 * 8

    # Duplicate prevention when replace_future=False
    with pytest.raises(DuplicateError):
        save_schedule(
            [PlanEntry(id=None, subject_id=s1.id, date=today.isoformat(), planned_minutes=60)],
            start_date=today,
            replace_future=False,
            db_path=db_path,
        )

    # Rollback on failed replacement (non-existent subject_id 9999 mid-batch preserves existing plan)
    before_count = get_total_planned_minutes(start_date=today, db_path=db_path)
    bad_batch = [
        PlanEntry(id=None, subject_id=s1.id, date=today.isoformat(), planned_minutes=50),
        PlanEntry(id=None, subject_id=9999, date=today.isoformat(), planned_minutes=50),
    ]
    with pytest.raises(NotFoundError):
        save_schedule(bad_batch, start_date=today, replace_future=True, db_path=db_path)
    assert get_total_planned_minutes(start_date=today, db_path=db_path) == before_count
    assert len(get_plan_entries_by_date(today, db_path=db_path)) == 2

    # Clear future keeps historical entry intact
    deleted = clear_future_schedule(today, db_path=db_path)
    assert deleted == saved_n
    assert len(get_plan_entries_by_date(yesterday, db_path=db_path)) == 1
    assert count_planned_days(start_date=today, db_path=db_path) == 0


def test_stale_plan_detection_across_changes(tmp_path: Path) -> None:
    db_path = tmp_path / "stale.db"
    init_db(db_path)
    today = date.today()

    s1 = create_subject("Biology", today + timedelta(days=6), 3, "#10B981", db_path=db_path)
    settings = UserSettings(daily_study_minutes=240)
    save_settings(settings, db_path=db_path)

    res = generate_schedule([s1], settings, start_date=today)
    save_schedule(res.entries, start_date=today, db_path=db_path)

    status = get_schedule_consistency_status(reference_date=today, db_path=db_path)
    assert status.has_future_plan is True
    assert status.is_stale is False
    assert status.preview_changed is False

    # Preview-only change (focus_duration, preferred_start_time) must NOT trigger stale-plan warning
    preview_settings = UserSettings(
        daily_study_minutes=240,
        focus_duration=45,
        preferred_start_time="19:00",
    )
    save_settings(preview_settings, db_path=db_path)
    status_preview = get_schedule_consistency_status(reference_date=today, db_path=db_path)
    assert status_preview.is_stale is False
    assert status_preview.preview_changed is True

    # Allocation change: difficulty updated -> stale = True
    update_subject(s1.id, s1.name, s1.exam_date, 5, s1.color, db_path=db_path)
    assert get_schedule_consistency_status(reference_date=today, db_path=db_path).is_stale is True

    # Regenerate clears stale flag
    subjects_now = list_subjects(db_path=db_path)
    res2 = generate_schedule(subjects_now, preview_settings, start_date=today)
    save_schedule(res2.entries, start_date=today, db_path=db_path)
    assert get_schedule_consistency_status(reference_date=today, db_path=db_path).is_stale is False

    # Adding a subject triggers stale = True
    s2 = create_subject("History", today + timedelta(days=4), 2, "#F59E0B", db_path=db_path)
    assert get_schedule_consistency_status(reference_date=today, db_path=db_path).is_stale is True

    # Deleting that subject restores consistency or regenerating clears it; test daily availability change too
    delete_subject(s2.id, db_path=db_path)
    save_settings(UserSettings(daily_study_minutes=300, focus_duration=45, preferred_start_time="19:00"), db_path=db_path)
    assert get_schedule_consistency_status(reference_date=today, db_path=db_path).is_stale is True


# ---------------------------------------------------------------------------
# Streamlit AppTest workflows for Schedule & Dashboard
# ---------------------------------------------------------------------------


def test_streamlit_schedule_generation_replacement_and_dashboard_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "ui_schedule.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    create_subject("Algorithms", today + timedelta(days=4), 5, "#4F46E5", db_path=db_path)
    create_subject("Networks", today + timedelta(days=6), 3, "#10B981", db_path=db_path)

    # Open Schedule page and generate initial plan
    at_sched = AppTest.from_file(str(PROJECT_ROOT / "pages" / "schedule.py"))
    at_sched.run()
    assert not at_sched.exception

    at_sched.button(key="schedule_generate_btn").click()
    at_sched.run()
    assert not at_sched.exception
    assert len(get_plan_entries_by_date(today, db_path=db_path)) == 2

    md = "\n".join(el.value for el in at_sched.markdown)
    assert "Algorithms" in md
    assert "Networks" in md

    # Clicking Generate again prompts confirmation before replacing existing future plan
    at_sched.button(key="schedule_generate_btn").click()
    at_sched.run()
    assert not at_sched.exception
    assert len(at_sched.warning) >= 1
    at_sched.button(key="confirm_replace_plan_btn").click()
    at_sched.run()
    assert not at_sched.exception

    # Dashboard shows today's scheduled subjects while keeping actual hours at 0.0 hrs
    at_dash = AppTest.from_file(str(PROJECT_ROOT / "pages" / "dashboard.py"))
    at_dash.run()
    assert not at_dash.exception
    dash_md = "\n".join(el.value for el in at_dash.markdown)
    assert "Algorithms" in dash_md
    assert "Planned Today" in dash_md
    assert "0.0 hrs" in dash_md
