import os

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from gym_tracker import ui_workouts
from gym_tracker.storage import Repository
from gym_tracker.ui_workouts import ExerciseDialog, ExercisesPage, WorkoutDialog, WorkoutsPage


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication(["test-workout-ui"])


@pytest.fixture()
def repo(app, tmp_path, monkeypatch):
    def fail(_parent, error):
        raise AssertionError(str(error)) from error

    monkeypatch.setattr(ui_workouts, "_show_error", fail)
    repository = Repository(tmp_path)
    yield repository
    repository.close()


def populate_library(repo):
    exercise = ExerciseDialog(repo)
    exercise.name.setText("Жим лёжа")
    exercise.equipment.setCurrentIndex(exercise.equipment.findData("barbell"))
    exercise.muscle.setCurrentIndex(exercise.muscle.findData("Грудь"))
    exercise.bar.setText("15,5")
    exercise.accept()
    assert exercise.result() == QDialog.DialogCode.Accepted
    return repo.get_exercise(exercise.exercise_id)


def test_manual_workout_reaches_history_and_library(repo, monkeypatch):
    exercise = populate_library(repo)
    dialog = WorkoutDialog(repo, {"date": "2027-01-05"})
    dialog.name.setText("Грудь")
    dialog.start.setText("23:30")
    dialog.end.setText("00:15")
    monkeypatch.setattr(dialog, "_picker", lambda: exercise)
    dialog._add_exercise()
    dialog._add_set()
    dialog.table.item(0, 1).setText("45,5")
    dialog.table.item(0, 2).setText("8")
    dialog.table.item(0, 4).setCheckState(ui_workouts.CHECKED)
    dialog._copy_set()
    dialog.table.item(1, 1).setText("42")
    dialog.table.item(1, 5).setText("70")
    dialog._move_set(-1)
    dialog.accept()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert repo.get_setting(dialog.draft_key) is None
    workout = repo.get_workout(dialog.result_workout["id"])
    sets = workout["exercises"][0]["sets"]
    assert ui_workouts.duration(workout) == 45
    assert workout["muscle_groups"] == ["Грудь"]
    assert [entry["weight_kg"] for entry in sets] == [42, 45.5]
    assert [entry["rest_seconds"] for entry in sets] == [70, None]
    assert sets[1]["failure"] is True

    history = WorkoutsPage(repo)
    library = ExercisesPage(repo)
    assert history.table.rowCount() == library.history.rowCount() == 1
    assert history.table.item(0, 6).text() == "700"
    history.search.setText("Несовпадение")
    assert history.table.rowCount() == 0


def test_reopen_draft_and_preserve_units(repo, monkeypatch):
    exercise = populate_library(repo)
    dialog = WorkoutDialog(repo)
    dialog.name.setText("Черновик")
    monkeypatch.setattr(dialog, "_picker", lambda: exercise)
    dialog._add_exercise()
    dialog._add_set()
    dialog.table.item(0, 1).setText("50")
    dialog.table.item(0, 2).setText("неправильно")
    dialog.reject()
    assert repo.list_workouts() == []
    repo.set_setting("units", "imperial")

    resumed = WorkoutDialog(repo)
    assert resumed.name.text() == "Черновик"
    assert resumed.table.item(0, 2).text() == "неправильно"
    assert float(resumed.table.item(0, 1).text()) == pytest.approx(110.231, rel=0.001)
    resumed.table.item(0, 2).setText("9")
    resumed.accept()
    entry = repo.list_workouts()[0]["exercises"][0]["sets"][0]
    assert entry["weight_kg"] == pytest.approx(50)
    assert entry["reps"] == 9
    assert repo.get_setting(resumed.draft_key) is None


def test_edit_import_maps_exercise_without_persisting(repo, monkeypatch):
    exercise = populate_library(repo)
    dialog = WorkoutDialog(
        repo,
        {
            "date": "2027-02-01",
            "name": "Проверка импорта",
            "exercises": [{"name": "Bench", "sets": [{"type": "warmup", "reps": 11}]}],
        },
        preview=True,
    )
    monkeypatch.setattr(dialog, "_picker", lambda: exercise)
    dialog._map_exercise()
    dialog.table.item(0, 2).setText("12")
    dialog.accept()
    mapped = dialog.result_workout["exercises"][0]
    assert mapped["name"] == "Жим лёжа"
    assert mapped["exercise_id"] == exercise["id"]
    assert mapped["sets"][0]["reps"] == 12
    assert mapped["sets"][0]["weight_kg"] is None
    assert repo.list_workouts() == []
    assert repo.get_setting(dialog.draft_key) is None
