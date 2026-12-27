#!/usr/bin/env bash
# Sets up a cloud session VM from our images.
# cloud/setup.sh copies this folder out of a pulled image and runs it as either
# root or a non-root user:
#
#   apply.sh <toolchain-image> [<workspace-image> ...]
#
# It copies the toolchain out of the first image, merges each workspace image's
# Gradle, Kotlin/Native and Kotlin npm caches into ~/.gradle, ~/.konan and
# ~/.kotlin, then writes the session config. A workspace image that's missing is
# skipped with a warning; the session then downloads those dependencies on
# first build.

set -euo pipefail

toolchain_image="$1"; shift

log() { echo "==> $*"; }

is_root=0
if [ "$(id -u)" -eq 0 ]; then
  is_root=1
  jdk_dir=/opt/jdk
  android_sdk_dir=/opt/android-sdk
  bin_dir=/usr/local/bin
  profile_file=/etc/profile.d/zz-android-build.sh
else
  jdk_dir="$HOME/.local/jdk"
  if [ -d /opt/android-sdk ] && [ -w /opt/android-sdk ]; then
    android_sdk_dir=/opt/android-sdk
  else
    android_sdk_dir="$HOME/.local/android-sdk"
  fi
  bin_dir="$HOME/.local/bin"
  profile_file="$HOME/.android-build-env.sh"
fi

active_cid=""
cleanup() {
  if [ -n "$active_cid" ]; then
    docker rm -f "$active_cid" >/dev/null 2>&1 || true
    active_cid=""
  fi
}
trap cleanup EXIT

# Empties an existing directory in place before copying into it, so a writable
# target like /opt/android-sdk can be updated without write permission on /opt.
replace_dir_from_cid() { # <cid> <path in image> <destination dir>
  local cid="$1" src="$2" dest="$3"
  mkdir -p "$dest"
  find "$dest" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  docker cp "$cid:${src}/." "$dest/"
}

copy_caches_from_cid() { # <cid> <image>
  local cid="$1" image="$2"
  log "Caches from ${image}"
  if ! { docker cp "$cid:/opt/gradle-home/." "$HOME/.gradle/" \
      && docker cp "$cid:/opt/konan/." "$HOME/.konan/" \
      && docker cp "$cid:/root/.kotlin/kotlin-npm-tooling/." "$HOME/.kotlin/kotlin-npm-tooling/"; }; then
    log "warning: couldn't copy caches from ${image}; skipping it"
  fi
}

log "Toolchain from ${toolchain_image}"
active_cid="$(docker create "$toolchain_image")"
replace_dir_from_cid "$active_cid" /opt/jdk "$jdk_dir"
replace_dir_from_cid "$active_cid" /opt/android-sdk "$android_sdk_dir"
mkdir -p "$bin_dir"
rm -f "$bin_dir/git-lfs"
docker cp "$active_cid:/usr/local/bin/git-lfs" "$bin_dir/git-lfs"

mkdir -p "$HOME/.gradle" "$HOME/.konan" "$HOME/.kotlin/kotlin-npm-tooling"
if [ "$#" -eq 0 ]; then
  docker cp "$active_cid:/opt/gradle-home/." "$HOME/.gradle/"
elif [ "$1" = "$toolchain_image" ]; then
  copy_caches_from_cid "$active_cid" "$1"
  shift
fi
cleanup

for image in "$@"; do
  if active_cid="$(docker create "$image")"; then
    copy_caches_from_cid "$active_cid" "$image"
    cleanup
  else
    log "warning: couldn't create container for ${image}; skipping it"
  fi
done

# Trust the session proxy's CA in this JDK too, in case a JVM tool runs without
# the session's JAVA_TOOL_OPTIONS truststore. The CA doesn't exist yet while
# setup runs: each session adds it to the system Java truststore when it
# starts, so point the JDK at that store instead of importing the CA here.
if [ -f /etc/ssl/certs/java/cacerts ]; then
  ln -sf /etc/ssl/certs/java/cacerts "$jdk_dir/lib/security/cacerts"
fi

# Software OpenGL (Mesa llvmpipe) for `android apksim`, which runs an app
# headlessly. Without libEGL it falls back to a renderer that silently skips
# RenderEffects and shaders. Installed here, not in the image: only the folders
# above are copied out of it.
opengl_pkgs=(libegl1 libegl-mesa0 libgles2 libgl1-mesa-dri libgbm1)
if ! dpkg -s "${opengl_pkgs[@]}" >/dev/null 2>&1; then
  log "OpenGL libraries"
  apt_install_opengl() {
    if [ "$is_root" -eq 1 ]; then
      apt-get update -q \
        && DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "${opengl_pkgs[@]}"
    elif command -v sudo >/dev/null 2>&1; then
      sudo -n apt-get update -q \
        && sudo -n apt-get install -y -q --no-install-recommends "${opengl_pkgs[@]}"
    else
      return 1
    fi
  }
  if ! apt_install_opengl; then
    log "warning: couldn't install the OpenGL libraries; apksim won't render shaders"
  fi
fi

# Fetch Paparazzi golden images from LFS on every clone.
if [ "$is_root" -eq 1 ]; then
  PATH="$bin_dir:$PATH" git lfs install --system --skip-repo || true
else
  PATH="$bin_dir:$PATH" git lfs install --skip-repo || true
fi

# Gradle settings for every session. org.gradle.java.home runs Gradle on the JDK
# the workspace image built with, whatever JAVA_HOME a shell has: the JDK Gradle
# runs on is part of the JVM and Android compile cache keys, so another one
# misses every cached compile. A repo's gradle/gradle-daemon-jvm.properties
# still takes precedence.
gp="$HOME/.gradle/gradle.properties"
touch "$gp"
sed -i '/^org.gradle.java.home=/d; /^org.gradle.java.installations.paths=/d; /^warningsAsErrors=/d' "$gp"
cat >> "$gp" <<EOF
org.gradle.java.home=${jdk_dir}
org.gradle.java.installations.paths=${jdk_dir}
warningsAsErrors=false
EOF

# Environment for every session shell. As root, the zz- prefix sorts it after
# the image's java.sh, which would otherwise set JAVA_HOME to its own JDK.
if [ "$is_root" -eq 1 ]; then
  rm -f /etc/profile.d/android-build.sh
  path_prefix="${jdk_dir}/bin:${android_sdk_dir}/platform-tools"
else
  path_prefix="${jdk_dir}/bin:${android_sdk_dir}/platform-tools:${bin_dir}"
fi

cat > "$profile_file" <<EOF
export ANDROID_HOME=${android_sdk_dir}
export ANDROID_SDK_ROOT=${android_sdk_dir}
export JAVA_HOME=${jdk_dir}
export PATH="${path_prefix}:\$PATH"
# Ensure JDKs Gradle auto-provisions (e.g. JetBrains Runtime via
# gradle/gradle-daemon-jvm.properties) trust the VM proxy CA.
if [ -f /etc/ssl/certs/java/cacerts ]; then
  case " \${JAVA_TOOL_OPTIONS:-} " in
    *" -Djavax.net.ssl.trustStore="*) ;;
    *) export JAVA_TOOL_OPTIONS="\${JAVA_TOOL_OPTIONS:+\${JAVA_TOOL_OPTIONS} }-Djavax.net.ssl.trustStore=/etc/ssl/certs/java/cacerts -Djavax.net.ssl.trustStorePassword=changeit" ;;
  esac
fi
# Kotlin/Wasm browser tests run in the Chromium/Chrome available on the VM.
if [ -z "\${CHROME_BIN:-}" ] || [ ! -x "\$CHROME_BIN" ]; then
  for _chrome in /opt/pw-browsers/chromium /opt/ms-playwright/chromium-*/chrome-linux64/chrome /usr/bin/google-chrome; do
    if [ -x "\$_chrome" ]; then
      export CHROME_BIN="\$_chrome"
      break
    fi
  done
  unset _chrome
fi
EOF
chmod +x "$profile_file"

# Source it from the top of .bashrc: below the early return for non-interactive
# shells it never runs there. Drops lines for older android-build(-env).sh too.
{
  printf '[ -f "%s" ] && . "%s"\n' "$profile_file" "$profile_file"
  grep -vE 'android-build(-env)?\.sh' "$HOME/.bashrc" 2>/dev/null || true
} > "$HOME/.bashrc.new"
mv "$HOME/.bashrc.new" "$HOME/.bashrc"

log "Session ready"
