Together, `surface-karya` and `ghostsearch` query indexed operational documents over a subprocess boundary (`dist/index.mjs` or `bin/ghostsearch_cli.py`) and render rubric-verified Generative UI result tables (`Recall@3 = 1.0000`, `12/12` verified UI cards vs `0/12` raw search payloads).

Run: `python integrations/ghostsearch/run_example.py --ghostsearch-dir /path/to/ghostsearch` (or `pytest -v tests/test_ghostsearch_integration.py`).
