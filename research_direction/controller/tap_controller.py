"""
TAP-Scale: Token-Aware Predictive Autoscaler (Novel Contribution)
1. Virtual PagedAttention KV-Cache block ledger
2. Lead-Velocity EWMA derivative projection over cloud provisioning latency (T_cold)
"""

import math
from typing import Dict, List


class TAPScaleController:
    def __init__(
        self,
        min_replicas: int = 1,
        max_replicas: int = 5,
        t_cold_s: float = 60.0,
        kv_block_size: int = 16,
        blocks_per_replica: int = 2500,  # ~40,000 token capacity in A100 VRAM
        saturation_threshold: float = 0.80,
        scale_down_cooldown_s: float = 90.0,
        ewma_alpha: float = 0.35,
    ):
        self.min_replicas = min_replicas
        self.max_replicas = max_replicas
        self.t_cold_s = t_cold_s
        self.kv_block_size = kv_block_size
        self.blocks_per_replica = blocks_per_replica
        self.saturation_threshold = saturation_threshold
        self.scale_down_cooldown_s = scale_down_cooldown_s
        self.alpha = ewma_alpha

        self.last_scale_down_time = 0.0
        self.last_eval_time = 0.0
        self.prev_omega = 0.0
        self.velocity_ewma = 0.0

    def calculate_saturation_index(self, current_replicas: int, telemetry: Dict) -> float:
        """
        Computes the ratio of in-flight + waiting KV blocks to total cluster capacity
        """
        if current_replicas <= 0:
            return 1.0

        total_cluster_blocks = current_replicas * self.blocks_per_replica
        in_flight_tokens = telemetry.get("in_flight_tokens", 0)
        waiting_tokens = telemetry.get("waiting_tokens", 0)

        needed_blocks = math.ceil((in_flight_tokens + waiting_tokens) / self.kv_block_size)
        omega = needed_blocks / total_cluster_blocks
        return omega

    def evaluate(self, current_replicas: int, telemetry: Dict, current_time_s: float) -> int:
        dt = max(current_time_s - self.last_eval_time, 1e-3)
        omega = self.calculate_saturation_index(current_replicas, telemetry)

        # 1. Compute velocity derivative: d(Omega)/dt
        instant_velocity = (omega - self.prev_omega) / dt if self.last_eval_time > 0 else 0.0
        self.velocity_ewma = (self.alpha * instant_velocity) + ((1.0 - self.alpha) * self.velocity_ewma)

        # 2. Predictive Lead Projection: Forecast demand T_cold seconds into the future
        projected_omega = omega + (self.velocity_ewma * self.t_cold_s)

        self.prev_omega = omega
        self.last_eval_time = current_time_s

        # 3. Decision Rule: Trigger scale-out BEFORE the queue collapses during cold start
        if projected_omega > self.saturation_threshold:
            # Calculate needed instances to bring projected omega back to safety target (0.65)
            target_omega = 0.65
            needed_replicas = math.ceil((projected_omega / target_omega) * current_replicas)
            desired = min(max(current_replicas + 1, needed_replicas), self.max_replicas)
        elif omega < 0.25 and current_replicas > self.min_replicas:
            # Scaledown hysteresis
            desired = max(current_replicas - 1, self.min_replicas)
        else:
            desired = current_replicas

        # Enforce scale-down cooldown
        if desired < current_replicas and (current_time_s - self.last_scale_down_time) < self.scale_down_cooldown_s:
            return current_replicas
        if desired < current_replicas:
            self.last_scale_down_time = current_time_s

        return desired
