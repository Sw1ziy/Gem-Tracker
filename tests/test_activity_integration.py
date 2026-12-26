from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QDialog

from gym_tracker.activity import ActivityRepository
from gym_tracker.energy import EnergyStore
from gym_tracker.files import PhotoStore, create_backup, restore_backup
from gym_tracker.nutrition import NutritionStore
from gym_tracker.storage import Repository, SCHEMA_VERSION, migrate_database
from gym_tracker.ui_activity_edit import ActivityEditor, NutritionEditor
from gym_tracker.ui_main import MainWindow


def legacy_profile(path: Path):
    path.mkdir()
    database = path / "gym.sqlite3"
    connection = sqlite3.connect(database, isolation_level=None)
    connection.execute("PRAGMA foreign_keys=ON")
    migrate_database(connection, target=1)
    connection.execute("INSERT INTO Workouts (id,date,name,notes) VALUES (9,'2027-01-03','Силовая','Старая запись')")
    connection.execute("INSERT INTO Exercises (id,name,name_key) VALUES (13,'Жим','жим')")
    connection.execute("""INSERT INTO WorkoutExercises
        (id,workout_id,exercise_id,position,name,additional_muscle_groups) VALUES (5,9,13,1,'Жим','[]')""")
    connection.execute("""INSERT INTO WorkoutSets
        (workout_exercise_id,number,weight_kg,reps,type,failure) VALUES (5,1,55.25,8,'working',0)""")
    return SimpleNamespace(connection=connection, path=database, data_dir=path)


def test_version_one_database_and_backup_migrate_without_loss(tmp_path):
    legacy = legacy_profile(tmp_path / "legacy")
    photo = tmp_path / "original.png"
    Image.new("RGB", (22, 40), "blue").save(photo)
    filename = "32" * 16 + ".png"
    originals = legacy.data_dir / "photos"
    originals.mkdir()
    (originals / filename).write_bytes(photo.read_bytes())
    legacy.connection.execute(
        "INSERT INTO ProgressPhotos (id,date,angle,filename,original_name) VALUES (15,'2027-01-03','front',?,?)",
        (filename, photo.name),
    )
    old_backup = tmp_path / "old.zip"
    create_backup(legacy, legacy.data_dir, old_backup)
    legacy.connection.close()

    repo = Repository(legacy.data_dir)
    try:
        assert repo.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert repo.get_workout(9)["exercises"][0]["sets"][0]["weight_kg"] == 55.25
        assert repo.list_photos()[0]["id"] == 15
        ActivityRepository(repo).save_activity({"type": "walking", "date": "2027-01-03", "name": "Ходьба"})
        restore_backup(repo, repo.data_dir, old_backup)
        assert repo.get_workout(9)["notes"] == "Старая запись"
        assert repo.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert ActivityRepository(repo).list_activities() == []
        assert PhotoStore(repo).path(repo.list_photos()[0]["filename"]).read_bytes() == photo.read_bytes()
    finally:
        repo.close()


def test_version_two_backup_carries_nutrition_activity_and_original_html(tmp_path):
    repo = Repository(tmp_path / "profile")
    try:
        store = ActivityRepository(repo)
        notes = NutritionStore(repo)
        path = tmp_path / "tracker.html"
        path.write_bytes(b"<html><body>Ride data</body></html>")
        identity = store.save_activity({"type": "cycling", "date": "2027-01-05", "name": "Трек"}, attachment=path)
        notes.save_day({"date": "2027-01-05", "calories_kcal": 2180.5, "status": "complete"})
        backup = tmp_path / "new.zip"
        create_backup(repo, repo.data_dir, backup)
        notes.delete_day("2027-01-05")
        store.delete_activity(identity)
        restore_backup(repo, repo.data_dir, backup)
        assert notes.get_day("2027-01-05")["calories_kcal"] == 2180.5
        assert store.get_attachment(identity) == ("tracker.html", path.read_bytes())
    finally:
        repo.close()


def test_activity_editor_nutrition_and_shared_calendar(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["test-activity-ui"])
    repo = Repository(tmp_path)
    try:
        store = ActivityRepository(repo)
        notes = NutritionStore(repo)
        repo.save_workout({
            "date": "2027-01-05", "name": "Силовая", "start_time": "12:00", "end_time": "13:00",
            "exercises": [{"name": "Присед", "sets": [{"weight_kg": 50, "reps": 6, "rest_seconds": 97}]}],
        })
        trip = ActivityEditor(store, "2027-01-05")
        trip.name.setText("Вечерняя поездка")
        trip.durations["moving_seconds"].setText("00:42:15")
        trip.numbers["distance_km"][0].setText("14,5")
        trip._save()
        assert trip.result() == QDialog.DialogCode.Accepted
        assert store.get_activity(trip.result_row["id"])["moving_seconds"] == 2535
        intake = NutritionEditor(notes, "2027-01-05")
        intake.fields["calories_kcal"].setText("2480,5")
        intake._save()
        assert intake.result() == QDialog.DialogCode.Accepted
        assert notes.get_day("2027-01-05")["protein_g"] is None

        window = MainWindow(repo)
        window.show()
        window.open_activity_day("2027-01-05")
        app.processEvents()
        assert window.activity.day_table.rowCount() == 2
        assert "Присед" in window.activity.day_detail.toPlainText()
        assert "97" in window.activity.day_detail.toPlainText()
        assert "Энергобаланс" in window.activity.energy_detail.toPlainText()
        window.calendar.calendar.setSelectedDate(QDate(2027, 1, 5))
        assert window.calendar.sessions.rowCount() == 2
        window.activity.tabs.setCurrentIndex(2)
        window.activity.bike_period.kind.setCurrentIndex(window.activity.bike_period.kind.findData("all"))
        assert "14,5" in window.activity.bike_summary.toPlainText()
        window.close()
    finally:
        repo.close()


def test_energy_store_counts_all_dates_of_long_activity(tmp_path):
    repo = Repository(tmp_path)
    try:
        storage = ActivityRepository(repo)
        storage.save_activity({
            "date": "2027-01-01", "name": "Маршрут", "type": "cycling", "start_time": "22:00",
            "duration_seconds": 30 * 3600, "moving_seconds": 3600,
            "calories_kcal": 300, "calories_kind": "active", "calories_source": "Устройство",
        })
        result = EnergyStore(repo).days(["2027-01-01", "2027-01-02", "2027-01-03"], storage.list_activities())
        assert [row["cycling_kcal"] for row in result] == pytest.approx([20, 240, 40])
    finally:
        repo.close()
