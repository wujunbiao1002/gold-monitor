#!/usr/bin/env bash
# Run on the release runner. The server owns its .env, data and logs.
set -euo pipefail
umask 077

base=${DEPLOY_SERVER_PATH%/}
port=${DEPLOY_SERVER_PORT:-22}
[[ $DEPLOY_SERVER_HOST =~ ^[a-zA-Z0-9][a-zA-Z0-9.:-]*$ &&
   $DEPLOY_SERVER_USER =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ &&
   $port =~ ^[0-9]{1,5}$ && -n $DEPLOY_SERVER_SSH_SECRET_KEY ]] || {
  echo '::error::Missing or invalid SSH configuration. Check DEPLOY_SERVER_HOST, PORT, USER and SSH_SECRET_KEY.' >&2
  exit 1
}
[[ $DEPLOY_IMAGE =~ ^ghcr.io/[a-z0-9._-]+/[a-z0-9._-]+(/runtime)?:[0-9a-f]{40}$ &&
   $GITHUB_ACTOR =~ ^[a-zA-Z0-9_-]+(\[bot\])?$ && -n $REGISTRY_TOKEN ]]

local_dir=$(mktemp -d)
remote_dir=
remote() {
  ssh -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=15 \
    -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o "UserKnownHostsFile=$local_dir/known_hosts" \
    -i "$local_dir/key" -p "$port" -l "$DEPLOY_SERVER_USER" "$DEPLOY_SERVER_HOST" "$@"
}
cleanup() {
  if [[ $remote_dir =~ ^/tmp/gold-monitor\.[[:alnum:]]{8}$ ]]; then
    remote "sudo -n rm -rf -- '$remote_dir'" || true
  fi
  rm -f -- "$local_dir/key" "$local_dir/known_hosts"
  rmdir -- "$local_dir"
}
trap cleanup EXIT
printf '%s\n' "$DEPLOY_SERVER_SSH_SECRET_KEY" | tr -d '\r' > "$local_dir/key"
if [[ -z $DEPLOY_SERVER_KNOWN_HOSTS ]]; then
  echo '::error::Set DEPLOY_SERVER_KNOWN_HOSTS to a verified host key before deployment.' >&2
  exit 1
fi
printf '%s\n' "$DEPLOY_SERVER_KNOWN_HOSTS" | tr -d '\r' > "$local_dir/known_hosts"
unset DEPLOY_SERVER_SSH_SECRET_KEY

if [[ -z $base ]]; then
  # An existing service can supply its directory without publishing the server layout.
  base=$(remote "sudo -n docker inspect --format '{{ if eq (index .Config.Labels \"com.docker.compose.project\") \"gold-monitor\" }}{{ index .Config.Labels \"com.docker.compose.project.working_dir\" }}{{ end }}' gold-monitor") || {
    echo '::error::Set DEPLOY_SERVER_PATH when installing for the first time.' >&2
    exit 1
  }
fi
[[ $base =~ ^(/[a-zA-Z0-9_.-]+)+$ && $base/ != */../* && $base/ != */./* ]] || {
  echo '::error::Invalid DEPLOY_SERVER_PATH. Use an absolute service directory.' >&2
  exit 1
}
if [[ ${GITHUB_ACTIONS:-} == true ]]; then
  printf '::add-mask::%s\n' "$base"
fi
remote "sudo -n test -r '$base/.env'" || {
  echo '::error::The deployment account cannot read the service .env via sudo -n.' >&2
  exit 1
}
remote_dir=$(remote 'sudo -n mktemp -d /tmp/gold-monitor.XXXXXXXX')
[[ $remote_dir =~ ^/tmp/gold-monitor\.[[:alnum:]]{8}$ ]]
stage="$remote_dir/compose.yml"
# Preserve the verified image on a manual restart, including a different package.
sed "s|ghcr.io/wujunbiao1002/gold-monitor:latest|$DEPLOY_IMAGE|" deploy/gold-monitor.compose.yml \
  | remote "sudo -n tee '$stage' >/dev/null"
printf '%s' "$REGISTRY_TOKEN" | remote "sudo -n docker --config '$remote_dir' login ghcr.io -u '$GITHUB_ACTOR' --password-stdin"
unset REGISTRY_TOKEN

# Resolve the env file and both bind mounts relative to the persistent directory.
compose="sudo -n env DEPLOY_IMAGE='$DEPLOY_IMAGE' docker --config '$remote_dir' compose --project-directory '$base' -p gold-monitor -f '$stage'"
echo "Validating Compose configuration"
remote "$compose config --quiet"
echo "Pulling verified image"
remote "$compose pull gold-monitor"
echo "Updating gold-monitor and waiting for process health"
remote "$compose up -d --no-deps --wait --wait-timeout 120 gold-monitor"
remote "sudo -n install -m 600 '$stage' '$base/compose.yml'"
