"""Subprocess adapter invoking ghostsearch through its public CLI or Node ESM boundary."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

from surface_karya.verify_repair import verify_output


class GhostSearchAdapterError(RuntimeError):
    """Raised when ghostsearch cannot be resolved, executed, or parsed."""


_NODE_ESM_BRIDGE = r"""
import fs from "node:fs";
import { pathToFileURL } from "node:url";

const distEntry = process.argv[1];
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const mod = await import(pathToFileURL(distEntry).href);
const GhostSearch = mod.GhostSearch || mod.default?.GhostSearch;
if (!GhostSearch) {
  console.error("GhostSearch export missing from", distEntry);
  process.exit(2);
}
const gs = new GhostSearch({ fields: ["title", "body", "source_ref"] });
gs.addDocuments(input.documents);
const topK = Number(input.top_k || 3);
const res = gs.search(input.query, { limit: topK });
const rawHits = Array.isArray(res) ? res : (res?.hits || res?.results || []);
const hits = rawHits.slice(0, topK).map((h) => ({
  id: h.id || h.document?.id || "",
  title: h.title || h.document?.title || "",
  score: Number(h.score ?? 1.0),
  source_ref: h.source_ref || h.document?.source_ref || "",
}));
console.log(JSON.stringify({
  query: input.query,
  total_docs: input.documents.length,
  returned: hits.length,
  hits,
}));
"""


def _validate_query_inputs(documents: List[Dict[str, Any]], query: str, top_k: int) -> None:
    if not isinstance(documents, list) or not documents:
        raise ValueError("GhostSearch input requires a non-empty 'documents' list")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("GhostSearch input requires a non-empty 'query' string")
    if not isinstance(top_k, int) or top_k < 1:
        raise ValueError("GhostSearch 'top_k' must be a positive integer")


def _resolve_ghostsearch_command(ghostsearch_dir: Optional[Path]) -> List[str]:
    candidate = ghostsearch_dir
    if candidate is None:
        env_path = os.environ.get("GHOSTSEARCH_DIR", "").strip()
        if env_path:
            candidate = Path(env_path)
    if candidate is None or not candidate.is_dir():
        raise GhostSearchAdapterError(f"ghostsearch checkout not found: {candidate}")

    cli_script = candidate / "bin" / "ghostsearch_cli.py"
    if cli_script.is_file():
        return [sys.executable, str(cli_script)]

    dist_mjs = candidate / "dist" / "index.mjs"
    if dist_mjs.is_file():
        node_bin = shutil.which("node")
        if not node_bin:
            raise GhostSearchAdapterError("node binary not found on PATH for dist/index.mjs invocation")
        return [node_bin, "--input-type=module", "-e", _NODE_ESM_BRIDGE, str(dist_mjs)]

    raise GhostSearchAdapterError(
        f"No public ghostsearch entrypoint (bin/ghostsearch_cli.py or dist/index.mjs) found in {candidate}"
    )


def run_ghostsearch_query(
    ghostsearch_dir: Optional[Path],
    documents: List[Dict[str, Any]],
    query: str,
    top_k: int = 3,
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Run a full-text document search through ghostsearch over a subprocess boundary."""
    _validate_query_inputs(documents, query, top_k)
    cmd = _resolve_ghostsearch_command(ghostsearch_dir)
    payload = {"documents": documents, "query": query.strip(), "top_k": top_k}

    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GhostSearchAdapterError(f"ghostsearch execution failed (timeout): {exc}") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise GhostSearchAdapterError(f"ghostsearch execution failed: {detail}")

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GhostSearchAdapterError(f"Malformed JSON from ghostsearch: {exc}") from exc

    if not isinstance(parsed, dict) or not isinstance(parsed.get("hits"), list):
        raise GhostSearchAdapterError("Unexpected response shape from ghostsearch")
    return parsed


def _load_fixture(fixture_path: Path) -> Dict[str, Any]:
    if not fixture_path.is_file():
        raise FileNotFoundError(f"Fixture file not found: {fixture_path}")
    try:
        data = json.loads(fixture_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed fixture JSON in {fixture_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Fixture JSON must be an object")
    return data


def _shape_search_surface(
    search_result: Dict[str, Any],
    surface_id: str,
    title: str,
) -> Dict[str, Any]:
    hits = search_result.get("hits", [])
    top_score = float(hits[0]["score"]) if hits else 0.0
    confidence = max(0.0, min(1.0, top_score))
    return {
        "surface_id": surface_id,
        "component_type": "table",
        "title": title.strip(),
        "status": "ready" if hits else "empty",
        "confidence_score": confidence,
        "props": search_result,
    }


def build_verified_search_surface(
    fixture_path: Path,
    ghostsearch_dir: Optional[Path] = None,
    rubric_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Query ghostsearch with fixture docs and verify the rendered Generative UI result table."""
    fixture = _load_fixture(fixture_path)
    docs = fixture.get("documents", [])
    query = fixture.get("query", "")
    top_k = int(fixture.get("top_k", 3))
    search_result = run_ghostsearch_query(ghostsearch_dir, docs, query, top_k=top_k)

    surface_payload = _shape_search_surface(
        search_result,
        surface_id=str(fixture.get("surface_id", "ghostsearch-ops-results")),
        title=str(fixture.get("title", f"Search Results ({search_result['query']})")),
    )
    verification = verify_output(surface_payload, rubric_path=rubric_path)
    return {"surface": surface_payload, "verification": asdict(verification)}


def run_ghostsearch_benchmark(
    fixture_path: Path,
    ghostsearch_dir: Path,
    top_k: int = 3,
) -> Tuple[int, int, float, int]:
    """Measure UI envelope verification before/after and Recall@K across judged queries."""
    fixture = _load_fixture(fixture_path)
    docs = fixture.get("documents", [])
    judged = fixture.get("judged_queries", [])
    if not judged:
        raise ValueError("Fixture requires non-empty 'judged_queries'")

    raw_passed = 0
    verified_passed = 0
    hits_found = 0
    for idx, case in enumerate(judged):
        res = run_ghostsearch_query(ghostsearch_dir, docs, case["query"], top_k=top_k)
        if verify_output(res).passed:
            raw_passed += 1
        surface = _shape_search_surface(
            res,
            surface_id=f"bench-search-{idx}",
            title=f"Search Results ({case['query']})",
        )
        if verify_output(surface).passed:
            verified_passed += 1
        returned_ids = {h["id"] for h in res.get("hits", [])}
        if case["expected_doc_id"] in returned_ids:
            hits_found += 1

    recall_at_k = round(hits_found / len(judged), 4)
    return raw_passed, verified_passed, recall_at_k, len(judged)
