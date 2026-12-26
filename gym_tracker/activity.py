from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .analytics import within
from .models import iso_date, iso_time, parse_number, required_name

if TYPE_CHECKING:
    from .storage import Repository


ACTIVITY_TYPES = {
    "cycling": "Велосипед",
    "courier": "Работа велокурьером",
    "cardio": "Кардио",
    "walking": "Ходьба",
    "other": "Другая активность",
}
RIDE_TYPES = {
    "leisure": "Прогулка", "work": "Работа", "training": "Тренировка", "other": "Другая поездка",
}
INTENSITIES = {"light": "Лёгкая", "moderate": "Умеренная", "vigorous": "Высокая"}
CALORIE_KINDS = {"active": "Активные сверх покоя", "gross": "Полный расход за период"}
ACTIVITY_FIELD_LABELS = {
    "date": "Дата", "name": "Название", "type": "Активность", "ride_type": "Тип поездки",
    "route": "Маршрут", "start_time": "Начало", "end_time": "Окончание",
    "duration_seconds": "Общая длительность, с", "moving_seconds": "Время движения, с",
    "stopped_seconds": "Время остановок, с", "distance_km": "Дистанция, км",
    "average_speed_kmh": "Средняя скорость, км/ч", "max_speed_kmh": "Максимальная скорость, км/ч",
    "elevation_gain_m": "Набор высоты, м", "elevation_loss_m": "Сброс высоты, м",
    "average_hr_bpm": "Средний пульс, уд/мин", "max_hr_bpm": "Максимальный пульс, уд/мин",
    "weight_kg": "Вес пользователя, кг", "intensity": "Интенсивность",
    "calories_kcal": "Оценка расхода, ккал", "calories_kind": "Вид оценки расхода",
    "calories_source": "Источник оценки", "calories_method": "Метод оценки",
    "calories_assumptions": "Допущения оценки", "calories_min_kcal": "Минимум оценки, ккал",
    "calories_max_kcal": "Максимум оценки, ккал", "met_override": "MET вручную",
    "notes": "Комментарий", "data_source": "Источник данных", "data_quality": "Ограничения данных",
}
ACTIVITY_FIELDS = tuple(ACTIVITY_FIELD_LABELS)
INTEGER_FIELDS = frozenset({"duration_seconds", "moving_seconds", "stopped_seconds", "average_hr_bpm", "max_hr_bpm"})
NUMBER_FIELDS = INTEGER_FIELDS | {
    "distance_km", "average_speed_kmh", "max_speed_kmh", "elevation_gain_m", "elevation_loss_m",
    "weight_kg", "calories_kcal", "calories_min_kcal", "calories_max_kcal", "met_override",
}
ENUM_FIELDS = {
    "type": ACTIVITY_TYPES, "ride_type": RIDE_TYPES,
    "intensity": INTENSITIES, "calories_kind": CALORIE_KINDS,
}
REQUIRED_FIELDS = ("date", "name", "type")
MAX_IMPORT_BYTES = 32 * 1024 * 1024
HTML_EXTENSIONS = {".html", ".htm"}

ACTIVITY_MIGRATION = """
CREATE TABLE ActivityAttachments (
    id INTEGER PRIMARY KEY,
    original_name TEXT NOT NULL,
    content BLOB NOT NULL
);
CREATE TABLE Activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('cycling', 'courier', 'cardio', 'walking', 'other')),
    ride_type TEXT,
    route TEXT,
    start_time TEXT,
    end_time TEXT,
    duration_seconds INTEGER,
    moving_seconds INTEGER,
    stopped_seconds INTEGER,
    distance_km REAL,
    average_speed_kmh REAL,
    max_speed_kmh REAL,
    elevation_gain_m REAL,
    elevation_loss_m REAL,
    average_hr_bpm INTEGER,
    max_hr_bpm INTEGER,
    weight_kg REAL,
    intensity TEXT,
    calories_kcal REAL,
    calories_kind TEXT,
    calories_source TEXT,
    calories_method TEXT,
    calories_assumptions TEXT,
    calories_min_kcal REAL,
    calories_max_kcal REAL,
    met_override REAL,
    notes TEXT,
    data_source TEXT,
    data_quality TEXT,
    attachment_id INTEGER REFERENCES ActivityAttachments(id)
);
CREATE INDEX ActivityDate ON Activities(date DESC, start_time DESC, id DESC);
CREATE INDEX ActivityAttachment ON Activities(attachment_id);
CREATE TABLE ActivityImportHistory (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    source TEXT NOT NULL,
    activity_count INTEGER NOT NULL
);
"""


def _choice(value: object, key: str) -> str | None:
    if value is None and key != "type":
        return None
    if isinstance(value, str) and value in ENUM_FIELDS[key]:
        return value
    raise ValueError(f"{ACTIVITY_FIELD_LABELS[key]}: выберите значение из списка.")


def normalize_activity(item: Mapping[str, Any]) -> dict[str, Any]:
    clean = {"date": iso_date(item.get("date")), "name": required_name(item.get("name"))}
    for key in ACTIVITY_FIELDS:
        if key in clean:
            continue
        value = item.get(key)
        if key in ENUM_FIELDS:
            clean[key] = _choice(value, key)
        elif key in ("start_time", "end_time"):
            clean[key] = iso_time(value)
        elif key in NUMBER_FIELDS:
            clean[key] = parse_number(value, ACTIVITY_FIELD_LABELS[key], integer=key in INTEGER_FIELDS)
        elif value is not None and not isinstance(value, str):
            raise ValueError(f"{ACTIVITY_FIELD_LABELS[key]}: введите текст.")
        else:
            clean[key] = value

    elapsed, moving, stopped = (clean[key] for key in ("duration_seconds", "moving_seconds", "stopped_seconds"))
    if elapsed is not None and ((moving or 0) + (stopped or 0)) > elapsed:
        raise ValueError("Время движения и остановок превышает общую длительность.")
    for low, high in (("average_speed_kmh", "max_speed_kmh"), ("average_hr_bpm", "max_hr_bpm"),
                      ("calories_min_kcal", "calories_kcal"), ("calories_kcal", "calories_max_kcal"),
                      ("calories_min_kcal", "calories_max_kcal")):
        if clean[low] is not None and clean[high] is not None and clean[low] > clean[high]:
            raise ValueError(f"«{ACTIVITY_FIELD_LABELS[low]}» превышает «{ACTIVITY_FIELD_LABELS[high]}».")
    if clean["calories_kcal"] is not None and clean["calories_kind"] is None:
        raise ValueError("Для оценки расхода укажите вид калорий: активные или полный расход.")
    if clean["met_override"] is not None and clean["met_override"] < 1:
        raise ValueError("MET должен быть не меньше 1.")
    if clean["weight_kg"] == 0:
        raise ValueError("Вес пользователя должен быть больше нуля. Неизвестный вес оставьте пустым.")
    return clean


def elapsed_seconds(item: Mapping[str, Any]) -> int | None:
    explicit = item.get("duration_seconds")
    if explicit is not None:
        return explicit
    moving, stopped = item.get("moving_seconds"), item.get("stopped_seconds")
    if moving is not None and stopped is not None:
        return moving + stopped
    start, end = item.get("start_time"), item.get("end_time")
    if start and end and start != end:
        first, last = time.fromisoformat(start), time.fromisoformat(end)
        return ((last.hour - first.hour) * 3600 + (last.minute - first.minute) * 60) % (24 * 3600)
    return None


def moving_time_seconds(item: Mapping[str, Any]) -> int | None:
    moving = item.get("moving_seconds")
    if moving is not None:
        return moving
    total, stopped = elapsed_seconds(item), item.get("stopped_seconds")
    if total is not None and stopped is not None and total >= stopped:
        return total - stopped
    return None


def cycling_category(item: Mapping[str, Any]) -> str | None:
    if item.get("type") == "courier":
        return "work"
    if item.get("type") == "cycling":
        return item.get("ride_type") if item.get("ride_type") in ("work", "leisure") else "other"
    return None


def possible_duplicate(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    if first.get("date") != second.get("date") or not first.get("date"):
        return False
    if first.get("type") != second.get("type") and not (cycling_category(first) and cycling_category(second)):
        return False
    names = [str(item.get("name") or "").strip().casefold().split() for item in (first, second)]
    same_name = bool(names[0]) and names[0] == names[1]
    starts = [item.get("start_time") for item in (first, second)]
    if not all(starts):
        return same_name
    first_distance, second_distance = first.get("distance_km"), second.get("distance_km")
    same_distance = (
        isinstance(first_distance, (int, float)) and isinstance(second_distance, (int, float))
        and abs(first_distance - second_distance) <= 0.05
    )
    return starts[0] == starts[1] and (same_name or same_distance)


def _attachment_data(path: Path) -> tuple[str, bytes]:
    path = Path(path)
    if path.suffix.lower() not in HTML_EXTENSIONS:
        raise ValueError("К активности можно прикрепить исходный отчёт HTML.")
    with path.open("rb") as stream:
        content = stream.read(MAX_IMPORT_BYTES + 1)
    if not content:
        raise ValueError("HTML-отчёт пуст.")
    if len(content) > MAX_IMPORT_BYTES:
        raise ValueError("Размер HTML-отчёта превышает 32 МиБ.")
    return path.name, content


class ActivityRepository:
    def __init__(self, repo: Repository):
        self.repo = repo

    def list_activities(self, first: str | None = None, last: str | None = None) -> list[dict]:
        clauses = []
        values = []
        if first is not None:
            clauses.append("a.date >= ?")
            values.append(iso_date(first))
        if last is not None:
            clauses.append("a.date <= ?")
            values.append(iso_date(last))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return [dict(row) for row in self.repo.connection.execute(
            self._activity_select() + where + " ORDER BY a.date DESC, a.start_time DESC, a.id DESC", values,
        )]

    @staticmethod
    def _activity_select() -> str:
        fields = ", ".join(f"a.{key}" for key in ACTIVITY_FIELDS)
        return (
            f"SELECT a.id, {fields}, f.original_name AS attachment_name FROM Activities a "
            "LEFT JOIN ActivityAttachments f ON a.attachment_id=f.id"
        )

    def get_activity(self, identity: int) -> dict | None:
        row = self.repo.connection.execute(self._activity_select() + " WHERE a.id=?", (identity,)).fetchone()
        return dict(row) if row is not None else None

    def get_attachment(self, identity: int) -> tuple[str, bytes] | None:
        row = self.repo.connection.execute("""
            SELECT f.original_name, f.content FROM Activities a
            JOIN ActivityAttachments f ON a.attachment_id=f.id WHERE a.id=?
        """, (identity,)).fetchone()
        return (row[0], row[1]) if row is not None else None

    def _store_attachment(self, attachment: tuple[str, bytes] | None) -> int | None:
        if attachment is None:
            return None
        return self.repo.connection.execute(
            "INSERT INTO ActivityAttachments (original_name,content) VALUES (?,?)", attachment,
        ).lastrowid

    def _clean_attachments(self) -> None:
        self.repo.connection.execute("""
            DELETE FROM ActivityAttachments
            WHERE NOT EXISTS (SELECT 1 FROM Activities WHERE attachment_id=ActivityAttachments.id)
        """)

    def _save(self, item: Mapping[str, Any], identity: int | None, attachment_id: int | None) -> int:
        values = [item[key] for key in ACTIVITY_FIELDS]
        fields = ", ".join(ACTIVITY_FIELDS)
        if identity is None:
            marks = ", ".join("?" for _ in range(len(values) + 1))
            return self.repo.connection.execute(
                f"INSERT INTO Activities ({fields},attachment_id) VALUES ({marks})", (*values, attachment_id),
            ).lastrowid
        assignments = ", ".join(f"{key}=?" for key in ACTIVITY_FIELDS)
        updated = self.repo.connection.execute(
            f"UPDATE Activities SET {assignments}, attachment_id=COALESCE(?,attachment_id) WHERE id=?",
            (*values, attachment_id, identity),
        )
        if not updated.rowcount:
            raise ValueError("Активность больше недоступна.")
        return identity

    def save_activity(
        self, item: Mapping[str, Any], *, attachment: Path | None = None, remove_attachment: bool = False,
    ) -> int:
        clean = normalize_activity(item)
        payload = _attachment_data(attachment) if attachment is not None else None
        if payload and remove_attachment:
            raise ValueError("Выберите замену либо удаление вложения.")
        with self.repo.transaction():
            identity = self._save(clean, item.get("id"), self._store_attachment(payload))
            if remove_attachment:
                self.repo.connection.execute("UPDATE Activities SET attachment_id=NULL WHERE id=?", (identity,))
            self._clean_attachments()
            return identity

    def delete_activity(self, identity: int) -> None:
        with self.repo.transaction():
            self.repo.connection.execute("DELETE FROM Activities WHERE id=?", (identity,))
            self._clean_attachments()

    def duplicate_ids(self, item: Mapping[str, Any]) -> list[int]:
        day = iso_date(item.get("date"))
        return [row["id"] for row in self.list_activities(day, day)
                if row["id"] != item.get("id") and possible_duplicate(item, row)]

    def import_activities(
        self, items: Sequence[Mapping[str, Any]], source: str, *, attachment: Path | None = None,
    ) -> list[int]:
        if not items:
            raise ValueError("Выберите хотя бы одну активность.")
        clean = [normalize_activity(item) for item in items]
        payload = _attachment_data(attachment) if attachment is not None else None
        with self.repo.transaction():
            attachment_id = self._store_attachment(payload)
            ids = [self._save(item, None, attachment_id) for item in clean]
            self.repo.connection.execute(
                "INSERT INTO ActivityImportHistory (date,source,activity_count) VALUES (?,?,?)",
                (datetime.now().astimezone().isoformat(timespec="seconds"), Path(source).name, len(ids)),
            )
        return ids

    def list_imports(self) -> list[dict]:
        return [dict(row) for row in self.repo.connection.execute(
            "SELECT date, source, activity_count FROM ActivityImportHistory ORDER BY id DESC",
        )]


def _total(values: Sequence[float | int | None]) -> float | int | None:
    known = [number for number in values if number is not None]
    return sum(known) if known else None


def _record(rows: Sequence[tuple[dict, float | int | None]]) -> dict | None:
    known = [(row, value) for row, value in rows if value is not None]
    if known:
        row, value = max(known, key=lambda pair: pair[1])
        return {**row, "value": value}
    return None


def cycling_stats(
    activities: Sequence[dict], first: str | None = None, last: str | None = None, *,
    category: str | None = None, energy_estimates: Mapping[int, float | None] | None = None,
) -> dict:
    rides = []
    for row in activities:
        ride_type = cycling_category(row)
        if ride_type is not None and category in (None, ride_type) and within(row["date"], first, last):
            rides.append(row)

    distances = [row.get("distance_km") for row in rides]
    moving = [moving_time_seconds(row) for row in rides]
    durations = [elapsed_seconds(row) for row in rides]
    gains = [row.get("elevation_gain_m") for row in rides]
    paired = [(distance, seconds) for distance, seconds in zip(distances, moving)
              if distance is not None and seconds is not None and seconds > 0]
    energy = [
        energy_estimates.get(row.get("id")) if energy_estimates is not None
        else row.get("calories_kcal") if row.get("calories_kind") == "active" else None
        for row in rides
    ]
    gross = [row.get("calories_kcal") if row.get("calories_kind") == "gross" else None for row in rides]
    known_days = [row["date"] for row in rides]
    start = first or min(known_days, default=None)
    end = last or max(known_days, default=None)
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 if start and end else 0
    distance_total = _total(distances)
    missing = Counter(
        key for key, values in (
            ("distance_km", distances), ("moving_seconds", moving), ("duration_seconds", durations),
            ("elevation_gain_m", gains), ("calories_kcal", energy),
        ) for value in values if value is None
    )
    missing["average_speed_kmh"] = len(rides) - len(paired)
    return {
        "count": len(rides), "distance_km": distance_total, "moving_seconds": _total(moving),
        "duration_seconds": _total(durations), "elevation_gain_m": _total(gains),
        "calories_kcal": _total(energy), "reported_gross_kcal": _total(gross),
        "average_speed_kmh": sum(distance for distance, _ in paired) * 3600 / sum(seconds for _, seconds in paired)
        if paired else None,
        "average_distance_per_day_km": distance_total / days if days > 0 and distance_total is not None else None,
        "distance_record": _record(list(zip(rides, distances))), "duration_record": _record(list(zip(rides, durations))),
        "days": max(days, 0), "missing": dict(missing),
    }
