#!/usr/bin/env bash
set -euo pipefail

site=${1:-site}
url=https://estcarisimo.github.io/hartography/

fail() {
  echo "::error::$1"
  exit 1
}

echo "The files for crawlers and agents exist and are not empty"
for file in robots.txt sitemap.xml llms.txt llms-full.txt assets/social-card.png; do
  test -s "$site/$file" || fail "$site/$file is missing or empty"
done
grep -qxF "Sitemap: ${url}sitemap.xml" "$site/robots.txt" || fail "robots.txt does not name the sitemap"

echo "Every page is in sitemap.xml and llms.txt, and has its metadata"
pages=$(cd "$site" && find . -name index.html | sed 's|^\./||')
test -n "$pages" || fail "$site has no pages"
while read -r page; do
  path=${page%index.html}
  grep -qF "<loc>$url$path</loc>" "$site/sitemap.xml" || fail "sitemap.xml lacks $url$path"
  grep -qF "($url${path}index.md): " "$site/llms.txt" || fail "llms.txt lacks a described link to $url${path}index.md"
  for tag in 'name="description"' 'property="og:title"' 'property="og:description"' \
    'property="og:url"' 'property="og:image"' 'name="twitter:card"'; do
    grep -qE "<meta $tag content=\"[^\"]+\">" "$site/$page" || fail "$page lacks $tag"
  done
  grep -qF "<link rel=\"describedby\" type=\"text/markdown\" href=\"${url}llms.txt\">" "$site/$page" ||
    fail "$page does not link llms.txt"
done <<<"$pages"

echo "The pages load nothing from other hosts"
remote=$(grep -rnoE --include='*.html' \
  -e '<(script|img|iframe|source|video|audio|embed|object)[^>]* (src|srcset|data)="?(https?:)?//[^" >]*' \
  -e '<link[^>]* rel="?(stylesheet|preconnect|dns-prefetch|preload|modulepreload|icon)[^>]* href="?(https?:)?//[^" >]*' \
  -e 'data-md-component="?source"?[ >]' "$site" || true)
remote+=$(grep -rnoE --include='*.css' --include='*.html' \
  -e "(url\(|@import )[\"']?(https?:)?//[^\"') ]*" "$site" || true)
if [ -n "$remote" ]; then
  echo "$remote"
  fail "a page loads something from another host"
fi

echo "The home page describes the software as JSON-LD"
python3 - "$site/index.html" <<'PY'
import json
import re
import sys

html = open(sys.argv[1], encoding="utf-8").read()
[document] = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.DOTALL)
assert json.loads(document)["@type"] == "SoftwareSourceCode"
PY

echo "$(wc -l <<<"$pages") pages checked"
