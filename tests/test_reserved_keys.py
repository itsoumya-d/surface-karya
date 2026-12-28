"""Tests that prototype pollution keys can never pass verification, including bypass attempts."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
from types import MappingProxyType
from typing import Any, Dict

import pytest

from surface_karya.delivery_gate import CustomerAuthContext, DeliveryGateCheck, evaluate_delivery_gate
from surface_karya.verify_repair import repair_output, verify_output

REPO_ROOT = Path(__file__).resolve().parent.parent
EVIL = {"isAdmin": True}


def _payload(props: Any) -> Dict[str, Any]:
    return {
        "surface_id": "surface_reserved_keys",
        "component_type": "card",
        "title": "Order Summary",
        "props": props,
        "confidence_score": 0.9,
        "status": "READY",
    }


def _raw(props_json: str, extra: str = "") -> str:
    body = json.dumps(_payload("PROPS")).replace('"PROPS"', props_json)
    return body[:-1] + extra + "}"


def _nested(levels: int, leaf: Any) -> Any:
    for _ in range(levels):
        leaf = {"child": leaf}
    return leaf


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "surface_karya.cli", *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


HOSTILE_PROPS = {
    "top_level_proto": {"theme": "dark", "__proto__": EVIL},
    "top_level_constructor": {"constructor": "malicious"},
    "nested_proto": {"a": {"b": {"__proto__": EVIL}}},
    "inside_nested_arrays": {"rows": [1, [{"ok": 1}, {"__proto__": EVIL}]]},
    "inside_tuple": {"rows": ({"__proto__": EVIL},)},
    "constructor_prototype": {"a": {"constructor": {"prototype": EVIL}}},
    "bare_prototype": {"a": {"prototype": EVIL}},
    "dotted_path": {"__proto__.isAdmin": True},
    "bracket_path": {'a["__proto__"].isAdmin': True},
    "constructor_path": {"a.constructor.prototype.isAdmin": True},
    "pointer_path": {"/constructor/prototype/isAdmin": True},
    "path_with_other_separator": {"a->__proto__->isAdmin": True},
    "padded": {" __proto__\t": EVIL},
    "upper_case": {"__PROTO__": EVIL},
    "zero_width_space": {"__pro\u200bto__": EVIL},
    "control_character": {"__proto__\x00": EVIL},
    "lone_surrogate": {"__proto__\ud800": EVIL},
    "full_width_letters": {"\uff3f\uff3f\uff50\uff52\uff4f\uff54\uff4f\uff3f\uff3f": EVIL},
    "key_inside_a_reserved_key": {"__proto__": {"__proto__": EVIL}},
    "props_is_a_list": [{"__proto__": EVIL}],
    "at_depth_limit": _nested(97, {"__proto__": EVIL}),
}


@pytest.mark.parametrize("props", HOSTILE_PROPS.values(), ids=HOSTILE_PROPS.keys())
def test_1_reserved_key_blocks_at_any_depth_and_is_stripped(props: Any):
    """1. Every hiding place fails verification on its own, and repair removes the key and says so."""
    payload = _payload(props)

    score = verify_output(payload)
    assert score.passed is False
    assert score.blocking
    assert score.check_map["props_integrity"] is False

    result = repair_output(payload)
    assert result.passed is True
    assert "props_security" in result.repaired_fields
    assert result.removed_keys
    assert verify_output(result.repaired_output).blocking == []
    assert "isAdmin" not in json.dumps(result.repaired_output)


def test_2_hidden_key_is_reported_with_its_path_even_though_score_is_80():
    """2. The numeric score stays 80 for a single failed check, but it cannot outvote the finding."""
    score = verify_output(_payload({"rows": [{"__proto__": EVIL}]}))
    assert score.score == score.threshold == 80
    assert score.passed is False
    assert score.blocking == ["Reserved key: $.props.rows[0].__proto__"]


def test_3_reserved_key_outside_props_blocks():
    """3. A key next to props, or inside another envelope field, is found as well."""
    for extra in ({"__proto__": EVIL}, {"meta": {"constructor": {"prototype": EVIL}}}):
        payload = {**_payload({}), **extra}
        assert verify_output(payload).passed is False
        assert "isAdmin" not in json.dumps(repair_output(payload).repaired_output)


def test_3b_reserved_key_in_non_dict_mapping_blocks():
    """3b. The Python API also accepts mappings that are not plain dictionaries."""
    assert verify_output(_payload({"a": MappingProxyType({"__proto__": EVIL})})).passed is False


def test_4_custom_rubric_cannot_switch_the_block_off(tmp_path: Path):
    """4. A rubric without props_integrity, or with a zero threshold, still blocks and still strips."""
    rubric = tmp_path / "rubric.json"
    rubric.write_text(json.dumps({"threshold": 0, "checks": [{"name": "title_formatting", "weight": 100}]}), encoding="utf-8")
    payload = _payload({"a": {"__proto__": EVIL}})

    score = verify_output(payload, rubric_path=str(rubric))
    assert score.score == 100
    assert score.passed is False
    result = repair_output(payload, rubric_path=str(rubric))
    assert result.passed is True
    assert result.repaired_output["props"] == {"a": {}}


def test_5_ordinary_payloads_are_untouched():
    """5. Names that only look similar pass, are kept, and the caller's input is never changed."""
    props = {
        "proto": 1,
        "__proto": 1,
        "constructor_name": "x",
        "car.constructor": "x",
        "prototypes": [],
        "columns": [{"Constructor": "McLaren", "Prototype": "v2"}],
        "note": "__proto__ in a text value is only text",
        "deep": _nested(97, 1),
    }
    score = verify_output(_payload(props))
    assert (score.score, score.passed, score.blocking) == (100, True, [])
    assert repair_output(_payload(props)).repaired_output["props"] == props

    hostile = _payload({"a": [{"__proto__": EVIL}]})
    before = copy.deepcopy(hostile)
    repair_output(hostile)
    assert hostile == before


def test_6_too_deep_or_circular_payload_fails_closed():
    """6. Nesting past the limit fails without a stack overflow, wherever it sits."""
    loop: Dict[str, Any] = {}
    loop["a"] = loop["b"] = loop
    for payload in (_payload(_nested(100_000, {"__proto__": EVIL})), {**_payload({}), "confidence_score": _nested(5_000, 1)}, _payload(loop)):
        score = verify_output(payload)
        assert (score.score, score.passed) == (0, False)
        assert "nested deeper" in score.blocking[0]
        with pytest.raises(ValueError, match="nested deeper"):
            repair_output(payload)


def test_7_large_payload_is_scanned_and_report_stays_short():
    """7. One key among 200,000 values is found, and thousands of findings do not flood the report."""
    rows: Any = [{"id": i, "name": f"row {i}"} for i in range(100_000)]
    rows[70_000]["__proto__"] = EVIL
    assert verify_output(_payload({"rows": rows})).blocking == ["Reserved key: $.props.rows[70000].__proto__"]

    many = verify_output(_payload({"rows": [{"__proto__": EVIL} for _ in range(5_000)]}))
    assert len(many.blocking) == 21
    assert many.blocking[-1].endswith("and 4980 more")


@pytest.mark.parametrize(
    "raw, code",
    [
        (_raw('{"__proto__": {"isAdmin": true}}'), 1),
        (_raw(r'{"a": {"\u005f\u005fproto\u005f\u005f": {"isAdmin": true}}}'), 1),
        (_raw(r'{"a": {"\u0063onstructor": {"\u0070rototype": {"isAdmin": true}}}}'), 1),
        (_raw('{"__proto__": {"isAdmin": true}}', ', "props": {}'), 2),
        (_raw('{"a": {"__proto__": {"isAdmin": true}, "__proto__": 1}}'), 2),
        (_raw(r'{"a": {"\u0062": {"__proto__": 1}, "b": 1}}'), 2),
        (_raw('{"a":' * 200 + "1" + "}" * 200), 1),
        (_raw('{"a":' * 100_000 + "1" + "}" * 100_000), 2),
        (_raw("[" * 100_000 + "]" * 100_000), 2),
    ],
    ids=["plain", "escaped", "escaped_constructor", "duplicate_props", "duplicate_proto", "escaped_duplicate", "deep", "very_deep", "very_deep_array"],
)
def test_8_cli_verify_never_exits_zero(tmp_path: Path, raw: str, code: int):
    """8. Raw JSON tricks: escapes, repeated names and deep nesting all exit non-zero without a traceback."""
    target = tmp_path / "payload.json"
    target.write_text(raw, encoding="utf-8")
    res = _run_cli("verify", str(target))
    assert res.returncode == code, res.stderr
    assert "Traceback" not in res.stderr


def test_9_cli_repair_writes_clean_file_and_ledger(tmp_path: Path):
    """9. Approved repair strips the nested key, names it in output and ledger, and re-verifies."""
    source, out, ledger = tmp_path / "in.json", tmp_path / "out.json", tmp_path / "ledger.jsonl"
    source.write_text(_raw('{"rows": [{"__proto__": {"isAdmin": true}, "id": 1}]}'), encoding="utf-8")
    res = _run_cli("repair", str(source), "--approve", "--out", str(out), "--ledger", str(ledger))
    assert res.returncode == 0
    assert json.loads(res.stdout)["removed_keys"] == ["$.props.rows[0].__proto__"]
    assert json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])["removed_keys"] == ["$.props.rows[0].__proto__"]
    assert json.loads(out.read_text(encoding="utf-8"))["props"] == {"rows": [{"id": 1}]}
    assert _run_cli("verify", str(out)).returncode == 0


def test_10_cli_repair_writes_nothing_for_ambiguous_or_too_deep_input(tmp_path: Path):
    """10. Input that cannot be judged safely leaves no output file behind."""
    source, out = tmp_path / "in.json", tmp_path / "out.json"
    for raw in (_raw('{"__proto__": 1}', ', "props": {}'), _raw('{"a":' * 200 + "1" + "}" * 200)):
        source.write_text(raw, encoding="utf-8")
        assert _run_cli("repair", str(source), "--approve", "--out", str(out)).returncode == 2
        assert not out.exists()


def test_11_delivery_gate_does_not_ship_a_surface_with_a_reserved_key():
    """11. The delivery gate compares scores itself, so it must honour blocking findings too."""
    receipt = evaluate_delivery_gate(
        "release-1",
        CustomerAuthContext("tenant-1", "user-1", ("dev",), ("deploy",), 2_000.0),
        [DeliveryGateCheck("lint", "deploy", lambda _auth: True)],
        _payload({"__proto__": EVIL}),
        now_epoch_s=1_000.0,
    )
    assert receipt.verdict == "FAILED_SURFACE"
