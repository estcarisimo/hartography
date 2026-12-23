#!/usr/bin/env bash
set -euo pipefail

image=$1
profile=security/seccomp-chromium.json

echo "The image prints its version"
docker run --rm "$image" --version

echo "The image holds the list of networks"
networks=$(docker run --rm --network none --entrypoint python "$image" \
  -c 'from hartography.rules import load_rules; print(load_rules().sha256)')
test "$networks" = "$(sha256sum src/hartography/networks.toml | cut -d' ' -f1)"

echo "The image holds the seccomp profile of this commit"
docker run --rm --network none --entrypoint cat "$image" \
  /usr/share/hartography/seccomp-chromium.json | cmp - "$profile"

echo "The image holds no CAIDA or Borges data"
datasets=$(docker run --rm --network none --user 0:0 --entrypoint find "$image" / -xdev \
  \( -name '*.pfx2as*' -o -name '*as-org2info*' -o -name '*prefix2as*' \
  -o -name '*consolidated_groups*' -o -path /cache/\* \) -print)
if [ -n "$datasets" ]; then
  echo "::error::the image holds CAIDA or Borges data:"
  echo "$datasets"
  exit 1
fi

echo "Chromium starts inside the image"
docker run --rm --ipc=host --security-opt "seccomp=$profile" "$image" doctor

echo "The cache directory is writable for pwuser and for any other user"
for user in pwuser "$(id -u):$(id -g)"; do
  docker run --rm --user "$user" --entrypoint sh "$image" \
    -c 'mkdir "$HARTOGRAPHY_CACHE_DIR/as2org" && touch "$HARTOGRAPHY_CACHE_DIR/as2org/x"'
done

echo "Image size: $(docker image inspect --format '{{.Size}}' "$image") bytes"
