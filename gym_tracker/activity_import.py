from __future__ import annotations

import csv
import io
import json
import math
import re
import reprlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .activity import (
    ACTIVITY_FIELDS, HTML_EXTENSIONS, INTEGER_FIELDS,
    MAX_IMPORT_BYTES, NUMBER_FIELDS, normalize_activity,
)


ASSETS = Path(__file__).with_name("assets")
ACTIVITY_IMPORT_SUFFIXES = {".json", ".csv", ".txt", ".tsv", ".gpx"} | HTML_EXTENSIONS
TABLE_COLUMNS = tuple(ACTIVITY_FIELDS)
HTML_SCRIPT_ID = "gym-tracker-cycling-v1"
GPX_NAMESPACES = {"", "http://www.topografix.com/GPX/1/0", "http://www.topografix.com/GPX/1/1"}
GARMIN_NAMESPACES = tuple(f"http://www.garmin.com/xmlschemas/TrackPointExtension/v{v}" for v in (1, 2))
COLUMN_UNITS = {
    "distance": "distance_km", "speed": "average_speed_kmh / max_speed_kmh",
    "height": "elevation_gain_m / elevation_loss_m", "weight": "weight_kg",
    "calories": "calories_kcal", "duration": "duration_seconds / moving_seconds / stopped_seconds",
    "heart_rate": "average_hr_bpm / max_hr_bpm",
}
_ALTERNATE_UNIT = re.compile(
    r"^(distance|(?:average_|max_)?speed|elevation(?:_gain|_loss)?|weight|calories|duration|moving|stopped|"
    r"(?:average_|max_)?hr)_(mi|mile|miles|m|mph|kmh|mps|kph|ft|feet|lb|lbs|pounds|kj|cal|"
    r"min|mins|minutes|h|hr|hours|sec|s|ms|milliseconds|hz)$", re.IGNORECASE,
)


@dataclass(slots=True)
class ActivityImportPreview:
    document: dict[str, Any]
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def activities(self) -> list[dict[str, Any]]:
        rows = self.document.get("activities")
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


@lru_cache(maxsize=1)
def _schema() -> tuple[dict, Draft202012Validator]:
    definition = json.loads((ASSETS / "cycling_schema.json").read_text(encoding="utf-8-sig"))
    return definition, Draft202012Validator(definition, format_checker=FormatChecker())


def _path(parts) -> str:
    return "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in parts)


def _schema_text(error) -> str:
    key = next(reversed(error.path), None)
    if error.validator == "required":
        absent = [name for name in error.validator_value if name not in error.instance]
        return "Заполните обязательные поля: " + ", ".join(absent) + "."
    if error.validator == "enum":
        return "Допустимые значения: " + ", ".join("null" if item is None else str(item) for item in error.validator_value) + "."
    if error.validator == "const":
        return f"Ожидается значение {error.validator_value!r}."
    if error.validator == "format":
        return "Укажите реальную дату в формате ГГГГ-ММ-ДД."
    if error.validator == "pattern":
        return "Укажите время в формате ЧЧ:ММ." if key in ("start_time", "end_time") else "Поле не может быть пустым."
    if error.validator == "minItems":
        return "Добавьте хотя бы одну активность."
    if error.validator in ("minimum", "maximum", "exclusiveMinimum"):
        return "Укажите число из допустимого диапазона."
    if error.validator == "type":
        expected = error.validator_value
        parts = [expected] if isinstance(expected, str) else expected
        words = {"object": "объект", "array": "массив", "string": "текст",
                 "number": "число", "integer": "целое число", "null": "null"}
        return "Ожидается " + " или ".join(words[name] for name in parts) + "."
    return "Проверьте значение по схеме импорта."


def _unknown(row: dict, known, prefix: str) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    known = set(known)
    for key, value in row.items():
        if key in known:
            continue
        if _ALTERNATE_UNIT.fullmatch(key):
            errors.append(f"{prefix}.{key}: единица не поддерживается. Пересчитайте значение в единицу из схемы.")
        else:
            warnings.append(f"{prefix}.{key}: неизвестное поле {reprlib.repr(value)}. Оно будет пропущено.")
    return errors, warnings


def validate_activity_import(payload: object) -> ActivityImportPreview:
    declaration, validator = _schema()
    errors = []
    schema_rows_with_errors = set()
    for error in validator.iter_errors(payload):
        locations = list(error.path)
        if len(locations) >= 2 and locations[0] == "activities":
            schema_rows_with_errors.add(locations[1])
        errors.append(f"{_path(locations)}: {_schema_text(error)}")
    warnings = []
    if not isinstance(payload, dict):
        return ActivityImportPreview({}, errors)
    new_errors, new_warnings = _unknown(payload, declaration["properties"], "$")
    errors.extend(new_errors)
    warnings.extend(new_warnings)
    if isinstance(payload.get("units"), dict):
        new_errors, new_warnings = _unknown(payload["units"], COLUMN_UNITS, "$.units")
        errors.extend(new_errors)
        warnings.extend(new_warnings)
    rows = payload.get("activities")
    if isinstance(rows, list):
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            prefix = f"$.activities[{index}]"
            new_errors, new_warnings = _unknown(row, TABLE_COLUMNS, prefix)
            errors.extend(new_errors)
            warnings.extend(new_warnings)
            if index in schema_rows_with_errors or new_errors:
                continue
            try:
                normalize_activity(row)
            except ValueError as exc:
                errors.append(f"{prefix}: {exc}")
    return ActivityImportPreview(payload, list(dict.fromkeys(errors)), list(dict.fromkeys(warnings)))


def _json_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError(f"В объекте JSON дважды указано поле {key!r}.")
        values[key] = value
    return values


def _json_bad_constant(value: str) -> None:
    raise ValueError(f"Недопустимое значение {value}. Для неизвестных данных используйте null.")


def parse_activity_json(content: str) -> ActivityImportPreview:
    return validate_activity_import(json.loads(
        content, object_pairs_hook=_json_fields, parse_constant=_json_bad_constant,
    ))


def _row_value(key: str, raw: str | None) -> str | float | int | None:
    if raw is None or not raw.strip() or raw.strip().lower() == "null":
        return None
    if key not in NUMBER_FIELDS:
        return raw.strip()
    try:
        if key in INTEGER_FIELDS:
            return int(raw)
        return float(raw.replace(",", "."))
    except ValueError:
        return raw


def _table_preview(content: str, delimiter: str) -> ActivityImportPreview:
    reader = csv.DictReader(io.StringIO(content, newline=""), delimiter=delimiter, strict=True)
    headings = [title.strip() for title in reader.fieldnames or []]
    if len(set(headings)) != len(headings):
        return ActivityImportPreview({}, ["В таблице повторяются заголовки столбцов."])
    missing = {"date", "name", "type"}.difference(headings)
    if missing:
        return ActivityImportPreview({}, [f"Отсутствуют обязательные столбцы: {', '.join(sorted(missing))}."])
    reader.fieldnames = headings
    errors, warnings = _unknown(dict.fromkeys(headings), TABLE_COLUMNS, "Столбцы")
    records = []
    for raw in reader:
        if None in raw:
            errors.append(f"Строка {reader.line_num}: значений больше, чем столбцов.")
            raw.pop(None)
        if not any(value is not None and value.strip() for value in raw.values()):
            continue
        records.append({key: _row_value(key, value) for key, value in raw.items() if key and key in TABLE_COLUMNS})
        for key, value in raw.items():
            if key and key not in TABLE_COLUMNS and value:
                warnings.append(f"Строка {reader.line_num}, {key!r}: {reprlib.repr(value)}.")
    preview = validate_activity_import({"schema_version": 1, "activities": records})
    return ActivityImportPreview(preview.document, errors + preview.errors, warnings + preview.warnings)


class _CycleHtml(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.inside = False
        self.blocks: list[list[str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "script" and attributes.get("id") == HTML_SCRIPT_ID and attributes.get("type") == "application/json":
            self.blocks.append([])
            self.inside = True

    def handle_data(self, data: str) -> None:
        if self.inside:
            self.blocks[-1].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.inside = False


def _html_preview(content: str) -> ActivityImportPreview:
    parser = _CycleHtml()
    parser.feed(content)
    parser.close()
    if not parser.blocks:
        return ActivityImportPreview({}, [
            "В HTML нет блока Gym Tracker Cycling v1. Заполните данные вручную и прикрепите оригинал "
            "либо преобразуйте отчёт во внешний JSON по схеме.",
        ])
    if len(parser.blocks) != 1 or parser.inside:
        return ActivityImportPreview({}, ["HTML должен содержать один закрытый блок Gym Tracker Cycling v1."])
    return parse_activity_json("".join(parser.blocks[0]))


def _float_gpx(value: str | None) -> float | None:
    if value is not None:
        try:
            number = float(value)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _gps_distance(first: tuple[float, float], second: tuple[float, float]) -> float:
    lat_a, lat_b = math.radians(first[0]), math.radians(second[0])
    longitude = math.radians(second[1] - first[1])
    half = math.sin((lat_b - lat_a) / 2) ** 2 + math.cos(lat_a) * math.cos(lat_b) * math.sin(longitude / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(max(0.0, min(1.0, half))))


def _gpxtime(value: str | None) -> datetime | None:
    if value and "T" in value:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


@dataclass(slots=True)
class _TrackPoint:
    coordinates: tuple[float, float] | None
    elevation: float | None
    moment: datetime | None
    heart: float | None


def _track_point(xml: ET.Element, prefix: str) -> _TrackPoint:
    lat, long = _float_gpx(xml.get("lat")), _float_gpx(xml.get("lon"))
    coordinates = (lat, long) if lat is not None and long is not None and -90 <= lat <= 90 and -180 <= long <= 180 else None
    heart = None
    extensions = xml.find(prefix + "extensions")
    if extensions is not None:
        for namespace in GARMIN_NAMESPACES:
            raw = extensions.findtext(f"{{{namespace}}}TrackPointExtension/{{{namespace}}}hr")
            if raw is not None:
                bpm = _float_gpx(raw)
                heart = bpm if bpm is not None and 0 < bpm <= 1_000 else None
                break
    return _TrackPoint(coordinates, _float_gpx(xml.findtext(prefix + "ele")),
                       _gpxtime(xml.findtext(prefix + "time")), heart)


def _track_activity(track: ET.Element, prefix: str, label: str, source: str) -> tuple[dict, list[str]]:
    segments = [
        [_track_point(xml, prefix) for xml in element.findall(prefix + "trkpt")]
        for element in track.findall(prefix + "trkseg")
    ]
    points = [point for segment in segments for point in segment]
    row = {
        "date": None,
        "type": "cycling",
        "name": (track.findtext(prefix + "name") or "").strip() or label,
        "route": (track.findtext(prefix + "desc") or track.findtext(prefix + "cmt") or "").strip() or None,
        "data_source": source,
    }
    remarks = ["Время движения, время остановок и скорости отсутствуют: точки GPX не подтверждают смену режима."]
    edge_count = dist_count = elev_count = 0
    distance = up = down = 0.0
    for segment in segments:
        for a, b in zip(segment, segment[1:]):
            edge_count += 1
            if a.coordinates is not None and b.coordinates is not None:
                distance += _gps_distance(a.coordinates, b.coordinates)
                dist_count += 1
            if a.elevation is not None and b.elevation is not None:
                difference = b.elevation - a.elevation
                up += max(difference, 0)
                down += max(-difference, 0)
                elev_count += 1
    if edge_count and dist_count == edge_count:
        row["distance_km"] = round(distance, 4)
        remarks.append("Дистанция рассчитана по прямым между соседними точками внутри сегментов.")
    else:
        remarks.append("Дистанция неизвестна: недостаточно корректных координат.")
    if edge_count and elev_count == edge_count:
        row["elevation_gain_m"], row["elevation_loss_m"] = round(up, 1), round(down, 1)
        remarks.append("Набор и сброс высоты рассчитаны по соседним точкам без сглаживания.")
    else:
        remarks.append("Набор и сброс высоты неизвестны: высота записана не на всех участках.")
    heart = [point.heart for point in points if point.heart is not None]
    if heart:
        row["average_hr_bpm"], row["max_hr_bpm"] = round(sum(heart) / len(heart)), round(max(heart))
        remarks.append(f"Пульс рассчитан по {len(heart)} из {len(points)} точек с данными Garmin.")
    else:
        remarks.append("Нет образцов пульса Garmin в точках трека.")
    observed = [point.moment for point in points if point.moment is not None]
    aware = {value.utcoffset() is not None for value in observed}
    if observed and len(aware) == 1:
        if True in aware:
            remarks.append("Часы точек переведены в локальный часовой пояс компьютера.")
        else:
            remarks.append("В треке отсутствует часовой пояс. Проверьте локальную дату и время.")
        sample = observed[0].astimezone() if True in aware else observed[0]
        row["date"] = sample.date().isoformat()
        start, end = points[0].moment, points[-1].moment
        if start is not None:
            row["start_time"] = (start.astimezone() if True in aware else start).strftime("%H:%M")
        if end is not None and len(points) > 1:
            row["end_time"] = (end.astimezone() if True in aware else end).strftime("%H:%M")
        if start is not None and end is not None and len(points) > 1 and all(a <= b for a, b in zip(observed, observed[1:])):
            row["duration_seconds"] = round((end - start).total_seconds())
        else:
            remarks.append("Общая длительность неизвестна: нужны метки обеих крайних точек в правильном порядке.")
            row.pop("end_time", None)
    else:
        remarks.append("Не удалось определить дату трека по меткам времени. Укажите дату в предпросмотре.")
    row["data_quality"] = "\n".join(remarks)
    return row, ["Тип «Велосипед» установлен для предпросмотра, проверьте его.", *remarks]


def _gpx_preview(content: str, source: Path) -> ActivityImportPreview:
    if "\x00" in content:
        raise ValueError("GPX должен быть текстовым файлом UTF-8.")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", content, re.IGNORECASE):
        raise ValueError("GPX с объявлением DTD или сущностей не поддерживается.")
    xml = ET.fromstring(content)
    prefix, _, root = xml.tag.rpartition("}")
    namespace = prefix[1:] if prefix else ""
    if root != "gpx" or namespace not in GPX_NAMESPACES:
        raise ValueError("Ожидается документ GPX с корневым элементом gpx.")
    prefix = f"{{{namespace}}}" if namespace else ""
    tracks = xml.findall(prefix + "trk")
    if not tracks:
        raise ValueError("GPX не содержит записанных треков (trk).")
    rows, warnings = [], []
    for index, track in enumerate(tracks, 1):
        name = f"{source.stem} · {index}" if len(tracks) > 1 else source.stem
        row, notes = _track_activity(track, prefix, name, source.name)
        rows.append(row)
        warnings.extend(f"Трек {index}: {note}" for note in notes)
    preview = validate_activity_import({"schema_version": 1, "activities": rows})
    return ActivityImportPreview(preview.document, preview.errors, warnings + preview.warnings)


def read_activity_import(path: Path) -> ActivityImportPreview:
    path = Path(path)
    extension = path.suffix.casefold()
    if extension not in ACTIVITY_IMPORT_SUFFIXES:
        return ActivityImportPreview({}, ["Поддерживаются JSON, CSV, TXT/TSV, GPX и документированный HTML."])
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_IMPORT_BYTES + 1)
        if len(data) > MAX_IMPORT_BYTES:
            raise ValueError("Файл превышает ограничение 32 МиБ.")
        content = data.decode("utf-8-sig")
        if extension == ".json":
            return parse_activity_json(content)
        if extension in HTML_EXTENSIONS:
            return _html_preview(content)
        if extension == ".gpx":
            return _gpx_preview(content, path)
        heading = content.splitlines()[0] if content else ""
        delimiter = (";" if ";" in heading and "," not in heading else ",") if extension == ".csv" else "\t"
        return _table_preview(content, delimiter)
    except UnicodeDecodeError:
        return ActivityImportPreview({}, ["Файл для автоматического разбора должен быть в UTF-8."])
    except json.JSONDecodeError as exc:
        return ActivityImportPreview({}, [f"Некорректный JSON. Строка {exc.lineno}, столбец {exc.colno}."])
    except (OSError, ValueError, OverflowError, csv.Error, ET.ParseError, RecursionError) as exc:
        return ActivityImportPreview({}, [f"Не удалось прочитать данные: {exc}"])


def write_cycling_template(path: Path) -> None:
    Path(path).write_bytes((ASSETS / "cycling_example.json").read_bytes())
