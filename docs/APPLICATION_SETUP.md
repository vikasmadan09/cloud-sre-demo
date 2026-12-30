# Application setup and local operation

This guide covers the Python application independently of the Kubernetes workload setup. For a fresh Windows machine, complete the WSL and Kubernetes prerequisites in [the Kubernetes reproduction guide](../infra/kubernetes/README.md) first. This application can also be run without Kubernetes if you provide a reachable Prometheus instance or skip the live telemetry workflow.

## 1. Services and ports

The §start.sh§ script starts three processes:

| Process | Entry point | Default address | Responsibility |
|---|---|---|---|
| Policy backend | §uvicorn backend:app§ | §http://localhost:8000§ | Simulated service/FinOps data, validation evidence, deterministic guardrails and proposal records |
| MCP server | §python3 mcp_server.py§ | §http://localhost:8001/mcp§ | Exposes telemetry, FinOps and guarded-remediation tools to ADK agents |
| Event receiver | §uvicorn event_receiver:app§ | §http://localhost:8002§ | Alertmanager webhook, incident ledger, ADK Runner invocation and human-governed learning APIs |

The backend also exposes §/insights§ and §/metrics§. The event receiver exposes §/health§, incident lookup and learning/review routes.

## 2. Prerequisites

- Python 3.10+ (use a version supported by the installed Google ADK release).
- Git.
- A Google AI Studio API key with access to the configured Gemini model.
- Docker/kind/Helm/kubectl only when reproducing the Kubernetes alert source; see the Kubernetes guide.
- A reachable Prometheus API for live telemetry. In the documented local setup this is provided by port-forwarding the kind Prometheus service to §127.0.0.1:9090§.

Check versions:

§§§bash
python3 --version
git --version
§§§

## 3. Clone and select the working branch

§§§bash
mkdir -p ~/projects
cd ~/projects
git clone https://github.com/vikasmadan09/cloud-sre-demo.git
cd cloud-sre-demo
git fetch origin
git switch decision/fail-closed-finops-validation
git pull --ff-only origin decision/fail-closed-finops-validation
git status
§§§

Keep the working copy in the WSL Linux filesystem (for example, §~/projects§), not under §/mnt/c§, unless you have a specific reason to use the Windows-mounted filesystem.

## 4. Create the Python environment

From the repository root:

§§§bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
§§§

The dependency file includes Google ADK, FastAPI/Uvicorn, FastMCP, HTTPX, Pydantic, python-dotenv, LiteLLM and Prometheus client libraries. Use the repository's pinned/ranged requirements as the install source; do not independently upgrade framework packages when reproducing a known run.

## 5. Configure environment variables

Create a local environment file. Do not commit it:

§§§bash
cat > .env <<'EOF'
GOOGLE_API_KEY=replace_with_your_google_ai_studio_key
GEMINI_MODEL=replace_with_a_model_available_to_your_API_key
SRE_BEARER_TOKEN=replace_with_a_long_random_local_demo_token
SRE_BACKEND_URL=http://127.0.0.1:8000
SRE_MCP_URL=http://127.0.0.1:8001/mcp
PROMETHEUS_URL=http://127.0.0.1:9090
PROMETHEUS_NAMESPACE=sre-demo
LEARNING_REVIEW_TOKEN=replace_with_a_long_random_review_token
EOF
§§§

Edit the placeholders. Use one shared §SRE_BEARER_TOKEN§ value for the backend and MCP server. It is checked by the policy backend when a remediation decision is requested. The built-in fallback is intended only for an isolated local demonstration; set your own value for a fresh setup.

The application processes read configuration from their process environment. Before starting the services, export the values from §.env§:

§§§bash
set -a
source .env
set +a
§§§

This is important: simply creating §.env§ does not make every process launched by §start.sh§ inherit its contents. The ADK agent module calls python-dotenv during import, but the backend and MCP processes should not depend on that side effect; explicitly exporting the values is the consistent startup method.

### Environment variable reference

| Variable | Used by | Required? | Purpose |
|---|---|---:|---|
| §GOOGLE_API_KEY§ | Google ADK / model client | Yes for model-backed incident runs | API key for model calls |
| §GEMINI_MODEL§ | ADK agent | No | Model name; code has a default. Set a model available to your API key |
| §SRE_BEARER_TOKEN§ | Backend, MCP, closed-loop evaluator | Strongly recommended | Shared bearer token used by MCP/evaluator for remediation requests |
| §SRE_BACKEND_URL§ | MCP server | No | Backend base URL; default is localhost port 8000 |
| §SRE_MCP_URL§ | ADK agent | No | MCP Streamable HTTP endpoint; default is localhost port 8001 with §/mcp§ |
| §PROMETHEUS_URL§ | MCP server | No | Prometheus base URL; default is localhost port 9090 |
| §PROMETHEUS_NAMESPACE§ | MCP server | No | Kubernetes namespace used in PromQL; default is §sre-demo§ |
| §LEARNING_REVIEW_TOKEN§ | Event receiver / learning loop | Recommended | If set, required in §X-Learning-Review-Token§ for learning/review routes |
| §ALERTMANAGER_WEBHOOK_TOKEN§ | Event receiver | Optional | If set, webhook must include matching §X-Alertmanager-Token§ |
| §SRE_EVENT_DB§ | Event receiver / learning loop default | No | SQLite file for incident ledger and, by default, learning data |
| §SRE_LEARNING_DB§ | Learning loop | No | Optional separate SQLite file; defaults to §SRE_EVENT_DB§ or §sre_incidents.db§ |
| §ADK_MAX_CONCURRENT_INCIDENTS§ | Runner service | No | Maximum concurrent ADK incident runs; default 3 |

The backend policy database defaults to §cloud_sre_finops.db§. The event receiver/learning database defaults to §sre_incidents.db§. These paths are relative to the process working directory unless an absolute path is configured.

**Security:** never commit §.env§, API keys, bearer tokens, review tokens, or real customer/incident data. Keep the local services bound to a trusted development environment. A configured review token is required before exposing the learning API beyond localhost/trusted networks. The built-in demo token is not production authentication.

## 6. Start and stop the services

Ensure the virtual environment is active, environment values have been exported, and (for live telemetry) Prometheus is reachable at the configured URL.

§§§bash
./start.sh
§§§

The script starts the backend, MCP server and event receiver as child processes. Keep this terminal open. Press Ctrl+C to stop them; the script's trap terminates its child processes.

In another terminal, activate the same virtual environment and check the event receiver:

§§§bash
cd ~/projects/cloud-sre-demo
source .venv/bin/activate
curl -i http://127.0.0.1:8002/health
§§§

Expected health response:

§§§json
{"status":"ok","service":"sre-event-receiver"}
§§§

Check the backend dashboard at §http://localhost:8000/insights§ and its Prometheus-format metrics at §http://localhost:8000/metrics§. The MCP server uses Streamable HTTP at §http://localhost:8001/mcp§; it is intended for ADK/MCP clients rather than a human-facing web page.

## 7. Start dependencies for a complete incident run

For the full alert-to-agent path, these must be reachable:

1. Prometheus at §PROMETHEUS_URL§. In the kind walkthrough, keep a port-forward running:
   §kubectl port-forward -n monitoring svc/<prometheus-service-name> 9090:9090§.
2. Backend on port 8000.
3. MCP server on port 8001.
4. Event receiver on port 8002.
5. Google model API access via §GOOGLE_API_KEY§.

The Kubernetes runbook describes the Alertmanager webhook gateway and the cluster-to-WSL network path. A webhook can be accepted by the receiver while the asynchronous ADK task later fails; inspect the incident status/result rather than treating HTTP 202 as proof of workflow completion.

## 8. Run the automated tests

With the virtual environment active:

§§§bash
python -m unittest discover -s tests -v
§§§

These tests cover deterministic backend policy/authentication and alert-payload parsing. They do not require you to claim that a live cloud environment has been tested.

## 9. Run the deterministic policy evaluation

Start the backend and ensure §SRE_BEARER_TOKEN§ in the evaluator environment matches the backend token:

§§§bash
python evals/closed_loop_eval.py --skip-tier2
§§§

This runs Tier 1 backend contract checks, including curated decision outcomes and negative authentication/FinOps evidence cases. It writes a timestamped JSON report under §evals/reports/§. A non-zero exit code means the deterministic suite failed.

## 10. Run the full ADK evaluation

With backend, MCP, Prometheus and Google model access available:

§§§bash
python evals/closed_loop_eval.py
§§§

The full run includes Tier 2 agent workflows and may use multiple model calls. The default delay between scenarios is 15 seconds. To adjust it:

§§§bash
python evals/closed_loop_eval.py --delay-seconds 20
§§§

An optional Gemini judge can be requested:

§§§bash
python evals/closed_loop_eval.py --llm-judge
§§§

This incurs additional model calls. The judge is supplementary and cannot override deterministic failures. See [Evaluation and learning loop](EVALUATION_AND_LEARNING.md) for interpretation and limitations.

## 11. Local state and generated files

The application creates local SQLite databases and evaluation artifacts while running. Common files include:

- §cloud_sre_finops.db§ — seeded service/cost data, FinOps validation references and remediation proposal records.
- §sre_incidents.db§ — incident ledger and learning/review data unless configured otherwise.
- §evals/runtime_observations.jsonl§ — expected runtime guardrail blocks/observations; these are not evaluation failures.
- §evals/harvested_anomalies.jsonl§ — failed evaluation scenarios harvested for human curation.
- §evals/reports/§ — timestamped closed-loop evaluation reports.
- §evals/instruction_proposal_evaluations.jsonl§ — baseline/candidate proposal evaluation history.
- §evals/.instruction_proposal_baseline_cache.json§ — cached baseline traces used to reduce repeated model calls.

Treat databases, logs, traces and reports as potentially sensitive. They may contain incident identifiers, operational descriptions or model outputs. Do not publish them without review.

## 12. Troubleshooting

| Symptom | Likely checks |
|---|---|
| Module not found | Activate §.venv§ and rerun §pip install -r requirements.txt§ from the repository root |
| Model authentication/quota error | Verify §GOOGLE_API_KEY§, selected §GEMINI_MODEL§ availability and quota |
| MCP connection refused | Confirm MCP process is running on port 8001 and §SRE_MCP_URL§ ends with §/mcp§ |
| Backend returns 401 | Backend and MCP/evaluator must use exactly the same §SRE_BEARER_TOKEN§; restart processes after changes |
| Prometheus tool returns unavailable | Check Prometheus port-forward, §PROMETHEUS_URL§ and target health |
| Agent cannot reach Prometheus | Confirm the WSL process can curl §$PROMETHEUS_URL/api/v1/query§ |
| Review API returns 401 | Send the configured §X-Learning-Review-Token§ header |
| Webhook returns 401 | If §ALERTMANAGER_WEBHOOK_TOKEN§ is set, configure Alertmanager to send the matching §X-Alertmanager-Token§ header |
| Incident remains FAILED | Inspect event receiver logs and §GET /incidents/{incident_id}§; stored error includes the exception class, with traceback in server logs |

## 13. Safe shutdown

Stop §start.sh§ with Ctrl+C. Stop any Kubernetes port-forwards separately. If you want to remove only Python dependencies, deactivate the virtual environment and remove §.venv§:

§§§bash
deactivate
rm -rf .venv
§§§

Do not delete the SQLite databases or evaluation history unless you intentionally want to reset your local demonstration state.