from __future__ import annotations

import csv
import io
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from .models import iso_date, parse_number

if TYPE_CHECKING:
    from .storage import Repository


NUTRITION_SQL = """
CREATE TABLE NutritionDays (
    date TEXT PRIMARY KEY NOT NULL,
    calories_kcal REAL,
    protein_g REAL,
    fat_g REAL,
    carbs_g REAL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'complete', 'skipped')),
    notes TEXT
);
CREATE TABLE WorkoutEnergy (
    workout_id INTEGER PRIMARY KEY REFERENCES Workouts(id) ON DELETE CASCADE,
    intensity TEXT,
    met_override REAL,
    calories_kcal REAL,
    calories_kind TEXT,
    calories_source TEXT,
    calories_method TEXT,
    calories_assumptions TEXT,
    calories_min_kcal REAL,
    calories_max_kcal REAL,
    notes TEXT
);
CREATE TABLE NutritionImportHistory (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    source TEXT NOT NULL,
    day_count INTEGER NOT NULL
);
"""

STATUS_LABELS = {
    "draft": "Предварительный",
    "complete": "Завершённый",
    "skipped": "Пропущенный",
}
NUTRIENT_LABELS = {
    "calories_kcal": "Калории, ккал",
    "protein_g": "Белки, г",
    "fat_g": "Жиры, г",
    "carbs_g": "Углеводы, г",
}
NUTRITION_FIELDS = ("date", *NUTRIENT_LABELS, "status", "notes")


class NutritionDay(TypedDict, total=False):
    date: str
    calories_kcal: float | None
    protein_g: float | None
    fat_g: float | None
    carbs_g: float | None
    status: str
    notes: str | None


@dataclass(slots=True)
class NutritionPreview:
    records: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def normalize_nutrition(row: Mapping) -> NutritionDay:
    status = row.get("status")
    if status is None or status == "":
        status = "draft"
    if not isinstance(status, str) or status not in STATUS_LABELS:
        raise ValueError("Статус должен быть draft, complete или skipped.")
    notes = row.get("notes")
    if notes is not None and not isinstance(notes, str):
        raise ValueError("Комментарий должен быть текстом.")
    return {
        "date": iso_date(row.get("date")),
        **{key: parse_number(row.get(key), label) for key, label in NUTRIENT_LABELS.items()},
        "status": status,
        "notes": notes,
    }


def validate_nutrition(document: object) -> NutritionPreview:
    preview = NutritionPreview()
    if isinstance(document, dict) and "days" in document:
        version = document.get("schema_version", 1)
        if type(version) is not int or version != 1:
            preview.errors.append("Поддерживается версия схемы питания 1.")
        preview.warnings.extend(
            f"Неизвестное поле документа {key!r}." for key in document.keys() - {"schema_version", "days"}
        )
        records = document["days"]
    elif isinstance(document, dict):
        records = [document]
    else:
        records = document
    if not isinstance(records, list) or not records:
        preview.errors.append("Укажите хотя бы один дневной итог.")
        return preview
    for index, row in enumerate(records, 1):
        if not isinstance(row, dict):
            preview.errors.append(f"Запись {index}: ожидается объект с итогами дня.")
            continue
        preview.warnings.extend(
            f"Запись {index}: неизвестное поле {key!r} со значением {repr(value)[:180]}."
            for key, value in row.items() if key not in NUTRITION_FIELDS
        )
        try:
            preview.records.append(normalize_nutrition(row))
        except ValueError as exc:
            preview.records.append(dict(row))
            preview.errors.append(f"Запись {index}: {exc}")
    duplicates = Counter(
        row["date"] for row in preview.records if isinstance(row.get("date"), str)
    )
    preview.errors.extend(
        f"Дата {value} встречается в файле несколько раз. Оставьте по одной итоговой записи."
        for value, count in sorted(duplicates.items()) if count > 1
    )
    return preview


def _json_fields(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Поле {key!r} указано в одном объекте дважды.")
        result[key] = value
    return result


def _csv_value(field: str, raw: str | None) -> str | float | None:
    if raw is None or not raw.strip():
        return None
    if field in NUTRIENT_LABELS:
        try:
            return float(raw.replace(",", "."))
        except ValueError:
            return raw
    return raw if field == "notes" else raw.strip()


def read_nutrition(path: Path) -> NutritionPreview:
    try:
        text = path.read_text(encoding="utf-8-sig")
        if path.suffix.casefold() == ".json":
            return validate_nutrition(json.loads(text, object_pairs_hook=_json_fields))
        if path.suffix.casefold() != ".csv":
            return NutritionPreview(errors=["Выберите файл питания JSON или CSV."])
        header = text.splitlines()[0] if text else ""
        delimiter = ";" if ";" in header and "," not in header else ","
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        fields = [name.strip() for name in reader.fieldnames or []]
        if "date" not in fields:
            return NutritionPreview(errors=["CSV должен содержать столбец date."])
        if len(set(fields)) != len(fields):
            return NutritionPreview(errors=["В заголовке CSV есть повторяющиеся столбцы."])
        reader.fieldnames = fields
        rows, errors = [], []
        for row in reader:
            if None in row:
                errors.append(f"Строка {reader.line_num}: значений больше, чем столбцов.")
            if any(row.values()):
                rows.append({key: _csv_value(key, value) for key, value in row.items() if key is not None})
        preview = validate_nutrition(rows)
        preview.errors[:0] = errors
        return preview
    except json.JSONDecodeError as exc:
        return NutritionPreview(errors=[f"Некорректный JSON. Строка {exc.lineno}, столбец {exc.colno}."])
    except (OSError, ValueError, csv.Error, RecursionError) as exc:
        return NutritionPreview(errors=[f"Не удалось прочитать файл питания. {exc}"])


class NutritionStore:
    def __init__(self, repo: Repository):
        self.repo = repo

    def get_day(self, day: str) -> NutritionDay | None:
        row = self.repo.connection.execute(
            "SELECT * FROM NutritionDays WHERE date=?", (iso_date(day),)
        ).fetchone()
        return dict(row) if row is not None else None

    def list_days(self, first: str | None = None, last: str | None = None) -> list[NutritionDay]:
        start = iso_date(first) if first is not None else "0001-01-01"
        end = iso_date(last) if last is not None else "9999-12-31"
        return [
            dict(row) for row in self.repo.connection.execute(
                "SELECT * FROM NutritionDays WHERE date BETWEEN ? AND ? ORDER BY date DESC", (start, end),
            )
        ]

    def _upsert(self, row: NutritionDay) -> None:
        self.repo.connection.execute("""
            INSERT INTO NutritionDays (date, calories_kcal, protein_g, fat_g, carbs_g, status, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(date) DO UPDATE SET
                calories_kcal=excluded.calories_kcal, protein_g=excluded.protein_g,
                fat_g=excluded.fat_g, carbs_g=excluded.carbs_g, status=excluded.status, notes=excluded.notes
        """, tuple(row[field] for field in NUTRITION_FIELDS))

    def save_day(self, row: Mapping) -> None:
        self._upsert(normalize_nutrition(row))

    def delete_day(self, day: str) -> None:
        self.repo.connection.execute("DELETE FROM NutritionDays WHERE date=?", (iso_date(day),))

    def conflicting_dates(self, records: Sequence[Mapping]) -> list[str]:
        days = {row["date"] for row in records}
        return sorted(row["date"] for row in self.list_days() if row["date"] in days)

    def import_days(
        self, records: Sequence[Mapping], *, replace_existing: bool = False, source: str | None = None,
    ) -> int:
        preview = validate_nutrition([dict(row) for row in records])
        if preview.errors:
            raise ValueError("\n".join(preview.errors))
        with self.repo.transaction():
            conflicts = self.conflicting_dates(preview.records)
            if conflicts and not replace_existing:
                raise ValueError("Подтвердите обновление существующих итогов: " + ", ".join(conflicts))
            for row in preview.records:
                self._upsert(row)
            if source:
                self.repo.connection.execute(
                    "INSERT INTO NutritionImportHistory (date, source, day_count) VALUES (?, ?, ?)",
                    (datetime.now().astimezone().isoformat(timespec="seconds"), Path(source).name, len(preview.records)),
                )
        return len(preview.records)

    def list_imports(self) -> list[dict]:
        return [
            dict(row) for row in self.repo.connection.execute(
                "SELECT date, source, day_count FROM NutritionImportHistory ORDER BY id DESC"
            )
        ]
