#!/usr/bin/env bash
# Register globus-sdk-mcp with a Docker sandbox ("sbx") for a live agent run, replacing any earlier
# registration under the same name. Everything is read from environment variables, so nothing here
# is specific to one machine or account.
#
#   export GLOBUS_CLIENT_ID=...  GLOBUS_CLIENT_SECRET=...   # a client that can use the test collections
#   export SBX_SANDBOX=my-sandbox
#   tests/live-agent-runs/sbx-add.sh
#
# Required:
#   GLOBUS_CLIENT_ID, GLOBUS_CLIENT_SECRET   credentials the server uses (neither may contain a comma)
#   SBX_SANDBOX                              the sandbox to load the server into
# Optional:
#   GSM_WARDEN   warden file to run under (default: warden.yaml next to this script; "none" for no warden)
#   GSM_ARGS     extra server arguments, comma separated (e.g. "--services,transfer,--max-access,read")
#   GSM_COMMAND  how to start the server, comma separated
#                (default: uv,run,--directory,<repo root>,globus-sdk-mcp)
#   GSM_NAME     name to register the server under (default: gsm)
#   DRY_RUN=1    print the commands (with the secret hidden) instead of running them
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"

missing=()
for var in GLOBUS_CLIENT_ID GLOBUS_CLIENT_SECRET SBX_SANDBOX; do
  [[ -n "${!var:-}" ]] || missing+=("$var")
done
if ((${#missing[@]})); then
  echo "error: set ${missing[*]} (see the comments at the top of this script)" >&2
  exit 1
fi
for var in GLOBUS_CLIENT_ID GLOBUS_CLIENT_SECRET; do
  [[ "${!var}" != *,* ]] || { echo "error: $var must not contain a comma" >&2; exit 1; }
done

name="${GSM_NAME:-gsm}"
warden="${GSM_WARDEN:-$here/warden.yaml}"
command_="${GSM_COMMAND:-uv,run,--directory,$root,globus-sdk-mcp}"

args="GLOBUS_CLIENT_ID=$GLOBUS_CLIENT_ID,GLOBUS_CLIENT_SECRET=$GLOBUS_CLIENT_SECRET,$command_"
if [[ "$warden" != none ]]; then
  [[ -f "$warden" ]] || { echo "error: no warden file at $warden" >&2; exit 1; }
  args+=",--warden,$(cd "$(dirname "$warden")" && pwd)/$(basename "$warden")"
fi
[[ -z "${GSM_ARGS:-}" ]] || args+=",$GSM_ARGS"

run() {
  if [[ -n "${DRY_RUN:-}" ]]; then
    printf '%q ' "$@" | sed "s|$GLOBUS_CLIENT_SECRET|<secret>|g"; echo
  else
    "$@"
  fi
}

run sbx mcp remove "$name" || true   # fine if it was not registered yet
run sbx mcp add "$name" --command /usr/bin/env --args "$args"
run sbx mcp load "$name" --sandbox "$SBX_SANDBOX"
