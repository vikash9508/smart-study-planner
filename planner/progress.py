"""Pure-Python progress analytics engine for Smart Study Planner.

This module is independent of Streamlit and SQLite. It derives study metrics,
date-range filters, planned-vs-actual comparisons, goal completion, streaks,
GitHub-style consistency heatmaps, syllabus snapshots, session history views,
and deterministic rule-based insights directly from domain models.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Sequence

import pandas as pd

from planner.database import (
    calculate_study_streak,
    split_session_seconds_by_local_date,
)
from planner.models import (
    PlanEntry,
    SessionRecordView,
    StudySession,
    Subject,
    UserSettings,
    ValidationError,
    validate_iso_date,
)


class DateRangePreset(str, Enum):
    """Supported date-range filter presets."""

    TODAY = "Today"
    LAST_7_DAYS = "Last 7 days"
    LAST_30_DAYS = "Last 30 days"
    THIS_MONTH = "This month"
    ALL_TIME = "All time"
    CUSTOM = "Custom range"


@dataclass(frozen=True, slots=True)
class DateRangeWindow:
    """Resolved inclusive local calendar date window."""

    preset: str
    start_date: date
    end_date: date
    effective_historical_end: date
    includes_today: bool
    includes_future: bool
    has_historical_span: bool


@dataclass(frozen=True, slots=True)
class PeriodComparison:
    """Planned versus actual comparison for a day, week, or month bucket."""

    period_key: str
    label: str
    planned_seconds: int
    actual_seconds: int
    deficit_seconds: int
    extra_seconds: int
    adherence_pct: float | None
    is_in_progress: bool


@dataclass(frozen=True, slots=True)
class GoalAnalytics:
    """Daily study-goal achievement metrics evaluated against current settings."""

    daily_goal_minutes: int
    eligible_days_count: int
    achieved_days: int
    missed_days: int
    today_in_progress: bool
    goal_success_rate: float | None
    average_daily_seconds: float
    disclosure: str


@dataclass(frozen=True, slots=True)
class SubjectPerformanceRow:
    """Per-subject study time, adherence, deficit, and live syllabus snapshot."""

    subject_id: int
    name: str
    color: str
    difficulty: int
    exam_date: str
    days_until_exam: int
    actual_seconds: int
    planned_seconds: int
    deficit_seconds: int
    extra_seconds: int
    adherence_pct: float | None
    share_pct: float
    session_count: int
    completed_topics: int
    total_topics: int
    syllabus_pct: float | None


@dataclass(frozen=True, slots=True)
class StreakSummary:
    """Lifetime study streak and consistency metrics."""

    current_streak: int
    longest_streak: int
    distinct_studied_days: int
    last_study_date: str | None
    weekly_consistency_pct: float
    disclosure: str


@dataclass(frozen=True, slots=True)
class HeatmapDayCell:
    """Single local calendar day cell for the study consistency heatmap."""

    date: date
    date_iso: str
    minutes: float
    session_count: int
    is_day_off: bool
    is_future: bool
    week_index: int
    weekday_index: int


@dataclass(frozen=True, slots=True)
class SessionHistoryPage:
    """Paginated session history result."""

    items: list[SessionRecordView]
    total_count: int
    page: int
    page_size: int
    total_pages: int


@dataclass(frozen=True, slots=True)
class ProgressReport:
    """Complete analytics payload for Progress and Dashboard views."""

    date_window: DateRangeWindow
    total_actual_seconds: int
    total_sessions: int
    completed_sessions: int
    early_finished_sessions: int
    total_planned_seconds: int
    upcoming_planned_seconds: int
    adherence_pct: float | None
    average_session_seconds: float
    goal_analytics: GoalAnalytics
    streaks: StreakSummary
    lifetime_total_seconds: int
    lifetime_total_sessions: int
    activity_granularity: str
    period_comparisons: list[PeriodComparison]
    subject_rows: list[SubjectPerformanceRow]
    most_studied_subject: SubjectPerformanceRow | None
    largest_deficit_subject: SubjectPerformanceRow | None
    overall_completed_topics: int
    overall_total_topics: int
    overall_syllabus_pct: float | None
    insights: list[str]


def format_duration_compact(total_seconds: float | int) -> str:
    """Format seconds cleanly as 'Xh Ym' or 'Xm' or 'Xs'."""
    secs = max(0, int(round(total_seconds)))
    hours, rem = divmod(secs, 3600)
    mins, sec = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m" if sec == 0 else f"{mins}m {sec:02d}s"
    return f"{sec}s"


def _compute_adherence(actual_seconds: int, planned_seconds: int) -> float | None:
    if planned_seconds <= 0:
        return None
    return round((actual_seconds / planned_seconds) * 100.0, 1)


def _session_local_start(session: StudySession, local_tz=None) -> datetime:
    tz = local_tz or datetime.now().astimezone().tzinfo
    dt = datetime.fromisoformat(session.start_time.strip())
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)


def calculate_longest_streak(
    active_dates: set[date],
    *,
    weekly_days_off: Sequence[str] = (),
) -> int:
    """Compute longest consecutive study streak, bridging scheduled weekly days off."""
    if not active_dates:
        return 0

    days_off = set(weekly_days_off)
    ordered = sorted(active_dates)
    longest = 1
    current = 1

    for idx in range(1, len(ordered)):
        prev_day = ordered[idx - 1]
        curr_day = ordered[idx]
        gap_day = prev_day + timedelta(days=1)
        bridged_cleanly = True
        while gap_day < curr_day:
            if gap_day.strftime("%A") not in days_off:
                bridged_cleanly = False
                break
            gap_day += timedelta(days=1)
        if bridged_cleanly:
            current += 1
        else:
            current = 1
        if current > longest:
            longest = current

    return longest


def resolve_date_range(
    preset: str | DateRangePreset,
    *,
    custom_start: date | str | None = None,
    custom_end: date | str | None = None,
    reference_date: date | None = None,
    earliest_activity_date: date | None = None,
) -> DateRangeWindow:
    """Resolve a preset or custom date range into inclusive local calendar bounds."""
    today = reference_date or date.today()
    preset_val = preset.value if isinstance(preset, DateRangePreset) else str(preset)

    if preset_val == DateRangePreset.TODAY.value:
        start_d, end_d = today, today
    elif preset_val == DateRangePreset.LAST_7_DAYS.value:
        start_d, end_d = today - timedelta(days=6), today
    elif preset_val == DateRangePreset.LAST_30_DAYS.value:
        start_d, end_d = today - timedelta(days=29), today
    elif preset_val == DateRangePreset.THIS_MONTH.value:
        start_d, end_d = today.replace(day=1), today
    elif preset_val == DateRangePreset.ALL_TIME.value:
        start_d = min(earliest_activity_date, today) if earliest_activity_date else today
        end_d = today
    elif preset_val == DateRangePreset.CUSTOM.value:
        if custom_start is None or custom_end is None:
            raise ValidationError("Custom date range requires both start and end dates.")
        start_iso = validate_iso_date(
            custom_start, allow_past=True, field_label="Start date"
        )
        end_iso = validate_iso_date(
            custom_end, allow_past=True, field_label="End date"
        )
        start_d = date.fromisoformat(start_iso)
        end_d = date.fromisoformat(end_iso)
        if start_d > end_d:
            raise ValidationError("Start date cannot be later than end date.")
    else:
        raise ValidationError(f"Unsupported date range preset: {preset_val!r}.")

    effective_end = min(end_d, today)
    return DateRangeWindow(
        preset=preset_val,
        start_date=start_d,
        end_date=end_d,
        effective_historical_end=effective_end,
        includes_today=(start_d <= today <= end_d),
        includes_future=(end_d > today),
        has_historical_span=(start_d <= effective_end),
    )


def _choose_granularity(start_d: date, end_d: date) -> str:
    span_days = (end_d - start_d).days + 1
    if span_days <= 21:
        return "Daily"
    if span_days <= 120:
        return "Weekly"
    return "Monthly"


def _bucket_for_day(day_dt: date, granularity: str) -> tuple[str, str]:
    if granularity == "Daily":
        return day_dt.isoformat(), day_dt.strftime("%b %d")
    if granularity == "Weekly":
        week_start = day_dt - timedelta(days=day_dt.weekday())
        return week_start.isoformat(), f"Wk {week_start.strftime('%b %d')}"
    month_key = day_dt.strftime("%Y-%m")
    return month_key, day_dt.strftime("%b %Y")


def _build_period_comparisons(
    day_actual: dict[date, int],
    day_planned: dict[date, int],
    window: DateRangeWindow,
    granularity: str,
    today: date,
) -> list[PeriodComparison]:
    if not window.has_historical_span:
        return []

    buckets: dict[str, dict[str, object]] = {}
    cursor = window.start_date
    while cursor <= window.effective_historical_end:
        key, label = _bucket_for_day(cursor, granularity)
        if key not in buckets:
            buckets[key] = {
                "label": label,
                "planned": 0,
                "actual": 0,
                "in_progress": False,
            }
        bucket = buckets[key]
        bucket["planned"] = int(bucket["planned"]) + day_planned.get(cursor, 0)
        bucket["actual"] = int(bucket["actual"]) + day_actual.get(cursor, 0)
        if cursor == today:
            bucket["in_progress"] = True
        cursor += timedelta(days=1)

    rows: list[PeriodComparison] = []
    for key in sorted(buckets.keys()):
        b = buckets[key]
        p_sec = int(b["planned"])
        a_sec = int(b["actual"])
        rows.append(
            PeriodComparison(
                period_key=key,
                label=str(b["label"]),
                planned_seconds=p_sec,
                actual_seconds=a_sec,
                deficit_seconds=max(0, p_sec - a_sec),
                extra_seconds=max(0, a_sec - p_sec),
                adherence_pct=_compute_adherence(a_sec, p_sec),
                is_in_progress=bool(b["in_progress"]),
            )
        )
    return rows


def _compute_goal_analytics(
    day_actual: dict[date, int],
    window: DateRangeWindow,
    settings: UserSettings,
    today: date,
) -> GoalAnalytics:
    goal_seconds = settings.daily_study_minutes * 60
    days_off = set(settings.weekly_days_off)
    disclosure = (
        f"Evaluated using current settings ({settings.formatted_daily_availability}/day; "
        "historical target snapshots are not stored separately)."
    )

    if not window.has_historical_span:
        return GoalAnalytics(
            daily_goal_minutes=settings.daily_study_minutes,
            eligible_days_count=0,
            achieved_days=0,
            missed_days=0,
            today_in_progress=False,
            goal_success_rate=None,
            average_daily_seconds=0.0,
            disclosure=disclosure,
        )

    eligible_days = 0
    achieved_days = 0
    missed_days = 0
    today_in_progress = False
    total_actual = 0
    total_span_days = (window.effective_historical_end - window.start_date).days + 1

    cursor = window.start_date
    while cursor <= window.effective_historical_end:
        actual_sec = day_actual.get(cursor, 0)
        total_actual += actual_sec
        is_rest = cursor.strftime("%A") in days_off

        if not is_rest:
            if cursor == today:
                if actual_sec >= goal_seconds:
                    eligible_days += 1
                    achieved_days += 1
                else:
                    # Do not penalize an unfinished current day as a missed goal.
                    today_in_progress = True
            else:
                eligible_days += 1
                if actual_sec >= goal_seconds:
                    achieved_days += 1
                else:
                    missed_days += 1

        cursor += timedelta(days=1)

    success_rate = (
        round((achieved_days / eligible_days) * 100.0, 1)
        if eligible_days > 0
        else None
    )
    avg_daily = total_actual / total_span_days if total_span_days > 0 else 0.0

    return GoalAnalytics(
        daily_goal_minutes=settings.daily_study_minutes,
        eligible_days_count=eligible_days,
        achieved_days=achieved_days,
        missed_days=missed_days,
        today_in_progress=today_in_progress,
        goal_success_rate=success_rate,
        average_daily_seconds=avg_daily,
        disclosure=disclosure,
    )


def build_study_heatmap_grid(
    sessions: Sequence[StudySession],
    settings: UserSettings,
    *,
    weeks: int = 12,
    reference_date: date | None = None,
    local_tz=None,
) -> list[HeatmapDayCell]:
    """Build a Monday-to-Sunday GitHub-style study grid covering ``weeks`` weeks."""
    if not 1 <= weeks <= 52:
        raise ValidationError("Heatmap duration must be between 1 and 52 weeks.")

    validated = settings.validate()
    today = reference_date or date.today()
    days_off = set(validated.weekly_days_off)

    current_week_monday = today - timedelta(days=today.weekday())
    grid_start = current_week_monday - timedelta(weeks=weeks - 1)
    grid_end = current_week_monday + timedelta(days=6)

    seconds_by_day: dict[date, int] = {}
    session_count_by_day: dict[date, int] = {}

    for sess in sessions:
        splits = split_session_seconds_by_local_date(sess, local_tz=local_tz)
        for day_iso, sec in splits.items():
            if sec <= 0:
                continue
            d = date.fromisoformat(day_iso)
            if grid_start <= d <= today:
                seconds_by_day[d] = seconds_by_day.get(d, 0) + sec
                session_count_by_day[d] = session_count_by_day.get(d, 0) + 1

    cells: list[HeatmapDayCell] = []
    cursor = grid_start
    while cursor <= grid_end:
        offset_days = (cursor - grid_start).days
        week_idx = offset_days // 7
        weekday_idx = cursor.weekday()
        is_future = cursor > today
        sec = 0 if is_future else seconds_by_day.get(cursor, 0)
        cnt = 0 if is_future else session_count_by_day.get(cursor, 0)
        cells.append(
            HeatmapDayCell(
                date=cursor,
                date_iso=cursor.isoformat(),
                minutes=round(sec / 60.0, 1),
                session_count=cnt,
                is_day_off=cursor.strftime("%A") in days_off,
                is_future=is_future,
                week_index=week_idx,
                weekday_index=weekday_idx,
            )
        )
        cursor += timedelta(days=1)

    return cells


def filter_and_paginate_sessions(
    sessions: Sequence[StudySession],
    subject_map: dict[int, Subject],
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    subject_id: int | None = None,
    completion_type: str = "all",
    search_query: str = "",
    sort_order: str = "newest",
    page: int = 1,
    page_size: int = 10,
    local_tz=None,
) -> SessionHistoryPage:
    """Filter, sort, and paginate study sessions while preserving cross-midnight rows."""
    if page_size <= 0:
        raise ValidationError("Page size must be a positive integer.")
    if completion_type not in {"all", "completed", "finished_early"}:
        raise ValidationError(f"Invalid completion filter: {completion_type!r}.")
    if sort_order not in {"newest", "oldest"}:
        raise ValidationError(f"Invalid sort order: {sort_order!r}.")

    start_iso = start_date.isoformat() if start_date else None
    end_iso = end_date.isoformat() if end_date else None
    query_cf = search_query.strip().casefold()

    filtered: list[SessionRecordView] = []
    for sess in sessions:
        if subject_id is not None and sess.subject_id != subject_id:
            continue
        if completion_type != "all" and sess.completion_type != completion_type:
            continue

        subj = subject_map.get(sess.subject_id)
        subj_name = subj.name if subj is not None else f"Subject #{sess.subject_id}"
        subj_color = subj.color if subj is not None else "#64748B"

        if query_cf and query_cf not in subj_name.casefold():
            continue

        if start_iso is not None or end_iso is not None:
            day_keys = split_session_seconds_by_local_date(sess, local_tz=local_tz).keys()
            in_range = any(
                (start_iso is None or d >= start_iso)
                and (end_iso is None or d <= end_iso)
                for d in day_keys
            )
            if not in_range:
                continue

        filtered.append(
            SessionRecordView(
                session=sess,
                subject_name=subj_name,
                subject_color=subj_color,
            )
        )

    reverse_sort = sort_order == "newest"
    filtered.sort(
        key=lambda rec: (
            _session_local_start(rec.session, local_tz=local_tz),
            rec.session.id or 0,
        ),
        reverse=reverse_sort,
    )

    total_count = len(filtered)
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    clamped_page = max(1, min(page, total_pages))
    start_idx = (clamped_page - 1) * page_size
    items = filtered[start_idx : start_idx + page_size]

    return SessionHistoryPage(
        items=items,
        total_count=total_count,
        page=clamped_page,
        page_size=page_size,
        total_pages=total_pages,
    )


def generate_study_insights(report: ProgressReport) -> list[str]:
    """Generate deterministic, rule-based insights grounded strictly in real records."""
    insights: list[str] = []

    if report.total_actual_seconds > 0:
        hours = report.total_actual_seconds / 3600.0
        insights.append(
            f"You have logged {hours:.1f} hours ({format_duration_compact(report.total_actual_seconds)}) "
            f"across {report.total_sessions} focus session(s) in this period."
        )
    else:
        insights.append(
            "No focused study time has been logged in the selected period yet. "
            "Complete a Pomodoro session in Focus Zone to begin building insights."
        )

    ga = report.goal_analytics
    if ga.eligible_days_count > 0:
        insights.append(
            f"You achieved {ga.achieved_days} out of {ga.eligible_days_count} eligible "
            f"daily study goal(s) ({ga.goal_success_rate:.1f}% goal success rate)."
        )

    if report.most_studied_subject is not None:
        top = report.most_studied_subject
        insights.append(
            f"Your most studied subject in this period is {top.name} "
            f"({format_duration_compact(top.actual_seconds)}, {top.share_pct:.1f}% of study time)."
        )

    if report.total_planned_seconds > 0 and report.total_actual_seconds > report.total_planned_seconds:
        extra_mins = round((report.total_actual_seconds - report.total_planned_seconds) / 60.0)
        if extra_mins > 0:
            insights.append(
                f"Your logged study time exceeded your historical planned target by {extra_mins} minute(s)."
            )
    elif report.largest_deficit_subject is not None:
        ld = report.largest_deficit_subject
        deficit_mins = round(ld.deficit_seconds / 60.0)
        if deficit_mins > 0:
            insights.append(
                f"{ld.name} currently has the largest remaining planned study deficit "
                f"({deficit_mins} minute(s))."
            )

    # Nearest upcoming exam with live syllabus snapshot (strictly factual, no pass/fail claims)
    upcoming = sorted(
        (r for r in report.subject_rows if r.days_until_exam >= 0),
        key=lambda r: (r.days_until_exam, r.name.casefold()),
    )
    if upcoming:
        nearest = upcoming[0]
        if nearest.total_topics > 0 and nearest.syllabus_pct is not None:
            insights.append(
                f"Your nearest upcoming exam is {nearest.name} in {nearest.days_until_exam} day(s), "
                f"with {nearest.syllabus_pct:.1f}% ({nearest.completed_topics}/{nearest.total_topics}) "
                "of its recorded syllabus completed."
            )
        else:
            insights.append(
                f"Your nearest upcoming exam is {nearest.name} in {nearest.days_until_exam} day(s) "
                "(no syllabus topics recorded yet)."
            )

    return insights


def build_subject_performance_dataframe(rows: Sequence[SubjectPerformanceRow]) -> pd.DataFrame:
    """Convert subject performance rows to a sortable Pandas DataFrame for display."""
    if not rows:
        return pd.DataFrame(
            columns=[
                "Subject",
                "Actual",
                "Planned",
                "Adherence",
                "Deficit",
                "Sessions",
                "Syllabus",
            ]
        )
    records = []
    for r in rows:
        records.append(
            {
                "Subject": r.name,
                "Actual": format_duration_compact(r.actual_seconds),
                "Actual (hrs)": round(r.actual_seconds / 3600.0, 2),
                "Planned": format_duration_compact(r.planned_seconds)
                if r.planned_seconds > 0
                else "0m",
                "Adherence": (
                    f"{r.adherence_pct:.1f}%"
                    if r.adherence_pct is not None
                    else "Not Applicable"
                ),
                "Deficit": format_duration_compact(r.deficit_seconds)
                if r.deficit_seconds > 0
                else "0m",
                "Sessions": r.session_count,
                "Syllabus": (
                    f"{r.completed_topics}/{r.total_topics} ({r.syllabus_pct:.1f}%)"
                    if r.total_topics > 0 and r.syllabus_pct is not None
                    else "No topics"
                ),
            }
        )
    return pd.DataFrame(records)


def compute_progress_report(
    subjects: Sequence[Subject],
    sessions: Sequence[StudySession],
    plan_entries: Sequence[PlanEntry],
    settings: UserSettings,
    *,
    preset: str | DateRangePreset = DateRangePreset.LAST_30_DAYS,
    custom_start: date | str | None = None,
    custom_end: date | str | None = None,
    subject_id_filter: int | None = None,
    reference_date: date | None = None,
    local_tz=None,
) -> ProgressReport:
    """Compute a complete, consistent ProgressReport for Progress & Dashboard."""
    validated_settings = settings.validate()
    today = reference_date or date.today()

    # Pre-compute lifetime activity & active dates across all sessions (for streaks & All time)
    lifetime_total_seconds = 0
    lifetime_total_sessions = len(sessions)
    lifetime_active_dates: set[date] = set()
    session_splits_cache: list[tuple[StudySession, dict[str, int]]] = []
    earliest_date: date | None = None

    for sess in sessions:
        splits = split_session_seconds_by_local_date(sess, local_tz=local_tz)
        session_splits_cache.append((sess, splits))
        lifetime_total_seconds += sess.effective_seconds
        for day_iso, sec in splits.items():
            if sec > 0:
                d = date.fromisoformat(day_iso)
                if d <= today:
                    lifetime_active_dates.add(d)
                if earliest_date is None or d < earliest_date:
                    earliest_date = d

    for pe in plan_entries:
        pd_dt = date.fromisoformat(pe.date)
        if pd_dt <= today and (earliest_date is None or pd_dt < earliest_date):
            earliest_date = pd_dt

    window = resolve_date_range(
        preset,
        custom_start=custom_start,
        custom_end=custom_end,
        reference_date=today,
        earliest_activity_date=earliest_date,
    )

    # Streak summary (lifetime consistency)
    current_streak = calculate_study_streak(
        lifetime_active_dates,
        reference_date=today,
        weekly_days_off=validated_settings.weekly_days_off,
    )
    longest_streak = calculate_longest_streak(
        lifetime_active_dates,
        weekly_days_off=validated_settings.weekly_days_off,
    )
    last_study_iso = (
        max(lifetime_active_dates).isoformat() if lifetime_active_dates else None
    )
    week_start = today - timedelta(days=today.weekday())
    days_elapsed_this_week = (today - week_start).days + 1
    rest_days_this_week = sum(
        1
        for offset in range(days_elapsed_this_week)
        if (week_start + timedelta(days=offset)).strftime("%A")
        in set(validated_settings.weekly_days_off)
    )
    eligible_week_days = max(1, days_elapsed_this_week - rest_days_this_week)
    studied_this_week = sum(
        1
        for offset in range(days_elapsed_this_week)
        if (week_start + timedelta(days=offset)) in lifetime_active_dates
    )
    weekly_consistency = min(
        100.0, round((studied_this_week / eligible_week_days) * 100.0, 1)
    )
    streak_disclosure = (
        "Streaks use distinct local dates with logged focus sessions; yesterday stays active "
        "before today's first session, and current weekly days-off bridge streaks without "
        "adding unstudied days."
    )
    streaks = StreakSummary(
        current_streak=current_streak,
        longest_streak=longest_streak,
        distinct_studied_days=len(lifetime_active_dates),
        last_study_date=last_study_iso,
        weekly_consistency_pct=weekly_consistency,
        disclosure=streak_disclosure,
    )

    # Filter sessions and plan entries to selected window (+ optional subject filter)
    day_actual: dict[date, int] = {}
    day_planned: dict[date, int] = {}
    subject_actual: dict[int, int] = {}
    subject_planned: dict[int, int] = {}
    subject_session_counts: dict[int, int] = {}

    total_actual_seconds = 0
    total_sessions = 0
    completed_sessions = 0
    early_finished_sessions = 0
    total_planned_seconds = 0
    upcoming_planned_seconds = 0

    for sess, splits in session_splits_cache:
        if subject_id_filter is not None and sess.subject_id != subject_id_filter:
            continue
        touched_window = False
        for day_iso, sec in splits.items():
            d = date.fromisoformat(day_iso)
            if (
                window.has_historical_span
                and window.start_date <= d <= window.effective_historical_end
            ):
                touched_window = True
                day_actual[d] = day_actual.get(d, 0) + sec
                subject_actual[sess.subject_id] = (
                    subject_actual.get(sess.subject_id, 0) + sec
                )
                total_actual_seconds += sec
        if touched_window:
            total_sessions += 1
            subject_session_counts[sess.subject_id] = (
                subject_session_counts.get(sess.subject_id, 0) + 1
            )
            if sess.completion_type == "finished_early":
                early_finished_sessions += 1
            else:
                completed_sessions += 1

    for pe in plan_entries:
        if subject_id_filter is not None and pe.subject_id != subject_id_filter:
            continue
        pd_dt = date.fromisoformat(pe.date)
        p_sec = pe.planned_minutes * 60
        if pd_dt > today:
            if window.start_date <= pd_dt <= window.end_date:
                upcoming_planned_seconds += p_sec
            continue
        if (
            window.has_historical_span
            and window.start_date <= pd_dt <= window.effective_historical_end
        ):
            day_planned[pd_dt] = day_planned.get(pd_dt, 0) + p_sec
            subject_planned[pe.subject_id] = (
                subject_planned.get(pe.subject_id, 0) + p_sec
            )
            total_planned_seconds += p_sec

    adherence_pct = _compute_adherence(total_actual_seconds, total_planned_seconds)
    avg_session_sec = (
        total_actual_seconds / total_sessions if total_sessions > 0 else 0.0
    )

    goal_analytics = _compute_goal_analytics(
        day_actual, window, validated_settings, today
    )

    granularity = (
        _choose_granularity(window.start_date, window.effective_historical_end)
        if window.has_historical_span
        else "Daily"
    )
    period_comparisons = _build_period_comparisons(
        day_actual, day_planned, window, granularity, today
    )

    # Subject performance rows
    target_subjects = [
        s
        for s in subjects
        if s.id is not None and (subject_id_filter is None or s.id == subject_id_filter)
    ]
    subject_rows: list[SubjectPerformanceRow] = []
    for subj in target_subjects:
        assert subj.id is not None
        a_sec = subject_actual.get(subj.id, 0)
        p_sec = subject_planned.get(subj.id, 0)
        share = (
            round((a_sec / total_actual_seconds) * 100.0, 1)
            if total_actual_seconds > 0
            else 0.0
        )
        subject_rows.append(
            SubjectPerformanceRow(
                subject_id=subj.id,
                name=subj.name,
                color=subj.color,
                difficulty=subj.difficulty,
                exam_date=subj.exam_date,
                days_until_exam=subj.days_until_exam(reference_date=today),
                actual_seconds=a_sec,
                planned_seconds=p_sec,
                deficit_seconds=max(0, p_sec - a_sec),
                extra_seconds=max(0, a_sec - p_sec),
                adherence_pct=_compute_adherence(a_sec, p_sec),
                share_pct=share,
                session_count=subject_session_counts.get(subj.id, 0),
                completed_topics=subj.completed_topics,
                total_topics=subj.total_topics,
                syllabus_pct=subj.completion_percentage,
            )
        )

    subject_rows.sort(
        key=lambda r: (-r.actual_seconds, -r.planned_seconds, r.name.casefold())
    )
    most_studied = next((r for r in subject_rows if r.actual_seconds > 0), None)
    largest_deficit = max(
        (r for r in subject_rows if r.deficit_seconds > 0),
        key=lambda r: (r.deficit_seconds, -r.days_until_exam, r.name.casefold()),
        default=None,
    )

    # Live syllabus snapshot (independent of historical date range)
    overall_completed_topics = sum(s.completed_topics for s in target_subjects)
    overall_total_topics = sum(s.total_topics for s in target_subjects)
    overall_syllabus_pct = (
        round((overall_completed_topics / overall_total_topics) * 100.0, 1)
        if overall_total_topics > 0
        else None
    )

    report = ProgressReport(
        date_window=window,
        total_actual_seconds=total_actual_seconds,
        total_sessions=total_sessions,
        completed_sessions=completed_sessions,
        early_finished_sessions=early_finished_sessions,
        total_planned_seconds=total_planned_seconds,
        upcoming_planned_seconds=upcoming_planned_seconds,
        adherence_pct=adherence_pct,
        average_session_seconds=avg_session_sec,
        goal_analytics=goal_analytics,
        streaks=streaks,
        lifetime_total_seconds=lifetime_total_seconds,
        lifetime_total_sessions=lifetime_total_sessions,
        activity_granularity=granularity,
        period_comparisons=period_comparisons,
        subject_rows=subject_rows,
        most_studied_subject=most_studied,
        largest_deficit_subject=largest_deficit,
        overall_completed_topics=overall_completed_topics,
        overall_total_topics=overall_total_topics,
        overall_syllabus_pct=overall_syllabus_pct,
        insights=[],
    )
    insights = generate_study_insights(report)
    return ProgressReport(
        date_window=report.date_window,
        total_actual_seconds=report.total_actual_seconds,
        total_sessions=report.total_sessions,
        completed_sessions=report.completed_sessions,
        early_finished_sessions=report.early_finished_sessions,
        total_planned_seconds=report.total_planned_seconds,
        upcoming_planned_seconds=report.upcoming_planned_seconds,
        adherence_pct=report.adherence_pct,
        average_session_seconds=report.average_session_seconds,
        goal_analytics=report.goal_analytics,
        streaks=report.streaks,
        lifetime_total_seconds=report.lifetime_total_seconds,
        lifetime_total_sessions=report.lifetime_total_sessions,
        activity_granularity=report.activity_granularity,
        period_comparisons=report.period_comparisons,
        subject_rows=report.subject_rows,
        most_studied_subject=report.most_studied_subject,
        largest_deficit_subject=report.largest_deficit_subject,
        overall_completed_topics=report.overall_completed_topics,
        overall_total_topics=report.overall_total_topics,
        overall_syllabus_pct=report.overall_syllabus_pct,
        insights=insights,
    )
