# Integration with llm-control-plane

Runs an LLM gateway output envelope through `llm-control-plane`'s public CLI (`verify` and dry-run `repair`) and verifies the resulting `surface-karya` `card` UI envelope (`verify_output`).

Run: `python integrations/llm-control-plane/run_example.py --control-plane-dir ../llm-control-plane`

Limits: requires a local `llm-control-plane` checkout or installed package; calls dry-run repair only (never writes `--apply` changes to disk).
