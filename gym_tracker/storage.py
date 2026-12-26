from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import (
    EQUIPMENT, LOAD_TYPES, MUSCLES, SET_TYPES, WEIGHT_MODES,
    Exercise, Workout, iso_date, iso_time, parse_number, required_name,
)


SCHEMA_VERSION = 2
MIGRATIONS = {
    1: """
    CREATE TABLE MuscleGroups (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        name_key TEXT NOT NULL UNIQUE
    );
    CREATE TABLE Exercises (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        name_key TEXT NOT NULL,
        equipment TEXT,
        muscle_id INTEGER REFERENCES MuscleGroups(id),
        load_type TEXT,
        bar_weight_kg REAL,
        description TEXT,
        UNIQUE (name_key, equipment)
    );
    CREATE TABLE ExerciseMuscles (
        exercise_id INTEGER NOT NULL REFERENCES Exercises(id) ON DELETE CASCADE,
        muscle_id INTEGER NOT NULL REFERENCES MuscleGroups(id),
        PRIMARY KEY (exercise_id, muscle_id)
    );
    CREATE TABLE Workouts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT NOT NULL,
        name TEXT NOT NULL,
        start_time TEXT,
        end_time TEXT,
        duration_minutes INTEGER,
        notes TEXT
    );
    CREATE TABLE WorkoutMuscles (
        workout_id INTEGER NOT NULL REFERENCES Workouts(id) ON DELETE CASCADE,
        muscle_id INTEGER NOT NULL REFERENCES MuscleGroups(id),
        PRIMARY KEY (workout_id, muscle_id)
    );
    CREATE TABLE WorkoutExercises (
        id INTEGER PRIMARY KEY,
        workout_id INTEGER NOT NULL REFERENCES Workouts(id) ON DELETE CASCADE,
        exercise_id INTEGER NOT NULL REFERENCES Exercises(id) ON DELETE RESTRICT,
        position INTEGER NOT NULL,
        name TEXT NOT NULL,
        equipment TEXT,
        muscle_group TEXT,
        additional_muscle_groups TEXT NOT NULL,
        load_type TEXT,
        bar_weight_kg REAL,
        notes TEXT,
        UNIQUE (workout_id, position)
    );
    CREATE TABLE WorkoutSets (
        id INTEGER PRIMARY KEY,
        workout_exercise_id INTEGER NOT NULL REFERENCES WorkoutExercises(id) ON DELETE CASCADE,
        number INTEGER NOT NULL,
        weight_kg REAL,
        weight_mode TEXT,
        bar_weight_kg REAL,
        plates_weight_kg REAL,
        reps INTEGER,
        type TEXT NOT NULL,
        failure INTEGER NOT NULL,
        rest_seconds INTEGER,
        notes TEXT,
        UNIQUE (workout_exercise_id, number)
    );
    CREATE TABLE BodyMeasurements (
        date TEXT PRIMARY KEY NOT NULL,
        weight_kg REAL,
        waist_cm REAL,
        chest_cm REAL,
        biceps_cm REAL,
        hips_cm REAL,
        notes TEXT
    );
    CREATE TABLE ProgressPhotos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT NOT NULL,
        angle TEXT NOT NULL,
        filename TEXT NOT NULL UNIQUE,
        original_name TEXT NOT NULL,
        caption TEXT
    );
    CREATE TABLE ImportHistory (
        id INTEGER PRIMARY KEY,
        date TEXT NOT NULL,
        source TEXT NOT NULL,
        workout_count INTEGER NOT NULL
    );
    CREATE TABLE Settings (
        key TEXT PRIMARY KEY NOT NULL,
        value TEXT NOT NULL
    );
    CREATE INDEX WorkoutDate ON Workouts(date DESC, id DESC);
    CREATE INDEX ExerciseHistory ON WorkoutExercises(exercise_id);
    CREATE INDEX PhotoDate ON ProgressPhotos(date DESC, angle);
    """
}


def migration_sql(target: int) -> str:
    if target == 2:
        from .activity import ACTIVITY_MIGRATION
        from .nutrition import NUTRITION_SQL

        return ACTIVITY_MIGRATION + ";\n" + NUTRITION_SQL
    return MIGRATIONS[target]


def migrate_database(connection: sqlite3.Connection, target: int = SCHEMA_VERSION) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > target:
        raise ValueError("Эта база создана более новой версией Gym Tracker.")
    for next_version in range(version + 1, target + 1):
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in migration_sql(next_version).split(";"):
                if statement.strip():
                    connection.execute(statement)
            if next_version == 1:
                connection.executemany(
                    "INSERT INTO MuscleGroups (name, name_key) VALUES (?, ?)",
                    [(group, group.casefold()) for group in MUSCLES],
                )
            connection.execute(f"PRAGMA user_version = {next_version}")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise


def optional_choice(value: str | None, choices: dict[str, str], label: str) -> str | None:
    if value is not None and (not isinstance(value, str) or value not in choices):
        raise ValueError(f"{label}: неизвестное значение {value!r}.")
    return value


class Repository:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir).resolve()
        self.path = self.data_dir / "gym.sqlite3"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.reopen()

    def reopen(self) -> None:
        self.connection = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        self.connection.row_factory = sqlite3.Row
        try:
            self.connection.execute("PRAGMA foreign_keys = ON")
            self.connection.execute("PRAGMA journal_mode = WAL")
            migrate_database(self.connection)
        except BaseException:
            self.connection.close()
            raise

    def close(self) -> None:
        self.connection.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def _muscle_id(self, name: str) -> int:
        label = required_name(name)
        self.connection.execute(
            "INSERT INTO MuscleGroups (name, name_key) VALUES (?, ?) ON CONFLICT(name_key) DO NOTHING",
            (label, label.casefold()),
        )
        return self.connection.execute(
            "SELECT id FROM MuscleGroups WHERE name_key = ?", (label.casefold(),)
        ).fetchone()[0]

    def muscle_groups(self) -> list[str]:
        names = [row[0] for row in self.connection.execute("SELECT name FROM MuscleGroups")]
        return sorted(names, key=str.casefold)

    def add_muscle_group(self, name: str) -> None:
        self._muscle_id(name)

    def list_exercises(self) -> list[Exercise]:
        groups: dict[int, list[str]] = defaultdict(list)
        for row in self.connection.execute("""
            SELECT a.exercise_id, m.name FROM ExerciseMuscles a
            JOIN MuscleGroups m ON m.id = a.muscle_id ORDER BY m.name
        """):
            groups[row["exercise_id"]].append(row["name"])
        exercises = []
        for row in self.connection.execute("""
            SELECT e.id, e.name, e.equipment, m.name AS muscle_group, e.load_type,
                   e.bar_weight_kg, e.description
            FROM Exercises e LEFT JOIN MuscleGroups m ON m.id = e.muscle_id
        """):
            exercise = dict(row)
            exercise["additional_muscle_groups"] = groups[row["id"]]
            exercises.append(exercise)
        return sorted(exercises, key=lambda exercise: exercise["name"].casefold())

    def get_exercise(self, exercise_id: int) -> Exercise | None:
        return next((exercise for exercise in self.list_exercises() if exercise["id"] == exercise_id), None)

    def _find_exercise(self, name: str, equipment: str | None) -> int | None:
        row = self.connection.execute(
            "SELECT id FROM Exercises WHERE name_key = ? AND equipment IS ?",
            (name.casefold(), equipment),
        ).fetchone()
        return row[0] if row else None

    def _save_exercise(self, exercise: Exercise) -> int:
        name = required_name(exercise.get("name"))
        equipment = optional_choice(exercise.get("equipment"), EQUIPMENT, "Оборудование")
        load_type = optional_choice(exercise.get("load_type"), LOAD_TYPES, "Тип нагрузки")
        bar_weight = parse_number(exercise.get("bar_weight_kg"), "Вес грифа")
        exercise_id = exercise.get("id")
        existing = self._find_exercise(name, equipment)
        if existing is not None and existing != exercise_id:
            raise ValueError("Упражнение с таким названием и оборудованием уже есть.")
        primary = exercise.get("muscle_group")
        primary_id = self._muscle_id(primary) if primary else None
        values = (name, name.casefold(), equipment, primary_id, load_type, bar_weight, exercise.get("description"))
        if exercise_id is None:
            exercise_id = self.connection.execute("""
                INSERT INTO Exercises (name, name_key, equipment, muscle_id, load_type, bar_weight_kg, description)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, values).lastrowid
        else:
            updated = self.connection.execute("""
                UPDATE Exercises SET name=?, name_key=?, equipment=?, muscle_id=?, load_type=?,
                    bar_weight_kg=?, description=? WHERE id=?
            """, (*values, exercise_id))
            if not updated.rowcount:
                raise ValueError("Упражнение больше недоступно.")
            self.connection.execute("DELETE FROM ExerciseMuscles WHERE exercise_id=?", (exercise_id,))
        for group in exercise.get("additional_muscle_groups") or []:
            group_id = self._muscle_id(group)
            if group_id != primary_id:
                self.connection.execute("""
                    INSERT OR IGNORE INTO ExerciseMuscles (exercise_id, muscle_id) VALUES (?, ?)
                """, (exercise_id, group_id))
        return exercise_id

    def save_exercise(self, exercise: Exercise) -> int:
        with self.transaction():
            return self._save_exercise(exercise)

    def delete_exercise(self, exercise_id: int) -> None:
        try:
            self.connection.execute("DELETE FROM Exercises WHERE id=?", (exercise_id,))
        except sqlite3.IntegrityError as exc:
            raise ValueError("Упражнение используется в истории тренировок.") from exc

    def list_workouts(self) -> list[Workout]:
        workouts = [dict(row) for row in self.connection.execute("""
            SELECT * FROM Workouts ORDER BY date DESC, start_time DESC, id DESC
        """)]
        groups: dict[int, list[str]] = defaultdict(list)
        for row in self.connection.execute("""
            SELECT a.workout_id, m.name FROM WorkoutMuscles a
            JOIN MuscleGroups m ON m.id = a.muscle_id ORDER BY m.name
        """):
            groups[row["workout_id"]].append(row["name"])

        sets_by_exercise: dict[int, list[dict]] = defaultdict(list)
        for row in self.connection.execute("""
            SELECT * FROM WorkoutSets ORDER BY workout_exercise_id, number
        """):
            item = dict(row)
            item.pop("id")
            owner = item.pop("workout_exercise_id")
            item["failure"] = bool(item["failure"])
            sets_by_exercise[owner].append(item)

        exercises: dict[int, list[Exercise]] = defaultdict(list)
        for row in self.connection.execute("""
            SELECT * FROM WorkoutExercises ORDER BY workout_id, position
        """):
            item = dict(row)
            owner = item.pop("workout_id")
            item.pop("position")
            item["additional_muscle_groups"] = json.loads(item["additional_muscle_groups"])
            item["sets"] = sets_by_exercise[item.pop("id")]
            exercises[owner].append(item)
        for workout in workouts:
            workout["muscle_groups"] = groups[workout["id"]]
            workout["exercises"] = exercises[workout["id"]]
        return workouts

    def get_workout(self, workout_id: int) -> Workout | None:
        return next((workout for workout in self.list_workouts() if workout["id"] == workout_id), None)

    def _save_workout(self, workout: Workout) -> int:
        values = (
            iso_date(workout.get("date")), required_name(workout.get("name")),
            iso_time(workout.get("start_time")), iso_time(workout.get("end_time")),
            parse_number(workout.get("duration_minutes"), "Длительность", integer=True),
            workout.get("notes"),
        )
        workout_id = workout.get("id")
        if workout_id is None:
            workout_id = self.connection.execute("""
                INSERT INTO Workouts (date,name,start_time,end_time,duration_minutes,notes)
                VALUES (?,?,?,?,?,?)
            """, values).lastrowid
        else:
            updated = self.connection.execute("""
                UPDATE Workouts SET date=?,name=?,start_time=?,end_time=?,duration_minutes=?,notes=? WHERE id=?
            """, (*values, workout_id))
            if not updated.rowcount:
                raise ValueError("Тренировка больше недоступна.")
            self.connection.execute("DELETE FROM WorkoutMuscles WHERE workout_id=?", (workout_id,))
            self.connection.execute("DELETE FROM WorkoutExercises WHERE workout_id=?", (workout_id,))
        for group in workout.get("muscle_groups") or []:
            self.connection.execute(
                "INSERT OR IGNORE INTO WorkoutMuscles (workout_id,muscle_id) VALUES (?,?)",
                (workout_id, self._muscle_id(group)),
            )
        for index, exercise in enumerate(workout.get("exercises") or [], 1):
            name = required_name(exercise.get("name"))
            equipment = optional_choice(exercise.get("equipment"), EQUIPMENT, "Оборудование")
            load_type = optional_choice(exercise.get("load_type"), LOAD_TYPES, "Тип нагрузки")
            bar_weight = parse_number(exercise.get("bar_weight_kg"), "Вес грифа")
            library_id = exercise.get("exercise_id")
            if library_id is None:
                library_id = self._find_exercise(name, equipment)
            if library_id is None:
                library_id = self._save_exercise({**exercise, "id": None})
            elif not self.connection.execute("SELECT 1 FROM Exercises WHERE id=?", (library_id,)).fetchone():
                raise ValueError(f"Упражнение «{name}» больше недоступно. Сопоставьте его заново.")
            workout_exercise = self.connection.execute("""
                INSERT INTO WorkoutExercises
                    (workout_id,exercise_id,position,name,equipment,muscle_group,
                     additional_muscle_groups,load_type,bar_weight_kg,notes)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (
                workout_id, library_id, index, name, equipment, exercise.get("muscle_group"),
                json.dumps(exercise.get("additional_muscle_groups") or [], ensure_ascii=False),
                load_type, bar_weight, exercise.get("notes"),
            )).lastrowid
            for number, item in enumerate(exercise.get("sets") or [], 1):
                set_type = item.get("type") or "working"
                if set_type in ("drop_set", "dropset"):
                    set_type = "drop"
                optional_choice(set_type, SET_TYPES, "Тип подхода")
                mode = optional_choice(item.get("weight_mode"), WEIGHT_MODES, "Режим веса")
                self.connection.execute("""
                    INSERT INTO WorkoutSets
                        (workout_exercise_id,number,weight_kg,weight_mode,bar_weight_kg,
                         plates_weight_kg,reps,type,failure,rest_seconds,notes)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    workout_exercise, number, parse_number(item.get("weight_kg"), "Вес"),
                    mode, parse_number(item.get("bar_weight_kg"), "Вес грифа"),
                    parse_number(item.get("plates_weight_kg"), "Вес блинов"),
                    parse_number(item.get("reps"), "Повторения", integer=True),
                    set_type, int(bool(item.get("failure") or set_type == "failure")),
                    parse_number(item.get("rest_seconds"), "Отдых", integer=True), item.get("notes"),
                ))
        return workout_id

    def save_workout(self, workout: Workout, *, draft_key: str | None = None) -> int:
        with self.transaction():
            workout_id = self._save_workout(workout)
            if draft_key is not None:
                self.connection.execute("DELETE FROM Settings WHERE key=?", (draft_key,))
            return workout_id

    def delete_workout(self, workout_id: int) -> None:
        with self.transaction():
            self.connection.execute("DELETE FROM Workouts WHERE id=?", (workout_id,))
            self.connection.execute("DELETE FROM Settings WHERE key=?", (f"draft_workout_{workout_id}",))

    def import_workouts(self, workouts: Sequence[Workout], source: str) -> list[int]:
        if not workouts:
            raise ValueError("Выберите хотя бы одну тренировку.")
        with self.transaction():
            ids = [self._save_workout({**workout, "id": None}) for workout in workouts]
            self.connection.execute(
                "INSERT INTO ImportHistory (date,source,workout_count) VALUES (?,?,?)",
                (datetime.now().astimezone().isoformat(timespec="seconds"), Path(source).name, len(ids)),
            )
        return ids

    def list_imports(self) -> list[dict]:
        return [dict(row) for row in self.connection.execute("SELECT * FROM ImportHistory ORDER BY id DESC")]

    def list_measurements(self) -> list[dict]:
        return [dict(row) for row in self.connection.execute("SELECT * FROM BodyMeasurements ORDER BY date DESC")]

    def save_measurement(self, data: dict) -> None:
        fields = ("weight_kg", "waist_cm", "chest_cm", "biceps_cm", "hips_cm")
        values = [parse_number(data.get(field), field) for field in fields]
        self.connection.execute("""
            INSERT INTO BodyMeasurements (date,weight_kg,waist_cm,chest_cm,biceps_cm,hips_cm,notes)
            VALUES (?,?,?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET
                weight_kg=excluded.weight_kg, waist_cm=excluded.waist_cm,
                chest_cm=excluded.chest_cm, biceps_cm=excluded.biceps_cm,
                hips_cm=excluded.hips_cm, notes=excluded.notes
        """, (iso_date(data.get("date")), *values, data.get("notes")))

    def delete_measurement(self, value: str) -> None:
        self.connection.execute("DELETE FROM BodyMeasurements WHERE date=?", (value,))

    def list_photos(self) -> list[dict]:
        return [dict(row) for row in self.connection.execute("SELECT * FROM ProgressPhotos ORDER BY date DESC, id DESC")]

    def add_photo(self, data: dict) -> int:
        filename = data["filename"]
        if not filename or filename in (".", "..") or Path(filename).name != filename:
            raise ValueError("Недопустимое имя файла фотографии.")
        return self.connection.execute("""
            INSERT INTO ProgressPhotos (date,angle,filename,original_name,caption) VALUES (?,?,?,?,?)
        """, (
            iso_date(data["date"]), required_name(data["angle"]), filename,
            Path(data["original_name"]).name, data.get("caption"),
        )).lastrowid

    def delete_photo(self, photo_id: int) -> None:
        self.connection.execute("DELETE FROM ProgressPhotos WHERE id=?", (photo_id,))

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.connection.execute("SELECT value FROM Settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self.set_settings({key: value})

    def set_settings(self, values: dict[str, Any]) -> None:
        with self.transaction():
            self.connection.executemany("""
                INSERT INTO Settings (key,value) VALUES (?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """, [(key, json.dumps(value, ensure_ascii=False, allow_nan=False)) for key, value in values.items()])
