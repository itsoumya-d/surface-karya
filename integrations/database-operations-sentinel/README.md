# database-operations-sentinel Integration

Together, `surface-karya` and `database-operations-sentinel` validate jurisdictional database compliance (`gb`, `de`) and replication-lag failover gates over subprocess public API before verifying Generative UI governance cards.

Run end to end with fixtures:

```bash
python3 integrations/database-operations-sentinel/run_example.py --sentinel-dir /path/to/database-operations-sentinel
```

Measured on `fixtures/sentinel_cases.json` (`10` UK compliance + lag boundary cases):
- Before: `4 / 10` (`0.4000`) recall with naive allow-all UI card emission.
- After: `10 / 10` (`1.0000`) matched governance decisions (`compliant: 4, blocked: 6`), `100 / 100` verified card score, `6 / 6` integration tests passing (`pytest -v tests/test_database_operations_sentinel_integration.py`).

Limits: executes `sentinel` over JSON stdin/stdout against synthetic fixtures in-process without connecting to live PostgreSQL/SQL Server clusters.
