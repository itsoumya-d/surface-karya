# `surface-karya` + `risk-stream-eval`

Connects `surface-karya`'s UI envelope verification (`verify_output`) to `risk-stream-eval`'s public `scripts/skill_cli.mjs` (`inspect` and dry-run `repair`) over Node subprocess (zero copied code).

Run end to end:

```bash
python3 integrations/risk-stream-eval/run_example.py --risk-stream-dir ../risk-stream-eval
pytest -v tests/test_risk_stream_eval_integration.py
```

Limits: when `--risk-stream-dir` is omitted in offline tests, the adapter evaluates the recorded JSON fixture output matching `scripts/skill_cli.mjs` instead of spawning an external Node checkout.
