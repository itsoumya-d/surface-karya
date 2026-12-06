Together, `surface-karya` and `document-control-api` execute controlled clause retrieval through `document-control-api`'s public `POST /retrieval/search` HTTP/CLI interface (`integrations/document-control-api/`) and verify the rendered Generative UI table (`12/12` rubric-verified surfaces vs `0/12` raw payloads; `Recall@3 = 1.0000`).

Run: `python integrations/document-control-api/run_example.py --api-url http://127.0.0.1:8000 --api-key <key>` (or `pytest -v tests/test_document_control_api_integration.py`).
