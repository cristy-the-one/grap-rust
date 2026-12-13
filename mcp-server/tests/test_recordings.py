"""Recording boundaries, exact units, strict types and physical line references."""

import json
from pathlib import Path

import pytest

from grap_mcp.evidence import recordings


EXAMPLE = Path(__file__).parents[2] / "examples/link-recordings"
MAP = EXAMPLE / "frames.json"


def _file(tmp_path, text, suffix="csv"):
    path = tmp_path / f"capture.{suffix}"
    path.write_bytes(text.encode())
    return path


def test_interleaved_runs_and_tied_times_keep_physical_order_per_file(tmp_path):
    a = _file(tmp_path, '\ufeffevent,us,run,output\r\nread,0,b,-2147483648\r\n\r\nread,4,a,1\r\n'
              'tick,0,b,2147483647\r\nread,18446744073709551615,a,-8\r\n')
    b = _file(tmp_path, '{"event":"read","us":1,"run":"b","output":7}', "jsonl")
    data = recordings.read([a, b])
    x, y, z = data["runs"]
    assert [r["id"] for r in data["runs"]] == ["T1/b", "T1/a", "T2/b"]
    assert [(s["event"], s["us"], s["line"]) for s in x["steps"]] == [("read", 0, 2), ("tick", 0, 5)]
    assert y["steps"][1]["us"] == 2**64 - 1
    assert z["steps"][0]["output"] == 7


@pytest.mark.parametrize("data, message", [
    ("run,us,event,output,extra\n", "header"),
    ("run,us,us,output\n", "header"),
    ("run,us,event,output\n", "no observations"),
    ("run,us,event,output\nr,1,tick,1\ns,0,tick,0\nr,0,tick,1", "line 4: clock"),
    ("run,us,event,output\nx,1.1,tick,1", "line 2: expected a decimal"),
    ("run,us,event,output\nx,0,tick,2147483648", "output must"),
    ("run,us,event,output\nx,-1,tick,0", "us must"),
    ("run,us,event,output\nx,18446744073709551616,tick,0", "us must"),
    ("run,us,event,output\nx,0,tick", "line 2"),
    ("run,us,event,output\nx,0,read(),0", "event identifier"),
    ("run,us,event,output\n<bad>,0,x,0", "run identifier"),
])
def test_csv_rejects_bad_or_incomplete_rows(tmp_path, data, message):
    with pytest.raises(ValueError, match=message):
        recordings.read([_file(tmp_path, data)])


@pytest.mark.parametrize("fields", [
    '"us":true,"output":0', '"us":0.0,"output":0', '"us":0,"output":false',
    '"us":0,"output":1,"output":2', '"us":0,"output":0,"extra":2', '"us":0',
])
def test_jsonl_no_type_coercion_or_field_loss(tmp_path, fields):
    with pytest.raises(ValueError, match="line 1"):
        recordings.read([_file(tmp_path, '{"event":"e","run":"x",' + fields + '}', "jsonl")])


def test_candump_fd_extended_id_and_fraction_scale(tmp_path):
    config = json.loads(MAP.read_bytes())
    config.update(sample_id="00000711", event_byte=9, output_byte=11, signed=False)
    mapping = _file(tmp_path, json.dumps(config), "json")
    log = _file(tmp_path, "(7.9) can0 710#\n(8.000000) can0 711#01FF\n(8.0) can1 00000711#0100\n"
                "(8.000001) can0 00000711##1" + "00"*9 + "0200FF\n", "log")
    data = recordings.read([log], can_map=mapping)
    source, = data["sources"]
    assert source["ignored_frames"] == 2 and source["resets"][0]["line"] == 1
    assert data["runs"][0]["steps"] == [dict(line=4, us=100001, event="good", output=255)]


@pytest.mark.parametrize("text, message", [
    ("(1.0) can0 711#0100", "before first reset"),
    ("(1.0) can0 710#", "empty CAN run"),
    ("(1.0) can0 710#\n(1.0) can0 710#", "empty CAN run"),
    ("(1.0) can0 710#\n(0.9) can0 711#0100", "clock moved"),
    ("(1.0) can0 710#\n(1.1) can0 711#02", "missing sample"),
    ("(1.0) can0 710#\n(1.1) can0 711#FF00", "unmapped event"),
    ("(1.0) can0 710#\n(1.1) can0 711#010", "invalid CAN payload"),
    ("(1.0000001) can0 710#", "expected a timestamped"),
    ("(1.0) can0 800#00", "CAN ID"),
])
def test_candump_does_not_infer_silent_resets_or_drop_bad_samples(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        recordings.read([_file(tmp_path, text, "candump")], can_map=MAP)


@pytest.mark.parametrize("update", [
    dict(reset_id="711"), dict(event_byte=1), dict(signed="true"), dict(other="unknown"),
    dict(events={"1": "read"}), dict(output_byte=True), dict(sample_id="20000000"),
])
def test_validate_map_before_decoding(tmp_path, update):
    config = dict(json.loads(MAP.read_bytes()), **update)
    with pytest.raises(ValueError):
        recordings.read([EXAMPLE / "probe.candump"], can_map=_file(tmp_path, json.dumps(config), "json"))


def test_limits_duplicate_input_and_ignored_mapping_are_explicit(tmp_path, monkeypatch):
    file = _file(tmp_path, "run,us,event,output\nrun,1,x,0\nrun,2,x,0")
    with pytest.raises(ValueError, match="duplicates"):
        recordings.read([file], [file])
    with pytest.raises(ValueError, match="needs"):
        recordings.read([file], can_map=MAP)
    with pytest.raises(ValueError, match="can-map"):
        recordings.read([EXAMPLE / "probe.candump"])
    monkeypatch.setattr(recordings, "MAX_SAMPLES", 1)
    with pytest.raises(ValueError, match="observations"):
        recordings.read([file])
    monkeypatch.setattr(recordings, "MAX_BYTES", 5)
    with pytest.raises(ValueError, match="exceed"):
        recordings.read([file])
