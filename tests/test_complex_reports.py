from __future__ import annotations

import csv
import json
import os

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from gym_tracker.activity import ActivityRepository
from gym_tracker.complex_reports import export_complex_report
from gym_tracker.energy import EnergyStore
from gym_tracker.exchange import ReportPhoto, read_import
from gym_tracker.nutrition import NutritionStore
from gym_tracker.storage import Repository
from gym_tracker.ui_exchange import ReportDialog


@pytest.fixture()
def repo(tmp_path):
    profile = Repository(tmp_path / "profile")
    profile.set_settings({
        "energy_sex": "male", "age": 31, "height_cm": 175, "weight_kg": 76,
        "routine_activity": "sedentary", "target_calories_kcal": 2200,
    })
    for day, weight in (("2025-01-03", 47.5), ("2025-01-04", 52.5)):
        identity = profile.save_workout({
            "date": day, "name": "Силовая тренировка", "start_time": "18:00", "end_time": "19:00",
            "exercises": [{"name": "Жим", "equipment": "barbell", "sets": [
                {"type": "working", "weight_kg": weight, "reps": 8, "rest_seconds": 90},
            ]}],
        })
        EnergyStore(profile).save_workout(identity, {
            "calories_kcal": 145, "calories_kind": "active", "calories_source": "Фитнес-трекер",
            "calories_min_kcal": 120, "calories_max_kcal": 170,
        })
    ActivityRepository(profile).save_activity({
        "date": "2025-01-04", "name": "Ночная доставка <метка>", "type": "courier", "ride_type": "work",
        "start_time": "23:30", "end_time": "00:30", "duration_seconds": 3600, "moving_seconds": 3600,
        "distance_km": 20.5, "calories_kind": "active", "calories_source": "Фитнес-трекер", "calories_kcal": 160,
        "data_quality": "Пульс неизвестен",
    })
    NutritionStore(profile).save_day({
        "date": "2025-01-04", "calories_kcal": 1900, "protein_g": 122.5, "fat_g": None,
        "carbs_g": 195, "status": "complete",
    })
    profile.save_measurement({"date": "2025-01-04", "weight_kg": 75.5, "waist_cm": 82.4})
    try:
        yield profile
    finally:
        profile.close()


@pytest.mark.parametrize("suffix", [".html", ".md", ".json", ".csv"])
def test_period_report_contains_activity_strength_nutrition_and_energy(tmp_path, repo, suffix):
    image = tmp_path / "explicitly-selected.jpg"
    Image.new("RGB", (36, 64), "#4c7a69").save(image)
    target = tmp_path / f"report{suffix}"
    export_complex_report(
        target, repo, title="Комплексный отчёт", first="2025-01-01", last="2025-01-05",
        photos=[ReportPhoto(image, "2025-01-04", "front", "Выбранный снимок")],
    )
    text = target.read_text(encoding="utf-8-sig")
    assert "Комплексный отчёт" in text or suffix == ".csv"
    assert "Выбранный снимок" in text

    if suffix == ".json":
        report = json.loads(text)
        journal = report["journal"]
        assert report["measurements"][0]["waist_cm"] == 82.4
        assert report["workouts"][0]["exercises"][0]["sets"][0]["rest_seconds"] == 90
        assert journal["cycling_summary"]["distance_km"] == 20.5
        assert journal["cycling_summary"]["calories_kcal"] == pytest.approx(160)
        assert journal["coverage"]["days_without_entries"] == 3
        assert journal["coverage"]["days_with_continuation_only"] == 1
        assert [row["date"] for row in journal["energy"]] == ["2025-01-03", "2025-01-04", "2025-01-05"]
        assert journal["energy"][2]["cycling_kcal"] == pytest.approx(80)
        assert journal["energy"][2]["balance_kcal"] is None
        assert journal["energy_summary"]["missing_days"] == 4
        assert journal["nutrition"][0]["fat_g"] is None
        assert journal["workout_energy"][0]["calories_min_kcal"] == 120
        assert journal["working_weight_progression"][-1]["max_working_weight"] == 52.5
        assert len(report["photos"]) == 1

    elif suffix == ".csv":
        with target.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        assert any(row["record_type"] == "nutrition" and row["protein_g"] == "122.5" and row["fat_g"] == ""
                   for row in rows)
        assert any(row["record_type"] == "energy_day" and row["date"] == "2025-01-05" and row["balance_kcal"] == ""
                   for row in rows)
        assert any(row["record_type"] == "activity" and row["distance_km"] == "20.5" for row in rows)
        assert any(row["record_type"] == "working_weight" and row["max_working_weight"] == "52.5" for row in rows)
        preview = read_import(target)
        assert not preview.errors and not preview.warnings
        assert len(preview.workouts) == 2

    elif suffix == ".html":
        assert "data:image/png;base64," in text and "data:image/jpeg;base64," in text
        assert "src=\"http" not in text
        assert "Ночная доставка &lt;метка&gt;" in text
        assert "Прогрессия рабочих весов" in text

    else:
        assert "## Дневник питания" in text and '"protein_g": 122.5' in text
        assert "## Методы расчёта" in text and "data:image/png;base64," in text


def test_empty_day_keeps_consumption_unknown_and_photo_requires_selection(tmp_path, repo):
    target = tmp_path / "empty-day.json"
    export_complex_report(target, repo, title="День", first="2025-02-01", last="2025-02-01")
    report = json.loads(target.read_text(encoding="utf-8"))
    row = report["journal"]["energy"][0]
    assert row["date"] == "2025-02-01" and row["forecast"] is True
    assert row["consumed_kcal"] is None and row["balance_kcal"] is None
    assert report["photos"] == [] and report["workouts"] == []


def test_day_report_dialog_accepts_calendar_week_and_month(repo):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["test-period-dialog"])
    dialog = ReportDialog(repo, activity_date="2025-02-02")
    assert dialog._complex_bounds() == ("2025-02-02", "2025-02-02")
    dialog.complex_scope.setCurrentIndex(dialog.complex_scope.findData("week"))
    assert dialog._complex_bounds() == ("2025-01-27", "2025-02-02")
    dialog.complex_scope.setCurrentIndex(dialog.complex_scope.findData("month"))
    assert dialog._complex_bounds() == ("2025-02-01", "2025-02-28")
    dialog.complex_scope.setCurrentIndex(dialog.complex_scope.findData("all"))
    assert dialog._complex_bounds() == (None, None)
    dialog.close()
    app.processEvents()
