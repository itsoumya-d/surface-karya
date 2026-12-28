"""Runs the original `shape_surface_payload` of this repo and writes fixtures/shapesurfacepayload.json.

The Go core in go/shapesurfacepayload must give the same answer for every case.
"""

import dataclasses
import enum
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from surface_karya.customer_agent import shape_surface_payload  # noqa: E402

# Each case: ("short_name", [first argument, second argument, ...]).
CASES = [
    ("web_card_with_data", ["web", "Order confirmed.", ["Track", "Receipt"], {"order_id": "A-101", "total": 42}]),
    ("web_card_with_actions", ["web", "Choose a plan.", ["Starter", "Pro"], None]),
    ("messaging_two_replies", ["messaging", "Need help with billing?", ["Yes", "No"], None]),
    ("messaging_three_replies", ["messaging", "Pick a time slot.", ["9 AM", "1 PM", "5 PM"], None]),
    ("voice_strips_url", ["voice", "Visit https://example.com/help for details.", ["Ignore"], {"k": 1}]),
    ("voice_strips_markdown", ["voice", "Your *order* is **ready** `now` ~~soon~~.", [], None]),
    ("empty_voice_only_markdown_and_url", ["voice", "  **https://example.com**  ", [], None]),
    ("empty_messaging_blank_replies", ["messaging", "", ["", "   ", "\t"], None]),
    ("limit_messaging_caps_at_three", ["messaging", "Pick one.", ["One", " Two ", "Three", "Four", "Five"], None]),
    ("unicode_voice_and_web", ["voice", "Namaste 🙏 *Kolkata* https://example.com/नमस्ते  done", [], None]),
    ("duplicate_actions_preserved", ["messaging", "Repeat?", ["Retry", "Retry", "Cancel", "Cancel"], None]),
    ("invalid_channel_falls_back_to_card", ["unknown", "Fallback copy.", ["OK"], {"fallback": True}]),
]


def call(args):
    """Calls the original function with the arguments of one case."""
    return shape_surface_payload(*args)


def plain(value):
    """Turns a result into plain JSON data."""
    if dataclasses.is_dataclass(value):
        return plain(dataclasses.asdict(value))
    if isinstance(value, enum.Enum):
        return plain(value.value)
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(plain(v) for v in value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def main():
    cases = []
    for name, args in CASES:
        case = {"name": name, "args": plain(args)}
        try:
            case["expected"] = plain(call(args))
        except Exception as error:
            case["error"] = type(error).__name__
        cases.append(case)
    data = {"unit": "shapesurfacepayload", "source": "surface_karya/customer_agent.py:shape_surface_payload", "cases": cases}
    out = ROOT / "fixtures" / "shapesurfacepayload.json"
    out.parent.mkdir(exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)
    out.write_text(text + "\n", encoding="utf-8")
    print(f"{len(cases)} cases written to fixtures/shapesurfacepayload.json")


if __name__ == "__main__":
    main()
