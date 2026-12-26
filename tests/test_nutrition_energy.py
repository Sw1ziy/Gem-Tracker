from __future__ import annotations

import pytest

from gym_tracker.activity import ActivityRepository
from gym_tracker.energy import EnergyStore, activity_dates, energy_for_day, mifflin, summarize_energy
from gym_tracker.nutrition import NutritionStore, read_nutrition, validate_nutrition
from gym_tracker.storage import Repository


DAY = "2027-01-05"
PROFILE = {
    "age": 30, "height_cm": 180, "weight_kg": 80, "energy_sex": "male", "routine_activity": "sedentary",
}
COMPLETE = {"date": DAY, "status": "complete", "calories_kcal": 2240}


@pytest.fixture()
def repo(tmp_path):
    instance = Repository(tmp_path)
    yield instance
    instance.close()


def ride(**fields):
    return {"date": DAY, "name": "Поездка", "type": "cycling", **fields}


def test_nutrition_csv_preview_and_confirmed_input_updates_daily_totals(repo, tmp_path):
    store = NutritionStore(repo)
    store.save_day({"date": DAY, "calories_kcal": 2100, "fat_g": 80, "status": "complete"})
    source = tmp_path / "intake.csv"
    source.write_text(
        "date;calories_kcal;protein_g;fat_g;carbs_g;status;surprise\n"
        "2027-01-05;2200;145,5;;200;complete;raw value\n"
        "2027-01-06;;0;;;draft;\n",
        encoding="utf-8-sig",
    )
    preview = read_nutrition(source)
    assert not preview.errors
    assert "raw value" in preview.warnings[0]
    assert preview.records[0]["protein_g"] == 145.5
    assert preview.records[1]["protein_g"] == 0
    assert preview.records[1]["calories_kcal"] is None
    with pytest.raises(ValueError, match="обновление"):
        store.import_days(preview.records, source=source.name)
    assert store.get_day(DAY)["calories_kcal"] == 2100
    assert store.get_day("2027-01-06") is None
    assert store.list_imports() == []
    assert store.import_days(preview.records, replace_existing=True, source=source.name) == 2
    assert store.get_day(DAY)["calories_kcal"] == 2200
    assert store.get_day(DAY)["fat_g"] is None
    assert store.list_imports()[0]["day_count"] == 2


def test_nutrition_invalid_schema_and_internal_duplicates():
    invalid = validate_nutrition({
        "schema_version": 2, "days": [
            {"date": DAY, "status": "complete", "calories_kcal": -1},
            {"date": DAY, "protein_g": 0},
        ],
    })
    assert len(invalid.errors) == 3
    assert any("несколько раз" in issue for issue in invalid.errors)
    assert validate_nutrition([{"date": DAY, "protein_g": None}]).records[0]["protein_g"] is None


def test_mifflin_moving_time_and_uncertainty():
    reading = energy_for_day(
        DAY, profile=PROFILE, nutrition=COMPLETE, today="2027-01-06",
        activities=[ride(duration_seconds=3600, moving_seconds=1800, stopped_seconds=1800, met_override=6)],
    )
    assert mifflin(80, 180, 30, "female") == 1614
    assert reading["bmr_kcal"] == 1780
    assert reading["routine_kcal"] == pytest.approx(356)
    assert reading["cycling_kcal"] == pytest.approx(210)
    assert reading["entries"][0]["gross_kcal"] == pytest.approx(252)
    assert reading["total_kcal"] == pytest.approx(2346)
    assert reading["balance_kcal"] == pytest.approx(-106)
    assert reading["balance_min_kcal"] == pytest.approx(2240 - (2136 * 1.15 + 210 * 1.25))
    assert reading["balance_max_kcal"] == pytest.approx(2240 - (2136 * 0.85 + 210 * 0.75))
    assert reading["forecast"] is False
    assert reading["incomplete"] is False


def test_workout_rest_and_manual_gross_replaces_other_estimate():
    workout = {
        "date": DAY, "id": 8, "name": "Силовая", "duration_minutes": 60,
        "exercises": [{"sets": [{"rest_seconds": 600}, {"rest_seconds": 1800}]}],
    }
    reading = energy_for_day(DAY, profile=PROFILE, workouts=[workout], today="2027-01-06")
    assert reading["strength_kcal"] == pytest.approx(182)
    tracked = {
        **workout, "met_override": 20, "calories_kind": "gross",
        "calories_kcal": 300, "calories_source": "Фитнес-трекер", "calories_method": "Пульс",
        "calories_min_kcal": 250, "calories_max_kcal": 350,
    }
    external = energy_for_day(DAY, profile=PROFILE, workouts=[tracked], today="2027-01-06")
    item = external["entries"][0]
    assert item["source"] == "Фитнес-трекер"
    assert item["method"] == "Пульс"
    assert item["gross_kcal"] == 300
    assert item["active_kcal"] == pytest.approx(216)
    assert item["active_min_kcal"] == pytest.approx(166)
    assert item["active_max_kcal"] == pytest.approx(266)


def test_overlapping_timed_work_and_strength_count_once():
    workout = {"date": DAY, "name": "Силовая", "start_time": "11:00", "end_time": "12:00",
               "calories_kcal": 360, "calories_kind": "active"}
    courier = ride(type="courier", start_time="10:30", end_time="11:30", calories_kcal=240, calories_kind="active")
    estimates = energy_for_day(DAY, profile=PROFILE, workouts=[workout], activities=[courier])
    assert estimates["strength_kcal"] == 360
    assert estimates["cycling_kcal"] == 120
    assert estimates["activity_kcal"] == 480
    assert estimates["entries"][1]["adjusted"] is True


def test_uncertain_overlap_does_not_count_untimed_activities_twice():
    timed = ride(start_time="10:00", end_time="11:00", calories_kcal=220, calories_kind="active")
    untimed_courier = ride(type="courier", calories_kcal=410, calories_kind="active")
    other = ride(type="cardio", calories_kcal=325, calories_kind="active")
    estimates = energy_for_day(DAY, profile=PROFILE, activities=[timed, untimed_courier, other])
    assert estimates["activity_kcal"] == 410
    assert estimates["incomplete"] is True
    assert [item["counted_kcal"] for item in estimates["entries"]] == [0, 410, 0]


def test_daily_estimates_split_multiple_calendar_days_at_midnight(repo):
    repo.set_settings(PROFILE)
    activities = ActivityRepository(repo)
    activities.save_activity(ride(
        start_time="23:30", duration_seconds=102_600, calories_kcal=285, calories_kind="active",
        calories_source="Ручная оценка",
    ))
    stored = activities.list_activities()
    dates = ("2027-01-05", "2027-01-06", "2027-01-07")
    assert activity_dates(stored[0]) == dates
    estimates = EnergyStore(repo).days(dates, stored)
    assert [row["cycling_kcal"] for row in estimates] == pytest.approx([5, 240, 40])
    assert [row["entries"][0]["counted_date"] for row in estimates] == list(dates)


def test_missing_values_and_preliminary_days_stay_out_of_final_average():
    missing = energy_for_day(
        DAY, profile=PROFILE, today="2027-01-07",
        activities=[ride(duration_seconds=3600, distance_km=12)],
    )
    assert missing["cycling_kcal"] is None
    assert missing["activity_kcal"] is None
    assert missing["balance_kcal"] is None
    assert missing["incomplete"] is True
    assert missing["forecast"] is True
    assert energy_for_day(DAY, profile={}, nutrition=COMPLETE)["total_kcal"] is None
    explicit_zero = energy_for_day(DAY, profile=PROFILE, nutrition={**COMPLETE, "calories_kcal": 0})
    assert explicit_zero["balance_kcal"] == pytest.approx(-2136)
    final = energy_for_day(DAY, profile=PROFILE, nutrition=COMPLETE, today="2027-01-07")
    draft = energy_for_day(
        "2027-01-06", profile=PROFILE, nutrition={"status": "draft", "calories_kcal": 1000}, today="2027-01-07",
    )
    assert draft["forecast"] is True
    assert draft["balance_kcal"] == pytest.approx(-1136)
    skipped = energy_for_day(DAY, profile=PROFILE, nutrition={**COMPLETE, "status": "skipped"})
    assert skipped["balance_kcal"] is None
    report = summarize_energy([missing, final, draft])
    assert report["final_days"] == report["provisional_days"] == report["missing_days"] == 1
    assert report["average_balance_kcal"] == pytest.approx(104)


def test_settings_weight_precedence_workout_overrides_and_optional_allowance(repo):
    repo.set_settings({
        **PROFILE, "target_calories_kcal": 2200, "target_protein_g": 125,
        "target_fat_g": 70, "target_carbs_g": 220, "activity_allowance_percent": 50,
    })
    repo.save_measurement({"date": "2027-01-04", "weight_kg": 76})
    repo.save_measurement({"date": "2027-01-06", "weight_kg": 92})
    workout_id = repo.save_workout({
        "date": DAY, "name": "Силовая", "start_time": "09:00", "end_time": "10:00",
    })
    store = EnergyStore(repo)
    with pytest.raises(ValueError, match="источник"):
        store.save_workout(workout_id, {"calories_kcal": 300, "calories_kind": "active"})
    store.save_workout(
        workout_id, {"calories_kcal": 200, "calories_kind": "active", "calories_source": "Часы", "notes": "Проверка"},
    )
    row = store.day(DAY, [ride(weight_kg=72, moving_seconds=3600, start_time="10:00", end_time="11:00", met_override=5)])
    assert row["weight_kg"] == 76
    assert row["entries"][0]["weight_kg"] == 76
    assert row["entries"][1]["weight_kg"] == 72
    assert "Проверка" in row["entries"][0]["assumptions"]
    assert row["activity_allowance_kcal"] == pytest.approx((200 + 302.4) / 2)
    assert row["activity_targets"]["target_carbs_g"] == pytest.approx(220 + row["activity_allowance_kcal"] / 4)
    assert repo.get_setting("target_carbs_g") == 220
    repo.delete_workout(workout_id)
    assert store.get_workout(workout_id) is None


def test_today_weigh_in_does_not_backdate_yesterdays_continuation(repo):
    repo.set_settings({key: value for key, value in PROFILE.items() if key != "weight_kg"})
    repo.save_measurement({"date": "2027-01-06", "weight_kg": 78})
    activity = ride(start_time="23:50", end_time="00:20", moving_seconds=1800, met_override=6)
    result = EnergyStore(repo).day("2027-01-06", [activity])
    assert result["weight_kg"] == 78
    assert result["entries"][0]["weight_kg"] is None
    assert result["entries"][0]["counted_kcal"] is None
    assert result["incomplete"] is True
