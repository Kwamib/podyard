#!/bin/sh
# Build a kubeconfig that can ONLY do what the podyard ServiceAccount allows
# (civicgrid-gitops infra/podyard/rbac.yaml): look, never change.
# Run on the laptop, where your normal admin kubectl works. Writes the file
# with mode 600 and checks the permissions before you copy it anywhere.
#
#   mkdir -p ~/podyard-config && ./make-kubeconfig.sh
#   (writes ~/podyard-config/podyard.kubeconfig unless you pass a path)
set -eu
OUT=${1:-$HOME/podyard-config/podyard.kubeconfig}
SERVER=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
CA=$(kubectl -n podyard get secret podyard-token -o jsonpath='{.data.ca\.crt}')
TOKEN=$(kubectl -n podyard get secret podyard-token -o jsonpath='{.data.token}' | base64 -d)
[ -n "$SERVER" ] && [ -n "$CA" ] && [ -n "$TOKEN" ] || { echo "missing server, CA or token (is infra/podyard synced?)"; exit 1; }
umask 077
cat > "$OUT" <<KUBE
apiVersion: v1
kind: Config
clusters:
- name: civicgrid-prod
  cluster:
    server: $SERVER
    certificate-authority-data: $CA
users:
- name: podyard
  user:
    token: $TOKEN
contexts:
- name: podyard
  context:
    cluster: civicgrid-prod
    user: podyard
current-context: podyard
KUBE
echo "wrote $OUT (only you can read it)"
echo "permission check (expect yes, yes, no, no, no):"
for check in "list pods -A" "get pods/log -A" "get secrets -A" "delete pods -A" "create pods/exec -A"; do
  # shellcheck disable=SC2086
  printf '  %-22s %s\n' "$check" "$(KUBECONFIG=$OUT kubectl auth can-i $check 2>/dev/null || true)"
done
