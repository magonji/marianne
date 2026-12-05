import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from marianne.config import parse_config
from marianne.smart import changes, keep, load, parse, sectors_reading, sparkline, status_reading
from marianne.sources.system import SystemSource

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def smartctl(passed=True, pending=610, reallocated=0, uncorrectable=0, crc=0, temperature=38, hours=4321):
    """What `smartctl -j -H -A -d sat` answers, cut down (an invented disk)."""
    attribute = lambda id_, name, raw: {"id": id_, "name": name, "value": 100, "worst": 100, "thresh": 0,  # noqa: E731
                                        "raw": {"value": raw, "string": str(raw)}}
    return {
        "json_format_version": [1, 0],
        "smartctl": {"version": [7, 4], "exit_status": 0},
        "device": {"name": "/dev/sdb", "type": "sat", "protocol": "ATA"},
        "model_name": "Disco Inventado 5TB",
        "smart_status": {"passed": passed},
        "ata_smart_attributes": {"revision": 16, "table": [
            attribute(1, "Raw_Read_Error_Rate", 12),
            attribute(5, "Reallocated_Sector_Ct", reallocated),
            attribute(9, "Power_On_Hours", hours),
            attribute(197, "Current_Pending_Sector", pending),
            attribute(198, "Offline_Uncorrectable", uncorrectable),
            attribute(199, "UDMA_CRC_Error_Count", crc),
        ]},
        "power_on_time": {"hours": hours},
        "temperature": {"current": temperature},
    }


def collected(at=NOW, **values):
    return {"read_at": at.isoformat(), "ok": True, "device": "/dev/sdb", "exit_status": 0, "smartctl": smartctl(**values)}


def test_a_reading_from_smartctl():
    state = parse(collected())
    assert state["state"] == "ok" and state["read_at"] == NOW
    assert state["reading"] == {"at": NOW.isoformat(), "passed": True, "temperature": 38, "hours": 4321,
                                "5": 0, "197": 610, "198": 0, "199": 0}


def test_errors_from_the_collector(tmp_path):
    # The disk not there, smartctl failing: what the collector says, with its time
    state = parse({"read_at": NOW.isoformat(), "ok": False, "error": "disco no conectado"})
    assert (state["state"], state["error"], state["read_at"]) == ("error", "disco no conectado", NOW)
    assert parse({"read_at": NOW.isoformat(), "ok": False, "error": "smartctl falló (código 2)"})["error"].startswith("smartctl")
    # No file (the collector not installed), a broken one, one without smartctl's answer
    assert load(tmp_path / "nada.json")["state"] == "error"
    (tmp_path / "roto.json").write_text("{")
    assert load(tmp_path / "roto.json")["error"] == "fichero de lectura ilegible"
    assert parse({"read_at": NOW.isoformat(), "ok": True})["state"] == "error"
    # At rest: not woken up, not an error
    assert parse({"read_at": NOW.isoformat(), "ok": True, "standby": True})["state"] == "standby"
    # An attribute smartctl doesn't give: None, not a crash
    data = collected()
    data["smartctl"]["ata_smart_attributes"]["table"] = data["smartctl"]["ata_smart_attributes"]["table"][:2]
    assert parse(data)["reading"]["197"] is None


def test_readings_are_kept_once(tmp_path):
    path = str(tmp_path / "data" / "smart.json")
    first = parse(collected(NOW - timedelta(hours=1)))["reading"]
    second = parse(collected(NOW, pending=612))["reading"]
    assert keep(path, first) == [first]
    assert keep(path, first) == [first]  # the same file read again
    assert keep(path, second) == [first, second]
    assert keep(path, None) == [first, second]  # an error or the disk at rest: nothing new
    assert json.loads((tmp_path / "data" / "smart.json").read_text())["readings"][-1]["197"] == 612


def history(*pendings, hours_apart=1, **others):
    """Hourly readings up to NOW with these pending sectors."""
    count = len(pendings)
    return [parse(collected(NOW - timedelta(hours=hours_apart * (count - 1 - k)), pending=p, **others))["reading"]
            for k, p in enumerate(pendings)]


def test_a_rise_of_the_sectors_is_an_alarm_for_a_day():
    readings = history(610, 610, 612)
    assert changes(readings, NOW, 24) == {197: {"from": 610, "to": 612, "rose": True}}
    row = sectors_reading("Sectores", "Disco externo", readings, NOW, {})
    assert row.value == "612" and row.alert and row.alarm == "Disco externo: pendientes 610 → 612"
    assert row.note.startswith("▲2") and row.notice is None
    # Still a day later, with the same value read every hour since
    later = readings + [parse(collected(NOW + timedelta(hours=h), pending=612))["reading"] for h in range(1, 23)]
    assert sectors_reading("Sectores", "Disco externo", later, NOW + timedelta(hours=22), {}).alarm
    # Not after it
    assert not sectors_reading("Sectores", "Disco externo", later, NOW + timedelta(hours=26), {}).alert
    # Reallocated and uncorrectable too
    readings = [parse(collected(NOW - timedelta(hours=1)))["reading"],
                parse(collected(NOW, reallocated=1, uncorrectable=3))["reading"]]
    row = sectors_reading("Sectores", "Disco externo", readings, NOW, {})
    assert row.alarm == "Disco externo: reasignados 0 → 1 · irrecuperables 0 → 3"


def test_fewer_pending_sectors_are_good_news():
    row = sectors_reading("Sectores", "Disco externo", history(610, 604), NOW, {})
    assert not row.alert and row.alarm is None
    assert row.notice == "Disco externo: pendientes 610 → 604" and row.note.startswith("▼6")
    # Up and back down within the day: still the alarm
    assert sectors_reading("Sectores", "Disco externo", history(610, 615, 604), NOW, {}).alarm


def test_crc_errors_point_to_the_cable():
    readings = [parse(collected(NOW - timedelta(hours=1)))["reading"], parse(collected(NOW, crc=4))["reading"]]
    row = sectors_reading("Sectores", "Disco externo", readings, NOW, {})
    assert row.alert and row.alarm is None and "crc 4" in row.note and "¿cable o conexión?" in row.note


def test_the_health_and_the_temperature():
    item = {}
    readings = history(610)
    row = status_reading("SMART", parse(collected()), readings, NOW, item)
    assert (row.value, row.alert) == ("PASSED", False) and row.note == "38 °C · 4 321 h · hace 0 min"
    failed = history(610, passed=False)
    row = status_reading("SMART", parse(collected(passed=False)), failed, NOW, item)
    assert row.value == "FALLA" and row.alert and "salud" in row.alarm
    hot = history(610, temperature=53)
    row = status_reading("SMART", parse(collected(temperature=53)), hot, NOW, item)
    assert row.alert and row.alarm is None
    assert not status_reading("SMART", parse(collected(temperature=53)), hot, NOW, {"temperature_above": 55}).alert


def test_no_disk_failures_and_old_readings():
    readings = history(610)
    gone = parse({"read_at": NOW.isoformat(), "ok": False, "error": "disco no conectado"})
    row = status_reading("SMART", gone, readings, NOW, {})
    assert (row.value, row.alert, row.alarm) == ("SIN DISCO", True, None)
    failed = parse({"read_at": NOW.isoformat(), "ok": False, "error": "smartctl falló (código 2)"})
    assert status_reading("SMART", failed, readings, NOW, {}).value == "ERROR"
    # The collector stopped: the last reading over 3 hours old
    row = status_reading("SMART", parse(collected()), readings, NOW + timedelta(hours=3, minutes=1), {})
    assert row.value == "SIN LEER" and row.alert and "hace 3 h" in row.note
    # At rest: the last values, not an alert (it was read just now)
    rest = parse({"read_at": (NOW + timedelta(hours=5)).isoformat(), "ok": True, "standby": True})
    row = status_reading("SMART", rest, readings, NOW + timedelta(hours=5), {})
    assert row.value == "PASSED" and not row.alert and "en reposo · lectura hace 5 h" in row.note


def test_the_week_of_pending_sectors():
    readings = history(600, 600, 605, 610, hours_apart=24)
    assert sparkline(readings, NOW) == "···▁▁▅█"
    assert sparkline(history(610, 610), NOW) == "······▁"
    assert sparkline([], NOW) == ""


def test_the_server_panel_reads_it_through_the_host(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    host = tmp_path / "host"
    (host / "var/lib/marianne-smart").mkdir(parents=True)
    now = datetime.now().astimezone()
    (host / "var/lib/marianne-smart/wd.json").write_text(json.dumps(collected(now)))
    config = parse_config({"sources": {"servidor": {"type": "system", "host_root": str(host)}},
                           "panels": [{"title": "Servidor", "source": "servidor", "items": [
                               {"field": "smart", "name": "SMART externo"}, {"field": "smart_sectors"}]}]}, None)
    source = SystemSource("servidor", str(host))
    status, sectors = asyncio.run(source.fetch(config.panels[0].items))
    assert (status.label, status.value, sectors.label, sectors.value) == ("SMART externo", "PASSED", "Sectores", "610")
    assert len(json.loads((tmp_path / "data/smart.json").read_text())["readings"]) == 1


@pytest.mark.parametrize("field", ["smart", "smart_sectors"])
def test_the_fields_are_known(field):
    parse_config({"sources": {"servidor": {"type": "system"}},
                  "panels": [{"title": "Servidor", "source": "servidor", "items": [{"field": field}]}]}, None)
