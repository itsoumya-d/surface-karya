"""Versioned prompt rendering, token-bounded RAG context assembly, and variant experimentation."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Callable, Mapping, Sequence


class PromptOrchestrationError(ValueError):
    """Raised when prompt templates, context budgets, variables, or executors fail validation."""


@dataclass(frozen=True)
class ContextChunk:
    """Single retrieved context document with relevance score and token estimate."""

    doc_id: str
    text: str
    relevance_score: float
    token_estimate: int


@dataclass(frozen=True)
class PromptTemplate:
    """Versioned prompt template with explicit required placeholder names."""

    template_id: str
    version: str
    template: str
    required_vars: tuple[str, ...] = ()

    def validate(self) -> None:
        if not self.template_id.strip() or not self.version.strip() or not self.template.strip():
            raise PromptOrchestrationError("template_id, version, and template must be non-empty strings")


@dataclass(frozen=True)
class RenderedPrompt:
    """Compiled prompt text with deterministic RAG inclusion metadata."""

    template_id: str
    version: str
    text: str
    included_doc_ids: tuple[str, ...]
    dropped_doc_ids: tuple[str, ...]
    used_context_tokens: int


@dataclass(frozen=True)
class EvalSample:
    """Single fixed evaluation case for comparing prompt/RAG configurations."""

    sample_id: str
    variables: Mapping[str, str]
    chunks: tuple[ContextChunk, ...]
    expected_terms: tuple[str, ...]
    required_citations: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExperimentVariantResult:
    """Measured variant evaluation outcome with SHA-256 audit digest."""

    variant_name: str
    total_cases: int
    passed_cases: int
    pass_rate: float
    audit_digest: str


def assemble_rag_context(
    chunks: Sequence[ContextChunk],
    max_tokens: int,
    min_relevance: float = 0.5,
) -> tuple[str, tuple[str, ...], tuple[str, ...], int]:
    """Deduplicate, relevance-filter, and deterministically pack RAG chunks into max_tokens."""
    if max_tokens <= 0:
        raise PromptOrchestrationError("max_tokens must be greater than 0")
    if not (0.0 <= min_relevance <= 1.0):
        raise PromptOrchestrationError("min_relevance must be in [0.0, 1.0]")

    best_by_id: dict[str, ContextChunk] = {}
    for ch in chunks:
        if not ch.doc_id.strip() or not ch.text.strip():
            raise PromptOrchestrationError("chunk doc_id and text must be non-empty")
        if not (0.0 <= ch.relevance_score <= 1.0):
            raise PromptOrchestrationError(f"chunk '{ch.doc_id}' relevance_score must be in [0.0, 1.0]")
        if ch.token_estimate <= 0:
            raise PromptOrchestrationError(f"chunk '{ch.doc_id}' token_estimate must be > 0")
        prev = best_by_id.get(ch.doc_id)
        if prev is None or ch.relevance_score > prev.relevance_score:
            best_by_id[ch.doc_id] = ch

    ranked = sorted(best_by_id.values(), key=lambda c: (-c.relevance_score, c.doc_id))
    included: list[ContextChunk] = []
    dropped_ids: list[str] = []
    used = 0
    for ch in ranked:
        if ch.relevance_score < min_relevance or used + ch.token_estimate > max_tokens:
            dropped_ids.append(ch.doc_id)
            continue
        included.append(ch)
        used += ch.token_estimate

    formatted = "\n".join(f"[{c.doc_id}] {c.text.strip()}" for c in included)
    return formatted, tuple(c.doc_id for c in included), tuple(dropped_ids), used


def render_versioned_prompt(
    template: PromptTemplate,
    variables: Mapping[str, str],
    chunks: Sequence[ContextChunk] = (),
    max_context_tokens: int = 1024,
    min_relevance: float = 0.5,
) -> RenderedPrompt:
    """Validate variables, pack RAG context, and substitute placeholders cleanly."""
    template.validate()
    subs: dict[str, str] = {}
    for key in template.required_vars:
        val = variables.get(key)
        if not isinstance(val, str) or not val.strip():
            raise PromptOrchestrationError(f"missing or empty required prompt variable: '{key}'")
        subs[key] = val.strip()

    ctx_text, included, dropped, used = assemble_rag_context(chunks, max_context_tokens, min_relevance)
    subs["context"] = ctx_text

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in subs:
            raise PromptOrchestrationError(f"unbound template placeholder: '{{{name}}}'")
        return subs[name]

    rendered_text = re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", _replace, template.template)
    return RenderedPrompt(template.template_id, template.version, rendered_text, included, dropped, used)


def evaluate_prompt_variants(
    variants: Mapping[str, PromptTemplate],
    samples: Sequence[EvalSample],
    executor: Callable[[RenderedPrompt, EvalSample], str],
    max_context_tokens: int = 1024,
    min_relevance: float = 0.5,
) -> tuple[ExperimentVariantResult, ...]:
    """Benchmark prompt variants against fixed samples and rank by deterministic pass rate."""
    if not variants or not samples or not callable(executor):
        raise PromptOrchestrationError("variants, samples, and callable executor are required")

    outcomes: list[ExperimentVariantResult] = []
    for name, tpl in variants.items():
        if not name.strip():
            raise PromptOrchestrationError("variant name must be non-empty")
        passed = 0
        trace: list[dict[str, object]] = []
        for sample in samples:
            prompt = render_versioned_prompt(tpl, sample.variables, sample.chunks, max_context_tokens, min_relevance)
            try:
                raw_output = executor(prompt, sample)
            except Exception as exc:
                raise PromptOrchestrationError(f"executor failed on '{sample.sample_id}': {exc}") from exc
            if not isinstance(raw_output, str) or not raw_output.strip():
                ok = False
            else:
                low = raw_output.lower()
                terms_ok = all(t.lower() in low for t in sample.expected_terms)
                cites_ok = all(f"[{cid}]" in raw_output and cid in prompt.included_doc_ids for cid in sample.required_citations)
                ok = terms_ok and cites_ok
            passed += int(ok)
            trace.append({"sample_id": sample.sample_id, "passed": ok, "tokens": prompt.used_context_tokens})
        digest = hashlib.sha256(json.dumps({"variant": name, "trace": trace}, sort_keys=True).encode()).hexdigest()
        outcomes.append(ExperimentVariantResult(name, len(samples), passed, round(passed / len(samples), 4), digest))

    return tuple(sorted(outcomes, key=lambda r: (-r.pass_rate, r.variant_name)))
