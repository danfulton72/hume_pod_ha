"""Tests against the worked example in Blue2Scale's BLE_SCALE_PROTOCOL.md."""

import importlib.util
import pathlib
import sys

BASE = pathlib.Path(__file__).parents[1] / "custom_components" / "hume_pod"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, BASE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


protocol = _load("protocol")
bia = _load("bia")


def le(vals):
    return b"".join(v.to_bytes(2, "little") for v in vals)


def test_user_command():
    assert protocol.build_user_command(True, 52, 173, 1).hex() == "fe010101ad340199"


def test_weight_packet():
    p = protocol.decode_packet(bytes.fromhex("cf0080512400000000 01a4".replace(" ", "")))
    assert p == protocol.WeightPacket(92.97, True)
    live = protocol.decode_packet(bytes.fromhex("cf0000512400000000 01a4".replace(" ", "")))
    assert live.stable is False


def test_session_flow_and_dedupe():
    s = protocol.MeasurementSession()
    s.feed(bytes.fromhex("cf000000000000000000cf"))  # idle
    s.feed(bytes.fromhex("cf0000a2030000000000aa"))  # 9.30 live
    s.feed(bytes.fromhex("cf00805a2400000000 0000".replace(" ", "")))  # 93.06 stable
    lo = bytes([0xBE, 0]) + le([3319, 3229, 270, 2307, 2321]) + b"\x00"
    assert s.feed(lo) is not None
    assert s.feed(lo) is None  # duplicate dropped
    assert not s.has_impedance
    s.feed(bytes([0xBE, 1]) + le([2951, 2890, 209, 1997, 2037]) + b"\x00")
    assert s.has_impedance and s.weight_kg == 93.06
    assert s.impedance[0] == (331.9, 322.9, 27.0, 230.7, 232.1)


def test_worked_example():
    r = bia.compute_body_composition(
        (331.9, 322.9, 27.0, 230.7, 232.1), (295.1, 289.0, 20.9, 199.7, 203.7), 93.05, 173, 52, True
    )
    assert r["bmi"] == 31.1
    assert r["body_fat"] == 34.7
    assert r["fat_mass"] == 32.3
    assert r["total_body_water"] == 44.4
    assert r["body_water"] == 47.7
    assert r["bmr"] == 1658
    assert r["visceral_fat"] == 14
    assert r["metabolic_age"] == 62
    assert abs(sum(r[f"{n}_muscle"] for n in bia.SEG_NAMES) - r["skeletal_muscle_mass"]) < 0.3
    assert len(r) == 39


def test_bad_contact_rejected():
    assert not bia.impedance_is_valid((0, 0, 0, 0, 0))
    assert bia.impedance_is_valid((331.9, 322.9, 27.0, 230.7, 232.1))


# Real Body Pod 2 advertisement (no local name; HA shows the address as name).
POD2_ADDR = "8C:8C:29:4E:33:42"
POD2_UUIDS = ["0000fff0-0000-1000-8000-00805f9b34fb", "00001812-0000-1000-8000-00805f9b34fb"]
POD2_MFR = {cid: bytes.fromhex("8c8c294e3342") + bytes(12) for cid in (94, 95, 100)}


def test_body_pod2_without_name_is_recognised():
    assert protocol.looks_like_body_pod(POD2_ADDR, POD2_ADDR, POD2_UUIDS, POD2_MFR)
    assert protocol.looks_like_body_pod(None, POD2_ADDR, POD2_UUIDS, {94: POD2_MFR[94]})
    assert protocol.is_placeholder_name(POD2_ADDR, POD2_ADDR)
    assert protocol.is_placeholder_name("8C-8C-29-4E-33-42", POD2_ADDR)
    assert not protocol.is_placeholder_name("Body Pod 2", POD2_ADDR)


def test_named_pod_recognised():
    assert protocol.looks_like_body_pod("Body Pod 2", "AA:BB:CC:DD:EE:FF", [], {})


def test_other_fff0_devices_rejected():
    other = "11:22:33:44:55:66"
    assert not protocol.looks_like_body_pod(other, other, POD2_UUIDS, {76: bytes(18)})
    assert not protocol.looks_like_body_pod(other, other, POD2_UUIDS, {})
    # Address in payload but no FFF0 service
    assert not protocol.looks_like_body_pod(POD2_ADDR, POD2_ADDR, [], POD2_MFR)
    # macOS-style UUID addresses can't be checked
    assert not protocol.looks_like_body_pod(
        None, "6E7A9A3C-0000-4000-8000-000000000000", POD2_UUIDS, POD2_MFR
    )


def test_body_pod2_lock_flag():
    settling = protocol.decode_packet(bytes.fromhex("cf0000ce18000000010119"))
    locked = protocol.decode_packet(bytes.fromhex("cf0000ce18000000010018"))
    assert settling == protocol.WeightPacket(63.5, False)
    assert locked == protocol.WeightPacket(63.5, True)
    session = protocol.MeasurementSession()
    for h in ("cf0000ab1800000001017c", "cf0000ce18000000010119", "cf0000ce18000000010018"):
        session.feed(bytes.fromhex(h))
    assert session.stable_weight_kg == 63.5 and session.weight_kg == 63.5


# Tail of a real Body Pod 2 weigh-in: locked weight (stage 05), impedance, then
# the final frame with the heart rate. The scale's screen showed 90 bpm.
POD2_TAIL = (
    "cf00003b240000000101d0",
    "cf00803b24000000010554",
    "be00870b3e0c18013e0b980bbf",
    "be01160aa60afb00e609240a35",
    "df02000051b53d70cac82e309b8ea660bb",
    "cf5ac00000000000000055",
)


def test_heart_rate_frame():
    assert protocol.decode_packet(bytes.fromhex(POD2_TAIL[-1])) == protocol.HeartRatePacket(90)
    assert protocol.decode_packet(bytes.fromhex(POD2_TAIL[1])) == protocol.WeightPacket(92.75, True)
    # Stage 00 without the heart-rate bits is still an ordinary locked weight frame
    assert protocol.decode_packet(bytes.fromhex("cf0000ce18000000010018")) == (
        protocol.WeightPacket(63.5, True)
    )


def test_session_records_heart_rate_and_keeps_weight():
    s = protocol.MeasurementSession()
    for hx in POD2_TAIL:
        s.feed(bytes.fromhex(hx))
    assert s.weight_kg == 92.75
    assert s.has_impedance
    assert s.heart_rate == 90


def test_implausible_heart_rate_ignored():
    s = protocol.MeasurementSession()
    s.feed(bytes.fromhex("cf00c00000000000000000"))
    s.feed(bytes.fromhex("cffac00000000000000000"))
    assert s.heart_rate is None
