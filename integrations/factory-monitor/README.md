# factory-monitor Integration

Together, `surface-karya` and `factory-monitor` submit operator count corrections through `factory-monitor`'s public REST endpoints (`POST /api/v1/audit/corrections` and `/commit`), pause large deltas (`|actual - reported| > 100`) for double confirmation, and emit a rubric-verified Generative UI summary card.

Run end to end with fixtures (or pass `--base-url http://localhost:8080` for a live `factory-monitor` server):

```bash
python3 integrations/factory-monitor/run_example.py
```

Measured on `fixtures/audit_corrections.json` (`6` cases): `0 / 6` baseline (no adapter) -> `6 / 6` expected decisions matched (`4` committed, `1` awaiting_confirmation, `1` rejected), `100 / 100` `verify_output` card score, `6 / 6` pytest tests passing.

Limits: the bundled example uses an in-process stdlib HTTP server matching the `CorrectionSubmit` wire contract when `--base-url` is omitted; live TimescaleDB persistence and WebSocket streaming run inside `factory-monitor`.
