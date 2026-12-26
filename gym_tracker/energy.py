from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, time
from math import ceil, isfinite
from statistics import mean
from typing import TYPE_CHECKING

from .activity import elapsed_seconds, moving_time_seconds
from .models import duration, iso_date, parse_number
from .nutrition import NutritionStore

if TYPE_CHECKING:
    from .storage import Repository


SEX_LABELS = {"male": "Мужской", "female": "Женский"}
ROUTINE_LEVELS = {
    "sedentary": "В основном сидя",
    "light": "Лёгкая повседневная подвижность",
    "moderate": "Умеренная повседневная подвижность",
    "high": "Высокая повседневная подвижность",
}
ROUTINE_FACTORS = {"sedentary": 1.20, "light": 1.35, "moderate": 1.50, "high": 1.65}
GOAL_LABELS = {
    "fat_loss": "Снижение жировой массы",
    "recomposition": "Рекомпозиция",
    "maintenance": "Поддержание веса",
    "muscle_gain": "Набор мышечной массы",
}
INTENSITY_LABELS = {"light": "Лёгкая", "moderate": "Умеренная", "vigorous": "Высокая"}
ENERGY_KIND_LABELS = {"active": "Активные сверх покоя", "gross": "Полные за интервал, включая покой"}
GOAL_FIELDS = ("target_calories_kcal", "target_protein_g", "target_fat_g", "target_carbs_g")
WORKOUT_ENERGY_FIELDS = (
    "intensity", "met_override", "calories_kcal", "calories_kind", "calories_source",
    "calories_method", "calories_assumptions", "calories_min_kcal", "calories_max_kcal", "notes",
)
MODEL_SOURCES = {
    "Миффлин — Сан Жеор, исходная публикация": "https://pubmed.ncbi.nlm.nih.gov/2305711/",
    "Adult Compendium of Physical Activities 2024": "https://pmc.ncbi.nlm.nih.gov/articles/PMC10818145/",
    "MET для велосипеда": "https://pacompendium.com/bicycling/",
    "MET для тренировок": "https://pacompendium.com/conditioning-exercise/",
    "MET для ходьбы": "https://pacompendium.com/walking/",
}
MODEL_NOTES = (
    "Оценка расхода в покое по Миффлину — Сан Жеору для взрослого. Возраст берётся из текущего профиля. "
    "Для исторической даты используется последний известный замер на эту дату или вес из профиля.",
    "Суточная база равна расходу в покое × коэффициент обычной активности. "
    "Коэффициент выбирается для быта без отдельно зарегистрированных нагрузок, включая курьерские поездки.",
    "Полный расход по MET = MET × 3,5 × кг / 200 × минуты. "
    "Сверх покоя учитывается только (MET − 1) × 3,5 × кг / 200 × минуты.",
    "Велосипедный MET применяется ко времени движения. Для силовых используются типовая интенсивность "
    "занятия и известные паузы между подходами. Без точного расписания работа и паузы распределяются по интервалу усреднённо.",
    "Ручная оценка заменяет MET для той же записи. Для полного внешнего расхода вычитается 1 MET покоя "
    "за весь период этой оценки, по умолчанию за общий записанный интервал активности.",
    "Пересечения учитываются один раз по большей средней скорости дополнительного расхода. "
    "Для записей без интервала берётся максимум из известной суммы интервалов и одной самой большой оценки "
    "без интервала. Дни с такими неопределёнными пересечениями помечаются как неполные.",
    "Диапазоны — ориентировочный сценарий для известных компонентов: ±15% для суточной базы, "
    "±25% для дополнительного расхода по MET и внешних оценок без собственных границ. "
    "Пропуски не отражены в диапазоне, это не статистический доверительный интервал.",
    "Баланс равен потреблению минус предполагаемый расход. Он не измеряет изменение жировой массы.",
)
BASE_UNCERTAINTY = 0.15
LOAD_UNCERTAINTY = 0.25
REST_MET_PER_KG_MIN = 3.5 / 200
MINUTES_PER_DAY = 1440


def _positive(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 and isfinite(value):
        return float(value)
    return None


def _choice(row: Mapping, key: str, choices: Mapping[str, str], label: str) -> str | None:
    value = row.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{label}: неизвестное значение.")
    return value


def validate_workout_energy(row: Mapping) -> dict:
    checked = {
        "intensity": _choice(row, "intensity", INTENSITY_LABELS, "Интенсивность"),
        "calories_kind": _choice(row, "calories_kind", ENERGY_KIND_LABELS, "Вид калорий"),
        "met_override": parse_number(row.get("met_override"), "MET"),
        "calories_kcal": parse_number(row.get("calories_kcal"), "Расход, ккал"),
        "calories_min_kcal": parse_number(row.get("calories_min_kcal"), "Нижняя граница расхода"),
        "calories_max_kcal": parse_number(row.get("calories_max_kcal"), "Верхняя граница расхода"),
    }
    for key in ("calories_source", "calories_method", "calories_assumptions", "notes"):
        value = row.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError("Источник, метод, допущения и комментарий должны быть текстом.")
        checked[key] = value.strip() or None if isinstance(value, str) else None
    met = checked["met_override"]
    if met is not None and not 1 <= met <= 30:
        raise ValueError("MET должен быть в диапазоне от 1 до 30.")
    amount = checked["calories_kcal"]
    lower, upper = checked["calories_min_kcal"], checked["calories_max_kcal"]
    if amount is None and (lower is not None or upper is not None):
        raise ValueError("Для диапазона сначала укажите расход энергии.")
    if amount is not None:
        if checked["calories_kind"] is None or checked["calories_source"] is None:
            raise ValueError("Для ручного расхода укажите вид калорий и источник оценки.")
        if (lower is not None and lower > amount) or (upper is not None and upper < amount):
            raise ValueError("Оценка расхода должна попадать в указанный диапазон.")
    return checked


def mifflin(weight_kg: float | None, height_cm: float | None, age: int | None, sex: str | None) -> float | None:
    weight_kg, height_cm, age = _positive(weight_kg), _positive(height_cm), _positive(age)
    if weight_kg is None or height_cm is None or age is None or age < 18 or sex not in SEX_LABELS:
        return None
    result = 10 * weight_kg + 6.25 * height_cm - 5 * age + (5 if sex == "male" else -161)
    return result if result > 0 else None


def met_energy(met: float, weight_kg: float, minutes: float) -> tuple[float, float]:
    factor = REST_MET_PER_KG_MIN * weight_kg * minutes
    return met * factor, max(0.0, (met - 1) * factor)


def _clock(value: str | None) -> float | None:
    if not value:
        return None
    parsed = time.fromisoformat(value)
    return parsed.hour * 60 + parsed.minute + parsed.second / 60


def _elapsed(row: Mapping) -> tuple[float | None, tuple[float, float] | None]:
    start, end = _clock(row.get("start_time")), _clock(row.get("end_time"))
    if start is not None and end is not None and end < start:
        end += MINUTES_PER_DAY
    if row["type"] == "strength":
        minutes = duration(row)
    else:
        seconds = elapsed_seconds(row)
        minutes = seconds / 60 if seconds is not None else None
    if start is not None and minutes and (end is None or end == start or minutes >= MINUTES_PER_DAY):
        end = start + minutes
    if start is None and end is not None and minutes and end >= minutes:
        start = end - minutes
    if start is None or end is None or end <= start:
        return minutes, None
    offset = date.fromisoformat(row["date"]).toordinal() * MINUTES_PER_DAY
    return minutes, (offset + start, offset + end)


def activity_dates(row: Mapping, *, strength: bool = False) -> tuple[str, ...]:
    """Calendar dates touched by the recorded interval or the log date if absent."""
    source = {**row, "type": "strength"} if strength else row
    _, span = _elapsed(source)
    if span is None:
        return (source["date"],)
    first = int(span[0] // MINUTES_PER_DAY)
    last = min(date.max.toordinal() + 1, ceil(span[1] / MINUTES_PER_DAY))
    return tuple(date.fromordinal(day).isoformat() for day in range(first, last))


def _session_met(row: Mapping, minutes: float, notes: list[str]) -> float | None:
    override = _positive(row.get("met_override"))
    if override is not None:
        notes.append("MET введён вручную для всего учитываемого периода.")
        return override
    intensity = row.get("intensity")
    kind = row["type"]
    if kind == "strength":
        base = {"light": 3.0, "moderate": 3.5, "vigorous": 6.0}.get(intensity, 3.5)
        notes.append("Типовой MET силового занятия выбран по интенсивности; без отметки используется 3,5.")
        sets = [entry for exercise in row.get("exercises", ()) for entry in exercise.get("sets", ())]
        rest = sum(entry.get("rest_seconds") or 0 for entry in sets[:-1]) / 60
        if 0 < rest <= minutes:
            notes.append(f"Известные паузы между подходами: {rest:g} мин с оценкой 1,5 MET.")
            return (base * (minutes - rest) + 1.5 * rest) / minutes
        if rest > minutes:
            notes.append("Записанные паузы превышают длительность занятия. Применён типовой MET за всё занятие.")
        return base
    if kind in ("cycling", "courier"):
        if intensity is not None:
            notes.append("MET велосипеда выбран по указанной интенсивности.")
            return {"light": 4.3, "moderate": 7.0, "vigorous": 9.0}.get(intensity)
        speed = row.get("average_speed_kmh")
        if speed is None and minutes > 0 and row.get("distance_km") is not None:
            speed = row["distance_km"] * 60 / minutes
        if speed is None:
            notes.append("Без скорости и отметки интенсивности использован ориентир 7 MET для велосипеда.")
            return 7.0
        speed_mph = speed / 1.609344
        notes.append("Категория MET по средней скорости; уклон, ветер и электропомощь неизвестны.")
        return next((met for upper, met in ((10, 4.0), (12, 6.8), (14, 8.0), (16, 10.0), (20, 12.0))
                     if speed_mph < upper), 16.8)
    if kind == "walking":
        notes.append("Ориентир MET по интенсивности ходьбы.")
        return {"light": 2.8, "moderate": 3.5, "vigorous": 5.0}.get(intensity, 3.5)
    if kind == "cardio" and intensity:
        notes.append("Ориентир MET по интенсивности кардио без уточнения упражнения.")
        return {"light": 3.5, "moderate": 5.0, "vigorous": 7.3}.get(intensity)
    return None


@dataclass(slots=True)
class _Estimate:
    entry: dict
    span: tuple[float, float] | None

    def add(self, fraction: float) -> None:
        for target, source in (
            ("counted_kcal", "active_kcal"), ("counted_min_kcal", "active_min_kcal"),
            ("counted_max_kcal", "active_max_kcal"),
        ):
            self.entry[target] += self.entry[source] * fraction


def _external(row: Mapping, elapsed: float | None, entry: dict) -> None:
    amount = row["calories_kcal"]
    kind = row.get("calories_kind")
    entry.update(
        source=row.get("calories_source") or "Внешняя оценка",
        method=row.get("calories_method") or "Внешняя оценка",
        kind=kind,
        duration_minutes=elapsed,
    )
    notes = entry["assumptions"]
    if row.get("calories_assumptions"):
        notes.append(row["calories_assumptions"])
    if row.get("met_override") is not None:
        notes.append("Альтернативный MET сохранён в исходной записи. Применена внешняя оценка.")
    if kind not in ENERGY_KIND_LABELS:
        notes.append("Укажите вид внешних калорий, чтобы учесть оценку в балансе.")
        return
    lower, upper = row.get("calories_min_kcal"), row.get("calories_max_kcal")
    lower = lower if lower is not None else amount * (1 - LOAD_UNCERTAINTY)
    upper = upper if upper is not None else amount * (1 + LOAD_UNCERTAINTY)
    rest = 0.0
    if kind == "gross":
        entry["gross_kcal"] = amount
        if elapsed is None or entry["weight_kg"] is None:
            notes.append("Для преобразования полного расхода в активный нужны вес и длительность всего интервала.")
            return
        rest = REST_MET_PER_KG_MIN * entry["weight_kg"] * elapsed
        notes.append("Из полного расхода за весь интервал вычтен стандартный покой по 1 MET.")
        if amount < rest:
            notes.append("Указанный полный расход меньше оценки стандартного покоя за этот интервал.")
    entry.update(
        active_kcal=max(0.0, amount - rest),
        active_min_kcal=max(0.0, lower - rest),
        active_max_kcal=max(0.0, upper - rest),
    )


def _estimate(row: Mapping, profile: Mapping) -> _Estimate:
    kind = row["type"]
    cycling = kind in ("cycling", "courier")
    category = "strength" if kind == "strength" else "cycling" if cycling else "other"
    own_weight = _positive(row.get("weight_kg"))
    if own_weight is not None:
        weight, weight_source = own_weight, "Запись активности"
    elif "_energy_weight_kg" in row:
        weight, weight_source = _positive(row["_energy_weight_kg"]), row.get("_energy_weight_source")
    else:
        weight = _positive(profile.get("weight_kg"))
        weight_source = (profile.get("weight_source") or "Профиль") if weight is not None else None
    elapsed, span = _elapsed(row)
    notes = [row["_energy_notes"]] if row.get("_energy_notes") else []
    entry = {
        "date": row["date"], "id": row.get("id"), "type": kind, "name": row["name"], "category": category,
        "ride_type": row.get("ride_type"),
        "source": "Adult Compendium of Physical Activities 2024", "method": "MET", "assumptions": notes,
        "kind": None, "weight_kg": weight, "weight_source": weight_source, "duration_minutes": None, "met": None,
        "gross_kcal": None, "active_kcal": None, "active_min_kcal": None, "active_max_kcal": None,
        "counted_kcal": None, "counted_min_kcal": None, "counted_max_kcal": None, "adjusted": False,
    }
    if row.get("calories_kcal") is not None:
        _external(row, elapsed, entry)
    else:
        if cycling:
            seconds = moving_time_seconds(row)
            minutes = seconds / 60 if seconds is not None else None
            if minutes is not None and elapsed is not None and minutes > elapsed:
                minutes = None
        else:
            minutes = elapsed
        entry["duration_minutes"] = minutes
        if minutes is None:
            notes.append("Неизвестно надёжное время движения." if cycling else "Неизвестна длительность активности.")
        if weight is None:
            notes.append("Неизвестен вес для расчёта расхода.")
        if minutes is not None and weight is not None:
            met = _session_met(row, minutes, notes)
            if met is None:
                notes.append("Укажите интенсивность, MET или внешнюю оценку для этого вида активности.")
            else:
                gross, active = met_energy(met, weight, minutes)
                entry.update(
                    met=met, gross_kcal=gross, active_kcal=active,
                    active_min_kcal=active * (1 - LOAD_UNCERTAINTY), active_max_kcal=active * (1 + LOAD_UNCERTAINTY),
                )
    if entry["active_kcal"] is not None:
        entry.update(counted_kcal=0.0, counted_min_kcal=0.0, counted_max_kcal=0.0)
    return _Estimate(entry, span)


def _combine(estimates: list[_Estimate], start: float, end: float) -> tuple[bool, list[str]]:
    timed, untimed = [], []
    missing = False
    for estimate in estimates:
        if estimate.entry["active_kcal"] is None:
            missing = True
        elif estimate.span is None:
            untimed.append(estimate)
        else:
            timed.append(estimate)
    spans = [
        (max(start, item.span[0]), min(end, item.span[1]), item)
        for item in timed
    ]
    edges = sorted({point for left, right, _ in spans for point in (left, right)})
    overlaps = False
    for left, right in zip(edges, edges[1:]):
        relevant = [item for first, last, item in spans if first <= left and right <= last]
        if not relevant:
            continue
        def rate(item: _Estimate) -> float:
            return item.entry["active_kcal"] / (item.span[1] - item.span[0])
        winner = max(relevant, key=rate)
        overlaps |= len(relevant) > 1
        winner.add((right - left) / (winner.span[1] - winner.span[0]))
    notes = []
    for left, right, item in spans:
        day_fraction = (right - left) / (item.span[1] - item.span[0])
        if day_fraction < 1:
            item.entry["assumptions"].append("На эту дату отнесена доля интервала по календарным суткам.")
        if item.entry["counted_kcal"] + 1e-8 < item.entry["active_kcal"] * day_fraction:
            item.entry["adjusted"] = True
            item.entry["assumptions"].append("Часть интервала совпала с другой активностью.")
    if overlaps:
        notes.append("Пересекающиеся интервалы учтены по одному разу, по большей оценке расхода за минуту.")
    positive_timed = [item for item in timed if item.entry["counted_kcal"] > 0]
    positive_untimed = [item for item in untimed if item.entry["active_kcal"] > 0]
    uncertain_overlap = bool(positive_untimed and (len(positive_untimed) > 1 or positive_timed))
    if untimed:
        best = max(untimed, key=lambda item: item.entry["active_kcal"])
        if best.entry["active_kcal"] > sum(item.entry["counted_kcal"] for item in timed):
            for item in positive_timed:
                item.entry.update(counted_kcal=0.0, counted_min_kcal=0.0, counted_max_kcal=0.0, adjusted=True)
                item.entry["assumptions"].append("Запись без интервала могла покрывать это время.")
            best.add(1.0)
        elif not timed:
            best.add(1.0)
        for item in positive_untimed:
            if not item.entry["counted_kcal"]:
                item.entry["adjusted"] = True
                item.entry["assumptions"].append("Учтена более высокая оценка из потенциально совпадающих записей.")
        if uncertain_overlap:
            notes.append("Часть активности без времени. Для возможных пересечений использована одна более высокая оценка.")
    if missing:
        notes.append("Некоторые зарегистрированные активности не оценены. Сумма и диапазон отражают известную часть.")
    return missing or uncertain_overlap, notes


def _for_date(rows: Iterable[Mapping], target: str) -> Iterable[Mapping]:
    for row in rows:
        if row["date"] <= target:
            yield row


def energy_for_day(
    day: str, *, profile: Mapping, workouts: Iterable[Mapping] = (), activities: Iterable[Mapping] = (),
    nutrition: Mapping | None = None, today: date | str | None = None,
) -> dict:
    current = date.fromisoformat(iso_date(day))
    today = date.fromisoformat(iso_date(today)) if isinstance(today, str) else (today or date.today())
    start, end = current.toordinal() * MINUTES_PER_DAY, (current.toordinal() + 1) * MINUTES_PER_DAY
    session_rows = ({**row, "type": "strength"} for row in _for_date(workouts, day))
    activity_rows = (row for row in _for_date(activities, day) if row["type"] != "strength")
    entries = []
    for group in (session_rows, activity_rows):
        for row in group:
            _, span = _elapsed(row)
            if span is not None and not (span[0] < end and span[1] > start):
                continue
            if span is None and row["date"] != day:
                continue
            estimate = _estimate(row, profile)
            estimate.entry["counted_date"] = day
            entries.append(estimate)
    partial, notes = _combine(entries, start, end)
    weight = _positive(profile.get("weight_kg"))
    bmr = mifflin(weight, profile.get("height_cm"), profile.get("age"), profile.get("energy_sex"))
    factor = ROUTINE_FACTORS.get(profile.get("routine_activity"))
    routine = bmr * (factor - 1) if bmr is not None and factor is not None else None
    baseline = bmr + routine if routine is not None else None
    if bmr is None:
        notes.append("Для оценки расхода в покое нужны возраст взрослого, рост, вес и выбранный пол формулы.")
    if factor is None:
        notes.append("Выберите обычную повседневную активность без отдельно зарегистрированных занятий и курьерских поездок.")
    known = [item.entry for item in entries if item.entry["counted_kcal"] is not None]
    sums = {
        key: sum(item[key] for item in known)
        for key in ("counted_kcal", "counted_min_kcal", "counted_max_kcal")
    }
    breakdown = {}
    for category in ("strength", "cycling", "other"):
        subset = [item.entry["counted_kcal"] for item in entries if item.entry["category"] == category]
        values = [value for value in subset if value is not None]
        breakdown[f"{category}_kcal"] = sum(values) if values or not subset else None
    total = baseline + sums["counted_kcal"] if baseline is not None else None
    total_min = baseline * (1 - BASE_UNCERTAINTY) + sums["counted_min_kcal"] if baseline is not None else None
    total_max = baseline * (1 + BASE_UNCERTAINTY) + sums["counted_max_kcal"] if baseline is not None else None
    status = nutrition.get("status", "draft") if nutrition else "missing"
    consumed = nutrition.get("calories_kcal") if nutrition and status != "skipped" else None
    forecast = current >= today or status != "complete"
    if forecast:
        notes.append("Расход за сутки — прогноз. Баланс при известном потреблении предварительный.")
    if consumed is None:
        notes.append("Потребление за день неизвестно. Баланс не рассчитан.")
    if status == "skipped":
        notes.append("День питания пропущен. Числа этого дня не используются для баланса.")
    percent = profile.get("activity_allowance_percent")
    allowance = (
        sums["counted_kcal"] * percent / 100
        if isinstance(percent, (int, float)) and not isinstance(percent, bool)
        and 0 <= percent <= 100 and (known or not entries)
        else None
    )
    goals = {key: profile.get(key) for key in GOAL_FIELDS}
    activity_targets = None
    if allowance is not None:
        activity_targets = dict(goals)
        if goals["target_calories_kcal"] is not None:
            activity_targets["target_calories_kcal"] += allowance
        if goals["target_carbs_g"] is not None:
            activity_targets["target_carbs_g"] += allowance / 4
    return {
        "date": day, "status": status, "nutrition": dict(nutrition) if nutrition else None,
        "consumed_kcal": consumed, "weight_kg": weight, "weight_source": profile.get("weight_source"),
        "bmr_kcal": bmr, "routine_kcal": routine, "routine_factor": factor, **breakdown,
        "activity_kcal": sums["counted_kcal"] if known or not entries else None,
        "total_kcal": total, "total_min_kcal": total_min, "total_max_kcal": total_max,
        "balance_kcal": consumed - total if consumed is not None and total is not None else None,
        "balance_min_kcal": consumed - total_max if consumed is not None and total_max is not None else None,
        "balance_max_kcal": consumed - total_min if consumed is not None and total_min is not None else None,
        "forecast": forecast, "incomplete": partial or baseline is None, "notes": notes,
        "entries": [item.entry for item in entries], "goals": goals,
        "activity_allowance_kcal": allowance, "activity_targets": activity_targets,
        "goal_type": profile.get("nutrition_goal"),
    }


def summarize_energy(days: Sequence[Mapping]) -> dict:
    observed = [row for row in days if row["balance_kcal"] is not None]
    final = [row for row in observed if not row["forecast"] and not row["incomplete"]]
    provisional = [row for row in observed if row["forecast"] or row["incomplete"]]
    return {
        "days": len(days), "final_days": len(final), "provisional_days": len(provisional),
        "missing_days": len(days) - len(observed),
        "average_balance_kcal": mean(row["balance_kcal"] for row in final) if final else None,
        "average_balance_min_kcal": mean(row["balance_min_kcal"] for row in final) if final else None,
        "average_balance_max_kcal": mean(row["balance_max_kcal"] for row in final) if final else None,
        "provisional_average_balance_kcal": mean(row["balance_kcal"] for row in provisional) if provisional else None,
    }


class EnergyStore:
    def __init__(self, repo: Repository):
        self.repo = repo

    def profile(self) -> dict:
        keys = (
            "age", "height_cm", "weight_kg", "energy_sex", "routine_activity", "nutrition_goal",
            "activity_allowance_percent", *GOAL_FIELDS,
        )
        return {key: self.repo.get_setting(key) for key in keys}

    def get_workout(self, workout_id: int) -> dict | None:
        row = self.repo.connection.execute(
            "SELECT * FROM WorkoutEnergy WHERE workout_id=?", (workout_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def save_workout(self, workout_id: int, row: Mapping) -> None:
        checked = validate_workout_energy(row)
        if all(value is None for value in checked.values()):
            self.delete_workout(workout_id)
            return
        columns = ", ".join(WORKOUT_ENERGY_FIELDS)
        placeholders = ", ".join("?" for _ in WORKOUT_ENERGY_FIELDS)
        updates = ", ".join(f"{key}=excluded.{key}" for key in WORKOUT_ENERGY_FIELDS)
        self.repo.connection.execute(
            f"INSERT INTO WorkoutEnergy (workout_id, {columns}) VALUES (?, {placeholders}) "
            f"ON CONFLICT(workout_id) DO UPDATE SET {updates}",
            (workout_id, *(checked[key] for key in WORKOUT_ENERGY_FIELDS)),
        )

    def delete_workout(self, workout_id: int) -> None:
        self.repo.connection.execute("DELETE FROM WorkoutEnergy WHERE workout_id=?", (workout_id,))

    def day(self, day: str, activities: Sequence[Mapping], *, today: date | str | None = None) -> dict:
        return self.days([day], activities, today=today)[0]

    def days(
        self, dates: Iterable[str], activities: Sequence[Mapping], *, today: date | str | None = None,
    ) -> list[dict]:
        dates = list(dates)
        if not dates:
            return []
        for value in dates:
            iso_date(value)
        profile = self.profile()
        measurements = sorted(
            (row for row in self.repo.list_measurements() if _positive(row["weight_kg"]) is not None),
            key=lambda row: row["date"], reverse=True,
        )
        overrides = {
            row["workout_id"]: dict(row) for row in self.repo.connection.execute("SELECT * FROM WorkoutEnergy")
        }
        wanted = set(dates)
        workout_index = defaultdict(list)
        activity_index = defaultdict(list)
        unique_dates = sorted(set(dates))
        day_starts = [date.fromisoformat(value).toordinal() * MINUTES_PER_DAY for value in unique_dates]
        day_ends = [start + MINUTES_PER_DAY for start in day_starts]
        for kind, rows, index in (
            ("strength", self.repo.list_workouts(), workout_index), (None, activities, activity_index),
        ):
            for row in rows:
                if kind == "strength":
                    row = {**row, "type": kind}
                    override = overrides.get(row["id"]) or {}
                    row = {**row, **{key: value for key, value in override.items() if key != "notes"}}
                    if override.get("notes"):
                        row["_energy_notes"] = override["notes"]
                weight, source = self._weight(row["date"], measurements, profile.get("weight_kg"))
                prepared = {**row, "_energy_weight_kg": weight, "_energy_weight_source": source}
                _, span = _elapsed(prepared)
                relevant = unique_dates[bisect_right(day_ends, span[0]):bisect_left(day_starts, span[1])] if span else [row["date"]]
                for value in relevant:
                    index[value].append(prepared)
        nutrition = {
            row["date"]: row for row in NutritionStore(self.repo).list_days(min(dates), max(dates))
        }
        result = []
        for value in dates:
            weight, source = self._weight(value, measurements, profile.get("weight_kg"))
            for_day = {**profile, "weight_kg": weight, "weight_source": source}
            result.append(energy_for_day(
                value, profile=for_day, workouts=workout_index[value], activities=activity_index[value],
                nutrition=nutrition.get(value), today=today,
            ))
        return result

    @staticmethod
    def _weight(
        day: str, measurements: Sequence[Mapping], fallback: float | None,
    ) -> tuple[float | None, str | None]:
        measure = next((row for row in measurements if row["date"] <= day), None)
        if measure is not None:
            return measure["weight_kg"], f'Замер {measure["date"]}'
        weight = _positive(fallback)
        return weight, "Профиль" if weight is not None else None
