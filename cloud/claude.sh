#!/usr/bin/env bash
# Claude Code-specific wrapper around cloud/setup.sh.
#
# Runs cloud/setup.sh with PRUNE_DOCKER=0, copies any Claude Code plugin
# marketplaces baked into pulled $WORKSPACES images (see workspace-image.yml's
# claude-marketplaces input), configures ~/.claude/settings.json (toolchain env,
# SessionStart hook sourcing the shell profile into CLAUDE_ENV_FILE, and
# marketplace plugin enablement), and prunes Docker images if WORKSPACES was
# set.
#
# Usage:
#   # Workspace-image mode (Claude Code on the web):
#   WORKSPACES="ghcr.io/embarrasdf/embarrasdf-workspace:latest" \
#     GHCR_TOKEN="..." bash claude.sh
#
#   # Lightweight mode (no Docker / GHCR_TOKEN):
#   bash claude.sh

set -uo pipefail

DEVOPS_REF="${DEVOPS_REF:-main}"
DEVOPS_RAW_BASE="${DEVOPS_RAW_BASE:-https://raw.githubusercontent.com/embarrasdf/devops/${DEVOPS_REF}}"
export DEVOPS_REF DEVOPS_RAW_BASE

if [ "$(id -u)" -eq 0 ]; then
  PROFILE_FILE=/etc/profile.d/zz-android-build.sh
  MARKETPLACES_DIR=/opt/claude-marketplaces
else
  PROFILE_FILE="$HOME/.android-build-env.sh"
  MARKETPLACES_DIR="$HOME/.local/share/claude-marketplaces"
fi

if [ -d /var/log ] && [ -w /var/log ]; then
  LOG_FILE=/var/log/cloud-setup.log
  STATUS_FILE=/var/log/cloud-setup.status
else
  LOG_FILE="$HOME/.cloud-setup.log"
  STATUS_FILE="$HOME/.cloud-setup.status"
fi

script_dir=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

WORK_TMP=""
if [ -n "$script_dir" ] && [ -f "$script_dir/setup.sh" ]; then
  setup_script="$script_dir/setup.sh"
else
  WORK_TMP="$(mktemp -d)"
  setup_script="$WORK_TMP/setup.sh"
  if ! curl -fsSL "${DEVOPS_RAW_BASE}/cloud/setup.sh" -o "$setup_script"; then
    msg="error: couldn't fetch ${DEVOPS_RAW_BASE}/cloud/setup.sh"
    echo "==> $(date -u +%H:%M:%S) $msg" | tee "$LOG_FILE" >&2
    echo "failed $(date -u +%Y-%m-%dT%H:%M:%SZ) Fetching cloud/setup.sh (exit 1)" > "$STATUS_FILE"
    rm -rf "$WORK_TMP"
    exit 1
  fi
fi

PRUNE_DOCKER=0 bash "$setup_script"
setup_status=$?

setup_state=""
setup_detail=""
if [ -f "$STATUS_FILE" ]; then
  read -r setup_state _ setup_detail < "$STATUS_FILE" || true
fi

exec > >(tee -a "$LOG_FILE") 2>&1

log() { echo "==> $(date -u +%H:%M:%S) $*"; }
set_status() { echo "$1 $(date -u +%Y-%m-%dT%H:%M:%SZ) $2" > "$STATUS_FILE"; }
step() { set_status running "$*"; log "$*"; current_step="$*"; }

current_step=""
failed_step=""
claude_failed=0
degraded=""
if [ "$setup_state" = "degraded" ] && [ -n "$setup_detail" ]; then
  degraded="$setup_detail"
fi

finish() {
  local code=$?
  [ -n "$WORK_TMP" ] && rm -rf "$WORK_TMP"
  if [ "$code" -ne 0 ]; then
    if [ "$claude_failed" -eq 1 ]; then
      set_status failed "${failed_step:-$current_step} (exit ${code})"
    elif [ "$setup_status" -ne 0 ] && [ -n "$setup_detail" ]; then
      set_status failed "$setup_detail"
    else
      set_status failed "${failed_step:-${current_step:-cloud/setup.sh}} (exit ${code})"
    fi
  elif [ -n "$degraded" ]; then
    set_status degraded "${degraded#; }"
  else
    set_status ok ""
  fi
  log "Claude Code setup finished after ${SECONDS}s: $(cut -d' ' -f1,3- "$STATUS_FILE")"
}
trap finish EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

status="$setup_status"

# Claude Code plugin marketplaces that workspace images carry, such as
# embarrasdf/harness (see workspace-image.yml's claude-marketplaces).
if [ -n "${WORKSPACES:-}" ]; then
  step "Copying Claude Code marketplaces"
  mkdir -p "$MARKETPLACES_DIR"
  find "$MARKETPLACES_DIR" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  for image in $WORKSPACES; do
    if docker image inspect "$image" >/dev/null 2>&1; then
      cid="$(docker create "$image")" || continue
      docker cp "$cid:/opt/claude-marketplaces/." "$MARKETPLACES_DIR/" 2>/dev/null || true
      docker rm "$cid" >/dev/null
    fi
  done
fi

# Claude Code's user settings, which apply in every session whatever folder it
# starts in. A session with several repos starts in the folder they're cloned
# into, where no repo's own .claude/ is read.
# - Its Bash tool doesn't read the shell profile: commands start from the PATH
#   the session was launched with. Source the profile written by setup.sh /
#   apply.sh to populate toolchain variables in env, and add a SessionStart hook
#   that sources the profile into CLAUDE_ENV_FILE, which Claude Code sources
#   before each Bash command. That puts the JDK and platform-tools first on
#   PATH; env can only replace PATH, which would pin the base image's PATH here.
# - Register each marketplace and enable all its plugins. Claude Code loads
#   plugins from a directory marketplace in place, so nothing is installed now,
#   when the claude CLI may not be there yet.
step "Writing Claude Code settings"
if [ -f "$PROFILE_FILE" ]; then
  # shellcheck disable=SC1090
  . "$PROFILE_FILE"
fi

if ! python3 - "$HOME/.claude/settings.json" "$MARKETPLACES_DIR" "$PROFILE_FILE" <<'EOF'
import json, os, sys

path, marketplaces, profile = sys.argv[1:]
settings = json.load(open(path)) if os.path.exists(path) else {}

env = settings.setdefault("env", {})
for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "JAVA_HOME", "CHROME_BIN"):
    val = os.environ.get(key)
    if val:
        env[key] = val

session_start = settings.setdefault("hooks", {}).setdefault("SessionStart", [])
# Replace any hook a snapshot from an earlier run may already have.
session_start[:] = [
    group for group in session_start
    if not any(
        marker in hook.get("command", "")
        for hook in group.get("hooks", [])
        for marker in (profile, "zz-android-build.sh", "android-build-env.sh")
    )
]
session_start.append({"hooks": [{
    "type": "command",
    # Resuming a session runs the hook again on the same file.
    "command": f'[ -z "$CLAUDE_ENV_FILE" ] || grep -qxF ". {profile}" "$CLAUDE_ENV_FILE" 2>/dev/null'
               f' || echo ". {profile}" >> "$CLAUDE_ENV_FILE"',
}]})

if os.path.isdir(marketplaces):
    for repo in sorted(os.listdir(marketplaces)):
        root = os.path.join(marketplaces, repo)
        if not os.path.isdir(root):
            continue
        manifest = os.path.join(root, ".claude-plugin", "marketplace.json")
        if not os.path.isfile(manifest):
            print(f"==> warning: {root} has no .claude-plugin/marketplace.json; skipping it")
            continue
        marketplace = json.load(open(manifest))
        name = marketplace["name"]
        settings.setdefault("extraKnownMarketplaces", {})[name] = {
            "source": {"source": "directory", "path": root}
        }
        for plugin in marketplace.get("plugins", []):
            settings.setdefault("enabledPlugins", {})[f"{plugin['name']}@{name}"] = True
        print(f"==> Claude Code marketplace {name} from {repo}")

os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path, "w") as f:
    json.dump(settings, f, indent=2)
    f.write("\n")
EOF
then
  status=1
  claude_failed=1
  : "${failed_step:=$current_step}"
fi

# Free the disk: the snapshot only needs the copied files.
if [ -n "${WORKSPACES:-}" ]; then
  step "Removing Docker images"
  docker system prune -af >/dev/null 2>&1 || true
fi

exit "$status"
