#!/usr/bin/env bash
set -Eeuo pipefail

# Docker Compose ignores a file-secret mode outside Swarm. Set host metadata
# before recreating web or worker; key contents are never read or replaced.
secret_path="${1:-${GITHUB_PRIVATE_KEY_HOST_PATH:-}}"
service_group="${GITHUB_APP_SECRET_GROUP:-inryeok-worker}"
expected_gid="${GITHUB_APP_SECRET_GID:-10001}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "run as root" >&2
  exit 2
fi
if [[ -z "${secret_path}" || ! -f "${secret_path}" ]]; then
  echo "GitHub App private key file is required" >&2
  exit 2
fi

actual_gid="$(getent group "${service_group}" | awk -F: '{print $3}')"
if [[ "${actual_gid}" != "${expected_gid}" ]]; then
  echo "GitHub App secret group GID does not match the expected worker GID" >&2
  exit 2
fi

chown root:"${service_group}" -- "${secret_path}"
chmod 0640 -- "${secret_path}"

read -r owner group mode < <(stat -c '%U %G %a' -- "${secret_path}")
if [[ "${owner}" != "root" || "${group}" != "${service_group}" || "${mode}" != "640" ]]; then
  echo "GitHub App private key permissions could not be verified" >&2
  exit 1
fi
