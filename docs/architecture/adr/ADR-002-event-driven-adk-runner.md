# ADR-002: Trigger SRE agent workflows from monitoring events

- **Status:** Accepted for local architecture POC
- **Date:** 2026-12-27

## Context

The original demonstration starts the multi-agent workflow through an interactive chat interface. That is useful for exploration, but it does not represent how an operational incident should enter an SRE automation system. In a monitored environment, a monitoring rule detects a condition and an alerting component notifies an application endpoint.

## Decision

Use an Alertmanager webhook as the event ingress and invoke the Google ADK `Runner` programmatically from a FastAPI event receiver.

The event receiver:
1. Accepts Alertmanager webhook payloads.
2. Processes firing alerts only and requires a service identity label.
3. Normalizes alert metadata into an incident context.
4. Claims the incident in a local SQLite event ledger to avoid duplicate execution on webhook retries.
5. Creates an isolated ADK session and calls `Runner.run_async`.
6. Records the workflow result and returns a processing response.

The existing sequential ADK workflow remains responsible for telemetry investigation, FinOps validation, and guarded remediation decisions. The Runner is the execution engine; it is not the monitoring trigger. Alertmanager remains responsible for delivering the event.

## Consequences and boundaries

- The workflow no longer requires a person to open a chat interface to start an investigation.
- A unique session is created per incident; this POC uses an in-memory ADK session service.
- The event ledger is local SQLite and is not a distributed queue or production incident store.
- The endpoint supports an optional shared token and is intended for a trusted local environment only.
- The local Kubernetes and Prometheus integration is now implemented separately from this ADR: a sample workload is scraped, a PrometheusRule triggers Alertmanager, and Alertmanager delivers the webhook to the event receiver.
- The remediation response remains a simulated decision record. The POC does not execute Kubernetes or cloud changes.
- Production deployment would require durable session/event storage, authenticated service-to-service delivery, queueing/retry controls, concurrency limits, observability, and operational ownership.
