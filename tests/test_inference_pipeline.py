"""Tests for model training and inference pipelines (quantization, distillation, acceleration)."""
import math
import pytest

from surface_karya.inference_pipeline import (
    DistillationConfig,
    ModelPipelineEngine,
    ModelPrecisionProfile,
    QuantizationType,
)


def test_normal_quantization_and_dequantization_roundtrip():
    """The normal case: quantizing float weights to INT8 and dequantizing preserves structure."""
    engine = ModelPipelineEngine()
    original_weights = [-0.85, -0.4, 0.0, 0.25, 0.75, 1.2]
    q_weights, scale, zero_point = engine.quantize_weights(
        original_weights, QuantizationType.INT8
    )

    assert len(q_weights) == len(original_weights)
    assert scale > 0.0
    for q in q_weights:
        assert -128 <= q <= 127

    reconstructed = engine.dequantize_weights(q_weights, scale, zero_point)
    for orig, rec in zip(original_weights, reconstructed):
        assert math.isclose(orig, rec, abs_tol=scale)


def test_empty_input_weights_and_logits():
    """Empty input: passing empty lists to quantization or loss calculation raises ValueError."""
    engine = ModelPipelineEngine()
    with pytest.raises(ValueError, match="Weights list cannot be empty"):
        engine.quantize_weights([], QuantizationType.INT8)

    cfg = DistillationConfig(teacher_model="t-1", student_model="s-1")
    with pytest.raises(ValueError, match="Logits cannot be empty"):
        engine.calibrate_distillation_loss([], [], cfg)


def test_malformed_input_mismatched_dimensions_and_alpha():
    """Malformed input: mismatched logit lengths or invalid alpha raises ValueError."""
    engine = ModelPipelineEngine()
    cfg = DistillationConfig(
        teacher_model="t-1", student_model="s-1", temperature=2.0, alpha_distill=0.5
    )
    with pytest.raises(ValueError, match="Logit length mismatch"):
        engine.calibrate_distillation_loss([1.0, 2.0], [1.0], cfg)

    with pytest.raises(ValueError, match="Alpha distillation weight must be in"):
        DistillationConfig(teacher_model="t", student_model="s", alpha_distill=1.5)


def test_boundary_values_and_batch_limits():
    """Boundary values: constant weights (zero variance) and batch size boundaries."""
    engine = ModelPipelineEngine(max_batch_size=32)
    # Constant weights where min == max
    const_weights = [0.5, 0.5, 0.5]
    q_w, scale, zero_point = engine.quantize_weights(
        const_weights, QuantizationType.INT8
    )
    assert len(q_w) == 3
    assert scale == 1.0
    assert zero_point == 0

    profile = ModelPrecisionProfile(
        model_name="small-domain-lm",
        parameter_count=500_000_000,
        precision=QuantizationType.INT8,
    )
    # Valid min batch
    res_min = engine.benchmark_inference(
        profile, prompt_tokens=10, max_generation_tokens=20, batch_size=1
    )
    assert res_min.batch_size == 1

    # Invalid max batch
    with pytest.raises(ValueError, match="Batch size 33 outside valid range"):
        engine.benchmark_inference(
            profile, prompt_tokens=10, max_generation_tokens=20, batch_size=33
        )


def test_dependency_failure_invalid_scales_and_temperatures():
    """Failing dependencies: zero/negative temperature or scale fails with explicit error."""
    engine = ModelPipelineEngine()
    with pytest.raises(ValueError, match="Temperature must be strictly positive"):
        DistillationConfig(teacher_model="t", student_model="s", temperature=0.0)

    with pytest.raises(ValueError, match="Temperature must be strictly positive"):
        DistillationConfig(teacher_model="t", student_model="s", temperature=-1.5)

    with pytest.raises(ValueError, match="Scale must be positive"):
        engine.dequantize_weights([10, 20], scale=0.0, zero_point=0)


def test_invariant_property_memory_savings_monotonicity():
    """Property that must always hold: memory savings increase monotonically as bit width decreases."""
    param_count = 1_000_000_000
    p_fp16 = ModelPrecisionProfile("m", param_count, QuantizationType.FP16)
    p_int8 = ModelPrecisionProfile("m", param_count, QuantizationType.INT8)
    p_int4 = ModelPrecisionProfile("m", param_count, QuantizationType.INT4)

    assert p_fp16.estimated_memory_mb > p_int8.estimated_memory_mb
    assert p_int8.estimated_memory_mb > p_int4.estimated_memory_mb

    engine = ModelPipelineEngine()
    res_fp16 = engine.benchmark_inference(p_fp16, 50, 50)
    res_int8 = engine.benchmark_inference(p_int8, 50, 50)
    res_int4 = engine.benchmark_inference(p_int4, 50, 50)

    assert res_int4.memory_saved_percent > res_int8.memory_saved_percent
    assert res_int8.memory_saved_percent > res_fp16.memory_saved_percent


def test_distillation_kl_divergence_non_negativity():
    """KL divergence loss is non-negative and is zero for identical logit distributions."""
    engine = ModelPipelineEngine()
    cfg = DistillationConfig(
        teacher_model="teacher", student_model="student", temperature=2.0
    )

    identical_logits = [2.0, 1.0, 0.5, -0.5]
    zero_loss = engine.calibrate_distillation_loss(
        identical_logits, identical_logits, cfg
    )
    assert math.isclose(zero_loss, 0.0, abs_tol=1e-5)

    different_logits = [0.1, 0.2, 0.3, 0.4]
    diff_loss = engine.calibrate_distillation_loss(
        identical_logits, different_logits, cfg
    )
    assert diff_loss > 0.0


def test_inference_benchmarking_throughput_and_acceleration():
    """Benchmarking reports positive throughput and acceleration flag."""
    engine = ModelPipelineEngine()
    profile = ModelPrecisionProfile(
        model_name="edge-model-v1",
        parameter_count=7_000_000_000,
        precision=QuantizationType.INT4,
    )
    engine.register_profile(profile)
    assert engine.get_profile("edge-model-v1") is profile

    res = engine.benchmark_inference(
        profile, prompt_tokens=128, max_generation_tokens=256, batch_size=4
    )
    assert res.accelerated is True
    assert res.throughput_tokens_per_sec > 0.0
    assert res.memory_saved_percent > 80.0
