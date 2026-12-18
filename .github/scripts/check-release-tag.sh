#!/usr/bin/env bash
set -euo pipefail

tag=$1
version=${tag#v}

if [ "$tag" = "$version" ] || ! [[ "$version" =~ ^[0-9A-Za-z_][0-9A-Za-z_.-]{0,127}$ ]]; then
  echo "::error::$tag is not a release tag of the form v<version>"
  exit 1
fi

package=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
if [ "$version" != "$package" ]; then
  echo "::error::tag $tag does not match the package version $package"
  exit 1
fi

git fetch --no-tags origin main
if ! git merge-base --is-ancestor HEAD origin/main; then
  echo "::error::tag $tag points to a commit that is not on main"
  exit 1
fi

echo "$tag is on main and names the package version $package"
