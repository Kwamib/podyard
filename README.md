# PodYard

A read-only, at-a-glance view of the CivicGrid Kubernetes cluster: every pod on
its node, colored by namespace, failing pods in red, plus ArgoCD sync status,
workloads, recent events, and one pod's logs on request.

Alertmanager tells you something is wrong. PodYard shows you where.

**Not monitoring** (no history, no alerts: Prometheus, Alertmanager and Slack do
that) and **not an admin tool**: it cannot change anything.

## How it is safe
- It logs in as the `podyard` ServiceAccount (civicgrid-gitops
  `infra/podyard/rbac.yaml`): get, list and watch pods, nodes, events, workloads,
  metrics and ArgoCD applications, and read one pod's logs. No secrets, no writes,
  no exec.
- It runs on Anansi, outside the cluster, so it takes no memory from the node and
  keeps working (and says so) when the cluster is down.
- Never expose it to the internet: home network or Tailscale only. Logs and event
  messages can contain internal details.
- Everything from the cluster is escaped before it reaches the page.

## Setup
1. Merge `infra/podyard/` in civicgrid-gitops; ArgoCD creates the ServiceAccount,
   role, binding and token.
2. On the laptop: `./make-kubeconfig.sh`, check the permission lines, then
   `scp podyard.kubeconfig anansi:~/podyard-config/` (create the folder first).
3. On Anansi:
   ```
   docker build -t podyard ~/Apps/podyard
   docker run -d --name podyard --restart unless-stopped \
     --user "$(id -u):$(id -g)" -p 8090:8080 \
     -v "$HOME/podyard-config/podyard.kubeconfig:/kube/config:ro" \
     -e KUBECONFIG=/kube/config -e PODYARD_CLUSTER=civicgrid-prod podyard
   ```
4. Open `http://<anansi-address>:8090` on the laptop or the TV.

Rotate the token: delete the Secret `podyard/podyard-token` (ArgoCD recreates
it), run `make-kubeconfig.sh` again and restart the container.

## Settings (environment variables)
| Name | Default | Meaning |
| --- | --- | --- |
| `PODYARD_CLUSTER` | civicgrid-prod | Name shown in the header |
| `PODYARD_CACHE_SECONDS` | 5 | Minimum time between cluster reads |
| `PODYARD_LOG_LINES` | 60 | Lines shown per log request |
