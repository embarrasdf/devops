#!/usr/bin/env bash
# Sets up a cloud session VM for building the embarrasdf Kotlin Multiplatform
# repos. Works as either root or a non-root user, in two modes:
#
# 1. Workspace-image mode (WORKSPACES is set):
#      WORKSPACES="ghcr.io/embarrasdf/embarrasdf-workspace:latest" \
#        GHCR_TOKEN="..." bash setup.sh
#    Pulls one or more workspace images built by workspace-image.yml (falling
#    back to TOOLCHAIN if none can be pulled), extracts and runs
#    toolchain/session/apply.sh to install the JDK, Android SDK, git-lfs and
#    warm Gradle/Kotlin caches, and prunes Docker images unless PRUNE_DOCKER=0.
#    Registry access needs a classic GitHub token with only the read:packages
#    scope exported as GHCR_TOKEN; the docker login is kept on tmpfs so the
#    token never reaches a VM snapshot even if the script is killed mid-run.
#
# 2. Lightweight mode (WORKSPACES is unset — no Docker or GHCR_TOKEN needed):
#      bash setup.sh
#    Reads toolchain/versions.env (from a local sibling checkout if present,
#    else raw.githubusercontent.com/embarrasdf/devops/${DEVOPS_REF:-main}),
#    ensures git-lfs and any missing Android SDK packages are installed via the
#    android CLI, installs central-mirror.init.gradle.kts and
#    warningsAsErrors=false, and writes the shell profile + ~/.bashrc sourcing.
#
# Output goes to /var/log/cloud-setup.log (or ~/.cloud-setup.log if /var/log is
# not writable), and /var/log/cloud-setup.status (or ~/.cloud-setup.status)
# holds one line, "<state> <time> <detail>", with state one of:
#   running   the step in the detail was under way when the run stopped,
#             unless it's still going; a killed run is left like this
#   ok        everything installed
#   degraded  finished, but without something, such as a workspace image
#   failed    exited with an error, or was stopped by a signal
#
# For Claude Code on the web sessions (marketplaces + ~/.claude/settings.json),
# run cloud/claude.sh instead, which wraps this script.

set -uo pipefail

if [ -n "${WORKSPACES:-}" ]; then
  GHCR_TOKEN="${GHCR_TOKEN:?export GHCR_TOKEN in the setup script when WORKSPACES is set; see the header of this script}"
fi
# Used only if no workspace image can be pulled, such as before its first build.
TOOLCHAIN="${TOOLCHAIN:-ghcr.io/embarrasdf/kmp-toolchain:latest}"
DEVOPS_REF="${DEVOPS_REF:-main}"
DEVOPS_RAW_BASE="${DEVOPS_RAW_BASE:-https://raw.githubusercontent.com/embarrasdf/devops/${DEVOPS_REF}}"

is_root=0
if [ "$(id -u)" -eq 0 ]; then
  is_root=1
fi

if [ -d /var/log ] && [ -w /var/log ]; then
  LOG_FILE=/var/log/cloud-setup.log
  STATUS_FILE=/var/log/cloud-setup.status
  DOCKERD_LOG=/var/log/dockerd.log
else
  LOG_FILE="$HOME/.cloud-setup.log"
  STATUS_FILE="$HOME/.cloud-setup.status"
  DOCKERD_LOG="$HOME/.dockerd.log"
fi

script_dir=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

exec > >(tee "$LOG_FILE") 2>&1

log() { echo "==> $(date -u +%H:%M:%S) $*"; }
set_status() { echo "$1 $(date -u +%Y-%m-%dT%H:%M:%SZ) $2" > "$STATUS_FILE"; }
# Marks the start of a step, so a killed run's status names where it stopped.
step() { set_status running "$*"; log "$*"; current_step="$*"; }

current_step=""
# The first step that failed but let the run go on.
failed_step=""
degraded=""
DOCKER_CONFIG=""
WORK_TMP=""

finish() {
  local code=$?
  [ -n "$DOCKER_CONFIG" ] && rm -rf "$DOCKER_CONFIG"
  [ -n "$WORK_TMP" ] && rm -rf "$WORK_TMP"
  if [ "$code" -ne 0 ]; then
    set_status failed "${failed_step:-$current_step} (exit ${code})"
  elif [ -n "$degraded" ]; then
    set_status degraded "${degraded#; }"
  else
    set_status ok ""
  fi
  log "Setup finished after ${SECONDS}s: $(cut -d' ' -f1,3- "$STATUS_FILE")"
}
trap finish EXIT
# Without these, a run stopped by a signal reaches finish with status 0.
trap 'exit 143' TERM
trap 'exit 130' INT

log "Setup started $(date -u +%Y-%m-%dT%H:%M:%SZ)"

fetch_devops_file() { # <relative-path> <destination>
  local rel="$1" dest="$2"
  if [ -n "$script_dir" ] && [ -f "$script_dir/../$rel" ]; then
    cp "$script_dir/../$rel" "$dest"
  else
    curl -fsSL "${DEVOPS_RAW_BASE}/${rel}" -o "$dest"
  fi
}

run_workspace_image_mode() {
  if ! docker info >/dev/null 2>&1; then
    step "Starting Docker"
    dockerd >"$DOCKERD_LOG" 2>&1 &
    for _ in $(seq 30); do docker info >/dev/null 2>&1 && break; sleep 1; done
  fi

  # Earlier versions of this script logged in to ~/.docker and could leave the
  # token there when killed; drop that login if a snapshot still has it.
  docker logout ghcr.io >/dev/null 2>&1 || true

  step "Logging in to ghcr.io"
  if [ -d /dev/shm ] && [ -w /dev/shm ]; then
    DOCKER_CONFIG="$(mktemp -d /dev/shm/docker-config.XXXXXX)"
  else
    DOCKER_CONFIG="$(mktemp -d)"
  fi
  export DOCKER_CONFIG
  if ! printf '%s' "$GHCR_TOKEN" | docker login ghcr.io -u token --password-stdin; then
    log "error: docker login to ghcr.io failed; check GHCR_TOKEN"
    exit 1
  fi

  step "Pulling $WORKSPACES"
  # Wait on the pulls only: a bare `wait` also waits on dockerd, which never
  # exits, so the script would hang until the environment kills it.
  local pids=() image
  for image in $WORKSPACES; do docker pull "$image" & pids+=("$!"); done
  wait "${pids[@]}" || true

  local pulled=""
  for image in $WORKSPACES; do
    if docker image inspect "$image" >/dev/null 2>&1; then
      pulled="$pulled $image"
    else
      log "warning: couldn't pull $image; continuing without it"
      degraded="$degraded; no $image"
    fi
  done

  # Workspace images are built on the toolchain image, so the first one also
  # supplies the toolchain.
  local toolchain="${pulled# }"
  toolchain="${toolchain%% *}"
  if [ -z "$toolchain" ]; then
    log "warning: no workspace image; installing the toolchain without caches"
    step "Pulling $TOOLCHAIN"
    docker pull "$TOOLCHAIN" || { log "error: couldn't pull $TOOLCHAIN"; exit 1; }
    toolchain="$TOOLCHAIN"
  fi

  step "Installing the toolchain and caches from $toolchain"
  WORK_TMP="$(mktemp -d)"
  local cid
  cid="$(docker create "$toolchain")" || exit 1
  docker cp "$cid:/opt/toolchain/session/." "$WORK_TMP/" || { docker rm -f "$cid" >/dev/null 2>&1 || true; exit 1; }
  docker rm "$cid" >/dev/null

  # shellcheck disable=SC2086
  bash "$WORK_TMP/apply.sh" "$toolchain" $pulled
  local status=$?
  [ "$status" -eq 0 ] || failed_step="$current_step"

  # Free the disk: the snapshot only needs the copied files.
  if [ "${PRUNE_DOCKER:-1}" != "0" ]; then
    step "Removing Docker images"
    docker system prune -af >/dev/null 2>&1 || true
  fi
  exit "$status"
}

run_lightweight_mode() {
  WORK_TMP="$(mktemp -d)"

  local bin_dir profile_file android_sdk_dir java_home=""
  if [ "$is_root" -eq 1 ]; then
    bin_dir=/usr/local/bin
    profile_file=/etc/profile.d/zz-android-build.sh
    android_sdk_dir="${ANDROID_HOME:-/opt/android-sdk}"
  else
    bin_dir="$HOME/.local/bin"
    profile_file="$HOME/.android-build-env.sh"
    if [ -n "${ANDROID_HOME:-}" ] \
        && { [ -w "$ANDROID_HOME" ] || { [ ! -e "$ANDROID_HOME" ] && [ -w "$(dirname "$ANDROID_HOME")" ]; }; }; then
      android_sdk_dir="$ANDROID_HOME"
    elif [ -d /opt/android-sdk ] && [ -w /opt/android-sdk ]; then
      android_sdk_dir=/opt/android-sdk
    else
      android_sdk_dir="$HOME/.local/android-sdk"
    fi
  fi

  if [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ]; then
    java_home="$JAVA_HOME"
  elif command -v java >/dev/null 2>&1; then
    java_home="$(dirname "$(dirname "$(readlink -f "$(command -v java)")")")"
  elif [ -x /opt/jdk/bin/java ]; then
    java_home=/opt/jdk
  fi

  step "Fetching toolchain metadata"
  fetch_devops_file "toolchain/versions.env" "$WORK_TMP/versions.env" || exit 1
  # shellcheck disable=SC1091
  . "$WORK_TMP/versions.env"

  step "Ensuring git-lfs"
  export PATH="$bin_dir:$PATH"
  if ! command -v git-lfs >/dev/null 2>&1; then
    if [ "$is_root" -eq 1 ] && command -v apt-get >/dev/null 2>&1; then
      apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends git-lfs || true
    elif command -v sudo >/dev/null 2>&1 && sudo -n apt-get --version >/dev/null 2>&1; then
      sudo -n apt-get update -q && sudo -n apt-get install -y -q --no-install-recommends git-lfs || true
    fi
  fi
  if ! command -v git-lfs >/dev/null 2>&1; then
    local arch lfs_arch lfs_bin
    arch="$(uname -m)"
    case "$arch" in
      x86_64) lfs_arch=amd64 ;;
      aarch64|arm64) lfs_arch=arm64 ;;
      *) lfs_arch="$arch" ;;
    esac
    mkdir -p "$bin_dir"
    curl -fsSL -o "$WORK_TMP/git-lfs.tar.gz" \
      "https://github.com/git-lfs/git-lfs/releases/download/v${GIT_LFS_VERSION}/git-lfs-linux-${lfs_arch}-v${GIT_LFS_VERSION}.tar.gz" || exit 1
    mkdir -p "$WORK_TMP/git-lfs"
    tar -xzf "$WORK_TMP/git-lfs.tar.gz" -C "$WORK_TMP/git-lfs" || exit 1
    lfs_bin="$(find "$WORK_TMP/git-lfs" -type f -name git-lfs | head -1)"
    [ -n "$lfs_bin" ] || { log "error: git-lfs binary not found in archive"; exit 1; }
    install -m0755 "$lfs_bin" "$bin_dir/git-lfs" || exit 1
  fi
  if [ "$is_root" -eq 1 ]; then
    git lfs install --system --skip-repo || true
  else
    git lfs install --skip-repo || true
  fi

  step "Checking Android SDK packages"
  mkdir -p "$android_sdk_dir"
  local missing_packages=() pkg
  while IFS= read -r pkg; do
    [ -z "$pkg" ] && continue
    if [ ! -f "$android_sdk_dir/${pkg//;/\/}/package.xml" ]; then
      missing_packages+=("$pkg")
    fi
  done <<< "$ANDROID_SDK_PACKAGES"

  if [ "${#missing_packages[@]}" -gt 0 ]; then
    local android_cli="$android_sdk_dir/cmdline-tools/latest/bin/android"
    if [ ! -x "$android_cli" ]; then
      step "Installing Android command-line tools ${ANDROID_CMDLINE_TOOLS_BUILD}"
      curl -fsSL -o "$WORK_TMP/cmdline-tools.zip" \
        "https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_CMDLINE_TOOLS_BUILD}_latest.zip" || exit 1
      mkdir -p "$WORK_TMP/cmdline-tools-unpack"
      unzip -q "$WORK_TMP/cmdline-tools.zip" -d "$WORK_TMP/cmdline-tools-unpack" || exit 1
      mkdir -p "$android_sdk_dir/cmdline-tools"
      rm -rf "$android_sdk_dir/cmdline-tools/latest"
      mv "$WORK_TMP/cmdline-tools-unpack/cmdline-tools" "$android_sdk_dir/cmdline-tools/latest" || exit 1
    fi

    step "Installing Android SDK packages: ${missing_packages[*]}"
    if [ -n "$java_home" ]; then
      export JAVA_HOME="$java_home"
    fi
    if [ -f /etc/ssl/certs/java/cacerts ]; then
      case " ${JAVA_TOOL_OPTIONS:-} " in
        *" -Djavax.net.ssl.trustStore="*) ;;
        *) export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:+${JAVA_TOOL_OPTIONS} }-Djavax.net.ssl.trustStore=/etc/ssl/certs/java/cacerts -Djavax.net.ssl.trustStorePassword=changeit" ;;
      esac
    fi
    "$android_cli" --no-metrics --sdk="$android_sdk_dir" sdk install "${missing_packages[@]}" > /dev/null || exit 1
    rm -rf "$android_sdk_dir/.temp" "$HOME/.android/cli" "$HOME/.android/bin"
  fi

  step "Configuring Gradle"
  mkdir -p "$HOME/.gradle/init.d"
  fetch_devops_file "toolchain/session/central-mirror.init.gradle.kts" \
    "$HOME/.gradle/init.d/central-mirror.init.gradle.kts" || exit 1
  local gp="$HOME/.gradle/gradle.properties"
  touch "$gp"
  sed -i '/^warningsAsErrors=/d' "$gp"
  printf 'warningsAsErrors=false\n' >> "$gp"

  step "Writing shell profile"
  local path_prefix=""
  if [ -n "$java_home" ]; then
    path_prefix="${java_home}/bin:"
  fi
  path_prefix="${path_prefix}${android_sdk_dir}/platform-tools"
  if [ "$is_root" -eq 1 ]; then
    rm -f /etc/profile.d/android-build.sh
  else
    path_prefix="${path_prefix}:${bin_dir}"
  fi

  {
    printf 'export ANDROID_HOME=%s\n' "$android_sdk_dir"
    printf 'export ANDROID_SDK_ROOT=%s\n' "$android_sdk_dir"
    if [ -n "$java_home" ]; then
      printf 'export JAVA_HOME=%s\n' "$java_home"
    fi
    printf 'export PATH="%s:$PATH"\n' "$path_prefix"
    cat <<'EOF'
# Ensure JDKs Gradle auto-provisions (e.g. JetBrains Runtime via
# gradle/gradle-daemon-jvm.properties) trust the VM proxy CA.
if [ -f /etc/ssl/certs/java/cacerts ]; then
  case " ${JAVA_TOOL_OPTIONS:-} " in
    *" -Djavax.net.ssl.trustStore="*) ;;
    *) export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:+${JAVA_TOOL_OPTIONS} }-Djavax.net.ssl.trustStore=/etc/ssl/certs/java/cacerts -Djavax.net.ssl.trustStorePassword=changeit" ;;
  esac
fi
# Kotlin/Wasm browser tests run in the Chromium/Chrome available on the VM.
if [ -z "${CHROME_BIN:-}" ] || [ ! -x "$CHROME_BIN" ]; then
  for _chrome in /opt/pw-browsers/chromium /opt/ms-playwright/chromium-*/chrome-linux64/chrome /usr/bin/google-chrome; do
    if [ -x "$_chrome" ]; then
      export CHROME_BIN="$_chrome"
      break
    fi
  done
  unset _chrome
fi
EOF
  } > "$profile_file" || exit 1
  chmod +x "$profile_file"

  {
    printf '[ -f "%s" ] && . "%s"\n' "$profile_file" "$profile_file"
    grep -vE 'android-build(-env)?\.sh' "$HOME/.bashrc" 2>/dev/null || true
  } > "$HOME/.bashrc.new"
  mv "$HOME/.bashrc.new" "$HOME/.bashrc"
}

if [ -n "${WORKSPACES:-}" ]; then
  run_workspace_image_mode
else
  run_lightweight_mode
fi
