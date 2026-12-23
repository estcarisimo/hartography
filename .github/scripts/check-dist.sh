#!/usr/bin/env bash
set -euo pipefail

dist=$1
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
wheel="$dist/hartography-$version-py3-none-any.whl"
sdist="$dist/hartography-$version.tar.gz"
test "$(find "$dist" -maxdepth 1 -type f \( -name '*.whl' -o -name '*.tar.gz' \) | sort)" = "$(printf '%s\n' "$sdist" "$wheel" | sort)"

echo "The distributions pass twine's checks"
uvx --from twine==7.0.0 twine check --strict "$wheel" "$sdist"

wheel_files=$(python3 -c 'import sys, zipfile; print("\n".join(zipfile.ZipFile(sys.argv[1]).namelist()))' "$wheel")
sdist_files=$(tar -tzf "$sdist" | sed "s|^hartography-$version/||")

echo "The wheel holds the list of networks, the report's template and py.typed"
for file in networks.toml templates/report.html py.typed; do
  unzip -p "$wheel" "hartography/$file" | cmp - "src/hartography/$file"
done

echo "The wheel holds only the package and its metadata"
unexpected=$(grep -v -E "^(hartography/|hartography-$version\.dist-info/)" <<<"$wheel_files" || true)
if [ -n "$unexpected" ]; then
  echo "::error::the wheel holds files outside the package:"
  echo "$unexpected"
  exit 1
fi

echo "The sdist holds only the package, the sandbox profiles and the project files"
unexpected=$(grep -v -E '^(src/hartography/|security/|CHANGELOG\.md$|CITATION\.cff$|LICENSE$|README\.md$|pyproject\.toml$|PKG-INFO$|\.gitignore$)' <<<"$sdist_files" || true)
if [ -n "$unexpected" ]; then
  echo "::error::the sdist holds unexpected files:"
  echo "$unexpected"
  exit 1
fi

echo "The README on PyPI links to the documentation site, not to files of the repository"
readme=$(unzip -p "$wheel" "hartography-$version.dist-info/METADATA")
grep -q 'https://estcarisimo.github.io/hartography/report/' <<<"$readme"
relative=$(grep -oE '\]\([^)]*\)' <<<"$readme" | grep -vE '^\]\((https?://|mailto:|#)' || true)
if [ -n "$relative" ]; then
  echo "::error::the README on PyPI has relative links:"
  echo "$relative"
  exit 1
fi

echo "Neither distribution holds CAIDA or Borges data"
datasets=$(printf '%s\n%s\n' "$wheel_files" "$sdist_files" | grep -E 'pfx2as|prefix2as|as-org2info|consolidated_groups|\.parquet$' || true)
if [ -n "$datasets" ]; then
  echo "::error::a distribution holds CAIDA or Borges data:"
  echo "$datasets"
  exit 1
fi

echo "The wheel installs in a clean environment and prints its version"
venv=$(mktemp -d)
uv venv --quiet --python 3.12 "$venv"
uv pip install --quiet --python "$venv/bin/python" "$wheel"
test "$("$venv/bin/hartography" --version)" = "hartography $version"
"$venv/bin/hartography" --help > /dev/null
rm -rf "$venv"
