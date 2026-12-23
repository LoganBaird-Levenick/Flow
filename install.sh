#!/usr/bin/env bash
# Install Flow, or get the newest version:
#
#   curl -fsSL https://raw.githubusercontent.com/LoganBaird-Levenick/Flow/main/install.sh | bash
#
# It needs Docker, puts a few files into ~/flow (or FLOW_DIR), downloads two ready-made images
# and starts them. Options are handed on: bash -s -- --ollama
set -euo pipefail

main() {
  local folder=${FLOW_DIR:-$HOME/flow} version=${FLOW_REF:-main} tool name temporary
  local source=${FLOW_SOURCE:-https://codeload.github.com/LoganBaird-Levenick/Flow/tar.gz/$version}
  for tool in curl tar docker; do
    command -v "$tool" >/dev/null || die "$tool is missing. Docker: https://docs.docker.com/get-docker/"
  done
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing. See https://docs.docker.com/compose/install/"
  if [[ -f $folder/docker/Dockerfile ]]; then
    die "$folder holds the source of Flow. Go there and run ./flow update"
  fi
  if [[ -e $folder && ! -f $folder/docker-compose.yml && -n $(ls -A "$folder") ]]; then
    die "$folder is not empty. Choose another folder with FLOW_DIR"
  fi

  temporary=$(mktemp -d)
  # shellcheck disable=SC2064 # the folder of now
  trap "rm -rf '$temporary'" EXIT
  echo "Getting Flow …"
  curl -fsSL "$source" | tar -xz -C "$temporary" --strip-components 1

  mkdir -p "$folder/docker"
  rm -rf "$folder/extension"
  # Moved, not written over: one of these is running if this is an update.
  for name in flow install.sh docker-compose.yml docker-compose.gpu.yml docker-compose.vm.yml \
    docker/seccomp.json .env.example extension LICENSE README.md; do
    mv -f "$temporary/$name" "$folder/$name"
  done
  chmod +x "$folder/flow"
  cd "$folder"
  ./flow up --pull "$@"
  echo "It is in $folder. Try ./flow help there."
}

die() { echo "flow: $*" >&2; exit 1; }

main "$@"
exit
