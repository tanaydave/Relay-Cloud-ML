"""
Autoscaler Baselines for Academic Literature Comparison:
1. Kubernetes HPA (Resource/CPU proxy)
2. KEDA (Queue-depth thresholding)
3. Target-RPS (Serverless request-rate proxy)
"""

import math
from typing import Dict, List


class BaseAutoscaler:
    def __init__(self, min_replicas: int = 1, max_replicas: int = 5, scale_down_cooldown_s: float = 60.0):
        self.min_replicas = min_replicas
        self.max_replicas = max_replicas
        self.scale_down_cooldown_s = scale_down_cooldown_s
        self.last_scale_down_time = 0.0

    def evaluate(self, current_replicas: int, telemetry: Dict, current_time_s: float) -> int:
        raise NotImplementedError


class KubernetesHPA(BaseAutoscaler):
    """
    Replicates Kubernetes Horizontal Pod Autoscaler:
    Desired = ceil(Current * (Metric / Target))
    """
    def __init__(self, target_cpu_percent: float = 60.0, **kwargs):
        super().__init__(**kwargs)
        self.target_cpu = target_cpu_percent

    def evaluate(self, current_replicas: int, telemetry: Dict, current_time_s: float) -> int:
        cpu = telemetry.get("cpu_percent", 30.0)
        if current_replicas <= 0 or cpu <= 0:
            return self.min_replicas

        desired = math.ceil(current_replicas * (cpu / self.target_cpu))
        desired = max(self.min_replicas, min(desired, self.max_replicas))

        if desired < current_replicas and (current_time_s - self.last_scale_down_time) < self.scale_down_cooldown_s:
            return current_replicas
        if desired < current_replicas:
            self.last_scale_down_time = current_time_s
        return desired


class KEDAScaledObject(BaseAutoscaler):
    """
    Replicates CNCF KEDA Queue Autoscaler:
    Desired = ceil(Waiting_Queue / Threshold)
    """
    def __init__(self, queue_threshold: float = 5.0, **kwargs):
        super().__init__(**kwargs)
        self.threshold = queue_threshold

    def evaluate(self, current_replicas: int, telemetry: Dict, current_time_s: float) -> int:
        waiting = telemetry.get("waiting_requests", 0)
        if current_replicas <= 0:
            return self.min_replicas

        avg_waiting = waiting / current_replicas
        if avg_waiting > self.threshold:
            desired = min(current_replicas + 1, self.max_replicas)
        elif avg_waiting == 0 and current_replicas > self.min_replicas:
            desired = max(current_replicas - 1, self.min_replicas)
        else:
            desired = current_replicas

        if desired < current_replicas and (current_time_s - self.last_scale_down_time) < self.scale_down_cooldown_s:
            return current_replicas
        if desired < current_replicas:
            self.last_scale_down_time = current_time_s
        return desired


class TargetRPSAutoscaler(BaseAutoscaler):
    """
    Replicates AWS SageMaker / GCP Cloud Run Request-Rate Autoscaler:
    Desired = ceil(Current_RPS / Target_RPS)
    """
    def __init__(self, target_rps_per_replica: float = 25.0, **kwargs):
        super().__init__(**kwargs)
        self.target_rps = target_rps_per_replica

    def evaluate(self, current_replicas: int, telemetry: Dict, current_time_s: float) -> int:
        rps = telemetry.get("current_rps", 0.0)
        desired = math.ceil(rps / self.target_rps) if rps > 0 else self.min_replicas
        desired = max(self.min_replicas, min(desired, self.max_replicas))

        if desired < current_replicas and (current_time_s - self.last_scale_down_time) < self.scale_down_cooldown_s:
            return current_replicas
        if desired < current_replicas:
            self.last_scale_down_time = current_time_s
        return desired
