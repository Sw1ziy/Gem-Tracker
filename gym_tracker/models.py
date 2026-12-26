from __future__ import annotations

from datetime import date, time
from math import isfinite
from typing import TypedDict


MUSCLES = (
    "Грудь", "Спина", "Бицепс", "Трицепс", "Плечи", "Ноги",
    "Ягодицы", "Пресс", "Предплечья", "Кардио", "Другие",
)
EQUIPMENT = {
    "barbell": "Штанга", "dumbbell": "Гантели", "machine": "Тренажёр",
    "cable": "Блок", "bodyweight": "Собственный вес", "other": "Другое",
}
LOAD_TYPES = {
    "external": "Внешний вес", "bodyweight": "Собственный вес",
    "assisted": "С противовесом", "cardio": "Кардио", "other": "Другое",
}
WEIGHT_MODES = {
    "total": "Общий вес", "bar_plates": "Гриф и блины",
    "dumbbell_each": "Одна гантель (из пары)", "dumbbell_pair": "Пара гантелей",
    "bodyweight": "Собственный вес", "added": "Дополнительный вес",
    "assisted": "Противовес",
}
SET_TYPES = {
    "working": "Рабочий", "warmup": "Разминка", "failure": "До отказа", "drop": "Дроп-сет",
}
WEEKDAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")


class SetEntry(TypedDict, total=False):
    number: int
    weight_kg: float | None
    reps: int | None
    type: str
    rest_seconds: int | None
    notes: str | None
    weight_mode: str
    bar_weight_kg: float | None
    plates_weight_kg: float | None
    failure: bool


class Exercise(TypedDict, total=False):
    id: int
    exercise_id: int
    name: str
    equipment: str | None
    muscle_group: str | None
    additional_muscle_groups: list[str]
    load_type: str | None
    bar_weight_kg: float | None
    description: str | None
    notes: str | None
    sets: list[SetEntry]


class Workout(TypedDict, total=False):
    id: int
    date: str
    name: str
    muscle_groups: list[str]
    start_time: str | None
    end_time: str | None
    duration_minutes: int | None
    notes: str | None
    exercises: list[Exercise]


def iso_date(value: str) -> str:
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError
        return value
    except ValueError as exc:
        raise ValueError("Укажите дату в формате ГГГГ-ММ-ДД.") from exc


def iso_time(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        if not isinstance(value, str) or time.fromisoformat(value).strftime("%H:%M") != value:
            raise ValueError
        return value
    except ValueError as exc:
        raise ValueError("Укажите время в формате ЧЧ:ММ.") from exc


def weekday(value: str) -> str:
    return WEEKDAYS[date.fromisoformat(value).weekday()]


def duration(workout: Workout) -> int | None:
    explicit = workout.get("duration_minutes")
    if explicit is not None:
        return explicit
    start, end = workout.get("start_time"), workout.get("end_time")
    if start is None or end is None:
        return None
    first, last = time.fromisoformat(start), time.fromisoformat(end)
    return ((last.hour - first.hour) * 60 + last.minute - first.minute) % (24 * 60)


def parse_number(value: object, label: str, *, integer: bool = False) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}: введите неотрицательное число.")
    if value < 0 or value > 1_000_000_000 or not isfinite(value):
        raise ValueError(f"{label}: число вне допустимого диапазона.")
    if integer and int(value) != value:
        raise ValueError(f"{label}: введите целое число.")
    return int(value) if integer else float(value)


def required_name(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Название обязательно.")
    return " ".join(value.split())
