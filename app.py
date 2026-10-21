"""PodYard: a read-only, at-a-glance view of a Kubernetes cluster.

Runs outside the cluster (on Anansi) with a kubeconfig whose only identity is
the `podyard` ServiceAccount (civicgrid-gitops infra/podyard/rbac.yaml). That
account can look at pods, nodes, events, workloads, metrics and ArgoCD apps,
and read one pod's logs on request. It cannot change anything, read secrets
or exec into pods, so a bug here cannot break the cluster.

    GET /             the dashboard (static/index.html)
    GET /api/state    one snapshot of the cluster, cached for CACHE_SECONDS
    GET /api/logs     the last lines of one pod's logs, on demand
    GET /healthz      liveness for Docker
"""

import os
import re
import threading
import time
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from kubernetes import client, config
from kubernetes.client.rest import ApiException

CLUSTER_NAME = os.environ.get("PODYARD_CLUSTER", "civicgrid-prod")
CACHE_SECONDS = float(os.environ.get("PODYARD_CACHE_SECONDS", "5"))
LOG_LINES = int(os.environ.get("PODYARD_LOG_LINES", "60"))
TIMEOUT = 10  # seconds per Kubernetes API call
STATIC = os.path.join(os.path.dirname(__file__), "static")

# A Kubernetes object name (RFC 1123); anything else is refused before it
# reaches the API.
NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")


def load_config():
    if os.environ.get("KUBECONFIG") or os.path.exists(os.path.expanduser("~/.kube/config")):
        config.load_kube_config()
    else:
        config.load_incluster_config()


load_config()
core = client.CoreV1Api()
apps = client.AppsV1Api()
custom = client.CustomObjectsApi()

app = FastAPI(title="PodYard", docs_url=None, redoc_url=None)


# ---------- quantities ----------
_SUFFIX = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40,
           "k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}


def mem_bytes(q):
    """'128Mi' -> 134217728. None or junk -> 0."""
    if not q:
        return 0
    m = re.fullmatch(r"([0-9.]+)([A-Za-z]*)", str(q))
    if not m:
        return 0
    num, suf = float(m.group(1)), m.group(2)
    return int(num * _SUFFIX.get(suf, 1))


def cpu_millicores(q):
    """'250m' -> 250, '1' -> 1000, '123456789n' -> 123."""
    if not q:
        return 0
    s = str(q)
    if s.endswith("n"):
        return int(float(s[:-1]) / 1e6)
    if s.endswith("u"):
        return int(float(s[:-1]) / 1e3)
    if s.endswith("m"):
        return int(float(s[:-1]))
    return int(float(s) * 1000)


def ts(dt):
    return dt.astimezone(timezone.utc).isoformat() if dt else None


# ---------- pod status, the way kubectl shows it ----------
def pod_status(p):
    if p.metadata.deletion_timestamp:
        return "Terminating"
    for cs in (p.status.init_container_statuses or []) + (p.status.container_statuses or []):
        st = cs.state
        if st and st.waiting and st.waiting.reason and st.waiting.reason != "PodInitializing":
            return st.waiting.reason          # CrashLoopBackOff, ImagePullBackOff...
        if st and st.terminated and st.terminated.reason and p.status.phase not in ("Succeeded",):
            if st.terminated.exit_code:
                return st.terminated.reason   # Error, OOMKilled
    phase = p.status.phase or "Unknown"
    if phase == "Succeeded":
        return "Completed"
    if phase == "Running":
        ready = all(cs.ready for cs in (p.status.container_statuses or []))
        return "Running" if ready else "NotReady"
    return phase                              # Pending, Failed, Unknown


def owner_of(p):
    refs = p.metadata.owner_references or []
    if not refs:
        return None
    r = refs[0]
    kind, name = r.kind, r.name
    if kind == "ReplicaSet":                  # deploy/foo-6d4b9 -> deploy/foo
        kind, name = "Deployment", name.rsplit("-", 1)[0]
    if kind == "Job" and re.search(r"-\d{6,}$", name):
        kind, name = "CronJob", name.rsplit("-", 1)[0]
    return f"{kind}/{name}"


# ---------- snapshot ----------
def snapshot():
    now = datetime.now(timezone.utc)
    nodes_raw = core.list_node(_request_timeout=TIMEOUT).items
    pods_raw = core.list_pod_for_all_namespaces(_request_timeout=TIMEOUT).items

    pod_use, node_use = {}, {}
    try:
        for m in custom.list_cluster_custom_object("metrics.k8s.io", "v1beta1", "pods",
                                                   _request_timeout=TIMEOUT)["items"]:
            key = (m["metadata"]["namespace"], m["metadata"]["name"])
            pod_use[key] = (sum(cpu_millicores(c["usage"].get("cpu")) for c in m["containers"]),
                            sum(mem_bytes(c["usage"].get("memory")) for c in m["containers"]))
        for m in custom.list_cluster_custom_object("metrics.k8s.io", "v1beta1", "nodes",
                                                   _request_timeout=TIMEOUT)["items"]:
            node_use[m["metadata"]["name"]] = (cpu_millicores(m["usage"].get("cpu")),
                                               mem_bytes(m["usage"].get("memory")))
    except ApiException:
        pass                                   # metrics-server down: show the rest

    pods = []
    req = {}
    for p in pods_raw:
        cpu_r = sum(cpu_millicores((c.resources.requests or {}).get("cpu"))
                    for c in p.spec.containers if c.resources)
        mem_r = sum(mem_bytes((c.resources.requests or {}).get("memory"))
                    for c in p.spec.containers if c.resources)
        mem_l = sum(mem_bytes((c.resources.limits or {}).get("memory"))
                    for c in p.spec.containers if c.resources and c.resources.limits)
        status = pod_status(p)
        node = p.spec.node_name
        if node and status not in ("Completed", "Failed"):
            r = req.setdefault(node, [0, 0])
            r[0] += cpu_r
            r[1] += mem_r
        use = pod_use.get((p.metadata.namespace, p.metadata.name))
        start = p.status.start_time or p.metadata.creation_timestamp
        pods.append({
            "ns": p.metadata.namespace,
            "name": p.metadata.name,
            "node": node,
            "status": status,
            "restarts": sum(cs.restart_count for cs in (p.status.container_statuses or [])),
            "age_s": int((now - start).total_seconds()) if start else None,
            "owner": owner_of(p),
            "images": [c.image for c in p.spec.containers],
            "containers": [c.name for c in p.spec.containers],
            "cpu_req_m": cpu_r, "mem_req": mem_r, "mem_limit": mem_l,
            "cpu_use_m": use[0] if use else None, "mem_use": use[1] if use else None,
        })

    nodes = []
    for n in nodes_raw:
        ready = any(c.type == "Ready" and c.status == "True" for c in (n.status.conditions or []))
        alloc = n.status.allocatable or {}
        use = node_use.get(n.metadata.name)
        r = req.get(n.metadata.name, [0, 0])
        labels = n.metadata.labels or {}
        nodes.append({
            "name": n.metadata.name,
            "ready": ready,
            "unschedulable": bool(n.spec.unschedulable),
            "size": labels.get("node.kubernetes.io/instance-type") or labels.get("beta.kubernetes.io/instance-type"),
            "kubelet": n.status.node_info.kubelet_version if n.status.node_info else None,
            "cpu_alloc_m": cpu_millicores(alloc.get("cpu")),
            "mem_alloc": mem_bytes(alloc.get("memory")),
            "pods_alloc": int(alloc.get("pods") or 0),
            "cpu_req_m": r[0], "mem_req": r[1],
            "cpu_use_m": use[0] if use else None, "mem_use": use[1] if use else None,
        })

    workloads = []
    for d in apps.list_deployment_for_all_namespaces(_request_timeout=TIMEOUT).items:
        workloads.append({"kind": "Deployment", "ns": d.metadata.namespace, "name": d.metadata.name,
                          "desired": d.spec.replicas or 0, "ready": d.status.ready_replicas or 0,
                          "images": [c.image for c in d.spec.template.spec.containers]})
    for s in apps.list_stateful_set_for_all_namespaces(_request_timeout=TIMEOUT).items:
        workloads.append({"kind": "StatefulSet", "ns": s.metadata.namespace, "name": s.metadata.name,
                          "desired": s.spec.replicas or 0, "ready": s.status.ready_replicas or 0,
                          "images": [c.image for c in s.spec.template.spec.containers]})
    for s in apps.list_daemon_set_for_all_namespaces(_request_timeout=TIMEOUT).items:
        workloads.append({"kind": "DaemonSet", "ns": s.metadata.namespace, "name": s.metadata.name,
                          "desired": s.status.desired_number_scheduled or 0,
                          "ready": s.status.number_ready or 0,
                          "images": [c.image for c in s.spec.template.spec.containers]})

    argo = []
    try:
        for a in custom.list_namespaced_custom_object("argoproj.io", "v1alpha1", "argocd", "applications",
                                                      _request_timeout=TIMEOUT)["items"]:
            st = a.get("status", {})
            argo.append({"name": a["metadata"]["name"],
                         "sync": st.get("sync", {}).get("status", "Unknown"),
                         "health": st.get("health", {}).get("status", "Unknown"),
                         "revision": (st.get("sync", {}).get("revision") or "")[:7]})
    except ApiException:
        pass

    events = []
    for e in core.list_event_for_all_namespaces(_request_timeout=TIMEOUT).items:
        when = e.last_timestamp or e.event_time or e.metadata.creation_timestamp
        events.append({"time": ts(when), "type": e.type, "reason": e.reason,
                       "object": f"{(e.involved_object.kind or '').lower()}/{e.involved_object.name}",
                       "ns": e.involved_object.namespace, "message": e.message, "count": e.count})
    events.sort(key=lambda x: x["time"] or "", reverse=True)

    return {"cluster": CLUSTER_NAME, "connected": True, "at": ts(now), "nodes": nodes, "pods": pods,
            "workloads": sorted(workloads, key=lambda w: (w["ns"], w["name"])),
            "argo": sorted(argo, key=lambda a: a["name"]), "events": events[:15]}


_cache = {"at": 0.0, "data": None, "error": None}
_lock = threading.Lock()


@app.get("/api/state")
def state():
    with _lock:
        if time.time() - _cache["at"] >= CACHE_SECONDS:
            try:
                _cache["data"], _cache["error"] = snapshot(), None
            except Exception as e:  # cluster unreachable, token revoked, timeout
                _cache["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            _cache["at"] = time.time()
        if _cache["error"]:
            body = dict(_cache["data"] or {"cluster": CLUSTER_NAME, "nodes": [], "pods": [],
                                           "workloads": [], "argo": [], "events": []})
            body.update(connected=False, error=_cache["error"])
            return JSONResponse(body)
        return JSONResponse(_cache["data"])


@app.get("/api/logs", response_class=PlainTextResponse)
def logs(ns: str = Query(...), pod: str = Query(...), container: str | None = None):
    for v in (ns, pod) + ((container,) if container else ()):
        if not NAME_RE.match(v):
            raise HTTPException(400, "bad name")
    try:
        return core.read_namespaced_pod_log(pod, ns, container=container, tail_lines=LOG_LINES,
                                            limit_bytes=64 * 1024, _request_timeout=TIMEOUT)
    except ApiException as e:
        raise HTTPException(e.status or 502, "logs unavailable")


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    return "ok"


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))
