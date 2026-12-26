from __future__ import annotations

import calendar
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from typing import Any

from .models import Exercise, SetEntry, Workout, duration


PERIODS = {
    "week": "Последние 7 дней", "month": "Последний месяц", "quarter": "Последние 3 месяца",
    "half": "Последние 6 месяцев", "year": "Последний год", "custom": "Произвольный период",
    "all": "Вся история",
}


def shift_month(value: date, months: int) -> date:
    year, month = divmod(value.year * 12 + value.month - 1 + months, 12)
    return date(year, month + 1, min(value.day, calendar.monthrange(year, month + 1)[1]))


def period_bounds(code: str, today: date | None = None) -> tuple[str | None, str | None]:
    today = today or date.today()
    if code in ("all", "custom"):
        return None, None
    if code == "week":
        first = today - timedelta(days=6)
    else:
        first = shift_month(today, -{"month": 1, "quarter": 3, "half": 6, "year": 12}[code]) + timedelta(days=1)
    return first.isoformat(), today.isoformat()


def within(value: str, first: str | None, last: str | None) -> bool:
    return (first is None or value >= first) and (last is None or value <= last)


def select_workouts(
    workouts: Iterable[Workout], first: str | None = None, last: str | None = None,
    exercise_id: int | None = None, muscle: str | None = None,
) -> list[Workout]:
    result = []
    for workout in workouts:
        if not within(workout["date"], first, last):
            continue
        exercises = workout.get("exercises", [])
        if exercise_id and not any(exercise.get("exercise_id") == exercise_id for exercise in exercises):
            continue
        muscles = {name.casefold() for name in workout.get("muscle_groups", [])}
        for exercise in exercises:
            muscles.add((exercise.get("muscle_group") or "").casefold())
            muscles.update(name.casefold() for name in exercise.get("additional_muscle_groups", []))
        if muscle and muscle.casefold() not in muscles:
            continue
        result.append(workout)
    return result


def weight_mode(exercise: Exercise, entry: SetEntry) -> str:
    if entry.get("weight_mode"):
        return entry["weight_mode"]
    load_type = exercise.get("load_type")
    if load_type == "assisted":
        return "assisted"
    if load_type == "bodyweight" or (load_type is None and exercise.get("equipment") == "bodyweight"):
        return "bodyweight"
    return "total"


def effective_weight(exercise: Exercise, entry: SetEntry) -> float | None:
    mode = weight_mode(exercise, entry)
    if mode == "bar_plates":
        bar = entry.get("bar_weight_kg")
        if bar is None:
            bar = exercise.get("bar_weight_kg")
        plates = entry.get("plates_weight_kg")
        return bar + plates if bar is not None and plates is not None else None
    weight = entry.get("weight_kg")
    if weight is None or mode in ("bodyweight", "added", "assisted"):
        return None
    return weight * 2 if mode == "dumbbell_each" else weight


def epley(exercise: Exercise, entry: SetEntry) -> float | None:
    reps = entry.get("reps")
    if (exercise.get("equipment") not in ("barbell", "dumbbell")
            or exercise.get("load_type") not in (None, "external") or not reps
            or entry.get("type") == "warmup"):
        return None
    weight = effective_weight(exercise, entry)
    if not weight:
        return None
    return weight if reps == 1 else weight * (1 + reps / 30)


def _sum_known(values: Iterable[float | int | None]) -> float | int | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def workout_stats(workout: Workout) -> dict[str, Any]:
    exercises = workout.get("exercises") or []
    sets = [(exercise, entry) for exercise in exercises for entry in exercise.get("sets") or []]
    rests = [entry["rest_seconds"] for _, entry in sets if entry.get("rest_seconds") is not None]
    warmup = 0
    working_weights = []
    volumes: dict[str, list[float]] = {"working": [], "warmup": []}
    special = {
        mode: {"sets": 0, "reps": [], "weighted_reps": [], "unknown_load_sets": 0}
        for mode in ("bodyweight", "added", "assisted")
    }
    unknown_volume = {"working": 0, "warmup": 0}
    for exercise, entry in sets:
        group = "warmup" if entry.get("type") == "warmup" else "working"
        warmup += group == "warmup"
        mode = weight_mode(exercise, entry)
        reps = entry.get("reps")
        if mode in special:
            group_stats = special[mode]
            group_stats["sets"] += 1
            if reps is not None:
                group_stats["reps"].append(reps)
            if mode != "bodyweight":
                if entry.get("weight_kg") is None or reps is None:
                    group_stats["unknown_load_sets"] += 1
                else:
                    group_stats["weighted_reps"].append(entry["weight_kg"] * reps)
            continue
        weight = effective_weight(exercise, entry)
        if weight is not None and group == "working":
            working_weights.append(weight)
        if weight is None or reps is None:
            unknown_volume[group] += 1
        else:
            volumes[group].append(weight * reps)
    return {
        "exercises": len(exercises), "working_sets": len(sets) - warmup, "warmup_sets": warmup,
        "reps": _sum_known(entry.get("reps") for _, entry in sets),
        "max_working_weight": max(working_weights, default=None),
        "working_volume": _sum_known(volumes["working"]), "warmup_volume": _sum_known(volumes["warmup"]),
        "volume": _sum_known(volumes["working"] + volumes["warmup"]),
        "rest_total": _sum_known(rests), "rest_avg": sum(rests) / len(rests) if rests else None,
        "known_rests": len(rests), "duration_minutes": duration(workout),
        "incomplete_volume": sum(unknown_volume.values()) > 0,
        "incomplete_working_volume": unknown_volume["working"] > 0,
        "incomplete_warmup_volume": unknown_volume["warmup"] > 0,
        "incomplete_reps": any(entry.get("reps") is None for _, entry in sets),
        "incomplete_rest": len(rests) < len(sets),
        "special_loads": {
            mode: {
                "sets": data["sets"], "reps": _sum_known(data["reps"]),
                "weighted_reps": _sum_known(data["weighted_reps"]),
                "unknown_load_sets": data["unknown_load_sets"],
            }
            for mode, data in special.items()
        },
    }


def personal_records(workouts: Iterable[Workout]) -> list[dict]:
    records = {}
    for workout in sorted(workouts, key=lambda item: (item["date"], item.get("start_time") or "", item.get("id", 0))):
        for exercise in workout.get("exercises") or []:
            identity = exercise.get("exercise_id") or exercise["name"].casefold()
            for entry in exercise.get("sets") or []:
                reps = entry.get("reps")
                weight = effective_weight(exercise, entry)
                if entry.get("type") == "warmup" or not reps or weight is None:
                    continue
                key = (identity, exercise.get("equipment"), exercise.get("load_type"), reps)
                if key not in records or weight > records[key]["weight_kg"]:
                    records[key] = {
                        "exercise_id": exercise.get("exercise_id"), "name": exercise["name"],
                        "equipment": exercise.get("equipment"), "load_type": exercise.get("load_type"),
                        "date": workout["date"], "reps": reps, "weight_kg": weight,
                    }
    return sorted(records.values(), key=lambda row: (row["name"].casefold(), row["reps"], row["date"]))


def period_stats(
    workouts: Sequence[Workout], first: str | None = None, last: str | None = None,
) -> dict[str, Any]:
    values = [workout_stats(workout) for workout in workouts]
    workout_groups: Counter[str] = Counter()
    set_groups: Counter[str] = Counter()
    for workout in workouts:
        exercises = workout.get("exercises") or []
        groups = set(workout.get("muscle_groups") or [])
        for exercise in exercises:
            muscle = exercise.get("muscle_group")
            groups.add(muscle or "Без группы")
            set_groups[muscle or "Без группы"] += len(exercise.get("sets") or [])
        workout_groups.update(groups)
    totals = {
        key: _sum_known(item[key] for item in values)
        for key in ("reps", "working_volume", "warmup_volume", "volume", "rest_total", "duration_minutes")
    }
    known_rests = sum(item["known_rests"] for item in values)
    dates = [workout["date"] for workout in workouts]
    first = first or min(dates, default=None)
    last = last or max(dates, default=None)
    days = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1 if first and last else 0
    return {
        **totals,
        "workouts": len(workouts),
        "workout_frequency_per_week": len(workouts) * 7 / days if days >= 7 else None,
        "workouts_by_group": dict(workout_groups), "sets_by_group": dict(set_groups),
        "exercises": sum(item["exercises"] for item in values),
        "working_sets": sum(item["working_sets"] for item in values),
        "warmup_sets": sum(item["warmup_sets"] for item in values),
        "max_working_weight": max(
            (item["max_working_weight"] for item in values if item["max_working_weight"] is not None), default=None
        ),
        "rest_avg": totals["rest_total"] / known_rests if known_rests else None,
        "incomplete_volume": any(item["incomplete_volume"] for item in values),
        "incomplete_working_volume": any(item["incomplete_working_volume"] for item in values),
        "incomplete_warmup_volume": any(item["incomplete_warmup_volume"] for item in values),
        "incomplete_rest": any(item["incomplete_rest"] for item in values),
        "incomplete_reps": any(item["incomplete_reps"] for item in values),
        "incomplete_duration": any(item["duration_minutes"] is None for item in values),
        "special_loads": {
            mode: {
                key: (sum(item["special_loads"][mode][key] for item in values)
                      if key in ("sets", "unknown_load_sets")
                      else _sum_known(item["special_loads"][mode][key] for item in values))
                for key in ("sets", "reps", "weighted_reps", "unknown_load_sets")
            }
            for mode in ("bodyweight", "added", "assisted")
        },
        "records": personal_records(workouts),
    }


def exercise_history(workouts: Iterable[Workout], exercise_id: int) -> list[dict]:
    history = []
    for workout in sorted(workouts, key=lambda item: (item["date"], item.get("start_time") or "", item.get("id", 0))):
        variants: dict[tuple, list[Exercise]] = {}
        for exercise in workout.get("exercises", []):
            if exercise.get("exercise_id") == exercise_id:
                key = (exercise.get("equipment"), exercise.get("load_type"))
                variants.setdefault(key, []).append(exercise)
        for (equipment, load_type), exercises in variants.items():
            summary = workout_stats({"exercises": exercises})
            estimates = [epley(exercise, item) for exercise in exercises for item in exercise.get("sets") or []]
            history.append({
                "date": workout["date"], "id": workout.get("id"), "name": workout["name"],
                "equipment": equipment, "load_type": load_type,
                "estimated_1rm": max((value for value in estimates if value is not None), default=None),
                **summary,
            })
    return history
