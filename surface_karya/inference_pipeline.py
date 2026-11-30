"""Model training and inference pipeline with quantization and distillation calibration."""
from dataclasses import dataclass
from enum import Enum
import math
from typing import Dict, List, Optional, Tuple


class QuantizationType(str, Enum):
    FP16 = "fp16"
    INT8 = "int8"
    INT4 = "int4"
    DYNAMIC = "dynamic"


@dataclass
class ModelPrecisionProfile:
    model_name: str
    parameter_count: int
    precision: QuantizationType
    quantization_scale: float = 1.0
    zero_point: int = 0
    estimated_memory_mb: float = 0.0
    acceleration_factor: float = 1.0

    def __post_init__(self) -> None:
        if not self.model_name or not self.model_name.strip():
            raise ValueError("Model name cannot be empty")
        if self.parameter_count <= 0:
            raise ValueError(f"Parameter count must be positive, got {self.parameter_count}")
        if self.quantization_scale <= 0:
            raise ValueError(f"Quantization scale must be positive, got {self.quantization_scale}")

        # Compute memory based on bit-width per parameter
        bits_per_param = {
            QuantizationType.FP16: 16,
            QuantizationType.INT8: 8,
            QuantizationType.INT4: 4,
            QuantizationType.DYNAMIC: 8,
        }[self.precision]
        bytes_total = (self.parameter_count * bits_per_param) / 8.0
        self.estimated_memory_mb = bytes_total / (1024.0 * 1024.0)

        # Acceleration speedup multiplier relative to FP32 baseline
        self.acceleration_factor = {
            QuantizationType.FP16: 1.8,
            QuantizationType.INT8: 3.2,
            QuantizationType.INT4: 5.4,
            QuantizationType.DYNAMIC: 2.5,
        }[self.precision]


@dataclass
class DistillationConfig:
    teacher_model: str
    student_model: str
    temperature: float = 2.0
    alpha_distill: float = 0.5

    def __post_init__(self) -> None:
        if not self.teacher_model or not self.teacher_model.strip():
            raise ValueError("Teacher model identifier cannot be empty")
        if not self.student_model or not self.student_model.strip():
            raise ValueError("Student model identifier cannot be empty")
        if self.temperature <= 0:
            raise ValueError(f"Temperature must be strictly positive, got {self.temperature}")
        if not (0.0 <= self.alpha_distill <= 1.0):
            raise ValueError(
                f"Alpha distillation weight must be in [0, 1], got {self.alpha_distill}"
            )


@dataclass
class InferenceBatchResult:
    batch_size: int
    input_tokens: int
    output_tokens: int
    latency_ms: float
    throughput_tokens_per_sec: float
    memory_saved_percent: float
    accelerated: bool


class ModelPipelineEngine:
    """Pipelines for model quantization, distillation evaluation, and inference benchmarking."""

    def __init__(self, target_device: str = "cpu", max_batch_size: int = 64) -> None:
        if max_batch_size <= 0:
            raise ValueError(f"Max batch size must be positive, got {max_batch_size}")
        self.target_device = target_device
        self.max_batch_size = max_batch_size
        self._profiles: Dict[str, ModelPrecisionProfile] = {}

    def register_profile(self, profile: ModelPrecisionProfile) -> None:
        self._profiles[profile.model_name] = profile

    def get_profile(self, model_name: str) -> Optional[ModelPrecisionProfile]:
        return self._profiles.get(model_name)

    def quantize_weights(
        self, weights: List[float], quant_type: QuantizationType
    ) -> Tuple[List[int], float, int]:
        """Quantize floating point weights to integer representations with scaling."""
        if not weights:
            raise ValueError("Weights list cannot be empty for quantization")

        qmin, qmax = {
            QuantizationType.FP16: (-32768, 32767),
            QuantizationType.INT8: (-128, 127),
            QuantizationType.INT4: (-8, 7),
            QuantizationType.DYNAMIC: (-128, 127),
        }[quant_type]

        w_min = min(weights)
        w_max = max(weights)

        if math.isclose(w_min, w_max, abs_tol=1e-9):
            scale = 1.0
            zero_point = 0
            q_weights = [0 for _ in weights]
            return q_weights, scale, zero_point

        scale = (w_max - w_min) / float(qmax - qmin)
        zero_point = int(round(-w_min / scale + qmin))
        zero_point = max(qmin, min(qmax, zero_point))

        q_weights = []
        for w in weights:
            val = int(round(w / scale)) + zero_point
            clamped = max(qmin, min(qmax, val))
            q_weights.append(clamped)

        return q_weights, scale, zero_point

    def dequantize_weights(
        self, q_weights: List[int], scale: float, zero_point: int
    ) -> List[float]:
        """Reconstruct float weights from quantized integers."""
        if scale <= 0:
            raise ValueError(f"Scale must be positive, got {scale}")
        return [(q - zero_point) * scale for q in q_weights]

    def calibrate_distillation_loss(
        self,
        teacher_logits: List[float],
        student_logits: List[float],
        config: DistillationConfig,
    ) -> float:
        """Calculate soft target KL-divergence distillation loss with temperature scaling."""
        if len(teacher_logits) != len(student_logits):
            raise ValueError(
                f"Logit length mismatch: teacher={len(teacher_logits)}, "
                f"student={len(student_logits)}"
            )
        if not teacher_logits:
            raise ValueError("Logits cannot be empty")

        t = config.temperature

        # Softmax with temperature
        t_scaled = [l_i / t for l_i in teacher_logits]
        s_scaled = [l_i / t for l_i in student_logits]

        max_t = max(t_scaled)
        max_s = max(s_scaled)

        exp_t = [math.exp(x - max_t) for x in t_scaled]
        exp_s = [math.exp(x - max_s) for x in s_scaled]

        sum_t = sum(exp_t)
        sum_s = sum(exp_s)

        p_teacher = [e / sum_t for e in exp_t]
        q_student = [e / sum_s for e in exp_s]

        # KL divergence: sum(p * log(p / q))
        kl_div = 0.0
        for p, q in zip(p_teacher, q_student):
            if p > 1e-12:
                q_safe = max(q, 1e-12)
                kl_div += p * math.log(p / q_safe)

        # Scale by T^2 as per standard Hinton distillation
        scaled_loss = kl_div * (t * t)
        return round(scaled_loss, 6)

    def benchmark_inference(
        self,
        profile: ModelPrecisionProfile,
        prompt_tokens: int,
        max_generation_tokens: int,
        batch_size: int = 1,
    ) -> InferenceBatchResult:
        """Simulate and benchmark pipeline throughput, memory footprint, and latency."""
        if prompt_tokens <= 0:
            raise ValueError(f"Prompt tokens must be positive, got {prompt_tokens}")
        if max_generation_tokens <= 0:
            raise ValueError(
                f"Generation tokens must be positive, got {max_generation_tokens}"
            )
        if batch_size <= 0 or batch_size > self.max_batch_size:
            raise ValueError(
                f"Batch size {batch_size} outside valid range [1, {self.max_batch_size}]"
            )

        total_tokens = prompt_tokens + max_generation_tokens
        # Baseline latency in ms per token for float32 (arbitrary reference 15ms/tok for 1B params)
        param_scale = profile.parameter_count / 1_000_000_000.0
        base_ms_per_tok = max(1.0, 15.0 * param_scale)
        accelerated_ms_per_tok = base_ms_per_tok / profile.acceleration_factor

        total_batch_tokens = total_tokens * batch_size
        latency_ms = (accelerated_ms_per_tok * total_tokens) * (1.0 + (batch_size - 1) * 0.15)
        throughput = (
            (total_batch_tokens / (latency_ms / 1000.0)) if latency_ms > 0 else 0.0
        )

        # Memory savings relative to 32-bit float
        baseline_bytes = (profile.parameter_count * 32) / 8.0
        current_bytes = profile.estimated_memory_mb * (1024.0 * 1024.0)
        saved_pct = ((baseline_bytes - current_bytes) / baseline_bytes) * 100.0

        return InferenceBatchResult(
            batch_size=batch_size,
            input_tokens=prompt_tokens,
            output_tokens=max_generation_tokens,
            latency_ms=round(latency_ms, 2),
            throughput_tokens_per_sec=round(throughput, 2),
            memory_saved_percent=round(saved_pct, 1),
            accelerated=profile.acceleration_factor > 1.0,
        )
