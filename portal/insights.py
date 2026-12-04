"""Staff-only participation and verified step summaries.

Steps come from the employee's active fitness source. Missing readings are
not treated as zero, and the rankings are activity counts rather than health scores.
"""
from datetime import date, timedelta

from django.db.models import Count, F, Sum
from django.utils import timezone

from accounts.models import Role, User
from challenges.models import Challenge, ChallengeEnrollment, ChallengeProgress, PointsLedger
from challenges.scoring import competition_step_totals
from fitness.models import DailyActivity


def step_period(period, today=None):
    today = today or timezone.localdate()
    if period == "week":
        return today - timedelta(days=today.weekday()), today
    if period == "month":
        return today.replace(day=1), today
    if period == "today":
        return today, today
    return None, None


def step_totals(user_ids, start=None, end=None):
    user_ids = list(user_ids)
    if not user_ids:
        return {}
    rows = DailyActivity.objects.filter(
        user_id__in=user_ids, source_id=F("user__fitness_account__active_source_id"),
        steps__isnull=False,
    )
    if start is not None:
        rows = rows.filter(local_date__gte=start)
    if end is not None:
        rows = rows.filter(local_date__lte=end)
    return {row["user_id"]: {"steps": row["steps"] or 0, "days": row["days"]}
            for row in rows.values("user_id").annotate(steps=Sum("steps"), days=Count("id"))}


# ---- Calendar months -------------------------------------------------------------------------
# A month is identified by its first day. A challenge's points and completion count in the month
# the challenge ends, so a finished month's results do not change later.

MONTH_HISTORY_LIMIT = 36


def parse_month(value):
    """'YYYY-MM' -> first day of that month, or None when the text is not a valid month."""
    try:
        year, month = (int(part) for part in (value or "").split("-"))
        return date(year, month, 1)
    except (TypeError, ValueError):
        return None


def month_bounds(first):
    following = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, following - timedelta(days=1)


def previous_month(first):
    return (first - timedelta(days=1)).replace(day=1)


def available_months(today=None):
    """Months with any synced steps or any challenge ending in them, newest first (never future)."""
    current = (today or timezone.localdate()).replace(day=1)
    earliest = [value for value in (
        DailyActivity.objects.order_by("local_date").values_list("local_date", flat=True).first(),
        Challenge.objects.order_by("end_date").values_list("end_date", flat=True).first(),
    ) if value is not None]
    oldest = min(earliest).replace(day=1) if earliest else current
    months, cursor = [], current
    while cursor >= oldest and len(months) < MONTH_HISTORY_LIMIT:
        months.append(cursor)
        cursor = previous_month(cursor)
    return months


def _ending_in(queryset, prefix, month):
    """Limit to challenges that end inside the given month (None = all time)."""
    if month is None:
        return queryset
    start, end = month_bounds(month)
    return queryset.filter(**{prefix + "challenge__end_date__gte": start, prefix + "challenge__end_date__lte": end})


def points_totals(user_ids, month=None):
    rows = _ending_in(PointsLedger.objects.filter(user_id__in=user_ids), "enrollment__", month)
    rows = rows.values("user_id").annotate(total=Sum("delta"))
    return {row["user_id"]: row["total"] or 0 for row in rows}


def completion_totals(user_ids, month=None):
    rows = _ending_in(ChallengeProgress.objects.filter(
        enrollment__user_id__in=user_ids, is_complete=True,
    ), "enrollment__", month).values("enrollment__user_id").annotate(total=Count("id"))
    return {row["enrollment__user_id"]: row["total"] for row in rows}


def joined_totals(user_ids, month=None):
    rows = _ending_in(ChallengeEnrollment.objects.filter(user_id__in=user_ids), "", month)
    rows = rows.values("user_id").annotate(total=Count("id"))
    return {row["user_id"]: row["total"] for row in rows}


SORT_FIELDS = {"points": "points", "steps": "steps", "challenges": "completed"}


def staff_rankings(sort="points", period="month", month=None):
    """Rank active employees. With ``month`` (first day of a month) every column covers that month only."""
    employees = list(User.objects.filter(role=Role.EMPLOYEE, is_active=True).select_related("profile__team"))
    ids = [employee.pk for employee in employees]
    start, end = month_bounds(month) if month else step_period(period)
    steps = competition_step_totals(ids, start, end)
    points = points_totals(ids, month)
    completions = completion_totals(ids, month)
    joined = joined_totals(ids, month)
    rows = [{"user": employee, "points": points.get(employee.pk, 0),
             "steps": steps.get(employee.pk, {}).get("steps"),
             "step_days": steps.get(employee.pk, {}).get("days", 0),
             "completed": completions.get(employee.pk, 0),
             "joined": joined.get(employee.pk, 0)} for employee in employees]
    field = SORT_FIELDS.get(sort, "points")
    rows.sort(key=lambda row: (-(row[field] or 0), row["user"].pk))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return rows


def monthly_winners(month, limit=10):
    """Top ``limit`` employees of one month for each category. Nobody with nothing to show is listed."""
    result = {}
    for sort, field in SORT_FIELDS.items():
        rows = [row for row in staff_rankings(sort, month=month) if (row[field] or 0) > 0][:limit]
        for rank, row in enumerate(rows, 1):
            row["rank"] = rank
        result[sort] = rows
    return result


def winners_history(months):
    """The #1 employee in each category for each month (None when nobody qualified)."""
    history = []
    for month in months:
        winners = monthly_winners(month, limit=1)
        history.append({"month": month, **{sort: (rows[0] if rows else None) for sort, rows in winners.items()}})
    return history
