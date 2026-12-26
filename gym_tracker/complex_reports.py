from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from .activity import (
    ACTIVITY_FIELDS, ACTIVITY_TYPES, CALORIE_KINDS, INTENSITIES, RIDE_TYPES, ActivityRepository, cycling_stats,
)
from .analytics import exercise_history, period_stats, within
from .exchange import ReportAppendix, ReportPhoto, ReportTable, _chart, export_report
from .models import EQUIPMENT, LOAD_TYPES


STATUS_LABELS = {"draft": "Предварительный", "complete": "Завершённый", "skipped": "Пропущенный",
                 "missing": "Нет записи"}

ACTIVITY_COLUMNS = {
    "date": "Дата", "name": "Активность", "type": "Категория", "ride_type": "Тип поездки",
    "route": "Маршрут", "start_time": "Начало", "end_time": "Конец",
    "duration_seconds": "Общее время, с", "moving_seconds": "В движении, с",
    "stopped_seconds": "Остановки, с", "distance_km": "Дистанция, км", "notes": "Комментарий",
    "data_source": "Источник данных", "data_quality": "Ограничения данных",
}
RIDE_COLUMNS = {
    "date": "Дата", "name": "Активность", "average_speed_kmh": "Средняя скорость, км/ч",
    "max_speed_kmh": "Макс. скорость, км/ч", "elevation_gain_m": "Набор высоты, м",
    "elevation_loss_m": "Сброс высоты, м", "average_hr_bpm": "Средний пульс, уд/мин",
    "max_hr_bpm": "Макс. пульс, уд/мин", "weight_kg": "Вес, кг",
    "intensity": "Интенсивность",
}
NUTRITION_COLUMNS = {
    "date": "Дата", "status": "Статус", "calories_kcal": "Потребление, ккал",
    "protein_g": "Белки, г", "fat_g": "Жиры, г", "carbs_g": "Углеводы, г", "notes": "Комментарий",
}
ENERGY_COLUMNS = {
    "date": "Дата", "bmr_kcal": "Базовый обмен, ккал", "routine_kcal": "Обычная активность, ккал",
    "strength_kcal": "Силовые, ккал", "cycling_kcal": "Велосипед, ккал", "other_kcal": "Прочее, ккал",
    "activity_kcal": "Нагрузки всего, ккал", "total_kcal": "Расход за сутки, ккал",
    "total_min_kcal": "Нижняя оценка расхода, ккал", "total_max_kcal": "Верхняя оценка расхода, ккал",
    "consumed_kcal": "Потребление, ккал", "balance_kcal": "Баланс, ккал",
    "balance_min_kcal": "Нижняя оценка баланса, ккал", "balance_max_kcal": "Верхняя оценка баланса, ккал",
    "activity_allowance_kcal": "Дополнительный ориентир, ккал", "forecast": "Прогноз",
    "incomplete": "Неполные данные",
}
ENERGY_ENTRY_COLUMNS = {
    "date": "Дата", "name": "Нагрузка", "category": "Категория", "duration_minutes": "Длительность, мин",
    "weight_kg": "Вес, кг", "weight_source": "Источники веса", "source": "Источник энергии",
    "kind": "Вид исходной оценки", "method": "Метод", "met": "MET", "gross_kcal": "Полный расход, ккал",
    "active_kcal": "Активный расход, ккал", "active_min_kcal": "Активный минимум, ккал",
    "active_max_kcal": "Активный максимум, ккал", "counted_kcal": "Учтено, ккал",
    "counted_min_kcal": "Учтено, нижняя оценка, ккал", "counted_max_kcal": "Учтено, верхняя оценка, ккал",
    "adjusted": "С поправкой на пересечение", "assumptions": "Допущения",
}
PROGRESSION_COLUMNS = {
    "date": "Дата", "exercise_name": "Упражнение", "session": "Тренировка", "equipment": "Оборудование",
    "load_type": "Тип нагрузки", "max_working_weight": "Макс. рабочий вес, кг",
    "working_sets": "Рабочие подходы", "reps": "Повторы", "working_volume": "Рабочий объём, кг × повт.",
    "estimated_1rm": "Приблизительный 1ПМ, кг", "incomplete_working_volume": "Неполный объём",
}


def _working_progression(workouts: Sequence[dict]) -> list[dict]:
    workouts_by_exercise: dict[int, list[dict]] = defaultdict(list)
    names = {}
    for workout in sorted(workouts, key=lambda row: row["date"]):
        exercise_ids = set()
        for exercise in workout.get("exercises") or []:
            identity = exercise.get("exercise_id")
            if identity is not None:
                exercise_ids.add(identity)
                names[identity] = exercise["name"]
        for identity in exercise_ids:
            workouts_by_exercise[identity].append(workout)
    rows = []
    for identity, sessions in workouts_by_exercise.items():
        name = names[identity]
        rows.extend(
            {
                **{key: row.get(key) for key in PROGRESSION_COLUMNS}, "session": row["name"],
                "exercise_name": name, "exercise_id": identity, "workout_id": row["id"],
            }
            for row in exercise_history(sessions, identity)
        )
    return sorted(rows, key=lambda row: (row["exercise_name"].casefold(), row["date"]))


def _coverage(first: str | None, last: str | None, days: Sequence[str]) -> dict:
    first = first or (days[0] if days else None)
    last = last or (days[-1] if days else None)
    total_days = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1 if first and last else None
    return {
        "from": first, "to": last, "calendar_days": total_days,
        "days_with_entries": len(days),
        "days_without_entries": total_days - len(days) if total_days is not None else None,
    }


def _section(title: str, values: Mapping[str, Any], labels: Mapping[str, str]) -> ReportTable:
    rows = ({"label": name, "value": values[key]} for key, name in labels.items() if key in values)
    return ReportTable(title, {"label": "Показатель", "value": "Значение"}, _rounded_rows(rows))


def _display_rows(
    rows: Iterable[Mapping[str, Any]], labels: Mapping[str, Mapping[str, str]],
) -> list[dict]:
    return [
        {key: labels[key].get(value, value) if key in labels else value for key, value in row.items()}
        for row in rows
    ]


def _rounded_rows(rows: Iterable[Mapping[str, Any]]) -> list[dict]:
    return [
        {key: round(value, 2) if isinstance(value, float) else value for key, value in row.items()}
        for row in rows
    ]


def _language_tables(journal: dict) -> list[ReportTable]:
    coverage = journal["coverage"]
    averages = journal["energy_summary"]
    tables = [
        _section("Полнота записей и средний баланс", {**coverage, **averages}, {
            "from": "Начало периода", "to": "Окончание периода", "calendar_days": "Календарные дни",
            "days_with_entries": "Дни с записями", "days_without_entries": "Дни без новых записей",
            "days_with_continuation_only": "Дни только с продолжением нагрузки",
            "final_days": "Дни с итоговым балансом", "provisional_days": "Дни с предварительным балансом",
            "average_balance_kcal": "Средний итоговый баланс, ккал",
            "average_balance_min_kcal": "Нижняя оценка среднего баланса, ккал",
            "average_balance_max_kcal": "Верхняя оценка среднего баланса, ккал",
            "missing_days": "Дни без рассчитанного баланса",
        })
    ]
    if journal["cycling_summary"]["count"]:
        cycling = _cycling_totals(journal["cycling_summary"])
        tables.append(_section("Велосипед за период", cycling, CYCLING_SUMMARY_LABELS))
        missing = journal["cycling_summary"]["missing"]
        if any(missing.values()):
            tables.append(_section("Велосипед · число поездок с пропусками", missing, CYCLING_SUMMARY_LABELS))
    if activities := journal["activities"]:
        labels = {"type": ACTIVITY_TYPES, "ride_type": RIDE_TYPES, "intensity": INTENSITIES}
        visible_rows = _display_rows(activities, labels)
        tables.extend([
            ReportTable("Велосипед, работа курьером и другая активность", ACTIVITY_COLUMNS, visible_rows),
            ReportTable("Скорость, высота и пульс", RIDE_COLUMNS, visible_rows),
        ])
    if nutrition := journal["nutrition"]:
        tables.append(ReportTable("Дневник питания", NUTRITION_COLUMNS, _display_rows(nutrition, {"status": STATUS_LABELS})))
    if energy := journal["energy"]:
        tables.append(ReportTable("Расход энергии и баланс по дням", ENERGY_COLUMNS, _rounded_rows(energy)))
        day_notes = [
            {"date": row["date"], "notes": "\n".join(row.get("notes") or []), "status": row.get("status")}
            for row in energy
        ]
        tables.append(ReportTable(
            "Статус и пропуски", {"date": "Дата", "status": "Питание", "notes": "Примечания"},
            _display_rows(day_notes, {"status": STATUS_LABELS}),
        ))
        entries = _display_rows(_energy_entries(energy), {
            "kind": CALORIE_KINDS,
            "category": {"cycling": "Велосипед", "strength": "Силовая", "other": "Другая"},
        })
        if entries:
            tables.append(ReportTable("Оценки по нагрузкам и допущения", ENERGY_ENTRY_COLUMNS, _rounded_rows(entries)))
    if progression := journal["working_weight_progression"]:
        tables.append(ReportTable(
            "Прогрессия рабочих весов", PROGRESSION_COLUMNS,
            _rounded_rows(_display_rows(progression, {"equipment": EQUIPMENT, "load_type": LOAD_TYPES})),
        ))
    if any(value is not None for value in journal["energy_profile"].values()):
        from .energy import GOAL_LABELS, ROUTINE_LEVELS, SEX_LABELS

        profile = _display_rows([journal["energy_profile"]], {
            "energy_sex": SEX_LABELS, "routine_activity": ROUTINE_LEVELS, "nutrition_goal": GOAL_LABELS,
        })[0]
        tables.append(_section("Параметры модели и постоянные цели", profile, {
            "age": "Возраст, лет", "height_cm": "Рост, см", "weight_kg": "Вес профиля, кг",
            "energy_sex": "Пол для формулы", "routine_activity": "Типичная бытовая активность",
            "nutrition_goal": "Цель", "activity_allowance_percent": "Доля нагрузки для ориентиров, %",
            "target_calories_kcal": "Цель калорий, ккал", "target_protein_g": "Цель белков, г",
            "target_fat_g": "Цель жиров, г", "target_carbs_g": "Цель углеводов, г",
        }))
    methods = [
        *({"label": "Модель расхода", "value": note} for note in journal["method_notes"]),
        *({"label": name, "value": value} for name, value in journal["method_sources"].items()),
    ]
    tables.append(ReportTable("Методы расчёта и границы оценок", {"label": "Метод / источник", "value": "Описание"}, methods))
    return tables


def _energy_entries(energy: Sequence[Mapping[str, Any]]) -> Iterable[dict]:
    for day in energy:
        for entry in day.get("entries") or []:
            yield {
                **entry,
                "date": day["date"],
                "activity_date": entry.get("date"),
                "assumptions": "\n".join(entry.get("assumptions") or []),
            }


def _graphs(journal: dict) -> list[dict[str, str]]:
    charts = []

    def add(title: str, days: Sequence[str], series: Mapping[str, Sequence[Any]]) -> None:
        chart = _chart(title, [date.fromisoformat(day) for day in days], series)
        if chart is not None:
            charts.append(chart)

    ride_days: dict[str, list[float]] = defaultdict(list)
    for row in journal["activities"]:
        if row.get("type") in ("cycling", "courier") and row.get("distance_km") is not None:
            ride_days[row["date"]].append(row["distance_km"])
    dates = sorted(ride_days)
    add("Велосипед по дням, км", dates, {"Известная дистанция": [sum(ride_days[day]) for day in dates]})
    energy = journal["energy"]
    days = [row["date"] for row in energy]
    add("Потребление и расчётный расход, ккал", days, {
        "Потребление": [row.get("consumed_kcal") for row in energy],
        "Расход": [row.get("total_kcal") for row in energy],
    })
    final = [not (row.get("forecast") or row.get("incomplete")) for row in energy]
    add("Расчётный баланс, ккал", days, {
        "Итоговый": [row.get("balance_kcal") if complete else None for row, complete in zip(energy, final)],
        "Предварительный": [row.get("balance_kcal") if not complete else None for row, complete in zip(energy, final)],
    })
    variants = defaultdict(dict)
    for row in journal["working_weight_progression"]:
        key = (row["exercise_id"], row["exercise_name"], row.get("equipment"), row.get("load_type"))
        if row["max_working_weight"] is not None:
            values = variants[key]
            day = row["date"]
            values[day] = max(values.get(day, 0), row["max_working_weight"])
    for (_, name, equipment, load), values in variants.items():
        if len(values) > 1:
            dates = sorted(values)
            variant = " · ".join(label for label in (EQUIPMENT.get(equipment), LOAD_TYPES.get(load)) if label)
            title = f"{name}, макс. рабочий вес, кг" + (f" · {variant}" if variant else "")
            add(title, dates, {"Рабочий вес": [values[day] for day in dates]})
    return charts


ACTIVITY_CSV_FIELDS = {
    **{key: key for key in ACTIVITY_FIELDS if key != "date"},
    "id": "activity_id", "name": "activity_name", "type": "activity_type", "notes": "activity_notes",
    "start_time": "activity_start_time", "end_time": "activity_end_time", "weight_kg": "activity_weight_kg",
    "attachment_name": "attachment_name",
}
NUTRITION_CSV_FIELDS = {key: key for key in NUTRITION_COLUMNS if key not in ("date", "notes", "status")}
NUTRITION_CSV_FIELDS.update({"status": "nutrition_status", "notes": "nutrition_notes"})
WORKOUT_ENERGY_CSV_FIELDS = {
    key: column for key, column in ACTIVITY_CSV_FIELDS.items()
    if key.startswith("calories_") or key in ("intensity", "met_override")
}
WORKOUT_ENERGY_CSV_FIELDS.update({"workout_id": "workout_id", "name": "workout_name", "notes": "energy_notes"})
ENERGY_CSV_FIELDS = {key: key for key in ENERGY_COLUMNS if key != "date"}
ENERGY_CSV_FIELDS.update({"status": "nutrition_status", "notes": "energy_notes"})
ENERGY_ENTRY_CSV_FIELDS = {
    key: key for key in ENERGY_ENTRY_COLUMNS if key not in ("date", "name", "weight_kg", "duration_minutes")
}
ENERGY_ENTRY_CSV_FIELDS.update({
    "name": "activity_name", "weight_kg": "activity_weight_kg", "duration_minutes": "energy_duration_minutes",
    "type": "activity_type", "id": "activity_id", "activity_date": "source_activity_date",
})
PROGRESSION_CSV_FIELDS = {key: key for key in PROGRESSION_COLUMNS if key not in ("date", "session")}
PROGRESSION_CSV_FIELDS.update({"session": "workout_name", "exercise_id": "exercise_id", "workout_id": "workout_id"})
CSV_COLUMNS = tuple(dict.fromkeys([
    *ACTIVITY_CSV_FIELDS.values(), *NUTRITION_CSV_FIELDS.values(), *ENERGY_CSV_FIELDS.values(),
    *ENERGY_ENTRY_CSV_FIELDS.values(), *PROGRESSION_CSV_FIELDS.values(), *WORKOUT_ENERGY_CSV_FIELDS.values(),
]))


def _csv_value(value: Any) -> Any:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (list, dict)):
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return "\n".join(value)
        return json.dumps(value, ensure_ascii=False)
    return value


def _csv_rows(journal: dict) -> Iterable[dict]:
    for kind, field_map, rows in (
        ("activity", ACTIVITY_CSV_FIELDS, journal["activities"]),
        ("nutrition", NUTRITION_CSV_FIELDS, journal["nutrition"]),
        ("energy_day", ENERGY_CSV_FIELDS, journal["energy"]),
        ("energy_activity", ENERGY_ENTRY_CSV_FIELDS, _energy_entries(journal["energy"])),
        ("working_weight", PROGRESSION_CSV_FIELDS, journal["working_weight_progression"]),
        ("workout_energy", WORKOUT_ENERGY_CSV_FIELDS, journal["workout_energy"]),
    ):
        for row in rows:
            yield {
                "record_type": kind, "date": row["date"],
                **{column: _csv_value(row.get(key)) for key, column in field_map.items()},
            }
    for kind, rows in (
        ("journal_coverage", journal["coverage"]), ("energy_summary", journal["energy_summary"]),
        ("cycling_summary", _cycling_totals(journal["cycling_summary"])),
        ("cycling_missing", journal["cycling_summary"]["missing"]),
        ("energy_profile", journal["energy_profile"]), ("method_source", journal["method_sources"]),
    ):
        for field, value in rows.items():
            yield {"record_type": kind, "field": field, "value": _csv_value(value)}
    for index, value in enumerate(journal["method_notes"], 1):
        yield {"record_type": "method_note", "field": f"note_{index}", "value": value}


CYCLING_SUMMARY_LABELS = {
    "count": "Поездки", "distance_km": "Сумма известных дистанций, км", "moving_seconds": "В движении, с",
    "duration_seconds": "Общая продолжительность, с", "elevation_gain_m": "Набор высоты, м",
    "average_speed_kmh": "Средняя скорость по поездкам с известной дистанцией и временем движения, км/ч",
    "average_distance_per_day_km": "Средняя дистанция за день, км",
    "calories_kcal": "Учтённый дополнительный расход, ккал",
    "reported_gross_kcal": "Записанный полный расход до корректировки, ккал",
    "distance_record": "Рекорд дистанции, км", "duration_record": "Рекорд длительности, с",
    "distance_record_name": "Поездка (рекорд дистанции)", "distance_record_date": "Дата рекорда дистанции",
    "duration_record_name": "Поездка (рекорд длительности)", "duration_record_date": "Дата рекорда длительности",
}


def _cycling_totals(summary: dict) -> dict:
    totals = {key: summary[key] for key in CYCLING_SUMMARY_LABELS if key in summary}
    for key in ("distance_record", "duration_record"):
        if record := totals[key]:
            totals[key] = record["value"]
            totals[f"{key}_name"] = record["name"]
            totals[f"{key}_date"] = record["date"]
    return totals


def _cycling_estimates(energy: Sequence[Mapping[str, Any]]) -> dict[int, float]:
    estimates = defaultdict(float)
    for entry in _energy_entries(energy):
        if entry.get("category") == "cycling" and entry.get("counted_kcal") is not None and entry.get("id") is not None:
            estimates[entry["id"]] += entry["counted_kcal"]
    return dict(estimates)


def export_complex_report(
    path: Path, repo, *, title: str, first: str | None, last: str | None, photos: Sequence[ReportPhoto] = (),
) -> None:
    from .energy import MODEL_NOTES, MODEL_SOURCES, EnergyStore, activity_dates, summarize_energy
    from .nutrition import NutritionStore

    if first and last and first > last:
        raise ValueError("Начало выбранного периода должно быть раньше окончания.")
    all_workouts = repo.list_workouts()
    workouts = [row for row in all_workouts if within(row["date"], first, last)]
    measurements = [row for row in repo.list_measurements() if within(row["date"], first, last)]
    all_activities = ActivityRepository(repo).list_activities()
    activities = [row for row in all_activities if within(row["date"], first, last)]
    nutrition = NutritionStore(repo).list_days(first, last)
    selected_photos = [item for item in photos if within(item.date, first, last)]
    populated = sorted({row["date"] for group in (workouts, activities, nutrition, measurements) for row in group}
                       | {item.date for item in selected_photos})
    continuing = {
        day
        for rows, strength in ((all_workouts, True), (all_activities, False))
        for row in rows
        for day in activity_dates(row, strength=strength)
        if day != row["date"] and within(day, first, last)
    }
    days = sorted(set(populated) | continuing)
    use_days = [first] if first and first == last else days
    energy_store = EnergyStore(repo)
    energy = energy_store.days(use_days, all_activities)
    coverage = _coverage(
        first or (days[0] if days else None), last or (days[-1] if days else None), populated,
    )
    coverage["days_with_continuation_only"] = len(continuing.difference(populated))
    energy_totals = summarize_energy(energy)
    if coverage["calendar_days"] is not None:
        energy_totals["days"] = coverage["calendar_days"]
        energy_totals["missing_days"] += coverage["calendar_days"] - len(energy)
    strength_inputs = [
        {**raw, "date": row["date"], "name": row["name"]}
        for row in workouts if (raw := energy_store.get_workout(row["id"])) is not None
    ]
    journal = {
        "coverage": coverage, "activities": activities, "nutrition": nutrition, "energy": energy,
        "working_weight_progression": _working_progression(workouts), "energy_summary": energy_totals,
        "workout_energy": strength_inputs, "energy_profile": energy_store.profile(),
        "cycling_summary": cycling_stats(
            activities, coverage["from"], coverage["to"], energy_estimates=_cycling_estimates(energy),
        ),
        "method_notes": [
            *MODEL_NOTES,
            "Отчёт включает дни с записями и продолжением нагрузок. Дни без записей учтены в полноте периода. "
            "Одна явно выбранная дата показывается даже без записей.",
            "Пустая ячейка или null означает отсутствие исходного значения или расчёта.",
        ],
        "method_sources": MODEL_SOURCES,
    }
    markup = path.suffix.casefold() in (".html", ".md")
    appendix = ReportAppendix(
        data=journal, tables=_language_tables(journal) if markup else [],
        charts=_graphs(journal) if markup else [],
        csv_columns=CSV_COLUMNS, csv_rows=_csv_rows(journal),
    )
    export_report(
        path, title=title, workouts=workouts, measurements=measurements, photos=selected_photos,
        summary=period_stats(workouts, first, last), appendix=appendix,
    )
