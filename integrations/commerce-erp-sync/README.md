Together, `surface-karya` and `commerce-erp-sync` gate order automation by syncing catalogs, placing idempotent integer-cent orders, reconciling ERP stock (`GET /health`, `POST /products/sync`, `POST /orders`, `POST /reconcile`), and verifying human-approval UI cards via `verify_output`.
Run from this repo: `python3 integrations/commerce-erp-sync/run_example.py --commerce-url http://127.0.0.1:8000`
Measured before -> after on `order_cases.json`: UI-only `1 / 3` -> combined **`3 / 3` cases matched (`6 / 6` pytest tests passing)**.
