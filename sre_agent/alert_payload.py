"""Normalize Alertmanager webhook payloads into incident workflow inputs."""
from dataclasses import dataclass
import hashlib
import json
from typing import Any


@dataclass(frozen=True)
class IncidentAlert:
    incident_id: str
    service_name: str
    alert_name: str
    severity: str
    description: str
    starts_at: str
    proposed_action: str
    target_replicas: int
    estimated_hourly_cost_delta_usd: float
    fingerprint: str

    def to_prompt(self) -> str:
        return (
            "An automated Kubernetes monitoring alert triggered this incident workflow. "
            "This is an event-driven SRE investigation, not a user chat.\n"
            f"Incident ID: {self.incident_id}\n"
            f"Alert: {self.alert_name}\n"
            f"Status: FIRING\n"
            f"Service: {self.service_name}\n"
            f"Severity: {self.severity}\n"
            f"Started at: {self.starts_at}\n"
            f"Monitoring description: {self.description}\n"
            f"Proposed action for policy evaluation: {self.proposed_action}\n"
            f"Target replicas: {self.target_replicas}\n"
            "Estimated incremental hourly cost (demo estimate): "
            f"${self.estimated_hourly_cost_delta_usd:.2f}\n"
            "Investigate the service using available telemetry tools, correlate the "
            "operational context, and validate FinOps before any scaling decision. "
            "If mandatory validation is unavailable, failed, or incomplete, do not "
            "call remediation. Preserve the evidence and escalate to the human on-call "
            "responder. Never claim that a Kubernetes change occurred."
        )


def parse_alertmanager_payload(payload: dict[str, Any]) -> list[IncidentAlert]:
    """Return firing alerts with a usable service label; ignore resolved alerts."""
    alerts = payload.get("alerts")
    if not isinstance(alerts, list):
        raise ValueError("Alertmanager payload must contain an alerts array.")

    incidents: list[IncidentAlert] = []
    for item in alerts:
        if not isinstance(item, dict) or item.get("status", payload.get("status")) != "firing":
            continue

        labels = item.get("labels") or {}
        annotations = item.get("annotations") or {}
        service = (
            labels.get("service")
            or labels.get("service_name")
            or labels.get("app")
        )
        if not service:
            raise ValueError("Firing alert is missing a service/service_name/app label.")

        fingerprint = str(item.get("fingerprint") or "")
        starts_at = str(item.get("startsAt") or "")
        alert_name = str(labels.get("alertname") or "KubernetesAlert")
        if not fingerprint:
            stable_payload = json.dumps(
                {"labels": labels, "startsAt": starts_at},
                sort_keys=True,
                separators=(",", ":"),
            )
            fingerprint = hashlib.sha256(stable_payload.encode("utf-8")).hexdigest()[:24]

        incident_id = hashlib.sha256(
            f"{fingerprint}:{starts_at}".encode("utf-8")
        ).hexdigest()[:16]

        try:
            replicas = int(annotations.get("target_replicas", 4))
            cost_delta = float(annotations.get("estimated_hourly_cost_delta_usd", 15.0))
        except (TypeError, ValueError) as exc:
            raise ValueError("Alert scaling annotations must contain numeric values.") from exc

        incidents.append(
            IncidentAlert(
                incident_id=incident_id,
                service_name=str(service).strip().lower(),
                alert_name=alert_name,
                severity=str(labels.get("severity") or "warning"),
                description=str(annotations.get("description") or annotations.get("summary") or ""),
                starts_at=starts_at,
                proposed_action=str(annotations.get("proposed_action") or "SCALE_PODS").upper(),
                target_replicas=replicas,
                estimated_hourly_cost_delta_usd=cost_delta,
                fingerprint=fingerprint,
            )
        )
    return incidents
