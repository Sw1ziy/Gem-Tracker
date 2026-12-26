from __future__ import annotations

import pytest

from gym_tracker.analytics import exercise_history, personal_records, workout_stats
from gym_tracker.storage import Repository


def test_volume_and_1rm_use_known_loads_and_normalized_weights():
    exercise = {
        "name": "Жим", "exercise_id": 1, "equipment": "barbell", "bar_weight_kg": 17.5,
        "sets": [
            {"type": "warmup", "weight_mode": "bar_plates", "plates_weight_kg": 0, "reps": 5, "rest_seconds": 0},
            {"type": "working", "weight_mode": "bar_plates", "plates_weight_kg": 30, "reps": 1, "rest_seconds": 60},
            {"type": "working", "weight_mode": "bar_plates", "plates_weight_kg": None, "reps": 5},
        ],
    }
    dumbbell = {"name": "Гантели", "equipment": "dumbbell",
                "sets": [{"type": "working", "weight_mode": "dumbbell_each", "weight_kg": 12.5, "reps": 4}]}
    assisted = {"name": "Подтягивания", "equipment": "bodyweight",
                "sets": [{"type": "working", "weight_mode": "assisted", "weight_kg": 10, "reps": 4},
                         {"type": "working", "weight_mode": "added", "weight_kg": 2.5, "reps": 3},
                         {"type": "working", "weight_mode": "bodyweight", "reps": 7}]}
    workout = {"date": "2027-01-05", "name": "Тест", "exercises": [exercise, dumbbell, assisted]}
    stats = workout_stats(workout)
    assert stats["warmup_volume"] == 87.5
    assert stats["working_volume"] == 147.5
    assert stats["rest_avg"] == 30
    assert stats["incomplete_volume"] is True
    assert stats["incomplete_rest"] is True
    assert stats["special_loads"]["assisted"]["weighted_reps"] == 40
    assert stats["special_loads"]["added"]["weighted_reps"] == 7.5
    assert stats["special_loads"]["bodyweight"]["reps"] == 7
    assert exercise_history([workout], 1)[0]["estimated_1rm"] == 47.5


def test_records_separate_equal_reps_and_equipment():
    def workout(equipment, weight, reps):
        return {"name": "Тест", "date": "2027-01-05",
                "exercises": [{"name": "Жим", "exercise_id": 1, "equipment": equipment,
                               "sets": [{"reps": reps, "weight_kg": weight}]}]}

    records = personal_records([
        workout("machine", 50, 8), workout("barbell", 30, 8),
        workout("barbell", 35, 8), workout("barbell", 25, 10),
    ])
    assert {(item["equipment"], item["reps"], item["weight_kg"]) for item in records} == {
        ("machine", 8, 50), ("barbell", 8, 35), ("barbell", 10, 25),
    }


def test_transaction_rolls_back_library_workouts_and_import_history(tmp_path):
    repo = Repository(tmp_path)
    records = [{"name": "Новая тренировка", "date": "2027-01-05", "exercises": [{"name": "Жим"}]},
               {"name": "Плохая дата", "date": "2027-02-31"}]
    try:
        with pytest.raises(ValueError):
            repo.import_workouts(records, "sample.json")
        assert repo.list_workouts() == repo.list_exercises() == repo.list_imports() == []
        identity = repo.import_workouts(records[:1], "sample.json")[0]
        exercise_id = repo.get_workout(identity)["exercises"][0]["exercise_id"]
        with pytest.raises(ValueError, match="используется"):
            repo.delete_exercise(exercise_id)
        repo.close()
        repo.reopen()
        assert repo.get_workout(identity)["name"] == "Новая тренировка"
        assert repo.list_imports()[0]["workout_count"] == 1
        repo.delete_workout(identity)
        repo.delete_exercise(exercise_id)
    finally:
        repo.close()
