# PodYard

**A read-only, at-a-glance view of a Kubernetes cluster.** Every pod sits on its
node, colored by namespace, with failing pods in red. Alongside it: ArgoCD sync
status, workload readiness, recent events, and one pod's logs on request.

> Alertmanager tells you something is wrong. PodYard shows you where.

![PodYard dashboard showing a node with 30 pods, ArgoCD apps and live events](docs/podyard-full.png)

## Why I built it

My cluster runs a production API, ArgoCD, cert-manager, an Envoy gateway and a
monitoring stack on a single small node. `kubectl` answers one question at a
time, and full dashboards are built for admins who want to change things. I
wanted a screen I could leave open on a laptop or the TV that answers "is
everything OK, and if not, where?" in one glance, and that cannot break anything
no matter who is looking at it.

It has already paid for itself: it is how I noticed the node sitting at 99%
memory used.

## What it is, and what it is not

- **It is** a live snapshot: nodes, pods, CPU and memory (used and reserved),
  ArgoCD apps, workloads, events, and logs for one pod at a time.
- **It is not monitoring.** No history and no alerts. Prometheus, Alertmanager
  and Slack do that.
- **It is not an admin tool.** It cannot change anything in the cluster.

## How it stays safe

- **Read-only identity.** It logs in as a dedicated `podyard` ServiceAccount that
  can only get, list and watch pods, nodes, events, workloads, metrics and ArgoCD
  applications, and read one pod's logs. No secrets, no writes, no exec.
- **Runs outside the cluster.** It lives on a separate home server, takes no
  memory from the node, and keeps working (and says so) when the cluster is down.
- **No credentials in this repo.** The kubeconfig is generated at runtime from
  the cluster and written to a folder outside the repo with owner-only
  permissions. Commits are scanned for secrets by pre-commit and GitHub Actions.
- **Escaped output.** Everything that comes from the cluster is escaped before it
  reaches the page.
- **Private network only.** Never expose it to the internet. Use your home
  network or Tailscale, since logs and event messages can contain internal
  details.

## Setup

**Requirements:** a cluster you have admin `kubectl` access to, Docker on the
machine that will run PodYard, and metrics-server in the cluster for CPU and
memory numbers (PodYard still works without it).

1. **Create the read-only identity.** Apply a ServiceAccount named `podyard` in
   a `podyard` namespace, a ClusterRole with only `get`, `list` and `watch` on the
   resources above plus `get` on `pods/log`, a binding between them, and a
   `kubernetes.io/service-account-token` Secret named `podyard-token`. I manage
   these through ArgoCD.

2. **Generate the kubeconfig** on the machine where your admin `kubectl` works:
   ```
   mkdir -p ~/podyard-config
   ./make-kubeconfig.sh
   ```
   It writes `~/podyard-config/podyard.kubeconfig` (mode 600) and prints what the
   new identity can and cannot do. Check those lines before going further. Copy
   the file to the server that will run PodYard if that is a different machine.

3. **Build and run:**
   ```
   docker build -t podyard .
   docker run -d --name podyard --restart unless-stopped \
     --user "$(id -u):$(id -g)" -p 8090:8080 \
     -v "$HOME/podyard-config/podyard.kubeconfig:/kube/config:ro" \
     -e KUBECONFIG=/kube/config -e PODYARD_CLUSTER=my-cluster podyard
   ```
   `--user` runs it as you rather than root, and `:ro` mounts the kubeconfig
   read-only.

4. **Open** `http://<server-address>:8090`.

**Rotating the token:** delete the `podyard/podyard-token` Secret (or let your
GitOps tool recreate it), run `make-kubeconfig.sh` again, and restart the
container.

## Settings

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `PODYARD_CLUSTER` | my-cluster | Name shown in the header |
| `PODYARD_CACHE_SECONDS` | 5 | Minimum time between cluster reads |
| `PODYARD_LOG_LINES` | 60 | Lines shown per log request |

## Built with

Python, FastAPI, the official Kubernetes Python client, and a single static HTML
page. No database and no build step.

## Roadmap

- **An app team view:** one card per app with plain-English status ("Running
  fine", "Restarting a lot", "Cannot start: image not found"), last deploy time
  and restart count, so people outside the platform team can check their app
  without `kubectl`.
- **Ship the RBAC manifests in this repo** so setup step 1 is a single
  `kubectl apply`.
- **A Helm chart** for running PodYard inside the cluster with its own
  read-only ServiceAccount.

## License

MIT. See [LICENSE](LICENSE).
