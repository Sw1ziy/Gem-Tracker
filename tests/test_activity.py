from __future__ import annotations

import json

import pytest

from gym_tracker.activity import ActivityRepository, cycling_stats, elapsed_seconds, moving_time_seconds
from gym_tracker.activity_import import ASSETS, read_activity_import, validate_activity_import
from gym_tracker.storage import Repository


def ride(**changes):
    return {"date": "2027-01-05", "type": "cycling", "name": "Поездка", "ride_type": "leisure", **changes}


def test_cycling_example_and_units(tmp_path):
    example = read_activity_import(ASSETS / "cycling_example.json")
    assert len(example.activities) == 2 and not example.errors
    bad_units = validate_activity_import({"schema_version": 1, "activities": [ride(distance_miles=5)]})
    assert "единица" in bad_units.errors[0]
    bad_declaration = validate_activity_import({"schema_version": 1, "units": {"distance": "mi"}, "activities": [ride()]})
    assert "$.units.distance" in bad_declaration.errors[0]
    preview = validate_activity_import({"schema_version": 1, "activities": [ride(calories_kcal=444)]})
    assert preview.errors
    path = tmp_path / "duplicate-keys.json"
    path.write_text('{"schema_version":1,"activities":[],"activities":[]}', encoding="utf-8")
    assert "дважды" in read_activity_import(path).errors[0]


@pytest.mark.parametrize(("extension", "delimiter"), [(".csv", ","), (".csv", ";"), (".txt", "\t")])
def test_flat_import_multiple_rides_and_unknown_value(tmp_path, extension, delimiter):
    path = tmp_path / ("document" + extension)
    path.write_text(
        delimiter.join(("date", "name", "type", "distance_km", "moving_seconds", "custom_note")) + "\n"
        + delimiter.join(("2027-01-05", "Работа", "courier", "25.5", "4100", "ignored")) + "\n"
        + delimiter.join(("2027-01-05", "Вечер", "cycling", "", "", "")) + "\n", encoding="utf-8-sig",
    )
    preview = read_activity_import(path)
    assert not preview.errors
    assert len(preview.activities) == 2
    assert preview.activities[0]["distance_km"] == 25.5
    assert preview.activities[1]["moving_seconds"] is None
    assert any("ignored" in warning for warning in preview.warnings)


def test_html_preview_reads_only_documented_json(tmp_path):
    path = tmp_path / "source.html"
    path.write_text("<html><p>Дистанция 23,4 км</p></html>", encoding="utf-8")
    assert "преобразуйте" in read_activity_import(path).errors[0]
    payload = json.dumps({"schema_version": 1, "activities": [ride(distance_km=8.1)]})
    path.write_text(
        '<html><p>Дистанция 23,4 км</p><script type="application/json" id="gym-tracker-cycling-v1">'
        + payload + '</script></html>',
        encoding="utf-8",
    )
    preview = read_activity_import(path)
    assert not preview.errors and preview.activities[0]["distance_km"] == 8.1


def test_gpx_tracks_dont_bridge_segments_or_guess_moving_time(tmp_path):
    path = tmp_path / "ride.gpx"
    path.write_text("""
<gpx xmlns="http://www.topografix.com/GPX/1/1" xmlns:g="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">
  <trk><name>Парк</name>
    <trkseg>
      <trkpt lat="10" lon="10"><ele>70</ele><time>2027-01-05T12:00:00Z</time>
        <extensions><g:TrackPointExtension><g:hr>120</g:hr></g:TrackPointExtension></extensions>
      </trkpt>
      <trkpt lat="10.01" lon="10"><ele>90</ele><time>2027-01-05T12:10:00Z</time>
        <extensions><g:TrackPointExtension><g:hr>140</g:hr></g:TrackPointExtension></extensions>
      </trkpt>
    </trkseg>
    <trkseg>
      <trkpt lat="60" lon="10"><ele>100</ele><time>2027-01-05T12:12:00Z</time></trkpt>
      <trkpt lat="60.01" lon="10"><ele>90</ele><time>2027-01-05T12:20:00Z</time></trkpt>
    </trkseg>
  </trk>
  <trk><name>Без времени</name>
    <trkseg><trkpt lat="60" lon="10"/><trkpt lat="60.01" lon="10"/></trkseg>
  </trk>
</gpx>
""".strip(), encoding="utf-8")
    preview = read_activity_import(path)
    assert preview.errors and "$.activities[1].date" in preview.errors[0]
    first, second = preview.activities
    assert first["distance_km"] == pytest.approx(2.2239, rel=0.001)
    assert first["duration_seconds"] == 1200
    assert moving_time_seconds(first) is None
    assert first["elevation_gain_m"] == 20
    assert first["elevation_loss_m"] == 10
    assert first["average_hr_bpm"] == 130 and first["max_hr_bpm"] == 140
    assert "часовой пояс" in first["data_quality"]
    assert second.get("max_hr_bpm") is None
    assert second.get("elevation_gain_m") is None
    second["date"] = first["date"]
    assert not validate_activity_import(preview.document).errors


def test_activity_crud_duplicate_candidates_and_attachment_reuse(tmp_path):
    repo = Repository(tmp_path / "profile")
    activity = ActivityRepository(repo)
    attachment = tmp_path / "original.htm"
    original_bytes = b"<html>Original report</html>"
    attachment.write_bytes(original_bytes)
    try:
        first, second = activity.import_activities([
            ride(start_time="10:00", distance_km=25), ride(start_time="14:00", distance_km=27),
        ], "ride.csv", attachment=attachment)
        assert activity.duplicate_ids(ride(start_time="10:00", distance_km=25)) == [first]
        assert activity.duplicate_ids(ride(name="Название из другого отчёта", start_time="10:00", distance_km=25.02)) == [first]
        assert set(activity.duplicate_ids(ride())) == {first, second}
        assert activity.duplicate_ids(ride(start_time="11:00", distance_km=25)) == []
        assert activity.get_attachment(first) == ("original.htm", original_bytes)
        assert repo.connection.execute("SELECT COUNT(*) FROM ActivityAttachments").fetchone()[0] == 1
        activity.delete_activity(first)
        assert activity.get_attachment(second) == ("original.htm", original_bytes)
        updated = activity.get_activity(second)
        updated["notes"] = "Исправлено в дневнике"
        assert activity.save_activity(updated, remove_attachment=True) == second
        assert activity.get_activity(second)["notes"] == "Исправлено в дневнике"
        assert activity.get_attachment(second) is None
        assert repo.connection.execute("SELECT COUNT(*) FROM ActivityAttachments").fetchone()[0] == 0
        assert activity.list_imports()[0]["activity_count"] == 2
        with pytest.raises(ValueError):
            activity.import_activities([ride(), ride(date="2027-02-31")], "invalid.json")
        assert len(activity.list_activities()) == len(activity.list_imports()) == 1
        assert activity.list_activities("2027-01-06", None) == []
    finally:
        repo.close()


def test_statistics_use_paired_times_and_unknowns():
    rows = [
        ride(id=1, type="courier", distance_km=20, moving_seconds=3600, stopped_seconds=1200,
             calories_kind="active", calories_kcal=220),
        ride(id=2, distance_km=25, moving_seconds=7200, duration_seconds=7200,
             elevation_gain_m=200, calories_kind="gross", calories_kcal=400),
        ride(id=3, distance_km=15, duration_seconds=1800),
        ride(id=4, moving_seconds=4800),
        ride(id=5, type="walking", distance_km=7, moving_seconds=3600),
    ]
    total = cycling_stats(rows, "2027-01-01", "2027-01-30")
    assert total["count"] == 4 and total["distance_km"] == 60
    assert total["moving_seconds"] == 15600 and total["duration_seconds"] == 13800
    assert total["average_speed_kmh"] == 15
    assert total["missing"]["average_speed_kmh"] == 2
    assert total["average_distance_per_day_km"] == 2
    assert total["distance_record"]["id"] == total["duration_record"]["id"] == 2
    assert total["calories_kcal"] == 220 and total["reported_gross_kcal"] == 400
    assert cycling_stats(rows, category="work", energy_estimates={1: 250})["calories_kcal"] == 250
    assert elapsed_seconds(ride(start_time="23:58", end_time="00:02")) == 240
    assert moving_time_seconds(ride(duration_seconds=120, stopped_seconds=30)) == 90
    assert cycling_stats([ride()])["distance_km"] is None
