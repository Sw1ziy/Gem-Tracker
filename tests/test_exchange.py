from __future__ import annotations

import base64
import csv
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from gym_tracker.exchange import (
    ASSETS, ReportPhoto, export_report, read_import, validate_import, write_import_template,
)
from gym_tracker.storage import Repository


def _example() -> dict:
    return json.loads((ASSETS / "workout_example.json").read_text(encoding="utf-8-sig"))


@pytest.mark.parametrize("suffix", [".json", ".csv", ".txt"])
def test_exported_template_can_be_imported(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"example{suffix}"
    write_import_template(path)
    preview = read_import(path)
    assert not preview.errors
    assert not preview.warnings
    assert len(preview.workouts) == 1
    workout = preview.workouts[0]
    assert workout["muscle_groups"] == ["Грудь", "Трицепс"]
    sets = workout["exercises"][0]["sets"]
    assert sets[0]["plates_weight_kg"] == 0
    assert sets[1]["weight_kg"] == 47.5
    assert sets[2].get("rest_seconds") is None
    assert sets[2]["failure"] is True


def test_preview_preserves_unknown_fields_and_reports_invalid_values() -> None:
    document = _example()
    workout = document["workouts"][0]
    workout["date"] = "2027-02-29"
    workout["total_energy"] = 102
    workout["exercises"][0]["sets"][0]["reps"] = -1
    workout["exercises"][0]["sets"][0]["tempo"] = "2-1-2"
    result = validate_import(document)
    assert any("workouts[0].date" in error for error in result.errors)
    assert any("sets[0].reps" in error for error in result.errors)
    assert any("total_energy" in warning and "102" in warning for warning in result.warnings)
    assert any("tempo" in warning and "2-1-2" in warning for warning in result.warnings)
    assert result.document is document


def test_legacy_drop_set_alias_is_normalized_without_mutating_input() -> None:
    document = _example()
    entry = document["workouts"][0]["exercises"][0]["sets"][0]
    entry["type"] = "drop_set"
    result = validate_import(document)
    assert not result.errors
    assert result.workouts[0]["exercises"][0]["sets"][0]["type"] == "drop"
    assert entry["type"] == "drop_set"


@pytest.mark.parametrize("content", [
    '{',
    '{"schema_version": 1, "schema_version": 2, "workouts": []}',
    '{"schema_version": 1, "workouts": [{"date": "2027-01-05", "name": "x", "exercises": [], "weight": NaN}]}',
    '{"schema_version": 1, "workouts": [{"date": "2027-01-05", "name": "x", "exercises": [], "weight": 1e500}]}',
])
def test_bad_json_is_reported(tmp_path: Path, content: str) -> None:
    path = tmp_path / "input.json"
    path.write_text(content, encoding="utf-8")
    assert read_import(path).errors


def test_csv_groups_distinct_workouts_on_same_day(tmp_path: Path) -> None:
    path = tmp_path / "input.csv"
    path.write_text(
        "workout_key;date;workout_name;exercise_key;exercise_name;weight_kg;reps;tempo\n"
        "A;2027-01-02;Тренировка;1;Жим;22,5;12;медленно\n"
        "A;2027-01-02;Тренировка;2;Жим;40;6;\n"
        "B;2027-01-02;Тренировка;1;Жим;;7;\n",
        encoding="utf-8",
    )
    preview = read_import(path)
    assert not preview.errors
    assert any("медленно" in warning for warning in preview.warnings)
    first, second = preview.workouts
    assert len(first["exercises"]) == 2
    assert first["exercises"][0]["sets"][0]["weight_kg"] == 22.5
    assert second["exercises"][0]["sets"][0].get("weight_kg") is None


def test_reports_preserve_raw_numbers_embed_selected_photos_and_roundtrip_workouts(tmp_path: Path) -> None:
    database = Repository(tmp_path / "profile")
    try:
        database.import_workouts(_example()["workouts"], "example.json")
        workouts = database.list_workouts()
    finally:
        database.close()

    original = tmp_path / "original.png"
    Image.effect_noise((800, 1400), 85).save(original)
    original_bytes = original.read_bytes()
    photos = [ReportPhoto(original, "2027-01-05", "front", "<личное фото>")]
    measurements = [{"date": "2027-01-05", "weight_kg": 81.25, "waist_cm": 80.4, "notes": "Утром"}]
    options = dict(title="<script>Форма</script>", workouts=workouts, measurements=measurements)
    comparison = {"Январь": {"workouts": 1}, "Февраль": {"workouts": 0}}
    for suffix in ("html", "md", "json", "csv"):
        output = tmp_path / f"report.{suffix}"
        export_report(output, photos=photos, comparison=comparison, **options)
        assert output.stat().st_size > 1000

    html_report = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert "<script>" not in html_report
    assert "&lt;личное фото&gt;" in html_report
    assert "data:image/jpeg;base64," in html_report
    assert "data:image/png;base64," in html_report
    assert "81.25" in html_report
    assert "47.5" in html_report
    assert "<th scope=\"col\">Январь</th><th scope=\"col\">Февраль</th>" in html_report

    json_report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    sets = json_report["workouts"][0]["exercises"][0]["sets"]
    assert sets[1]["weight_kg"] == 47.5
    assert sets[2]["rest_seconds"] is None
    photo_uri = json_report["photos"][0]["data_uri"]
    with Image.open(io.BytesIO(base64.b64decode(photo_uri.split(",")[1]))) as included:
        assert included.size == (800, 1400)
    assert original.read_bytes() == original_bytes

    markdown_report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert '"rest_seconds": null' in markdown_report
    assert markdown_report.index("Исходные данные") < markdown_report.index("data:image/")

    with (tmp_path / "report.csv").open(newline="", encoding="utf-8-sig") as file:
        csv_rows = list(csv.DictReader(file))
    photo_chunks = [row["photo_data_uri"] for row in csv_rows if row["record_type"] == "photo"]
    assert len(photo_chunks) > 1
    assert "".join(photo_chunks) == photo_uri
    csv_import = read_import(tmp_path / "report.csv")
    assert not csv_import.errors
    assert csv_import.workouts[0]["exercises"][0]["sets"][1]["weight_kg"] == 47.5

    export_report(tmp_path / "private.json", **options)
    private = json.loads((tmp_path / "private.json").read_text(encoding="utf-8"))
    assert private["photos"] == []

