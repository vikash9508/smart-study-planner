"""Pure-Python iCalendar (.ics) and CSV export engine for Smart Study Planner.

All exports are generated in memory as bytes without temporary filesystem files.
CSV string cells are sanitized against spreadsheet formula injection.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import io
from typing import Mapping, Sequence

from icalendar import Calendar, Event

from planner.models import (
    PlanEntry,
    StudySession,
    Subject,
    Topic,
    UserSettings,
    ValidationError,
    validate_iso_date,
)
from planner.progress import SubjectPerformanceRow
from planner.scheduler import build_daily_timeline, convert_minutes_to_focus_blocks

APP_PRODID = "-//Smart Study Planner//Study Schedule//EN"
FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True, slots=True)
class CalendarExportResult:
    """In-memory iCalendar export bytes plus preview & validation metadata."""

    ics_bytes: bytes
    event_count: int
    focus_event_count: int
    break_event_count: int
    total_focus_minutes: int
    total_break_minutes: int
    crosses_midnight: bool
    midnight_dates: list[str]
    timezone_label: str
    warnings: list[str]


def sanitize_csv_cell(value: object) -> object:
    """Neutralize spreadsheet formula injection on string cells while keeping numbers."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    if text and (
        text[0] in FORMULA_TRIGGER_CHARS
        or text.lstrip()[:1] in ("=", "+", "-", "@")
    ):
        return f"'{text}"
    return text


def _rows_to_csv_bytes(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL)
    writer.writerow([sanitize_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    return buf.getvalue().encode("utf-8-sig")


def _resolve_local_tz(local_tz=None):
    return local_tz or datetime.now().astimezone().tzinfo


def _timezone_display_label(tz) -> str:
    now_local = datetime.now(tz)
    offset = now_local.utcoffset()
    name = now_local.tzname() or "Local"
    if offset is None:
        return name
    total_mins = int(offset.total_seconds() // 60)
    sign = "+" if total_mins >= 0 else "-"
    abs_mins = abs(total_mins)
    hh, mm = divmod(abs_mins, 60)
    return f"{name} (UTC{sign}{hh:02d}:{mm:02d})"


def _is_revision_priority(subject: Subject, study_day: date) -> bool:
    return (date.fromisoformat(subject.exam_date) - study_day).days == 1


def export_schedule_to_ics(
    entries: Sequence[PlanEntry],
    subjects: Sequence[Subject],
    settings: UserSettings,
    *,
    start_date: date | str | None = None,
    end_date: date | str | None = None,
    grouping: str = "subject_blocks",
    include_breaks: bool = False,
    local_tz=None,
    dtstamp: datetime | None = None,
) -> CalendarExportResult:
    """Generate RFC 5545 iCalendar bytes in UTC from scheduled plan entries."""
    validated = settings.validate()
    if grouping not in {"subject_blocks", "individual_focus_blocks"}:
        raise ValidationError(f"Unsupported calendar grouping option: {grouping!r}.")

    start_iso = (
        validate_iso_date(start_date, allow_past=True, field_label="Export start date")
        if start_date is not None
        else None
    )
    end_iso = (
        validate_iso_date(end_date, allow_past=True, field_label="Export end date")
        if end_date is not None
        else None
    )
    if start_iso is not None and end_iso is not None and end_iso < start_iso:
        raise ValidationError("Export start date cannot be later than end date.")

    tz = _resolve_local_tz(local_tz)
    tz_label = _timezone_display_label(tz)
    stamp_utc = (
        dtstamp.astimezone(timezone.utc)
        if dtstamp is not None
        else datetime.now(timezone.utc).replace(microsecond=0)
    )

    subject_map = {s.id: s for s in subjects if s.id is not None}
    entries_by_day: dict[str, list[PlanEntry]] = {}
    for entry in entries:
        if entry.planned_minutes <= 0 or entry.subject_id not in subject_map:
            continue
        if start_iso is not None and entry.date < start_iso:
            continue
        if end_iso is not None and entry.date > end_iso:
            continue
        entries_by_day.setdefault(entry.date, []).append(entry)

    cal = Calendar()
    cal.add("version", "2.0")
    cal.add("prodid", APP_PRODID)
    cal.add("calscale", "GREGORIAN")
    cal.add("x-wr-calname", "Smart Study Planner")

    start_h, start_m = (int(p) for p in validated.preferred_start_time.split(":"))
    focus_event_count = 0
    break_event_count = 0
    total_focus_minutes = 0
    total_break_minutes = 0
    midnight_dates: list[str] = []

    for day_iso in sorted(entries_by_day.keys()):
        day_entries = sorted(
            entries_by_day[day_iso],
            key=lambda e: (-e.planned_minutes, e.subject_id),
        )
        day_dt = date.fromisoformat(day_iso)
        day_start_dt = datetime.combine(day_dt, time(start_h, start_m), tzinfo=tz)
        midnight_boundary = datetime.combine(
            day_dt + timedelta(days=1), time(0, 0), tzinfo=tz
        )
        day_crossed_midnight = False

        if grouping == "individual_focus_blocks":
            timeline = build_daily_timeline(day_entries, validated)
            cursor_dt = day_start_dt
            block_seq_by_subj: dict[int, int] = {}
            break_seq = 0

            for slot in timeline.slots:
                slot_start = cursor_dt
                slot_end = cursor_dt + timedelta(minutes=slot.duration_minutes)
                cursor_dt = slot_end

                if slot.duration_minutes <= 0:
                    continue

                if slot.slot_type == "focus" and slot.subject_id is not None:
                    subj = subject_map[slot.subject_id]
                    block_seq_by_subj[subj.id] = block_seq_by_subj.get(subj.id, 0) + 1
                    b_idx = block_seq_by_subj[subj.id]
                    is_rev = _is_revision_priority(subj, day_dt)
                    block_kind = "Partial Focus Block" if slot.is_partial else "Full Focus Block"

                    ev = Event()
                    ev.add(
                        "uid",
                        f"ssp-focus-{day_iso}-s{subj.id}-b{b_idx}@smartstudyplanner.local",
                    )
                    ev.add("dtstamp", stamp_utc)
                    ev.add("dtstart", slot_start.astimezone(timezone.utc))
                    ev.add("dtend", slot_end.astimezone(timezone.utc))
                    ev.add("summary", f"Study: {subj.name}")
                    ev.add(
                        "description",
                        "\n".join(
                            [
                                f"Block Type: {block_kind}",
                                f"Planned Focus Duration: {slot.duration_minutes} minutes",
                                f"Difficulty: {subj.difficulty}/5",
                                f"Examination Date: {subj.exam_date}",
                                f"Revision Priority (1.5x): {'Yes' if is_rev else 'No'}",
                                f"Local Schedule Timezone: {tz_label}",
                                "Generated by Smart Study Planner",
                            ]
                        ),
                    )
                    cal.add_component(ev)
                    focus_event_count += 1
                    total_focus_minutes += slot.duration_minutes
                    if slot_end > midnight_boundary:
                        day_crossed_midnight = True

                elif slot.slot_type == "break" and include_breaks:
                    break_seq += 1
                    ev = Event()
                    ev.add(
                        "uid",
                        f"ssp-break-{day_iso}-seq{break_seq}@smartstudyplanner.local",
                    )
                    ev.add("dtstamp", stamp_utc)
                    ev.add("dtstart", slot_start.astimezone(timezone.utc))
                    ev.add("dtend", slot_end.astimezone(timezone.utc))
                    ev.add("summary", f"{slot.label} ({slot.duration_minutes}m)")
                    ev.add(
                        "description",
                        "\n".join(
                            [
                                f"Break Interval: {slot.label}",
                                f"Duration: {slot.duration_minutes} minutes (not counted as study)",
                                "Generated by Smart Study Planner",
                            ]
                        ),
                    )
                    cal.add_component(ev)
                    break_event_count += 1
                    total_break_minutes += slot.duration_minutes
                    if slot_end > midnight_boundary:
                        day_crossed_midnight = True

        else:
            # Subject-level study blocks
            cursor_dt = day_start_dt
            for idx, entry in enumerate(day_entries):
                subj = subject_map[entry.subject_id]
                slot_start = cursor_dt
                slot_end = cursor_dt + timedelta(minutes=entry.planned_minutes)
                cursor_dt = slot_end
                is_rev = _is_revision_priority(subj, day_dt)
                breakdown = convert_minutes_to_focus_blocks(
                    entry.planned_minutes, validated.focus_duration, subject_id=subj.id
                )

                ev = Event()
                ev.add(
                    "uid",
                    f"ssp-subj-{day_iso}-s{subj.id}@smartstudyplanner.local",
                )
                ev.add("dtstamp", stamp_utc)
                ev.add("dtstart", slot_start.astimezone(timezone.utc))
                ev.add("dtend", slot_end.astimezone(timezone.utc))
                ev.add("summary", f"Study: {subj.name}")
                ev.add(
                    "description",
                    "\n".join(
                        [
                            f"Planned Focus Duration: {entry.planned_minutes} minutes",
                            (
                                f"Pomodoro Breakdown: {breakdown.full_blocks} full x {validated.focus_duration}m"
                                + (
                                    f" + {breakdown.partial_block_minutes}m partial"
                                    if breakdown.partial_block_minutes > 0
                                    else ""
                                )
                            ),
                            f"Difficulty: {subj.difficulty}/5",
                            f"Examination Date: {subj.exam_date}",
                            f"Revision Priority (1.5x): {'Yes' if is_rev else 'No'}",
                            f"Local Schedule Timezone: {tz_label}",
                            "Generated by Smart Study Planner",
                        ]
                    ),
                )
                cal.add_component(ev)
                focus_event_count += 1
                total_focus_minutes += entry.planned_minutes
                if slot_end > midnight_boundary:
                    day_crossed_midnight = True

                if include_breaks and idx < len(day_entries) - 1:
                    brk_start = cursor_dt
                    brk_end = cursor_dt + timedelta(minutes=validated.short_break_duration)
                    cursor_dt = brk_end
                    brk_ev = Event()
                    brk_ev.add(
                        "uid",
                        f"ssp-subj-break-{day_iso}-seq{idx + 1}@smartstudyplanner.local",
                    )
                    brk_ev.add("dtstamp", stamp_utc)
                    brk_ev.add("dtstart", brk_start.astimezone(timezone.utc))
                    brk_ev.add("dtend", brk_end.astimezone(timezone.utc))
                    brk_ev.add(
                        "summary",
                        f"Short Break ({validated.short_break_duration}m)",
                    )
                    brk_ev.add(
                        "description",
                        "Break between subjects (not counted as study)\nGenerated by Smart Study Planner",
                    )
                    cal.add_component(brk_ev)
                    break_event_count += 1
                    total_break_minutes += validated.short_break_duration
                    if brk_end > midnight_boundary:
                        day_crossed_midnight = True

        if day_crossed_midnight:
            midnight_dates.append(day_iso)

    warnings: list[str] = []
    if midnight_dates:
        warnings.append(
            f"{len(midnight_dates)} scheduled day(s) cross local midnight "
            f"({', '.join(midnight_dates[:3])}{'...' if len(midnight_dates) > 3 else ''}). "
            "Exported events continue accurately into the next calendar day."
        )

    return CalendarExportResult(
        ics_bytes=cal.to_ical(),
        event_count=focus_event_count + break_event_count,
        focus_event_count=focus_event_count,
        break_event_count=break_event_count,
        total_focus_minutes=total_focus_minutes,
        total_break_minutes=total_break_minutes,
        crosses_midnight=bool(midnight_dates),
        midnight_dates=midnight_dates,
        timezone_label=tz_label,
        warnings=warnings,
    )


def export_schedule_csv(
    entries: Sequence[PlanEntry],
    subjects: Sequence[Subject],
    settings: UserSettings,
    *,
    actual_seconds_by_key: Mapping[tuple[str, int], int] | None = None,
) -> bytes:
    """Export study schedule entries as UTF-8 BOM CSV."""
    validated = settings.validate()
    subject_map = {s.id: s for s in subjects if s.id is not None}
    headers = [
        "Date",
        "Subject",
        "Examination Date",
        "Difficulty",
        "Planned Study Minutes",
        "Actual Study Minutes",
        "Full Focus Blocks",
        "Partial Focus Block Minutes",
        "Revision Priority",
    ]

    rows: list[list[object]] = []
    sorted_entries = sorted(
        entries,
        key=lambda e: (e.date, -e.planned_minutes, e.subject_id),
    )
    for entry in sorted_entries:
        subj = subject_map.get(entry.subject_id)
        if subj is None:
            continue
        day_dt = date.fromisoformat(entry.date)
        breakdown = convert_minutes_to_focus_blocks(
            entry.planned_minutes, validated.focus_duration, subject_id=entry.subject_id
        )
        actual_sec = (
            actual_seconds_by_key.get((entry.date, entry.subject_id), 0)
            if actual_seconds_by_key is not None
            else 0
        )
        actual_min = round(actual_sec / 60.0, 2) if actual_sec > 0 else 0
        rows.append(
            [
                entry.date,
                subj.name,
                subj.exam_date,
                subj.difficulty,
                entry.planned_minutes,
                actual_min,
                breakdown.full_blocks,
                breakdown.partial_block_minutes,
                "Yes" if _is_revision_priority(subj, day_dt) else "No",
            ]
        )

    return _rows_to_csv_bytes(headers, rows)


def export_sessions_csv(
    sessions: Sequence[StudySession],
    subjects: Sequence[Subject],
) -> bytes:
    """Export study session history records (preserving legacy sessions) as UTF-8 BOM CSV."""
    subject_map = {s.id: s for s in subjects if s.id is not None}
    headers = [
        "Session Identifier",
        "Subject",
        "Start Timestamp",
        "End Timestamp",
        "Actual Focused Seconds",
        "Actual Study Minutes",
        "Planned Duration Minutes",
        "Completion Type",
        "Planned Study Date",
    ]

    rows: list[list[object]] = []
    for sess in sessions:
        subj = subject_map.get(sess.subject_id)
        subj_name = subj.name if subj is not None else f"Subject #{sess.subject_id}"
        eff_sec = sess.effective_seconds
        eff_min = round(eff_sec / 60.0, 2)
        planned_min = (
            round(sess.planned_duration_seconds / 60.0, 2)
            if sess.planned_duration_seconds is not None
            else ""
        )
        identifier = sess.session_uuid or f"legacy-{sess.id}"
        rows.append(
            [
                identifier,
                subj_name,
                sess.start_time,
                sess.end_time or "",
                eff_sec,
                eff_min,
                planned_min,
                sess.completion_type,
                sess.planned_date or "",
            ]
        )

    return _rows_to_csv_bytes(headers, rows)


def export_subject_performance_csv(
    performance_rows: Sequence[SubjectPerformanceRow],
) -> bytes:
    """Export subject performance metrics distinguishing period stats from live syllabus."""
    headers = [
        "Subject",
        "Examination Date",
        "Difficulty",
        "Planned Study Minutes (Period)",
        "Actual Focused Minutes (Period)",
        "Adherence Percentage (Period)",
        "Deficit Minutes (Period)",
        "Surplus Minutes (Period)",
        "Session Count (Period)",
        "Completed Topics (Live Snapshot)",
        "Total Topics (Live Snapshot)",
        "Syllabus Completion Percentage (Live Snapshot)",
    ]

    rows: list[list[object]] = []
    for r in performance_rows:
        rows.append(
            [
                r.name,
                r.exam_date,
                r.difficulty,
                round(r.planned_seconds / 60.0, 2),
                round(r.actual_seconds / 60.0, 2),
                r.adherence_pct if r.adherence_pct is not None else "Not Applicable",
                round(r.deficit_seconds / 60.0, 2),
                round(r.extra_seconds / 60.0, 2),
                r.session_count,
                r.completed_topics,
                r.total_topics,
                r.syllabus_pct if r.syllabus_pct is not None else "No topics",
            ]
        )

    return _rows_to_csv_bytes(headers, rows)


def export_subjects_and_topics_csv(
    subjects: Sequence[Subject],
    topics_by_subject: Mapping[int, Sequence[Topic]],
) -> bytes:
    """Export subjects and their syllabus topics as UTF-8 BOM CSV."""
    headers = [
        "Subject ID",
        "Subject",
        "Examination Date",
        "Difficulty",
        "Color",
        "Topic",
        "Topic Completed",
        "Topic Created At",
    ]

    rows: list[list[object]] = []
    for subj in subjects:
        if subj.id is None:
            continue
        topics = topics_by_subject.get(subj.id, ())
        if not topics:
            rows.append(
                [
                    subj.id,
                    subj.name,
                    subj.exam_date,
                    subj.difficulty,
                    subj.color,
                    "",
                    "",
                    "",
                ]
            )
        else:
            for topic in topics:
                rows.append(
                    [
                        subj.id,
                        subj.name,
                        subj.exam_date,
                        subj.difficulty,
                        subj.color,
                        topic.name,
                        "Yes" if topic.is_completed else "No",
                        topic.created_at,
                    ]
                )

    return _rows_to_csv_bytes(headers, rows)
