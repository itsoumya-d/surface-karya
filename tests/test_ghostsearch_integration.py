import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "ghostsearch"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "business_docs_search.json"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("ghostsearch_adapter", INTEGRATION_DIR / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_protocol_ghostsearch(tmp_path: Path, broken_cli: bool = False) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    (tmp_path / "package.json").write_text(json.dumps({"name": "ghostsearch", "version": "1.0.0"}), encoding="utf-8")
    cli_path = bin_dir / "ghostsearch_cli.py"
    if broken_cli:
        cli_path.write_text("import sys; sys.exit(2)\n", encoding="utf-8")
    else:
        cli_path.write_text(
            """import json, re, sys
payload = json.load(sys.stdin)
docs = payload["documents"]
q_tokens = set(re.findall(r"[a-z0-9]+", payload["query"].lower()))
top_k = int(payload.get("top_k", 3))
scored = []
for doc in docs:
    text = f"{doc.get('title', '')} {doc.get('body', '')} {doc.get('source_ref', '')}".lower()
    d_tokens = set(re.findall(r"[a-z0-9]+", text))
    overlap = len(q_tokens & d_tokens)
    if overlap > 0:
        score = round(overlap / max(len(q_tokens), 1), 4)
        scored.append({"id": doc["id"], "title": doc["title"], "score": score, "source_ref": doc.get("source_ref", "")})
scored.sort(key=lambda item: (-item["score"], item["id"]))
hits = scored[:top_k]
print(json.dumps({"query": payload["query"], "total_docs": len(docs), "returned": len(hits), "hits": hits}))
""",
            encoding="utf-8",
        )
    return tmp_path


def test_ghostsearch_end_to_end_verified_surface(tmp_path: Path) -> None:
    adapter = _load_adapter()
    gs_dir = _install_protocol_ghostsearch(tmp_path)
    result = adapter.build_verified_search_surface(FIXTURE_PATH, ghostsearch_dir=gs_dir)
    assert result["verification"]["passed"] is True
    assert result["surface"]["component_type"] == "table"
    assert result["surface"]["status"] == "ready"
    hits = result["surface"]["props"]["hits"]
    assert len(hits) >= 1
    assert hits[0]["id"] == "doc-gst-reconcile"


def test_ghostsearch_12_query_judged_benchmark(tmp_path: Path) -> None:
    adapter = _load_adapter()
    gs_dir = _install_protocol_ghostsearch(tmp_path)
    raw_passed, verified_passed, recall_at_k, total = adapter.run_ghostsearch_benchmark(FIXTURE_PATH, gs_dir, top_k=3)
    assert total == 12
    assert raw_passed == 0
    assert verified_passed == 12
    assert recall_at_k == 1.0


def test_rejects_empty_docs_empty_query_invalid_topk_and_bad_json(tmp_path: Path) -> None:
    adapter = _load_adapter()
    gs_dir = _install_protocol_ghostsearch(tmp_path)
    sample_docs = [{"id": "d1", "title": "Spec", "body": "Text"}]
    with pytest.raises(ValueError, match="documents"):
        adapter.run_ghostsearch_query(gs_dir, [], "gst")
    with pytest.raises(ValueError, match="query"):
        adapter.run_ghostsearch_query(gs_dir, sample_docs, "   ")
    with pytest.raises(ValueError, match="top_k"):
        adapter.run_ghostsearch_query(gs_dir, sample_docs, "gst", top_k=0)
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed"):
        adapter.build_verified_search_surface(bad, ghostsearch_dir=gs_dir)


def test_missing_checkout_and_broken_subprocess(tmp_path: Path) -> None:
    adapter = _load_adapter()
    sample_docs = [{"id": "d1", "title": "Spec", "body": "Text"}]
    with pytest.raises(adapter.GhostSearchAdapterError):
        adapter.run_ghostsearch_query(tmp_path / "missing-dir", sample_docs, "gst")
    broken = _install_protocol_ghostsearch(tmp_path / "broken", broken_cli=True)
    with pytest.raises(adapter.GhostSearchAdapterError, match="failed"):
        adapter.run_ghostsearch_query(broken, sample_docs, "gst")


def test_determinism_conservation_and_cli_example(tmp_path: Path) -> None:
    adapter = _load_adapter()
    gs_dir = _install_protocol_ghostsearch(tmp_path)
    a = adapter.build_verified_search_surface(FIXTURE_PATH, ghostsearch_dir=gs_dir)
    b = adapter.build_verified_search_surface(FIXTURE_PATH, ghostsearch_dir=gs_dir)
    assert a == b
    props = a["surface"]["props"]
    assert props["returned"] <= min(3, props["total_docs"])
    proc = subprocess.run(
        [sys.executable, str(INTEGRATION_DIR / "run_example.py"), "--ghostsearch-dir", str(gs_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["verification"]["passed"] is True
    assert out["surface"]["props"]["hits"][0]["id"] == "doc-gst-reconcile"
