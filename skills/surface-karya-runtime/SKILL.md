# Surface Karya Runtime Skill

Use this skill whenever an AI coding agent (Claude Code, Codex, or Cursor) needs to validate generative UI payloads against `rubric.json`, preview or apply bounded mechanical envelope repairs, evaluate service availability probes, or check reproducible task environment pins without manually reading the repository documentation.

## Steps

1. Inspect the active verification rubric and thresholds before processing payloads:
   `python3 -m surface_karya.cli inspect-rubric`
   Good result: exits `0` and prints JSON containing `threshold` (80) and all weighted `checks`.

2. Score an incoming generative UI surface payload without modifying any files:
   `python3 -m surface_karya.cli verify skills/surface-karya-runtime/fixtures/broken_surface.json`
   Good result: prints JSON with numeric `score`, `threshold`, `passed` boolean, and failing check details (`0` if passing, `1` if below threshold).

3. Run a non-destructive repair preview to inspect mechanical fixes and unresolved semantic issues:
   `python3 -m surface_karya.cli repair skills/surface-karya-runtime/fixtures/broken_surface.json --dry-run`
   Good result: prints `final_score`, `repaired_fields`, `unresolved_issues`, and `repaired_output` without creating or altering any files on disk.

4. Stop for explicit human approval before writing any repaired payload or audit ledger file, especially if `unresolved_issues` is non-empty, then apply with `--approve`:
   `python3 -m surface_karya.cli repair skills/surface-karya-runtime/fixtures/broken_surface.json --approve --out /tmp/repaired_surface.json --ledger /tmp/repair_ledger.jsonl`
   Good result: exits `0`, writes the validated payload to `--out`, appends one JSONL round record to `--ledger`, and omits `--approve` fails safely.

5. Evaluate endpoint latency percentiles and SLA compliance from probe telemetry:
   `python3 -m surface_karya.cli probe-check skills/surface-karya-runtime/fixtures/probes.json`
   Good result: exits `0` and prints `availability_percentage`, `p50_latency_ms`, `p95_latency_ms`, `p99_latency_ms`, and `active_incident` (`null` when healthy).

6. Validate pinned task runtime versions and deterministic environment hashes:
   `python3 -m surface_karya.cli check-task skills/surface-karya-runtime/fixtures/task_spec.json`
   Good result: exits `0` and prints deterministic `environment_hash` and `passed: true`.

7. Validate an agent-emitted data-lineage graph, list what a change would break, and render it:
   `python3 -m surface_karya.cli lineage-check skills/surface-karya-runtime/fixtures/lineage_graph.json --impact snowflake.raw.orders --mermaid`
   Good result: exits `0` and prints `passed: true`, `layers`, `downstream_impact`, a `chart` `surface` with `ui_score` 100, and `mermaid` text; a cyclic or dangling graph exits `1` with coded `issues` and is never rendered.
