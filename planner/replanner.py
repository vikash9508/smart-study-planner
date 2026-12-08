"""Pure-Python adaptive session-aware replanning engine.

Reuses ``planner.scheduler`` eligibility, 60% soft subject caps, revision
multipliers, and largest-remainder rounding while adjusting subject priority
weights from recent historical study deficits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import hashlib
import json
from typing import Sequence

from planner.database import split_session_seconds_by_local_date
from planner.models import (
    PlanEntry,
    StudySession,
    Subject,
    UserSettings,
    ValidationError,
    validate_difficulty,
    validate_iso_date,
)
from planner.scheduler import (
    MAX_PLANNING_HORIZON_DAYS,
    REVISION_PRIORITY_MULTIPLIER,
    SUBJECT_ALLOCATION_CAP_RATIO,
    allocate_day_minutes,
)

DEFAULT_LOOKBACK_DAYS = 7


@dataclass(frozen=True, slots=True)
class SubjectDeficitSummary:
    """Historical planned-vs-actual study deficit and bounded adaptive boost."""

    subject_id: int
    subject_name: str
    subject_color: str
    exam_date: str
    difficulty: int
    historical_planned_seconds: int
    historical_actual_seconds: int
    missed_seconds: int
    deficit_ratio: float
    priority_multiplier: float

    @property
    def missed_minutes(self) -> int:
        """Whole missed minutes rounded to nearest minute for display."""
        return round(self.missed_seconds / 60.0)


@dataclass(frozen=True, slots=True)
class ReplanDayDiff:
    """Comparison between existing and proposed allocation for a subject on a date."""

    date: str
    subject_id: int
    subject_name: str
    subject_color: str
    original_minutes: int
    proposed_minutes: int
    delta_minutes: int
    completed_today_minutes: int = 0
    remaining_today_minutes: int = 0


@dataclass(frozen=True, slots=True)
class ReplanPreview:
    """Structured preview returned before any adaptive replanning is applied."""

    replan_start_date: str
    lookback_start_date: str
    lookback_end_date: str
    daily_budget_minutes: int
    today_completed_minutes: int
    today_remaining_budget_minutes: int
    eligible_subjects: list[Subject]
    deficit_summaries: list[SubjectDeficitSummary]
    has_meaningful_deficit: bool
    proposed_entries: list[PlanEntry]
    original_entries: list[PlanEntry]
    day_diffs: list[ReplanDayDiff]
    revision_keys: frozenset[tuple[int, str]]
    warnings: list[str]
    message: str | None
    input_fingerprint: str


def compute_replan_fingerprint(
    subjects: Sequence[Subject],
    settings: UserSettings,
    existing_plans: Sequence[PlanEntry],
    sessions: Sequence[StudySession],
    replan_start_date: date | str,
    *,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> str:
    """Compute a deterministic fingerprint of all inputs used by a replan preview."""
    validated = settings.validate()
    start_iso = validate_iso_date(
        replan_start_date, allow_past=True, field_label="Replan start date"
    )
    payload = {
        "replan_start_date": start_iso,
        "lookback_days": int(lookback_days),
        "daily_study_minutes": validated.daily_study_minutes,
        "weekly_days_off": sorted(validated.weekly_days_off),
        "subjects": sorted(
            (int(s.id) if s.id is not None else -1, s.exam_date, int(s.difficulty))
            for s in subjects
        ),
        "future_plans": sorted(
            (pe.date, int(pe.subject_id), int(pe.planned_minutes))
            for pe in existing_plans
            if pe.date >= start_iso
        ),
        "sessions": sorted(
            (
                int(sess.id) if sess.id is not None else -1,
                int(sess.subject_id),
                sess.start_time,
                sess.effective_seconds,
            )
            for sess in sessions
        ),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_historical_deficits(
    subjects: Sequence[Subject],
    plan_entries: Sequence[PlanEntry],
    sessions: Sequence[StudySession],
    *,
    reference_date: date | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    local_tz=None,
) -> tuple[date, date, list[SubjectDeficitSummary]]:
    """Calculate per-subject historical deficits over the completed lookback window.

    Uses ``[reference_date - lookback_days, reference_date - 1]`` inclusive so
    future plans and unfinished today are never treated as missed work.
    """
    if isinstance(lookback_days, bool) or not isinstance(lookback_days, int) or lookback_days <= 0:
        raise ValidationError("Historical lookback window must be a positive number of days.")

    today = reference_date or date.today()
    lookback_end = today - timedelta(days=1)
    lookback_start = today - timedelta(days=lookback_days)
    start_iso = lookback_start.isoformat()
    end_iso = lookback_end.isoformat()

    planned_by_subject: dict[int, int] = {}
    for pe in plan_entries:
        if start_iso <= pe.date <= end_iso:
            planned_by_subject[pe.subject_id] = (
                planned_by_subject.get(pe.subject_id, 0) + pe.planned_minutes * 60
            )

    actual_by_subject: dict[int, int] = {}
    for sess in sessions:
        splits = split_session_seconds_by_local_date(sess, local_tz=local_tz)
        for day_iso, sec in splits.items():
            if start_iso <= day_iso <= end_iso and sec > 0:
                actual_by_subject[sess.subject_id] = (
                    actual_by_subject.get(sess.subject_id, 0) + sec
                )

    summaries: list[SubjectDeficitSummary] = []
    for subj in subjects:
        if subj.id is None:
            continue
        p_sec = planned_by_subject.get(subj.id, 0)
        a_sec = actual_by_subject.get(subj.id, 0)
        missed = max(0, p_sec - a_sec)
        if p_sec <= 0:
            ratio = 0.0
        else:
            ratio = min(1.0, max(0.0, missed / max(p_sec, 1)))
        summaries.append(
            SubjectDeficitSummary(
                subject_id=subj.id,
                subject_name=subj.name,
                subject_color=subj.color,
                exam_date=subj.exam_date,
                difficulty=subj.difficulty,
                historical_planned_seconds=p_sec,
                historical_actual_seconds=a_sec,
                missed_seconds=missed,
                deficit_ratio=round(ratio, 4),
                priority_multiplier=round(1.0 + ratio, 4),
            )
        )

    summaries.sort(key=lambda s: (-s.missed_seconds, s.exam_date, s.subject_id))
    return lookback_start, lookback_end, summaries


def build_adaptive_replan_preview(
    subjects: Sequence[Subject],
    existing_plans: Sequence[PlanEntry],
    sessions: Sequence[StudySession],
    settings: UserSettings,
    *,
    replan_start_date: date | str | None = None,
    reference_date: date | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    subject_cap_ratio: float = SUBJECT_ALLOCATION_CAP_RATIO,
    revision_multiplier: float = REVISION_PRIORITY_MULTIPLIER,
    max_horizon_days: int = MAX_PLANNING_HORIZON_DAYS,
    local_tz=None,
) -> ReplanPreview:
    """Build a non-destructive adaptive replanning preview."""
    validated_settings = settings.validate()
    today = reference_date or date.today()
    # Default adaptive replanning to tomorrow to protect today's active schedule.
    if replan_start_date is None:
        start_day = today + timedelta(days=1)
    else:
        start_iso = validate_iso_date(
            replan_start_date, allow_past=True, field_label="Replan start date"
        )
        start_day = date.fromisoformat(start_iso)

    if start_day < today:
        raise ValidationError(
            "Adaptive replanning cannot start in the past; choose today or a future date."
        )

    start_iso = start_day.isoformat()
    lookback_start, lookback_end, all_deficits = compute_historical_deficits(
        subjects,
        existing_plans,
        sessions,
        reference_date=today,
        lookback_days=lookback_days,
        local_tz=local_tz,
    )

    fingerprint = compute_replan_fingerprint(
        subjects,
        validated_settings,
        existing_plans,
        sessions,
        start_day,
        lookback_days=lookback_days,
    )

    original_future = [pe for pe in existing_plans if pe.date >= start_iso]

    # Today's completed focus seconds per subject (used if start_day == today)
    today_iso = today.isoformat()
    today_actual_sec_by_subj: dict[int, int] = {}
    for sess in sessions:
        sec_today = split_session_seconds_by_local_date(sess, local_tz=local_tz).get(
            today_iso, 0
        )
        if sec_today > 0:
            today_actual_sec_by_subj[sess.subject_id] = (
                today_actual_sec_by_subj.get(sess.subject_id, 0) + sec_today
            )

    today_completed_by_subj_min = {
        sid: int(round(sec / 60.0))
        for sid, sec in today_actual_sec_by_subj.items()
        if int(round(sec / 60.0)) > 0
    }
    today_completed_minutes = sum(today_completed_by_subj_min.values())
    today_remaining_budget = max(
        0, validated_settings.daily_study_minutes - today_completed_minutes
    )

    if not subjects:
        return ReplanPreview(
            replan_start_date=start_iso,
            lookback_start_date=lookback_start.isoformat(),
            lookback_end_date=lookback_end.isoformat(),
            daily_budget_minutes=validated_settings.daily_study_minutes,
            today_completed_minutes=today_completed_minutes,
            today_remaining_budget_minutes=today_remaining_budget,
            eligible_subjects=[],
            deficit_summaries=[],
            has_meaningful_deficit=False,
            proposed_entries=[],
            original_entries=original_future,
            day_diffs=[],
            revision_keys=frozenset(),
            warnings=[],
            message="No subjects available. Add subjects with upcoming exams first.",
            input_fingerprint=fingerprint,
        )

    days_off_set = set(validated_settings.weekly_days_off)
    if len(days_off_set) >= 7:
        return ReplanPreview(
            replan_start_date=start_iso,
            lookback_start_date=lookback_start.isoformat(),
            lookback_end_date=lookback_end.isoformat(),
            daily_budget_minutes=validated_settings.daily_study_minutes,
            today_completed_minutes=today_completed_minutes,
            today_remaining_budget_minutes=today_remaining_budget,
            eligible_subjects=[],
            deficit_summaries=all_deficits,
            has_meaningful_deficit=any(d.missed_seconds >= 60 for d in all_deficits),
            proposed_entries=[],
            original_entries=original_future,
            day_diffs=[],
            revision_keys=frozenset(),
            warnings=["All seven weekdays are configured as days off."],
            message=(
                "All seven weekdays are marked as days off. Remove at least one "
                "rest day in Settings before replanning."
            ),
            input_fingerprint=fingerprint,
        )

    validated_subjects: list[tuple[Subject, date]] = []
    for subj in subjects:
        if subj.id is None:
            raise ValidationError(f"Subject '{subj.name}' is missing an ID.")
        validate_difficulty(subj.difficulty)
        exam_dt = date.fromisoformat(
            validate_iso_date(subj.exam_date, allow_past=True, field_label="Exam date")
        )
        if exam_dt > start_day:
            validated_subjects.append((subj, exam_dt))

    if not validated_subjects:
        return ReplanPreview(
            replan_start_date=start_iso,
            lookback_start_date=lookback_start.isoformat(),
            lookback_end_date=lookback_end.isoformat(),
            daily_budget_minutes=validated_settings.daily_study_minutes,
            today_completed_minutes=today_completed_minutes,
            today_remaining_budget_minutes=today_remaining_budget,
            eligible_subjects=[],
            deficit_summaries=all_deficits,
            has_meaningful_deficit=any(d.missed_seconds >= 60 for d in all_deficits),
            proposed_entries=[],
            original_entries=original_future,
            day_diffs=[],
            revision_keys=frozenset(),
            warnings=["No eligible upcoming examinations remain after the selected replan date."],
            message="No eligible upcoming examinations exist after the selected replanning start date.",
            input_fingerprint=fingerprint,
        )

    last_exam_day = max(ex for _, ex in validated_subjects)
    final_study_day = last_exam_day - timedelta(days=1)
    horizon_days = (final_study_day - start_day).days + 1
    if horizon_days > max_horizon_days:
        raise ValidationError(
            f"Replanning horizon ({horizon_days} days) exceeds the maximum allowed "
            f"{max_horizon_days} days."
        )

    eligible_subjects = [s for s, _ in validated_subjects]
    eligible_ids = {s.id for s in eligible_subjects if s.id is not None}
    eligible_deficits = [d for d in all_deficits if d.subject_id in eligible_ids]
    adaptive_multipliers = {
        d.subject_id: d.priority_multiplier for d in eligible_deficits
    }
    has_meaningful_deficit = any(d.missed_seconds >= 60 for d in eligible_deficits)

    proposed_entries: list[PlanEntry] = []
    revision_keys: set[tuple[int, str]] = set()
    completed_today_map: dict[tuple[int, str], int] = {}
    remaining_today_map: dict[tuple[int, str], int] = {}

    current_day = start_day
    while current_day <= final_study_day:
        day_iso = current_day.isoformat()
        weekday_name = current_day.strftime("%A")
        day_eligible = [
            (subj, exam_dt)
            for subj, exam_dt in validated_subjects
            if exam_dt > current_day
        ]

        if current_day == today and start_day == today:
            # Replanning from today: allocate only remaining_budget_today (if not a day off),
            # then combine credited completed minutes + newly allocated remaining minutes.
            remaining_alloc: dict[int, int] = {}
            day_rev_ids: set[int] = set()
            if weekday_name not in days_off_set and day_eligible and today_remaining_budget > 0:
                remaining_alloc, day_rev_ids, _ = allocate_day_minutes(
                    day_eligible,
                    current_day,
                    today_remaining_budget,
                    subject_cap_ratio=subject_cap_ratio,
                    revision_multiplier=revision_multiplier,
                    priority_multipliers=adaptive_multipliers,
                )

            all_today_sids = set(today_completed_by_subj_min.keys()) | set(remaining_alloc.keys())
            combined_today = {
                sid: today_completed_by_subj_min.get(sid, 0) + remaining_alloc.get(sid, 0)
                for sid in all_today_sids
            }
            for sid in sorted(
                combined_today.keys(), key=lambda x: (-combined_today[x], x)
            ):
                total_mins = combined_today[sid]
                if total_mins <= 0:
                    continue
                proposed_entries.append(
                    PlanEntry(
                        id=None,
                        subject_id=sid,
                        date=day_iso,
                        planned_minutes=total_mins,
                    )
                )
                completed_today_map[(sid, day_iso)] = today_completed_by_subj_min.get(sid, 0)
                remaining_today_map[(sid, day_iso)] = remaining_alloc.get(sid, 0)
                if sid in day_rev_ids:
                    revision_keys.add((sid, day_iso))

        elif weekday_name not in days_off_set and day_eligible:
            allocations, day_rev_ids, _ = allocate_day_minutes(
                day_eligible,
                current_day,
                validated_settings.daily_study_minutes,
                subject_cap_ratio=subject_cap_ratio,
                revision_multiplier=revision_multiplier,
                priority_multipliers=adaptive_multipliers,
            )
            for sid in sorted(allocations.keys(), key=lambda x: (-allocations[x], x)):
                proposed_entries.append(
                    PlanEntry(
                        id=None,
                        subject_id=sid,
                        date=day_iso,
                        planned_minutes=allocations[sid],
                    )
                )
                if sid in day_rev_ids:
                    revision_keys.add((sid, day_iso))

        current_day += timedelta(days=1)

    warnings: list[str] = []
    if start_day == today and today_remaining_budget == 0:
        warnings.append(
            f"Daily budget ({validated_settings.daily_study_minutes} min) has already been "
            "reached or exceeded today; no additional study minutes are allocated for today."
        )

    total_missed_min = sum(d.missed_minutes for d in eligible_deficits)
    total_remaining_capacity = sum(pe.planned_minutes for pe in proposed_entries)
    if total_missed_min > 0 and total_missed_min > total_remaining_capacity:
        warnings.append(
            f"Total historical deficit ({total_missed_min} min) exceeds remaining "
            "available capacity before exams; adaptive replanning rebalances priorities "
            "without increasing your daily study budget."
        )

    if not proposed_entries:
        return ReplanPreview(
            replan_start_date=start_iso,
            lookback_start_date=lookback_start.isoformat(),
            lookback_end_date=lookback_end.isoformat(),
            daily_budget_minutes=validated_settings.daily_study_minutes,
            today_completed_minutes=today_completed_minutes,
            today_remaining_budget_minutes=today_remaining_budget,
            eligible_subjects=eligible_subjects,
            deficit_summaries=eligible_deficits,
            has_meaningful_deficit=has_meaningful_deficit,
            proposed_entries=[],
            original_entries=original_future,
            day_diffs=[],
            revision_keys=frozenset(),
            warnings=warnings,
            message=(
                "No remaining non-rest study days fall between the selected replanning "
                "date and your upcoming examination(s)."
            ),
            input_fingerprint=fingerprint,
        )

    # Build side-by-side day diffs across all affected (date, subject_id) pairs
    subj_map = {s.id: s for s in subjects if s.id is not None}
    orig_map = {(pe.date, pe.subject_id): pe.planned_minutes for pe in original_future}
    prop_map = {(pe.date, pe.subject_id): pe.planned_minutes for pe in proposed_entries}
    all_keys = sorted(set(orig_map.keys()) | set(prop_map.keys()))

    day_diffs: list[ReplanDayDiff] = []
    for d_iso, sid in all_keys:
        subj = subj_map.get(sid)
        orig_m = orig_map.get((d_iso, sid), 0)
        prop_m = prop_map.get((d_iso, sid), 0)
        day_diffs.append(
            ReplanDayDiff(
                date=d_iso,
                subject_id=sid,
                subject_name=subj.name if subj else f"Subject #{sid}",
                subject_color=subj.color if subj else "#4F46E5",
                original_minutes=orig_m,
                proposed_minutes=prop_m,
                delta_minutes=prop_m - orig_m,
                completed_today_minutes=completed_today_map.get((sid, d_iso), 0),
                remaining_today_minutes=remaining_today_map.get((sid, d_iso), 0),
            )
        )

    info_msg = None
    if not has_meaningful_deficit:
        info_msg = (
            f"No meaningful historical study deficit detected between {lookback_start.isoformat()} "
            f"and {lookback_end.isoformat()}; adaptive reprioritization may not be necessary."
        )

    return ReplanPreview(
        replan_start_date=start_iso,
        lookback_start_date=lookback_start.isoformat(),
        lookback_end_date=lookback_end.isoformat(),
        daily_budget_minutes=validated_settings.daily_study_minutes,
        today_completed_minutes=today_completed_minutes,
        today_remaining_budget_minutes=today_remaining_budget,
        eligible_subjects=eligible_subjects,
        deficit_summaries=eligible_deficits,
        has_meaningful_deficit=has_meaningful_deficit,
        proposed_entries=proposed_entries,
        original_entries=original_future,
        day_diffs=day_diffs,
        revision_keys=frozenset(revision_keys),
        warnings=warnings,
        message=info_msg,
        input_fingerprint=fingerprint,
    )
