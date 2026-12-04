import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "settlement-ledger-core"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "settlement_batch.json"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("settlement_ledger_adapter", INTEGRATION_DIR / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_protocol_ledger(tmp_path: Path, broken_mode: str = "") -> Path:
    """Create a minimal public-interface runtime harness matching settlement_ledger_core."""
    pkg = tmp_path / "settlement_ledger_core"
    pkg.mkdir(parents=True)
    if broken_mode == "malformed_stdout":
        code = """
import sys
class PostingLine:
    def __init__(self, account, delta_minor): pass
class AtomicBatchLedger:
    def __init__(self, country="sg"):
        self.country = country
    def commit_atomic_batch(self, *a, **kw):
        print("NOT-JSON")
        sys.exit(0)
"""
    elif broken_mode == "raise":
        code = """
class PostingLine:
    def __init__(self, account, delta_minor): pass
class AtomicBatchLedger:
    def __init__(self, country="sg"):
        self.country = country
    def commit_atomic_batch(self, *a, **kw):
        raise ValueError("risk floor breached")
"""
    else:
        code = """
from dataclasses import dataclass

@dataclass(frozen=True)
class PostingLine:
    account: str
    delta_minor: int

@dataclass(frozen=True)
class BatchCommitResult:
    batch_key: str
    entry_count: int
    deduplicated: bool
    chain_hash: str

class AtomicBatchLedger:
    def __init__(self, country: str = "sg"):
        self.country = country
        self._balances = {}
        self._seen = set()

    def commit_atomic_batch(self, batch_key, entries, account_floors=None):
        if batch_key in self._seen:
            return BatchCommitResult(batch_key, len(entries), True, "a" * 64)
        for _, lines in entries:
            if sum(line.delta_minor for line in lines) != 0:
                raise ValueError("entry does not balance")
            for line in lines:
                self._balances[line.account] = self._balances.get(line.account, 0) + line.delta_minor
        if account_floors:
            for acct, floor in account_floors.items():
                if self._balances.get(acct, 0) < floor:
                    raise ValueError(f"account {acct} below floor")
        self._seen.add(batch_key)
        return BatchCommitResult(batch_key, len(entries), False, "a" * 64)

    def trial_balance_net(self):
        return sum(self._balances.values())

    def verify_chain(self):
        return True
"""
    (pkg / "__init__.py").write_text(code, encoding="utf-8")
    return tmp_path


def test_end_to_end_verified_settlement(tmp_path: Path):
    adapter = _load_adapter()
    ledger_dir = _install_protocol_ledger(tmp_path)
    result = adapter.build_verified_settlement_surface(FIXTURE_PATH, ledger_dir=ledger_dir)
    assert result["verification"]["passed"] is True
    assert result["verification"]["score"] == 100
    surface = result["surface"]
    assert surface["component_type"] == "table"
    assert surface["status"] == "verified"
    assert surface["props"]["country"] == "sg"
    assert surface["props"]["entry_count"] == 2
    assert surface["props"]["trial_balance_net"] == 0
    assert surface["props"]["chain_valid"] is True


def test_replay_remains_deduplicated_and_balanced(tmp_path: Path):
    adapter = _load_adapter()
    ledger_dir = _install_protocol_ledger(tmp_path)
    result = adapter.build_verified_settlement_surface(FIXTURE_PATH, ledger_dir=ledger_dir)
    assert result["surface"]["props"]["deduplicated"] is True
    assert result["surface"]["props"]["trial_balance_net"] == 0


def test_empty_entries_rejected(tmp_path: Path):
    adapter = _load_adapter()
    ledger_dir = _install_protocol_ledger(tmp_path)
    bad = tmp_path / "empty.json"
    bad.write_text(json.dumps({"batch_key": "b-empty", "entries": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty 'entries'"):
        adapter.build_verified_settlement_surface(bad, ledger_dir=ledger_dir)


def test_float_minor_units_rejected(tmp_path: Path):
    adapter = _load_adapter()
    ledger_dir = _install_protocol_ledger(tmp_path)
    bad = tmp_path / "float.json"
    bad.write_text(
        json.dumps({
            "batch_key": "b-float",
            "entries": [{"entry_key": "e1", "lines": [{"account": "a", "delta_minor": 12.5}]}],
        }),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="integer minor units"):
        adapter.build_verified_settlement_surface(bad, ledger_dir=ledger_dir)


def test_missing_fixture_raises(tmp_path: Path):
    adapter = _load_adapter()
    with pytest.raises(FileNotFoundError):
        adapter.build_verified_settlement_surface(tmp_path / "missing.json", ledger_dir=tmp_path)


def test_missing_ledger_dir_raises(tmp_path: Path):
    adapter = _load_adapter()
    with pytest.raises(adapter.SettlementLedgerAdapterError, match="does not exist"):
        adapter.build_verified_settlement_surface(FIXTURE_PATH, ledger_dir=tmp_path / "nope")


def test_failing_ledger_raises_adapter_error(tmp_path: Path):
    adapter = _load_adapter()
    ledger_dir = _install_protocol_ledger(tmp_path, broken_mode="raise")
    with pytest.raises(adapter.SettlementLedgerAdapterError, match="risk floor breached"):
        adapter.build_verified_settlement_surface(FIXTURE_PATH, ledger_dir=ledger_dir)


def test_malformed_stdout_rejected(tmp_path: Path):
    adapter = _load_adapter()
    ledger_dir = _install_protocol_ledger(tmp_path, broken_mode="malformed_stdout")
    with pytest.raises(adapter.SettlementLedgerAdapterError, match="Malformed JSON"):
        adapter.build_verified_settlement_surface(FIXTURE_PATH, ledger_dir=ledger_dir)


def test_cli_example_exits_zero(tmp_path: Path):
    ledger_dir = _install_protocol_ledger(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(INTEGRATION_DIR / "run_example.py"), "--fixture", str(FIXTURE_PATH), "--ledger-dir", str(ledger_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    parsed = json.loads(proc.stdout)
    assert parsed["verification"]["passed"] is True
    assert parsed["surface"]["props"]["trial_balance_net"] == 0
