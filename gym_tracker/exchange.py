from __future__ import annotations

import base64
import csv
import io
import json
import math
import re
import reprlib
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

from .files import PHOTO_ANGLES
from .models import EQUIPMENT, LOAD_TYPES, SET_TYPES, WEIGHT_MODES

ASSETS = Path(__file__).with_name("assets")
IMPORT_SUFFIXES = {".json", ".csv", ".txt", ".tsv"}
REPORT_SUFFIXES = {".html", ".md", ".json", ".csv"}

WORKOUT_COLUMNS = {
    "date": "date", "workout_name": "name", "muscle_groups": "muscle_groups",
    "start_time": "start_time", "end_time": "end_time",
    "duration_minutes": "duration_minutes", "workout_notes": "notes",
}
EXERCISE_COLUMNS = {
    "exercise_name": "name", "equipment": "equipment", "muscle_group": "muscle_group",
    "additional_muscle_groups": "additional_muscle_groups", "load_type": "load_type",
    "exercise_bar_weight_kg": "bar_weight_kg", "exercise_notes": "notes",
}
SET_COLUMNS = {
    "set_number": "number", "weight_kg": "weight_kg", "weight_mode": "weight_mode",
    "bar_weight_kg": "bar_weight_kg", "plates_weight_kg": "plates_weight_kg",
    "reps": "reps", "set_type": "type", "failure": "failure",
    "rest_seconds": "rest_seconds", "set_notes": "notes",
}
FLAT_COLUMNS = (
    "workout_key", *WORKOUT_COLUMNS, "exercise_key", *EXERCISE_COLUMNS, *SET_COLUMNS,
)
MEASUREMENT_COLUMNS = {
    "weight_kg": "Вес, кг", "waist_cm": "Талия, см", "chest_cm": "Грудь, см",
    "biceps_cm": "Бицепс, см", "hips_cm": "Бёдра, см",
}
SET_LABELS = {
    "number": "№", "type": "Тип", "failure": "Отказ", "weight_mode": "Запись веса",
    "weight_kg": "Вес / противовес, кг", "bar_weight_kg": "Гриф, кг",
    "plates_weight_kg": "Блины всего, кг", "reps": "Повторы",
    "rest_seconds": "Отдых, с", "notes": "Комментарий",
}


@dataclass(slots=True)
class ImportPreview:
    document: dict[str, Any]
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def workouts(self) -> list[dict[str, Any]]:
        workouts = self.document.get("workouts")
        return [workout for workout in workouts if isinstance(workout, dict)] if isinstance(workouts, list) else []


@dataclass(frozen=True, slots=True)
class ReportPhoto:
    path: Path
    date: str
    angle: str
    caption: str = ""


@dataclass(frozen=True, slots=True)
class ReportTable:
    title: str
    columns: Mapping[str, str]
    rows: Sequence[Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class ReportAppendix:
    data: Mapping[str, Any]
    tables: Sequence[ReportTable]
    charts: Sequence[dict[str, str]]
    csv_columns: Sequence[str]
    csv_rows: Iterable[dict[str, Any]]


@lru_cache(maxsize=1)
def _import_validator() -> Draft202012Validator:
    schema = json.loads((ASSETS / "workout_schema.json").read_text(encoding="utf-8-sig"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _field_path(path: Sequence[object]) -> str:
    return "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in path)


def _schema_error(error: ValidationError) -> str:
    location = _field_path(list(error.absolute_path))
    messages = {
        "const": f"поддерживается только значение {error.validator_value!r}",
        "enum": f"допустимые значения: {', '.join('null' if v is None else str(v) for v in error.validator_value)}"
        if error.validator == "enum" else "",
        "format": "дата должна быть действительной и записана как ГГГГ-ММ-ДД",
        "minimum": f"минимальное значение: {error.validator_value}",
        "maximum": f"максимальное значение: {error.validator_value}",
        "minLength": "время должно быть в формате ЧЧ:ММ",
        "maxLength": "время должно быть в формате ЧЧ:ММ",
        "minItems": "требуется хотя бы одна тренировка",
        "pattern": "укажите непустое название" if error.validator_value == r"\S" else "время должно быть в формате ЧЧ:ММ",
        "uniqueItems": "значения должны быть уникальными",
    }
    message = messages.get(error.validator)
    if error.validator == "required":
        missing = [key for key in error.validator_value if key not in error.instance]
        message = f"обязательные поля: {', '.join(missing)}"
    elif error.validator == "type":
        expected = error.validator_value
        expected = [expected] if isinstance(expected, str) else expected
        types = {
            "integer": "целое число", "number": "число", "object": "объект",
            "array": "массив", "string": "строка", "boolean": "true или false", "null": "null",
        }
        message = f"допустимый тип: {' / '.join(types[value] for value in expected)}"
    return f"{location} — {message or error.message}."


def _unknown_fields(
    value: object, schema: Mapping[str, Any], defs: Mapping[str, Any], path: tuple[object, ...] = (),
) -> Iterator[str]:
    reference = schema.get("$ref")
    if reference:
        schema = defs[reference.rsplit("/", 1)[-1]]
    properties = schema.get("properties")
    if isinstance(value, dict) and properties is not None:
        for key, child in value.items():
            if key in properties:
                yield from _unknown_fields(child, properties[key], defs, (*path, key))
            else:
                sample = reprlib.repr(child)
                yield f"{_field_path((*path, key))} — неизвестное поле {sample}. При сохранении оно будет пропущено."
    elif isinstance(value, list) and "items" in schema:
        for index, child in enumerate(value):
            yield from _unknown_fields(child, schema["items"], defs, (*path, index))


def _value_errors(value: object, path: tuple[object, ...] = ()) -> Iterator[str]:
    if isinstance(value, float) and not math.isfinite(value):
        yield f"{_field_path(path)} — требуется конечное число."
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _value_errors(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _value_errors(child, (*path, index))


def validate_import(document: object) -> ImportPreview:
    """Collect all schema diagnostics and leave the document available for editing."""
    validator = _import_validator()
    errors = list(dict.fromkeys(_schema_error(error) for error in validator.iter_errors(document)))
    errors.extend(_value_errors(document))
    warnings = list(_unknown_fields(document, validator.schema, validator.schema["$defs"]))
    if isinstance(document, dict) and not errors:
        aliases = {"drop_set", "dropset"}
        if any(set_data.get("type") in aliases for set_data in _iter_sets(document)):
            document = deepcopy(document)
            for set_data in _iter_sets(document):
                if set_data.get("type") in aliases:
                    set_data["type"] = "drop"
    return ImportPreview(document if isinstance(document, dict) else {}, errors, warnings)


def _iter_sets(document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for workout in document["workouts"]:
        for exercise in workout["exercises"]:
            yield from exercise["sets"]


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"В объекте JSON дважды указано поле {key!r}.")
        result[key] = value
    return result


def _invalid_constant(constant: str) -> None:
    raise ValueError(f"Недопустимое значение JSON {constant}. Для неизвестных значений используйте null.")


def _flat_value(column: str, raw: str | None) -> Any:
    if raw is None or not raw.strip():
        return None
    value = raw.strip()
    if column.endswith("_notes"):
        return raw
    if column in {"muscle_groups", "additional_muscle_groups"}:
        return [group.strip() for group in value.split("|") if group.strip()]
    if column in {"duration_minutes", "set_number", "reps", "rest_seconds"}:
        try:
            return int(value)
        except ValueError:
            return value
    if column.endswith("_kg"):
        try:
            return float(value.replace(",", "."))
        except ValueError:
            return value
    if column == "failure":
        return {"true": True, "false": False, "1": True, "0": False}.get(value.lower(), value)
    return value


def _flat_fields(row: Mapping[str, str], columns: Mapping[str, str]) -> dict[str, Any]:
    return {
        key: value
        for column, key in columns.items()
        if (value := _flat_value(column, row.get(column))) is not None
    }


def _merge_row(
    target: dict[str, Any], incoming: dict[str, Any], number: int, errors: list[str],
) -> None:
    for key, value in incoming.items():
        if target.setdefault(key, value) != value:
            errors.append(f"Строка {number} — отличаются значения поля {key!r} у одной записи.")


def _read_flat(text: str, delimiter: str) -> ImportPreview:
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    reader.fieldnames = [name.strip() for name in reader.fieldnames or []]
    header = reader.fieldnames
    required = {"date", "workout_name", "exercise_name"}
    if not required.issubset(header):
        missing = ", ".join(sorted(required.difference(header)))
        return ImportPreview({}, [f"Отсутствуют обязательные столбцы: {missing}."])
    if len(set(header)) != len(header):
        return ImportPreview({}, ["В заголовке таблицы есть повторяющиеся имена столбцов."])
    report_columns = {"record_type", "field", "value", "waist_cm", "chest_cm", "biceps_cm", "hips_cm",
                      "measurement_notes", "photo_angle", "photo_caption", "photo_data_uri"}
    is_report = "record_type" in header
    known_columns = {*FLAT_COLUMNS, *report_columns} if is_report else set(FLAT_COLUMNS)
    unknown_columns = [column for column in header if column not in known_columns]
    warnings = [] if is_report else [
        f"Неизвестный столбец {column!r}. При сохранении он будет пропущен." for column in unknown_columns
    ]
    errors: list[str] = []
    workouts: dict[object, dict[str, Any]] = {}
    exercises: dict[object, dict[object, dict[str, Any]]] = defaultdict(dict)
    for row in reader:
        line = reader.line_num
        if None in row:
            errors.append(f"Строка {line} — больше значений, чем столбцов в заголовке.")
        if is_report and row.get("record_type") not in {"", "workout", "exercise", "set", None}:
            continue
        if not any(row.values()):
            continue
        for column in unknown_columns:
            if value := row.get(column):
                warnings.append(f"Строка {line}, {column!r} — {value[:160]!r}.")
        workout_fields = _flat_fields(row, WORKOUT_COLUMNS)
        workout_key = _flat_value("workout_key", row.get("workout_key"))
        if workout_key is None:
            workout_key = tuple(workout_fields.get(key) for key in ("date", "name", "start_time"))
        workout = workouts.setdefault(workout_key, {"exercises": []})
        _merge_row(workout, workout_fields, line, errors)
        exercise_fields = _flat_fields(row, EXERCISE_COLUMNS)
        set_fields = _flat_fields(row, SET_COLUMNS)
        exercise_key = _flat_value("exercise_key", row.get("exercise_key"))
        if not exercise_fields and not set_fields and not exercise_key:
            continue
        if exercise_key is None:
            exercise_key = exercise_fields.get("name")
        workout_exercises = exercises[workout_key]
        if exercise_key not in workout_exercises:
            workout_exercises[exercise_key] = {"sets": []}
            workout["exercises"].append(workout_exercises[exercise_key])
        exercise = workout_exercises[exercise_key]
        _merge_row(exercise, exercise_fields, line, errors)
        if set_fields or row.get("record_type") == "set":
            exercise["sets"].append(set_fields)
    document = {"schema_version": 1, "workouts": list(workouts.values())}
    preview = validate_import(document)
    return ImportPreview(preview.document, errors + preview.errors, warnings + preview.warnings)


def read_import(path: Path) -> ImportPreview:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in IMPORT_SUFFIXES:
        return ImportPreview({}, ["Поддерживаются JSON, CSV и структурированный TXT/TSV."])
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            content = stream.read()
        if suffix == ".json":
            document = json.loads(content, object_pairs_hook=_json_object, parse_constant=_invalid_constant)
            return validate_import(document)
        if suffix == ".csv":
            header = content.splitlines()[0] if content else ""
            delimiter = ";" if ";" in header and "," not in header else ","
        else:
            delimiter = "\t"
        return _read_flat(content, delimiter)
    except UnicodeDecodeError:
        return ImportPreview({}, ["Файл должен быть сохранён в кодировке UTF-8."])
    except json.JSONDecodeError as error:
        return ImportPreview({}, [f"Некорректный JSON. Строка {error.lineno}, столбец {error.colno}."])
    except csv.Error as error:
        return ImportPreview({}, [f"Некорректная структура таблицы: {error}."])
    except (OSError, ValueError, RecursionError) as error:
        return ImportPreview({}, [f"Не удалось прочитать файл. {error}"])


def _format_cell(value: Any) -> Any:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, list):
        return "|".join(value)
    return value


def _flat_rows(workouts: Sequence[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for workout_number, workout in enumerate(workouts, 1):
        header = {column: _format_cell(workout.get(key)) for column, key in WORKOUT_COLUMNS.items()}
        header["workout_key"] = workout_number
        exercises = workout.get("exercises") or []
        if not exercises:
            yield {**header, "record_type": "workout"}
        for exercise_number, exercise in enumerate(exercises, 1):
            exercise_row = {
                **header, "exercise_key": exercise_number,
                **{column: _format_cell(exercise.get(key)) for column, key in EXERCISE_COLUMNS.items()},
            }
            sets = exercise.get("sets") or []
            if not sets:
                yield {**exercise_row, "record_type": "exercise"}
            for position, set_data in enumerate(sets, 1):
                fields = {column: _format_cell(set_data.get(key)) for column, key in SET_COLUMNS.items()}
                fields["set_number"] = fields["set_number"] if fields["set_number"] is not None else position
                yield {**exercise_row, **fields, "record_type": "set"}


def _exercise_csv_format(rows: Iterable[dict[str, Any]], *, columns: Sequence[str], delimiter: str) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, columns, delimiter=delimiter, extrasaction="ignore", lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def write_import_template(path: Path) -> None:
    path = Path(path)
    example = (ASSETS / "workout_example.json").read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    if suffix == ".json":
        path.write_text(example, encoding="utf-8")
    elif suffix in {".csv", ".txt", ".tsv"}:
        workouts = json.loads(example)["workouts"]
        content = _exercise_csv_format(
            _flat_rows(workouts), columns=FLAT_COLUMNS, delimiter="," if suffix == ".csv" else "\t",
        )
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            stream.write(content)
    else:
        raise ValueError("Шаблон можно сохранить в формате JSON, CSV или TXT/TSV.")


_SUMMARY_LABELS = {
    "workouts": "Тренировок", "exercises": "Упражнений", "working_sets": "Рабочих подходов",
    "warmup_sets": "Разминочных подходов", "reps": "Повторов", "max_working_weight": "Макс. рабочий вес, кг",
    "working_volume": "Рабочий объём, кг × повт.", "warmup_volume": "Разминочный объём, кг × повт.",
    "volume": "Общий объём, кг × повт.", "rest_total": "Известный суммарный отдых, с",
    "rest_avg": "Средний известный отдых, с", "duration_minutes": "Длительность, мин",
    "incomplete_volume": "Неполные данные об объёме", "incomplete_reps": "Неполные данные о повторах",
    "incomplete_rest": "Неполные данные об отдыхе", "incomplete_duration": "Неполные данные о длительности",
    "workouts_by_group": "Тренировок по группам мышц", "sets_by_group": "Подходов по группам мышц",
    "workout_frequency_per_week": "Тренировок в неделю", "estimated_1rm": "Приблизительный 1ПМ, кг",
    "bodyweight_sets": "Подходов с собственным весом", "bodyweight_reps": "Повторов с собственным весом",
    "assisted_sets": "Подходов с противовесом", "assisted_reps": "Повторов с противовесом",
    "added_sets": "Подходов с дополнительным весом", "added_reps": "Повторов с дополнительным весом",
    "added_volume": "Объём дополнительного веса, кг × повт.",
    "incomplete_working_volume": "Неполные данные о рабочем объёме",
    "incomplete_warmup_volume": "Неполные данные о разминочном объёме",
    "known_rests": "Записанных интервалов отдыха", "special_loads": "Особые нагрузки",
    "bodyweight": "Собственный вес", "added": "Дополнительный вес", "assisted": "Противовес",
    "sets": "Подходов", "weighted_reps": "Вес × повторы", "unknown_load_sets": "Подходов с неполными данными",
}
_BODY_LABELS = {"date": "Дата", **MEASUREMENT_COLUMNS, "notes": "Комментарий"}
_RECORD_LABELS = {
    "name": "Упражнение", "date": "Дата", "equipment": "Оборудование",
    "reps": "Повторы", "weight_kg": "Вес, кг",
}


def _display(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value)


def _summary_items(
    data: Mapping[str, Any], groups: tuple[str, ...] = (),
) -> Iterator[tuple[str, Any]]:
    for key, value in data.items():
        if key == "records":
            continue
        label = " / ".join((*groups, _SUMMARY_LABELS.get(key, key)))
        if isinstance(value, Mapping):
            yield from _summary_items(value, (label,))
        else:
            yield label, value


def _comparison_items(
    comparison: Mapping[str, Any],
) -> tuple[list[str], list[tuple[str, list[Any]]]]:
    periods = [label for label, metrics in comparison.items() if isinstance(metrics, Mapping)]
    by_period: list[dict[str, Any]] = [dict(_summary_items(comparison[label])) for label in periods]
    names = dict.fromkeys(name for stats in by_period for name in stats)
    return periods, [(name, [stats.get(name) for stats in by_period]) for name in names]


def _data_uri(content: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"


def _image_record(photo: ReportPhoto) -> dict[str, str]:
    from PIL import Image, ImageOps

    with Image.open(photo.path) as original:
        image = ImageOps.exif_transpose(original)
        image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        if "A" in image.getbands() or "transparency" in image.info:
            rgba = image.convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        else:
            image = image.convert("RGB")
        image.info.clear()
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=90)
    return {
        "date": photo.date, "angle": photo.angle, "caption": photo.caption,
        "data_uri": _data_uri(buffer.getvalue(), "image/jpeg"),
    }


def _chart(title: str, dates: Sequence[date], series: Mapping[str, Sequence[Any]]) -> dict[str, str] | None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.dates import AutoDateLocator, ConciseDateFormatter, date2num
    from matplotlib.figure import Figure

    lines = {
        label: [math.nan if value is None else value for value in values]
        for label, values in series.items()
        if any(value is not None for value in values)
    }
    if not dates or not lines:
        return None
    figure = Figure(figsize=(7.1, 2.85), dpi=133, facecolor="#ffffff", layout="constrained")
    canvas = FigureCanvasAgg(figure)
    axes = figure.add_subplot()
    axes.set_facecolor("#f8faff")
    for label, values in lines.items():
        axes.plot(dates, values, label=label, marker="o", markersize=3, linewidth=1.6)
    first, last = date2num(min(dates)), date2num(max(dates))
    padding = max(1, (last - first) * 0.03)
    axes.set_xlim(max(first - padding, date2num(date.min)), min(last + padding, date2num(date.max)))
    locator = AutoDateLocator(minticks=2, maxticks=6)
    axes.xaxis.set_major_locator(locator)
    axes.xaxis.set_major_formatter(ConciseDateFormatter(
        locator, formats=["%Y", "%m.%Y", "%d.%m", "%H:%M", "%H:%M", "%S"],
        zero_formats=["", "%Y", "%m.%Y", "%d.%m", "%H:%M", "%H:%M"],
        offset_formats=["", "%Y", "%Y", "%d.%m.%Y", "%d.%m.%Y", "%d.%m.%Y"],
    ))
    axes.grid(axis="y", alpha=0.25)
    for position in ("top", "right"):
        axes.spines[position].set_visible(False)
    if len(lines) > 1:
        axes.legend(loc="best", frameon=False, fontsize=8)
    buffer = io.BytesIO()
    canvas.print_png(buffer)
    figure.clear()
    return {"title": title, "data_uri": _data_uri(buffer.getvalue(), "image/png")}


def _report_charts(
    workouts: Sequence[Mapping[str, Any]],
    measurements: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    from gym_tracker.analytics import exercise_history, period_stats

    charts = []

    def add(title: str, days: Sequence[date], series: Mapping[str, Sequence[Any]]) -> None:
        chart = _chart(title, days, series)
        if chart is not None:
            charts.append(chart)

    if workouts:
        by_day: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for workout in workouts:
            by_day[workout["date"]].append(workout)
        dates = sorted(by_day)
        daily = [period_stats(by_day[day]) for day in dates]
        days = [date.fromisoformat(day) for day in dates]
        add("Частота тренировок", days, {"Тренировок": [len(by_day[day]) for day in dates]})
        for key in ("duration_minutes", "rest_avg"):
            add(_SUMMARY_LABELS[key], days, {key: [stats.get(key) for stats in daily]})
        for fields, label in [
            (("working_sets", "warmup_sets"), "Подходы"),
            (("working_volume", "warmup_volume"), "Объём (по известным данным)"),
        ]:
            add(label, days, {_SUMMARY_LABELS[key]: [stats.get(key) for stats in daily] for key in fields})
        exercise_ids = {
            exercise.get("exercise_id")
            for workout in workouts for exercise in workout.get("exercises", [])
        }
        if len(exercise_ids) == 1 and None not in exercise_ids:
            exercise_id = next(iter(exercise_ids))
            variants: dict[tuple[str | None, str | None], list[dict]] = defaultdict(list)
            for row in exercise_history(workouts, exercise_id):
                variants[row.get("equipment"), row.get("load_type")].append(row)
            for (equipment, load_type), history in variants.items():
                days = [date.fromisoformat(row["date"]) for row in history]
                variant_title = f" · {EQUIPMENT.get(equipment, 'Оборудование неизвестно')} / {LOAD_TYPES.get(load_type, 'Тип нагрузки неизвестен')}"
                for key in ("max_working_weight", "reps", "volume", "working_sets", "estimated_1rm"):
                    label = _SUMMARY_LABELS[key]
                    add(label + variant_title, days, {label: [row.get(key) for row in history]})

    if measurements:
        ordered = sorted(measurements, key=lambda row: row["date"])
        days = [date.fromisoformat(row["date"]) for row in ordered]
        add("Вес тела, кг", days, {"Вес, кг": [row.get("weight_kg") for row in ordered]})
        add("Замеры тела, см", days, {
            title: [row.get(key) for row in ordered]
            for key, title in MEASUREMENT_COLUMNS.items() if key != "weight_kg"
        })
    return charts


def _set_rows(exercise: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    for index, row in enumerate(exercise.get("sets") or [], 1):
        staged = dict(row)
        staged["number"] = row.get("number", index)
        staged["type"] = SET_TYPES.get(row.get("type"), row.get("type"))
        staged["weight_mode"] = WEIGHT_MODES.get(row.get("weight_mode"), row.get("weight_mode"))
        yield staged


def _record_rows(records: Sequence[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for record in records:
        yield {**record, "equipment": EQUIPMENT.get(record.get("equipment"), record.get("equipment"))}


@lru_cache(maxsize=1)
def _html_environment() -> Environment:
    environment = Environment(
        loader=FileSystemLoader(ASSETS), autoescape=select_autoescape(("html",)),
        trim_blocks=True, lstrip_blocks=True,
    )
    environment.filters["display"] = _display
    return environment


def _html_report(report: dict[str, Any], tables: Sequence[ReportTable] = ()) -> str:
    from gym_tracker.analytics import workout_stats

    workouts = report["workouts"]
    return _html_environment().get_template("report.html").render(
        report=report, title=report["title"],
        summary=list(_summary_items(report["summary"])),
        comparison=_comparison_items(report["comparison"]),
        records=list(_record_rows(report["summary"].get("records") or [])),
        workout_stats=[list(_summary_items(workout_stats(workout))) for workout in workouts],
        set_rows=_set_rows, set_labels=SET_LABELS, record_labels=_RECORD_LABELS,
        body_labels=_BODY_LABELS, equipment_labels=EQUIPMENT, load_labels=LOAD_TYPES, angle_labels=PHOTO_ANGLES,
        appendix_tables=tables,
    )


def _md_cell(value: Any) -> str:
    return (
        _display(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    )


def _md_table(headers: Iterable[Any], rows: Iterable[Iterable[Any]]) -> str:
    headers = list(headers)
    content = [headers, ["---"] * len(headers), *rows]
    return "\n".join("| " + " | ".join(_md_cell(value) for value in row) + " |" for row in content)


def _markdown_report(report: dict[str, Any], tables: Sequence[ReportTable] = ()) -> str:
    parts = [f"# {_md_cell(report['title'])}"]
    if summary := list(_summary_items(report["summary"])):
        parts.extend(["## Общая статистика", _md_table(("Показатель", "Значение"), summary)])
    periods, comparison = _comparison_items(report["comparison"])
    if comparison:
        parts.extend([
            "## Сравнение периодов",
            _md_table(("Показатель", *periods), ((label, *values) for label, values in comparison)),
        ])
    if records := report["summary"].get("records"):
        parts.extend([
            "## Личные рекорды",
            _md_table(_RECORD_LABELS.values(), (
                (record.get(key) for key in _RECORD_LABELS) for record in _record_rows(records)
            )),
        ])
    for workout in report["workouts"]:
        parts.append(f"## {_md_cell(workout['date'])} · {_md_cell(workout['name'])}")
        metadata = [
            ("Мышцы", workout.get("muscle_groups")), ("Начало", workout.get("start_time")),
            ("Окончание", workout.get("end_time")), ("Длительность, мин", workout.get("duration_minutes")),
            ("Заметки", workout.get("notes")),
        ]
        parts.append(_md_table(("Поле", "Значение"), metadata))
        for exercise in workout.get("exercises") or []:
            parts.append(f"### {_md_cell(exercise['name'])}")
            parts.append(_md_table(SET_LABELS.values(), ((row.get(key) for key in SET_LABELS) for row in _set_rows(exercise))))
    if report["measurements"]:
        parts.extend([
            "## Замеры тела",
            _md_table(_BODY_LABELS.values(), (
                (row.get(key) for key in _BODY_LABELS) for row in report["measurements"]
            )),
        ])
    for table in tables:
        parts.extend([
            f"## {_md_cell(table.title)}",
            _md_table(table.columns.values(), ((row.get(key) for key in table.columns) for row in table.rows)),
        ])
    raw = json.dumps(
        {key: value for key, value in report.items() if key not in {"charts", "photos"}},
        ensure_ascii=False, indent=2, allow_nan=False,
    )
    fence = "\x60" * max(3, max((len(match) + 1 for match in re.findall(r"\x60+", raw)), default=0))
    parts.extend(["## Исходные данные", f"{fence}json\n{raw}\n{fence}"])
    if report["charts"]:
        parts.append("## Графики")
        parts.extend(f"![{_md_cell(chart['title'])}]({chart['data_uri']})" for chart in report["charts"])
    if report["photos"]:
        parts.append("## Фотографии")
        for photo in report["photos"]:
            caption = _md_cell(photo["caption"] or PHOTO_ANGLES.get(photo["angle"], photo["angle"]))
            parts.append(f"{photo['date']} · {caption}\n\n![Фото]({photo['data_uri']})")
    return "\n\n".join(parts) + "\n"


def _report_csv_rows(report: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield from _flat_rows(report["workouts"])
    for row in report["measurements"]:
        yield {**row, "record_type": "measurement", "measurement_notes": row.get("notes")}
    for label, value in _summary_items(report["summary"]):
        yield {"record_type": "summary", "field": label, "value": json.dumps(value, ensure_ascii=False)}
    periods, comparison = _comparison_items(report["comparison"])
    for label, values in comparison:
        for period, value in zip(periods, values):
            yield {"record_type": "comparison", "field": f"{period} / {label}", "value": json.dumps(value, ensure_ascii=False)}
    for record in report["summary"].get("records") or []:
        yield {"record_type": "record", "date": record.get("date"), "exercise_name": record.get("name"),
               "equipment": record.get("equipment"), "weight_kg": record.get("weight_kg"), "reps": record.get("reps")}
    for number, photo in enumerate(report["photos"], 1):
        uri = photo["data_uri"]
        chunk_size = 30_000
        for offset in range(0, len(uri), chunk_size):
            yield {
                "record_type": "photo", "date": photo["date"], "photo_angle": photo["angle"],
                "photo_caption": photo["caption"], "field": f"{number}.{1 + offset // chunk_size}",
                "photo_data_uri": uri[offset:offset + chunk_size],
            }


def _write_report(path: Path, content: str, encoding: str) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding=encoding, newline="", dir=path.parent, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def export_report(
    path: Path,
    *,
    title: str,
    workouts: Sequence[Mapping[str, Any]],
    measurements: Sequence[Mapping[str, Any]] = (),
    photos: Sequence[ReportPhoto] = (),
    summary: Mapping[str, Any] | None = None,
    comparison: Mapping[str, Any] | None = None,
    appendix: ReportAppendix | None = None,
) -> None:
    """Write the selected report locally. Images enter the report only through photos."""
    from gym_tracker.analytics import period_stats

    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in REPORT_SUFFIXES:
        raise ValueError("Отчёт можно сохранить в HTML, Markdown, JSON или CSV.")
    report = {
        "schema_version": 1, "title": title, "workouts": list(workouts), "measurements": list(measurements),
        "summary": dict(summary) if summary is not None else period_stats(workouts),
        "comparison": dict(comparison or {}),
        "photos": [_image_record(photo) for photo in photos],
        "charts": _report_charts(workouts, measurements) if suffix in {".html", ".md"} else [],
    }
    tables: Sequence[ReportTable] = ()
    if appendix is not None:
        report["journal"] = appendix.data
        report["charts"].extend(appendix.charts)
        tables = appendix.tables
    encoding = "utf-8"
    if suffix == ".html":
        content = _html_report(report, tables)
    elif suffix == ".md":
        content = _markdown_report(report, tables)
    elif suffix == ".json":
        content = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    else:
        columns = (
            "record_type", *FLAT_COLUMNS, "waist_cm", "chest_cm", "biceps_cm", "hips_cm",
            "measurement_notes", "field", "value", "photo_angle", "photo_caption", "photo_data_uri",
        )
        rows = _report_csv_rows(report)
        if appendix is not None:
            from itertools import chain

            columns = tuple(dict.fromkeys((*columns, *appendix.csv_columns)))
            rows = chain(rows, appendix.csv_rows)
        content = _exercise_csv_format(rows, columns=columns, delimiter=",")
        encoding = "utf-8-sig"
    _write_report(path, content, encoding)

