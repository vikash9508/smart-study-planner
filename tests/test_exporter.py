"""Automated tests for Phase 7 iCalendar (.ics), CSV exports, and UI download flows."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from pathlib import Path
import pytest
from icalendar import Calendar
from streamlit.testing.v1 import AppTest

from planner.database import (
    create_subject,
    create_topic,
    init_db,
    save_schedule,
    save_settings,
    save_study_session,
)
from planner.exporter import (
    export_schedule_csv,
    export_schedule_to_ics,
    export_sessions_csv,
    export_subject_performance_csv,
    export_subjects_and_topics_csv,
    sanitize_csv_cell,
)
from planner.models import PlanEntry, StudySession, Subject, Topic, UserSettings
from planner.progress import DateRangePreset, compute_progress_report

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UTF8_BOM = b"\xef\xbb\xbf"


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


# ---------------------------------------------------------------------------
# Pure-Python iCalendar (.ics) Export Tests
# ---------------------------------------------------------------------------


def test_export_schedule_to_ics_subject_blocks_valid_utc() -> None:
    today = date(2026, 12, 8)
    exam = today + timedelta(days=5)
    settings = UserSettings(
        daily_study_minutes=120,
        focus_duration=25,
        short_break_duration=5,
        preferred_start_time="09:00",
        weekly_days_off=[],
    )
    subjects = [
        _subj(1, "Math", exam, difficulty=4),
        _subj(2, "Physics", exam, difficulty=2),
    ]
    entries = [
        _plan(today, 1, 80),
        _plan(today, 2, 40),
    ]

    res = export_schedule_to_ics(
        entries,
        subjects,
        settings,
        start_date=today,
        end_date=today,
        grouping="subject_blocks",
        include_breaks=False,
    )

    assert res.event_count == 2
    assert res.focus_event_count == 2
    assert res.break_event_count == 0
    assert res.total_focus_minutes == 120
    assert res.crosses_midnight is False

    cal = Calendar.from_ical(res.ics_bytes)
    assert str(cal.get("VERSION")) == "2.0"
    assert "Smart Study Planner" in str(cal.get("PRODID"))

    vevents = [c for c in cal.walk() if c.name == "VEVENT"]
    assert len(vevents) == 2
    for ev in vevents:
        dtstart = ev.decoded("DTSTART")
        dtend = ev.decoded("DTEND")
        assert dtstart.tzinfo is not None
        assert dtend > dtstart
        assert ev.get("UID")
        assert ev.get("SUMMARY")
        assert ev.get("DESCRIPTION")


def test_export_schedule_to_ics_individual_blocks_with_breaks_and_filter() -> None:
    today = date(2026, 12, 8)
    tomorrow = today + timedelta(days=1)
    exam = today + timedelta(days=4)
    settings = UserSettings(
        daily_study_minutes=120,
        focus_duration=25,
        short_break_duration=5,
        long_break_duration=15,
        long_break_interval=2,
        preferred_start_time="18:00",
    )
    subjects = [_subj(1, "Chemistry", exam, difficulty=3)]
    entries = [
        _plan(today, 1, 60),  # 2x25 + 1x10 => 3 focus blocks
        _plan(tomorrow, 1, 50),
    ]

    res = export_schedule_to_ics(
        entries,
        subjects,
        settings,
        start_date=today,
        end_date=today,
        grouping="individual_focus_blocks",
        include_breaks=True,
    )

    assert res.focus_event_count == 3
    assert res.break_event_count == 2
    assert res.event_count == 5
    assert res.total_focus_minutes == 60
    assert res.total_break_minutes == 20

    cal = Calendar.from_ical(res.ics_bytes)
    vevents = [c for c in cal.walk() if c.name == "VEVENT"]
    assert len(vevents) == 5
    summaries = [str(ev.get("SUMMARY")) for ev in vevents]
    assert any("Chemistry" in s for s in summaries)
    assert any("Break" in s for s in summaries)


def test_export_schedule_to_ics_midnight_crossing_and_empty_handling() -> None:
    today = date(2026, 12, 8)
    exam = today + timedelta(days=3)
    settings = UserSettings(
        daily_study_minutes=180,
        preferred_start_time="22:30",
        weekly_days_off=["Wednesday"],
    )
    subjects = [_subj(1, "Literature", exam, difficulty=3)]
    entries = [
        _plan(today, 1, 180),
        _plan(today + timedelta(days=1), 1, 0),
    ]

    res = export_schedule_to_ics(
        entries,
        subjects,
        settings,
        grouping="subject_blocks",
        include_breaks=False,
    )
    assert res.event_count == 1
    assert res.crosses_midnight is True
    assert today.isoformat() in res.midnight_dates
    assert any("midnight" in w.lower() for w in res.warnings)

    cal = Calendar.from_ical(res.ics_bytes)
    vevent = [c for c in cal.walk() if c.name == "VEVENT"][0]
    assert vevent.decoded("DTEND") > vevent.decoded("DTSTART")

    empty_res = export_schedule_to_ics(
        entries,
        subjects,
        settings,
        start_date=today + timedelta(days=10),
        end_date=today + timedelta(days=12),
    )
    assert empty_res.event_count == 0
    empty_cal = Calendar.from_ical(empty_res.ics_bytes)
    assert [c for c in empty_cal.walk() if c.name == "VEVENT"] == []
    assert empty_res.total_focus_minutes == 0


# ---------------------------------------------------------------------------
# Pure-Python CSV Export & Sanitization Tests
# ---------------------------------------------------------------------------


def test_csv_formula_injection_sanitization() -> None:
    assert sanitize_csv_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert sanitize_csv_cell("+cmd|'/c calc'!A0") == "'+cmd|'/c calc'!A0"
    assert sanitize_csv_cell("-10+2") == "'-10+2"
    assert sanitize_csv_cell("@HYPERLINK") == "'@HYPERLINK"
    assert sanitize_csv_cell("\t=1+1") == "'\t=1+1"
    assert sanitize_csv_cell("\r+1") == "'\r+1"
    assert sanitize_csv_cell("  =1+1") == "'  =1+1"
    assert sanitize_csv_cell("Normal Math") == "Normal Math"
    assert sanitize_csv_cell(42) == 42


def test_csv_exports_utf8_bom_and_edge_cases() -> None:
    today = date(2026, 12, 8)
    exam = today + timedelta(days=5)
    settings = UserSettings(daily_study_minutes=120, focus_duration=25)
    evil_subj = _subj(1, "=SUM(A1) Biology", exam, difficulty=4)
    clean_subj = _subj(2, "Chemistry", exam, difficulty=2)

    entries = [_plan(today, 1, 80)]
    sched_bytes = export_schedule_csv(
        entries,
        [evil_subj, clean_subj],
        settings,
        actual_seconds_by_key={(today.isoformat(), 1): 1500},
    )
    assert sched_bytes.startswith(UTF8_BOM)
    sched_rows = list(csv.reader(io.StringIO(sched_bytes.decode("utf-8-sig"))))
    assert sched_rows[0][0] == "Date"
    assert sched_rows[1][1] == "'=SUM(A1) Biology"
    assert sched_rows[1][5] == "25.0"

    sessions = [
        StudySession(
            id=10,
            subject_id=99,
            start_time=_local_dt(today, 10, 0).isoformat(),
            end_time=_local_dt(today, 10, 25).isoformat(),
            duration_minutes=25,
            actual_seconds=None,
            completion_type="completed",
            planned_duration_seconds=None,
            planned_date=None,
        )
    ]
    sess_bytes = export_sessions_csv(sessions, [evil_subj])
    assert sess_bytes.startswith(UTF8_BOM)
    sess_rows = list(csv.reader(io.StringIO(sess_bytes.decode("utf-8-sig"))))
    assert sess_rows[1][1] == "Subject #99"
    assert sess_rows[1][4] == "1500"
    assert sess_rows[1][6] == ""

    report = compute_progress_report(
        [evil_subj, clean_subj],
        [],
        entries,
        settings,
        preset=DateRangePreset.ALL_TIME,
        reference_date=today,
    )
    perf_bytes = export_subject_performance_csv(report.subject_rows)
    assert perf_bytes.startswith(UTF8_BOM)
    perf_rows = list(csv.reader(io.StringIO(perf_bytes.decode("utf-8-sig"))))
    assert any(r[0] == "'=SUM(A1) Biology" for r in perf_rows[1:])

    topics_bytes = export_subjects_and_topics_csv(
        [evil_subj, clean_subj],
        {
            1: [Topic(id=1, subject_id=1, name="+Cell Cycle", is_completed=True, created_at="2026-12-08T10:00:00")],
            2: [],
        },
    )
    assert topics_bytes.startswith(UTF8_BOM)
    topic_rows = list(csv.reader(io.StringIO(topics_bytes.decode("utf-8-sig"))))
    assert topic_rows[1][1] == "'=SUM(A1) Biology"
    assert topic_rows[1][5] == "'+Cell Cycle"
    assert topic_rows[2][1] == "Chemistry"
    assert topic_rows[2][5] == ""


# ---------------------------------------------------------------------------
# Streamlit AppTest Export Workflows
# ---------------------------------------------------------------------------


def test_streamlit_schedule_ics_and_midnight_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "export_sched.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    subj = create_subject("Astronomy", today + timedelta(days=3), 4, "#4F46E5", db_path=db_path)
    assert subj.id is not None
    settings = UserSettings(daily_study_minutes=180, preferred_start_time="22:30")
    save_settings(settings, db_path=db_path)
    save_schedule(
        [_plan(today, subj.id, 180)],
        start_date=today,
        replace_future=False,
        db_path=db_path,
    )

    at = AppTest.from_file(str(PROJECT_ROOT / "pages" / "schedule.py"))
    at.run()
    assert not at.exception
    assert any("midnight" in w.value.lower() for w in at.warning)
    dl_buttons = at.get("download_button")
    assert any("Download Calendar (.ics)" in str(b.proto.label) for b in dl_buttons)


def test_streamlit_progress_exports_all_filtered_sessions_across_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "export_prog.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    s1 = create_subject("Algorithms", today + timedelta(days=5), 4, "#4F46E5", db_path=db_path)
    s2 = create_subject("Ethics", today + timedelta(days=6), 2, "#10B981", db_path=db_path)
    assert s1.id is not None and s2.id is not None

    for idx in range(11):
        start_dt = _local_dt(today - timedelta(days=idx % 5), 10, idx)
        save_study_session(
            StudySession(
                id=None,
                subject_id=s1.id,
                start_time=start_dt.isoformat(),
                end_time=(start_dt + timedelta(minutes=25)).isoformat(),
                duration_minutes=25,
                actual_seconds=1500,
                completion_type="completed",
                session_uuid=f"prog-exp-{idx}",
            ),
            db_path=db_path,
        )
    save_study_session(
        StudySession(
            id=None,
            subject_id=s2.id,
            start_time=_local_dt(today, 14, 0).isoformat(),
            end_time=_local_dt(today, 14, 25).isoformat(),
            duration_minutes=25,
            actual_seconds=1500,
            completion_type="finished_early",
            session_uuid="prog-exp-early",
        ),
        db_path=db_path,
    )

    at = AppTest.from_file(str(PROJECT_ROOT / "pages" / "progress.py"))
    at.run()
    assert not at.exception

    dl_labels = [str(b.proto.label) for b in at.get("download_button")]
    assert any("Export CSV (12)" in lbl for lbl in dl_labels)
    assert any("Download Subject Performance CSV (2 subjects)" in lbl for lbl in dl_labels)

    at.selectbox(key="history_completion_filter").select("finished_early").run()
    assert not at.exception
    dl_labels_filtered = [str(b.proto.label) for b in at.get("download_button")]
    assert any("Export CSV (1)" in lbl for lbl in dl_labels_filtered)


def test_streamlit_settings_export_center_empty_and_populated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "export_settings.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    at_empty = AppTest.from_file(str(PROJECT_ROOT / "pages" / "settings.py"))
    at_empty.run()
    assert not at_empty.exception
    assert len(at_empty.get("download_button")) == 0
    for key in (
        "settings_export_schedule_csv_empty",
        "settings_export_sessions_csv_empty",
        "settings_export_perf_csv_empty",
        "settings_export_ics_empty",
        "settings_export_subjects_csv_empty",
    ):
        assert at_empty.button(key=key).disabled is True

    today = date.today()
    subj = create_subject("Physics", today + timedelta(days=4), 5, "#4F46E5", db_path=db_path)
    assert subj.id is not None
    create_topic(subj.id, "Kinematics", db_path=db_path)
    save_schedule(
        [_plan(today, subj.id, 90)],
        start_date=today,
        replace_future=False,
        db_path=db_path,
    )
    save_study_session(
        StudySession(
            id=None,
            subject_id=subj.id,
            start_time=_local_dt(today, 9, 0).isoformat(),
            end_time=_local_dt(today, 9, 25).isoformat(),
            duration_minutes=25,
            actual_seconds=1500,
            completion_type="completed",
            session_uuid="settings-exp-1",
        ),
        db_path=db_path,
    )

    at_full = AppTest.from_file(str(PROJECT_ROOT / "pages" / "settings.py"))
    at_full.run()
    assert not at_full.exception
    dl_keys = {b.key for b in at_full.get("download_button")}
    assert dl_keys == {
        "settings_export_schedule_csv",
        "settings_export_sessions_csv",
        "settings_export_perf_csv",
        "settings_export_ics",
        "settings_export_subjects_csv",
    }
