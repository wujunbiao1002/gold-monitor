#!/usr/bin/env bash
# Run on the release runner. The server owns its .env, data and logs.
set -euo pipefail
umask 077

# Normalize single-line settings pasted from Windows and report names only.
trim() {
  local value=$1
  value="${value#"${value%%[![:space:]]*}"}"
  printf '%s' "${value%"${value##*[![:space:]]}"}"
}
DEPLOY_SERVER_HOST=$(trim "${DEPLOY_SERVER_HOST:-}")
DEPLOY_SERVER_USER=$(trim "${DEPLOY_SERVER_USER:-}")
base=$(trim "${DEPLOY_SERVER_PATH:-}")
base=${base%/}
port=$(trim "${DEPLOY_SERVER_PORT:-22}")
invalid=0
invalid_setting() {
  echo "::error::Missing or invalid Actions setting: $1" >&2
  invalid=1
}
[[ $DEPLOY_SERVER_HOST =~ ^[a-zA-Z0-9][a-zA-Z0-9.:-]*$ ]] || invalid_setting DEPLOY_SERVER_HOST
[[ $DEPLOY_SERVER_USER =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]] || invalid_setting DEPLOY_SERVER_USER
[[ $port =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || invalid_setting DEPLOY_SERVER_PORT
[[ -n ${DEPLOY_SERVER_SSH_SECRET_KEY:-} ]] || invalid_setting DEPLOY_SERVER_SSH_SECRET_KEY
[[ -n ${DEPLOY_SERVER_KNOWN_HOSTS:-} ]] || invalid_setting DEPLOY_SERVER_KNOWN_HOSTS
(( invalid == 0 )) || exit 1
port=$((10#$port))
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
# A raw server .pub line has no host field. Keep existing known_hosts entries intact.
target_host=$DEPLOY_SERVER_HOST
if [[ $port != 22 ]]; then
  target_host="[$DEPLOY_SERVER_HOST]:$port"
fi
printf '%s\n' "$DEPLOY_SERVER_KNOWN_HOSTS" | tr -d '\r' | awk -v target="$target_host" '
  $1 ~ /^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521))$/ {
    print target, $1, $2
    next
  }
  { print }
' > "$local_dir/known_hosts"
if ! ssh-keygen -F "$target_host" -f "$local_dir/known_hosts" >/dev/null 2>&1; then
  echo '::error::DEPLOY_SERVER_KNOWN_HOSTS must contain a server public key or an entry matching the SSH host and port.' >&2
  exit 1
fi
unset DEPLOY_SERVER_SSH_SECRET_KEY

if [[ -z ${DEPLOY_SERVER_PATH:-} ]]; then
  # An existing service can supply its directory without publishing the server layout.
  echo 'Using the existing Compose working directory'
  base=$(remote "sudo -n docker inspect --format '{{ if eq (index .Config.Labels \"com.docker.compose.project\") \"gold-monitor\" }}{{ index .Config.Labels \"com.docker.compose.project.working_dir\" }}{{ end }}' gold-monitor") || {
    status=$?
    if [[ $status == 255 ]]; then
      echo '::error::SSH connection failed. Check the pinned server key, port and login credentials.' >&2
    else
      echo '::error::Cannot inspect the current container. Check sudo and Docker, or set DEPLOY_SERVER_PATH for the first installation.' >&2
    fi
    exit 1
  }
else
  echo 'Using the directory configured by DEPLOY_SERVER_PATH'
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
sed "s|ghcr.io/wujunbiao1002/gold-monitor/runtime:latest|$DEPLOY_IMAGE|" deploy/gold-monitor.compose.yml \
  | remote "sudo -n tee '$stage' >/dev/null"
printf '%s' "$REGISTRY_TOKEN" | remote "sudo -n docker --config '$remote_dir' login ghcr.io -u '$GITHUB_ACTOR' --password-stdin"
unset REGISTRY_TOKEN

# Resolve the env file and both bind mounts relative to the persistent directory.
compose="sudo -n env DEPLOY_IMAGE='$DEPLOY_IMAGE' docker --config '$remote_dir' compose --project-directory '$base' -p gold-monitor -f '$stage'"
echo "Validating Compose configuration"
remote "$compose config --quiet" || { echo "::error::Cannot validate remote Compose configuration."; exit 1; }
echo "Pulling verified image"
remote "$compose pull gold-monitor" || { echo "::error::Cannot pull the release image on the server."; exit 1; }
echo "Updating gold-monitor and waiting for process health"
remote "$compose up -d --no-deps --wait --wait-timeout 120 gold-monitor" || { echo "::error::Service did not reach a healthy state."; exit 1; }
remote "sudo -n install -m 600 '$stage' '$base/compose.yml'"
