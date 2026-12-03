Together, `surface-karya` and `k8s-runtime-admission-guard` validate Kubernetes deployment manifests against Pod Security Standards and DLP rules over a subprocess CLI boundary before rendering verified Generative UI status cards. Neither copies the other's runtime code; policy enforcement stays in `admission_guard` while envelope scoring stays in `verify_repair`.

Run: `python integrations/k8s-runtime-admission-guard/run_example.py --guard-dir /path/to/k8s-runtime-admission-guard` (or `pytest tests/test_k8s_admission_integration.py`).
