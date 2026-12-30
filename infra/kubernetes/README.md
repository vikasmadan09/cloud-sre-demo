
# Reproducing the Kubernetes + Prometheus + Alertmanager path

This runbook is intended for a **new Windows laptop using WSL2/Ubuntu**. It starts from a fresh clone and walks through local tooling, kind cluster creation, monitoring installation, workload deployment, alert delivery and cleanup.

> **Safety and scope:** this is a local architecture POC. FinOps inputs are simulated/seeded. Remediation records a proposal requiring human approval; it does not change Kubernetes or cloud infrastructure. Do not expose these local services or review endpoints to an untrusted network.

## 1. What you will build

1. A sample FastAPI service named `search-api`, packaged as a Docker image.
2. A local Kubernetes cluster created by kind.
3. Prometheus, Alertmanager and Prometheus Operator CRDs installed with the Prometheus Community Helm chart.
4. A ServiceMonitor and PrometheusRule to scrape metrics and detect sustained CPU usage.
5. An AlertmanagerConfig that sends matching alerts to the Cloud SRE FastAPI webhook receiver running in WSL.
6. The event-driven path from alert intake to ADK Runner/MCP and a guarded decision.

Architecture at a glance:

```text
Windows laptop
└── WSL2 / Ubuntu
    ├── Git checkout: cloud-sre-demo
    ├── Docker CLI + Docker Engine
    ├── kubectl + kind + Helm
    ├── Cloud SRE services (:8000, :8001, :8002)
    └── kind cluster (Docker containers)
        ├── sre-demo: search-api Deployment + Service
        └── monitoring: Prometheus + Alertmanager
```

## 2. Prepare Windows and WSL2

### 2.1 Install WSL2 (Windows PowerShell, Administrator)

If WSL is not already installed:

```powershell
wsl --install -d Ubuntu
```

Restart if prompted, launch Ubuntu, and create your Linux username/password. Check the distribution and WSL version:

```powershell
wsl --status
wsl -l -v
```

Ubuntu should use WSL version 2. Official guide: [Install WSL](https://learn.microsoft.com/windows/wsl/install).

### 2.2 Update Ubuntu and install base packages (WSL terminal)

All commands from here onward are run inside WSL unless explicitly marked Windows PowerShell.

```bash
sudo apt-get update
sudo apt-get upgrade -y
sudo apt-get install -y ca-certificates curl git gnupg lsb-release make jq python3 python3-venv python3-pip unzip
```

### 2.3 Docker Engine

kind uses Docker containers as Kubernetes nodes. Docker must be running in the same WSL environment in which you run kind.

If Docker already works, skip installation and verify:

```bash
docker version
docker info
```

Both client and server information should be returned. If the daemon is unavailable, install/configure Docker Engine for your Ubuntu version using [Docker's official Ubuntu guide](https://docs.docker.com/engine/install/ubuntu/). Installing only the CLI is not enough. Docker Desktop is optional; a working Docker Engine in WSL is sufficient.

### 2.4 kubectl

Install kubectl by following [the official Linux instructions](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/), then verify:

```bash
kubectl version --client
```

### 2.5 kind

Follow the [kind installation guide](https://kind.sigs.k8s.io/docs/user/quick-start/#installation-and-usage). Example installation for x86-64 WSL:

```bash
KIND_VERSION=v0.27.0
case "$(uname -m)" in
  x86_64) KIND_ARCH=amd64 ;;
  aarch64|arm64) KIND_ARCH=arm64 ;;
  *) echo "Unsupported architecture: $(uname -m)"; exit 1 ;;
esac
curl -Lo ./kind "https://kind.sigs.k8s.io/dl/${KIND_VERSION}/kind-linux-${KIND_ARCH}"
chmod +x ./kind
sudo mv ./kind /usr/local/bin/kind
kind version
```

If that release is no longer available, use the current stable release shown in the official kind guide.

### 2.6 Helm

Install Helm using [the official installation instructions](https://helm.sh/docs/intro/install/). Verify:

```bash
helm version
```

### 2.7 Preflight

Do not continue until all commands succeed:

```bash
git --version
python3 --version
docker version
kubectl version --client
kind version
helm version
```

## 3. Clone the repository

Keep the checkout in the WSL Linux filesystem (for example, under `~/projects`) rather than `/mnt/c`; this generally gives better Linux filesystem performance.

```bash
mkdir -p ~/projects
cd ~/projects
git clone https://github.com/vikasmadan09/cloud-sre-demo.git
cd cloud-sre-demo
git fetch origin
git switch decision/fail-closed-finops-validation
git pull --ff-only origin decision/fail-closed-finops-validation
```

Confirm the branch and working tree:

```bash
git branch --show-current
git status
find infra/kubernetes -maxdepth 3 -type f -print | sort
```

Expected files:

```text
infra/kubernetes/search-api/
├── Dockerfile
├── app.py
├── deployment.yaml
├── requirements.txt
├── search-api-alert.yaml
├── search-api-alertmanager-config.yaml
├── search-api-servicemonitor.yaml
└── service.yaml
```

## 4. Create the local Kubernetes cluster

Create the cluster once:

```bash
kind create cluster --name cloud-sre-demo
kubectl cluster-info --context kind-cloud-sre-demo
kubectl get nodes -o wide
kubectl create namespace sre-demo --dry-run=client -o yaml | kubectl apply -f -
```

If it already exists, do not create it again. Check and select its context:

```bash
kind get clusters
kubectl config get-contexts
kubectl config use-context kind-cloud-sre-demo
kubectl get nodes
```

## 5. Install Prometheus and Alertmanager

Add the Prometheus Community chart repository and install kube-prometheus-stack:

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm upgrade --install sre-monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace --wait --timeout 10m
```

This chart installs Prometheus, Alertmanager, the Prometheus Operator and the CRDs used by ServiceMonitor, PrometheusRule and AlertmanagerConfig. Check readiness and CRDs:

```bash
kubectl get pods -n monitoring
kubectl get crd servicemonitors.monitoring.coreos.com
kubectl get crd prometheusrules.monitoring.coreos.com
kubectl get crd alertmanagerconfigs.monitoring.coreos.com
```

Wait for monitoring pods to become Ready before applying the monitoring manifests.

### Important: AlertmanagerConfig selection

The repository's AlertmanagerConfig is in namespace `sre-demo`, while Alertmanager is installed in `monitoring`. The Alertmanager custom resource must select both the namespace and the config.

For this walkthrough, explicitly configure both selectors to match all AlertmanagerConfig resources across namespaces. Create a local Helm values file:

```bash
cat > /tmp/cloud-sre-monitoring-values.yaml <<'EOF'
alertmanager:
  alertmanagerSpec:
    alertmanagerConfigSelector: {}
    alertmanagerConfigNamespaceSelector: {}
EOF
```

Install/upgrade the chart with those values (use the same values file on subsequent upgrades):

```bash
helm upgrade --install sre-monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace \
  --values /tmp/cloud-sre-monitoring-values.yaml \
  --wait --timeout 10m
```

An empty selector object selects all matching resources; a null namespace selector can restrict discovery to Alertmanager's own namespace. Verify the rendered/live configuration:

```bash
helm get values sre-monitoring -n monitoring --all
kubectl get alertmanager -n monitoring -o yaml
kubectl get alertmanagerconfig -A
```

The `search-api-webhook` AlertmanagerConfig has no extra labels, so the empty config selector is intentional for this isolated demo cluster. In a shared cluster, prefer restrictive namespace and label selectors rather than selecting every configuration. Check the Prometheus Operator/Alertmanager logs and loaded configuration when troubleshooting.

## 6. Build the sample workload and load it into kind

The Deployment expects the local image `search-api:0.1.0` with `imagePullPolicy: IfNotPresent`. Build it from the directory containing its Dockerfile:

```bash
cd ~/projects/cloud-sre-demo/infra/kubernetes/search-api
docker build -t search-api:0.1.0 .
```

kind nodes do not automatically share the host's Docker image cache. Load the image explicitly:

```bash
kind load docker-image search-api:0.1.0 --name cloud-sre-demo
docker image inspect search-api:0.1.0
```

## 7. Deploy and test search-api

```bash
cd ~/projects/cloud-sre-demo
kubectl apply -f infra/kubernetes/search-api/deployment.yaml
kubectl apply -f infra/kubernetes/search-api/service.yaml
kubectl rollout status deployment/search-api -n sre-demo --timeout=180s
kubectl get deployment,pods,svc -n sre-demo -o wide
```

Test the service through port-forwarding. Keep this command running in one terminal:

```bash
kubectl port-forward -n sre-demo svc/search-api 8088:8080
```

In a second WSL terminal:

```bash
curl -i http://127.0.0.1:8088/health
curl -s http://127.0.0.1:8088/
curl -s http://127.0.0.1:8088/metrics | head
```

Stop port-forwarding with Ctrl+C.

## 8. Apply Prometheus scraping and alert rules

```bash
cd ~/projects/cloud-sre-demo
kubectl apply -f infra/kubernetes/search-api/search-api-servicemonitor.yaml
kubectl apply -f infra/kubernetes/search-api/search-api-alert.yaml
kubectl get servicemonitor -n monitoring
kubectl get prometheusrule -n monitoring
```

The ServiceMonitor selects the Service labelled `app: search-api` and scrapes its named `http` port at `/metrics` every 15 seconds. The PrometheusRule evaluates sustained CPU usage for the `search-api` container in namespace `sre-demo`.

### 8.1 Verify Prometheus target

Find the Prometheus service:

```bash
kubectl get svc -n monitoring | grep prometheus
```

For the standard release name used in this guide, try:

```bash
kubectl port-forward -n monitoring svc/sre-monitoring-kube-prometheus-prometheus 9090:9090
```

Open `http://localhost:9090/targets` in a browser or query from WSL:

```bash
curl -G 'http://127.0.0.1:9090/api/v1/query' --data-urlencode 'query=up'
```

The search-api target should become UP. If the service name differs, use the name returned by `kubectl get svc -n monitoring`. Keep the port-forward running while you inspect Prometheus.

## 9. Make the Alertmanager webhook reachable from kind

The checked-in AlertmanagerConfig currently contains this URL:

```text
http://172.18.0.1:8002/webhooks/alertmanager
```

This is the Docker network gateway used in the original local setup. It is **not guaranteed to be the gateway on another laptop**. Discover the gateway for the kind Docker network:

```bash
docker network inspect kind
```

Inspect the network's `IPAM.Config[].Gateway` value. If it differs from `172.18.0.1`, edit the webhook URL in `infra/kubernetes/search-api/search-api-alertmanager-config.yaml` to use the gateway reported by your machine. Apply the config after starting the receiver (next section):

```bash
kubectl apply -f infra/kubernetes/search-api/search-api-alertmanager-config.yaml
kubectl get alertmanagerconfig search-api-webhook -n sre-demo -o yaml
```

The receiver must listen on `0.0.0.0:8002`, not only `127.0.0.1:8002`, so a container can reach it through the host gateway. The repository's `start.sh` binds it to `0.0.0.0`. If you make a machine-specific gateway edit, do not commit it unless you deliberately want that address shared. A future portability improvement would template this value.

## 10. Install Python dependencies and start Cloud SRE services

Open another WSL terminal and go to the repository root:

```bash
cd ~/projects/cloud-sre-demo
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Create a local `.env` file in the repository root:

```bash
cat > .env <<'EOF'
GOOGLE_API_KEY=replace_with_your_google_ai_studio_key
GEMINI_MODEL=gemini-2.0-flash
SRE_BEARER_TOKEN=replace_with_a_long_random_local_demo_token
PROMETHEUS_URL=http://127.0.0.1:9090
PROMETHEUS_NAMESPACE=sre-demo
SRE_BACKEND_URL=http://127.0.0.1:8000
SRE_MCP_URL=http://127.0.0.1:8001
EOF
```

Replace the placeholders with your own values. Use the same `SRE_BEARER_TOKEN` for backend and MCP authentication. The local fallback token is for isolated demo use only. Never commit `.env`, paste secrets into source files, or share the values in screenshots/logs.

If you use learning-review endpoints, set a strong `LEARNING_REVIEW_TOKEN` too. Keep review endpoints on a trusted local environment. If you configure an Alertmanager webhook token, make sure the sender and receiver use the same value.

Start the services:

```bash
./start.sh
```

The script starts the policy backend on port 8000, MCP server on 8001 and event receiver on 8002. Verify receiver health from another terminal:

```bash
curl -i http://127.0.0.1:8002/health
```

Keep the service terminal running. Stop with Ctrl+C. The application reads environment variables from the process environment; it does not automatically load this `.env` file. Export the values into the current shell before starting the services:

```bash
set -a
source .env
set +a
./start.sh
```

Keep this terminal open. The exported values are inherited by all three child processes.

## 11. Trigger and trace an incident

With search-api, Prometheus, Alertmanager and the Cloud SRE services running:

1. Start port-forwarding the sample service:

   ```bash
   kubectl port-forward -n sre-demo svc/search-api 8088:8080
   ```

2. In another terminal, trigger bounded CPU work:

   ```bash
   curl 'http://127.0.0.1:8088/burn?seconds=60'
   ```

   `/burn` accepts 1–60 seconds. It is a controlled test trigger, not a production load generator.

3. Open Prometheus at `http://localhost:9090/alerts` and look for `SearchAPIHighCPU`. The rule includes `for: 1m`; it will not fire immediately. CPU throttling, scheduling and scrape/evaluation intervals can affect whether the threshold is sustained. A single short request may not be enough; repeat the bounded request while watching Prometheus if needed.

4. Inspect Alertmanager. Find its service with `kubectl get svc -n monitoring | grep alertmanager`, then port-forward the service to local port 9093 and open `http://localhost:9093`. Check that the alert and receiver route are loaded.

5. Inspect the terminal running `./start.sh` for webhook intake and incident processing. The webhook endpoint is `POST /webhooks/alertmanager`; accepted incidents are processed asynchronously.

6. Use the incident ID logged by the receiver to retrieve `GET /incidents/{incident_id}` on port 8002. The resulting decision should show the guarded outcome. Even when FinOps validation succeeds, the proposal stops at `PENDING_HUMAN_APPROVAL`. No Kubernetes or cloud action is executed.

## 12. Useful verification commands

```bash
# Cluster and namespaces
kind get clusters
kubectl get nodes
kubectl get namespaces

# Application
kubectl get all -n sre-demo
kubectl logs -n sre-demo deployment/search-api
kubectl describe pod -n sre-demo -l app=search-api

# Monitoring resources
kubectl get servicemonitor,prometheusrule -n monitoring
kubectl get alertmanagerconfig -n sre-demo
kubectl get pods,svc -n monitoring

# Cloud SRE event receiver
curl -i http://127.0.0.1:8002/health
```

## 13. Troubleshooting

| Symptom | What to check |
|---|---|
| Docker cannot connect to daemon | Start/fix Docker Engine in WSL. kind cannot create nodes without a working Docker daemon. |
| kind cluster creation fails | Check Docker health, disk space and existing clusters with `kind get clusters`. |
| Pod image pull error | Confirm image tag `search-api:0.1.0`; rebuild and rerun `kind load docker-image search-api:0.1.0 --name cloud-sre-demo`. |
| Pod CrashLoopBackOff | Inspect `kubectl logs -n sre-demo deployment/search-api` and `kubectl describe pod -n sre-demo -l app=search-api`. |
| Service works but Prometheus target is DOWN | Check Service labels/port name, ServiceMonitor namespace/selector, Prometheus selection settings and `/targets`. |
| ServiceMonitor/PrometheusRule kind unknown | Install/repair kube-prometheus-stack and verify its CRDs before applying the resources. |
| Alert rule missing | Check Prometheus selects PrometheusRules in namespace `monitoring` and the rule labels match its selector. |
| Alert never fires | Check target health, query result, CPU threshold `> 0.4` and `for: 1m`; brief load may be insufficient. |
| AlertmanagerConfig exists but route is absent | Check Alertmanager's config namespace selector and label selector; inspect Operator/Alertmanager logs and loaded configuration. |
| Alertmanager cannot call webhook | Check receiver is running on port 8002, listens on `0.0.0.0`, and the webhook URL uses the kind network gateway. |
| Webhook reaches receiver but workflow fails | Inspect receiver logs, webhook auth settings, payload parsing and incident status. |
| Agent cannot query Prometheus | Ensure Prometheus port-forward is active on 9090 and `PROMETHEUS_URL` points to it. |
| Backend/MCP auth failure | Use the same `SRE_BEARER_TOKEN` for both services and restart them after changing config. |
| Google model call fails | Check `GOOGLE_API_KEY`, model availability and quota. Monitoring can be validated independently of model execution. |

## 14. Stop and clean up

Stop active port-forward commands with Ctrl+C. Stop the Python services with Ctrl+C in the terminal running `./start.sh`.

To remove only the sample workload and monitoring resources:

```bash
kubectl delete -f infra/kubernetes/search-api/search-api-alertmanager-config.yaml --ignore-not-found
kubectl delete -f infra/kubernetes/search-api/search-api-alert.yaml --ignore-not-found
kubectl delete -f infra/kubernetes/search-api/search-api-servicemonitor.yaml --ignore-not-found
kubectl delete -f infra/kubernetes/search-api/service.yaml --ignore-not-found
kubectl delete -f infra/kubernetes/search-api/deployment.yaml --ignore-not-found
```

To delete the whole local cluster (including Prometheus/Alertmanager and all cluster workloads):

```bash
kind delete cluster --name cloud-sre-demo
```

This does not delete the Git repository or source files. To remove the Python virtual environment, from the repository root run `rm -rf .venv`. Keep or remove `.env` deliberately; never commit it.

## 15. WSL file access and downloading

### Open the current WSL folder in Windows Explorer

From a WSL terminal:

```bash
explorer.exe .
```

You can also enter this in File Explorer's address bar (replace the distribution and username):

```text
\\wsl$\Ubuntu\home\<linux-username>\projects\cloud-sre-demo
```

List installed distribution names from Windows PowerShell with `wsl -l -v`.

### Copy a file from WSL to Windows Downloads

The Windows Downloads folder is commonly mounted under `/mnt/c/Users/<WindowsUserName>/Downloads`. Example:

```bash
cp path/to/output.log /mnt/c/Users/<WindowsUserName>/Downloads/
```

Replace the placeholder with the actual Windows profile folder name.

### Download a ZIP instead of cloning

A ZIP is convenient for source inspection, but Git clone is recommended for running the project, switching branches, pulling changes and contributing commits.

```bash
cd ~/Downloads
curl -L -o cloud-sre-demo.zip https://github.com/vikasmadan09/cloud-sre-demo/archive/refs/heads/decision/fail-closed-finops-validation.zip
unzip cloud-sre-demo.zip
```

A ZIP does not include Git history or configure a Git remote.

## 16. Official references

- [WSL installation](https://learn.microsoft.com/windows/wsl/install)
- [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [kind quick start](https://kind.sigs.k8s.io/docs/user/quick-start/)
- [kubectl on Linux](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/)
- [Helm installation](https://helm.sh/docs/intro/install/)
- [Prometheus Community Helm charts](https://github.com/prometheus-community/helm-charts)
- [Prometheus Operator API reference](https://prometheus-operator.dev/docs/api-reference/api/)

## 17. Boundaries of this walkthrough

These steps reproduce the local demonstration environment, not a production deployment. It is a single-node kind cluster; FinOps inputs are simulated; the event receiver uses process-local background tasks and SQLite; ADK sessions are in memory; and remediation is proposal-only with mandatory human approval. Production use would need durable messaging/state, production identity and secrets management, hardened networking, resilient deployment, real cost-data integrations, formal approval and a separately governed execution service.
