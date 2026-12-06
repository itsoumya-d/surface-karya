"""HTTP and CLI boundary adapter connecting surface-karya to document-control-api."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

from surface_karya.verify_repair import verify_output


class DocumentControlAdapterError(RuntimeError):
    """Raised when document-control-api cannot be reached, invoked, or parsed."""


_NODE_FASTIFY_INJECT_BRIDGE = r"""
import fs from "node:fs";
import { pathToFileURL } from "node:url";

const appEntry = process.argv[1];
const dbEntry = process.argv[2];
const apiKey = process.argv[3] || "local-dev-key";
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const [{ buildApp }, dbMod] = await Promise.all([
  import(pathToFileURL(appEntry).href),
  import(pathToFileURL(dbEntry).href),
]);
const app = buildApp(dbMod.memoryDatabase ? dbMod.memoryDatabase() : {}, apiKey);
const res = await app.inject({
  method: "POST",
  url: "/retrieval/search",
  headers: { "x-api-key": apiKey, "content-type": "application/json" },
  payload: input,
});
if (res.statusCode !== 200) {
  console.error("HTTP", res.statusCode, res.body);
  process.exit(2);
}
console.log(res.body);
"""


def _validate_search_inputs(documents: List[Dict[str, Any]], query: str, top_k: int) -> None:
    if not isinstance(documents, list) or not documents:
        raise ValueError("document-control-api search requires a non-empty 'documents' list")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("document-control-api search requires a non-empty 'query' string")
    if not isinstance(top_k, int) or top_k < 1:
        raise ValueError("document-control-api search 'top_k' must be a positive integer")


def _parse_search_response(raw_text: str) -> Dict[str, Any]:
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise DocumentControlAdapterError(f"Malformed JSON from document-control-api: {exc}") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("hits"), list):
        raise DocumentControlAdapterError("Unexpected response shape from document-control-api (missing 'hits')")
    return parsed


def _query_via_http(
    base_url: str,
    api_key: Optional[str],
    payload: Dict[str, Any],
    timeout_seconds: float,
) -> Dict[str, Any]:
    endpoint = base_url.rstrip("/") + "/retrieval/search"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["x-api-key"] = api_key
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout_seconds) as resp:
            return _parse_search_response(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise DocumentControlAdapterError(f"document-control-api HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise DocumentControlAdapterError(f"document-control-api HTTP request failed: {exc}") from exc


def _resolve_doc_api_command(doc_api_dir: Path, api_key: Optional[str]) -> List[str]:
    if not doc_api_dir.is_dir():
        raise DocumentControlAdapterError(f"document-control-api checkout not found: {doc_api_dir}")
    cli_script = doc_api_dir / "bin" / "doc_control_cli.py"
    if cli_script.is_file():
        return [sys.executable, str(cli_script)]

    dist_app = doc_api_dir / "dist" / "app.js"
    dist_db = doc_api_dir / "dist" / "db.js"
    if dist_app.is_file() and dist_db.is_file():
        node_bin = shutil.which("node")
        if not node_bin:
            raise DocumentControlAdapterError("node binary not found on PATH for dist/app.js invocation")
        return [node_bin, "--input-type=module", "-e", _NODE_FASTIFY_INJECT_BRIDGE, str(dist_app), str(dist_db), api_key or "local-dev-key"]

    raise DocumentControlAdapterError(
        f"No public document-control-api entrypoint (dist/app.js or bin/doc_control_cli.py) found in {doc_api_dir}"
    )


def _query_via_subprocess(
    doc_api_dir: Path,
    api_key: Optional[str],
    payload: Dict[str, Any],
    timeout_seconds: float,
) -> Dict[str, Any]:
    cmd = _resolve_doc_api_command(doc_api_dir, api_key)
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
        raise DocumentControlAdapterError(f"document-control-api execution failed (timeout): {exc}") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise DocumentControlAdapterError(f"document-control-api execution failed: {detail}")
    return _parse_search_response(proc.stdout)


def query_document_control_search(
    documents: List[Dict[str, Any]],
    query: str,
    api_url: Optional[str] = None,
    api_key: Optional[str] = None,
    doc_api_dir: Optional[Path] = None,
    top_k: int = 3,
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Query document-control-api POST /retrieval/search via HTTP or public checkout boundary."""
    _validate_search_inputs(documents, query, top_k)
    resolved_url = (api_url or os.environ.get("DOCUMENT_CONTROL_API_URL", "")).strip()
    resolved_key = api_key if api_key is not None else os.environ.get("DOCUMENT_CONTROL_API_KEY", "").strip()
    resolved_dir = doc_api_dir
    if resolved_dir is None:
        env_dir = os.environ.get("DOCUMENT_CONTROL_API_DIR", "").strip()
        if env_dir:
            resolved_dir = Path(env_dir)

    payload = {"documents": documents, "query": query.strip(), "topK": top_k}
    if resolved_url:
        return _query_via_http(resolved_url, resolved_key, payload, timeout_seconds)
    if resolved_dir is not None:
        return _query_via_subprocess(resolved_dir, resolved_key, payload, timeout_seconds)
    raise DocumentControlAdapterError(
        "No document-control-api endpoint or checkout configured (--api-url or --doc-api-dir)"
    )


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


def _shape_document_surface(
    search_result: Dict[str, Any],
    query: str,
    surface_id: str,
    title: str,
) -> Dict[str, Any]:
    hits = search_result.get("hits", [])
    top_score = float(hits[0]["hybridScore"]) if hits else 0.0
    confidence = max(0.0, min(1.0, top_score))
    return {
        "surface_id": surface_id,
        "component_type": "table",
        "title": title.strip(),
        "status": "ready" if hits else "empty",
        "confidence_score": confidence,
        "props": {"query": query, "returned": len(hits), "hits": hits},
    }


def build_verified_document_surface(
    fixture_path: Path,
    api_url: Optional[str] = None,
    api_key: Optional[str] = None,
    doc_api_dir: Optional[Path] = None,
    rubric_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Query document-control-api with fixture docs and verify the rendered Generative UI table."""
    fixture = _load_fixture(fixture_path)
    docs = fixture.get("documents", [])
    query = str(fixture.get("query", ""))
    top_k = int(fixture.get("top_k", 3))
    search_result = query_document_control_search(
        docs,
        query,
        api_url=api_url,
        api_key=api_key,
        doc_api_dir=doc_api_dir,
        top_k=top_k,
    )
    surface_payload = _shape_document_surface(
        search_result,
        query=query,
        surface_id=str(fixture.get("surface_id", "document-control-retrieval-results")),
        title=str(fixture.get("title", f"Document Control Search ({query})")),
    )
    verification = verify_output(surface_payload, rubric_path=rubric_path)
    return {"surface": surface_payload, "verification": asdict(verification)}


def run_document_control_benchmark(
    fixture_path: Path,
    api_url: Optional[str] = None,
    api_key: Optional[str] = None,
    doc_api_dir: Optional[Path] = None,
    top_k: int = 3,
) -> Tuple[int, int, float, int]:
    """Measure raw API payload vs surface-karya rubric pass rate and Recall@K across judged queries."""
    fixture = _load_fixture(fixture_path)
    docs = fixture.get("documents", [])
    judged = fixture.get("judged_queries", [])
    if not judged:
        raise ValueError("Fixture requires non-empty 'judged_queries'")

    raw_passed = 0
    verified_passed = 0
    hits_found = 0
    for idx, case in enumerate(judged):
        res = query_document_control_search(
            docs,
            case["query"],
            api_url=api_url,
            api_key=api_key,
            doc_api_dir=doc_api_dir,
            top_k=top_k,
        )
        if verify_output(res).passed:
            raw_passed += 1
        surface = _shape_document_surface(
            res,
            query=case["query"],
            surface_id=f"bench-doc-control-{idx}",
            title=f"Document Control Search ({case['query']})",
        )
        if verify_output(surface).passed:
            verified_passed += 1
        returned_ids = {h.get("docId") for h in res.get("hits", [])}
        if case["expected_doc_id"] in returned_ids:
            hits_found += 1

    recall_at_k = round(hits_found / len(judged), 4)
    return raw_passed, verified_passed, recall_at_k, len(judged)
