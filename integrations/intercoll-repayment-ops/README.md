# intercoll-repayment-ops Integration

Together, `surface-karya` and `intercoll-repayment-ops` gate repayment-plan approval UI cards against `intercoll-repayment-ops`'s public country rule packs (`packs/<country>/rules.json`) for affordability caps, contact-hour windows, and dispute/breathing-space human holds before emitting verified cards.

Run end to end with fixtures:

```bash
python3 integrations/intercoll-repayment-ops/run_example.py --ops-dir /path/to/intercoll-repayment-ops
```

Measured on `fixtures/repayment_cases.json` (`10` India `packs/in/rules.json` cases):
- Before: `4 / 10` matched with allow-all UI card emission.
- After: `10 / 10` matched (`approve: 4, block_affordability: 1, block_contact_hours: 2, escalate_human: 1, hold_compliance: 2`), `100 / 100` card score via `surface_karya.verify_output`, `6 / 6` integration tests passing (`pytest -v tests/test_intercoll_repayment_ops_integration.py`).

Limits: reads public `packs/<country>/rules.json` snapshots offline without calling a running .NET API server or live database.
