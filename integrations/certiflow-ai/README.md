# CertiFlow AI Governance Bridge

Together, `surface-karya` and [`certiflow-ai`](https://github.com/itsoumya-d/certiflow-ai) score generative UI payloads (`verify_output`) while gating agent actions on `certiflow-ai`'s public REST endpoints (`GET /api/health`, `POST /api/verify`, and `GET /api/export`).

Run: `python3 integrations/certiflow-ai/run_example.py --eval` (or pass `--base-url http://127.0.0.1:3000` against a running instance, and `pytest -v tests/test_certiflow_ai_integration.py`).

Limits: offline evaluation uses deterministic JSON fixtures served over a local HTTP contract stub when `--base-url` is omitted, without calling live Gemini keys or cloud databases.
