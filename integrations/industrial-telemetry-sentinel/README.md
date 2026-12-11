# surface-karya + industrial-telemetry-sentinel

Together, `surface-karya` and `industrial-telemetry-sentinel` ingest streaming sensor telemetry through `telemetry_sentinel.cli optimize`, track exact row conservation (`rows_in = rows_out + rows_rejected` -> `12 = 10 + 2` in `0.063 ms`), and verify the resulting Generative UI operations card via `verify_output` (`score=100/100`, `6/6` tests passing in `0.07s`).

Run: `python3 integrations/industrial-telemetry-sentinel/run_example.py --sentinel-dir ../industrial-telemetry-sentinel` (and `pytest -v tests/test_industrial_telemetry_sentinel_integration.py`).

Limits: invokes the sibling `telemetry_sentinel.cli` subprocess on JSON fixture feeds rather than connecting to a live MQTT/OPC-UA broker.
