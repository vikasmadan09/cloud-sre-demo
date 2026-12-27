import unittest

from sre_agent.alert_payload import parse_alertmanager_payload


class AlertPayloadTests(unittest.TestCase):
    def test_parses_firing_alert_into_incident(self):
        payload = {
            "status": "firing",
            "alerts": [{
                "status": "firing",
                "fingerprint": "abc123",
                "startsAt": "2026-12-27T08:00:00Z",
                "labels": {
                    "alertname": "SREHighLatency",
                    "service": "Checkout-API",
                    "severity": "critical",
                },
                "annotations": {
                    "description": "p95 latency exceeded the SLO threshold",
                    "target_replicas": "4",
                    "estimated_hourly_cost_delta_usd": "15",
                },
            }],
        }
        incidents = parse_alertmanager_payload(payload)
        self.assertEqual(len(incidents), 1)
        incident = incidents[0]
        self.assertEqual(incident.service_name, "checkout-api")
        self.assertEqual(incident.proposed_action, "SCALE_PODS")
        self.assertEqual(incident.target_replicas, 4)
        self.assertIn("event-driven SRE investigation", incident.to_prompt())

    def test_ignores_resolved_alerts(self):
        payload = {
            "status": "resolved",
            "alerts": [{
                "status": "resolved",
                "labels": {"service": "checkout-api"},
            }],
        }
        self.assertEqual(parse_alertmanager_payload(payload), [])

    def test_rejects_firing_alert_without_service_label(self):
        payload = {
            "alerts": [{
                "status": "firing",
                "labels": {"alertname": "SREHighLatency"},
            }],
        }
        with self.assertRaisesRegex(ValueError, "missing a service"):
            parse_alertmanager_payload(payload)

    def test_rejects_non_numeric_scaling_annotations(self):
        payload = {
            "alerts": [{
                "status": "firing",
                "labels": {"service": "checkout-api"},
                "annotations": {"target_replicas": "many"},
            }],
        }
        with self.assertRaisesRegex(ValueError, "numeric values"):
            parse_alertmanager_payload(payload)


if __name__ == "__main__":
    unittest.main()
