#!/usr/bin/env bash
# Refresh the `tenzing` cluster/user/context in the local kubeconfig from a k3s
# server's /etc/rancher/k3s/k3s.yaml. k3s renews that admin client cert itself
# (it's valid for a year), so the local copy expires and needs re-fetching -
# kubectl then fails with "the server has asked for the client to provide
# credentials".
#
# Only the `tenzing` entries are replaced; other contexts (edmund, ...) and the
# current context are left alone. The previous file is kept as config.bak-<ts>.
#
# Usage: update-kubeconfig-tenzing.sh [server-node]   (default: tenzing-noble-03)
# Env:   KUBECONFIG_FILE (default ~/.kube/config)

set -euo pipefail

node="${1:-tenzing-noble-03}"
name=tenzing
target="${KUBECONFIG_FILE:-$HOME/.kube/config}"

umask 077
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "Fetching k3s.yaml from $node..."
# -n: fail instead of prompting if sudo wants a password (no tty here).
ssh "$node" 'sudo -n cat /etc/rancher/k3s/k3s.yaml' > "$tmp/k3s.yaml"

# k3s names everything `default` and points at 127.0.0.1. Rename to $name and
# use the node's tailnet name (it's in the server cert's SANs).
sed -E \
  -e "s#^([[:space:]]*-?[[:space:]]*)(name|cluster|user|current-context): default\$#\1\2: $name#" \
  -e "s#server: https://(127\.0\.0\.1|localhost):6443#server: https://$node:6443#" \
  "$tmp/k3s.yaml" > "$tmp/new.yaml"

# Sanity-check the rewrite before touching the real kubeconfig.
for kind in clusters users contexts; do
  got="$(kubectl --kubeconfig "$tmp/new.yaml" config view -o jsonpath="{.$kind[*].name}")"
  [[ "$got" == "$name" ]] || { echo "unexpected $kind in k3s.yaml: '$got'" >&2; exit 1; }
done
kubectl --kubeconfig "$tmp/new.yaml" --request-timeout=10s get --raw /version > /dev/null \
  || { echo "fetched credentials don't work against https://$node:6443" >&2; exit 1; }

mkdir -p "$(dirname "$target")"
if [[ -f "$target" ]]; then
  current="$(kubectl --kubeconfig "$target" config current-context 2>/dev/null || true)"
  cp -p "$target" "$target.bak-$(date +%Y%m%d%H%M%S)"
  # First file wins on name clashes, so the fresh tenzing entries replace the old.
  KUBECONFIG="$tmp/new.yaml:$target" kubectl config view --flatten > "$tmp/merged.yaml"
  if [[ -n "$current" ]]; then
    kubectl --kubeconfig "$tmp/merged.yaml" config use-context "$current" > /dev/null
  fi
else
  cp "$tmp/new.yaml" "$tmp/merged.yaml"
fi

install -m 600 "$tmp/merged.yaml" "$target"

expiry="$(kubectl --kubeconfig "$target" config view --raw \
  -o jsonpath="{.users[?(@.name==\"$name\")].user.client-certificate-data}" \
  | base64 -d | openssl x509 -noout -enddate)"
echo "Updated $name in $target; client cert valid until ${expiry#notAfter=}"
