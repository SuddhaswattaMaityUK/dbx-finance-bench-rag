#!/usr/bin/env bash
# Renders every diagram source doc/diagrams/*.mmd to doc/images/<name>.png, at twice the size, on white.
# Needs Node and a Chrome or Chromium: set CHROME to its path if Puppeteer cannot find one, e.g.
#   CHROME=/opt/pw-browsers/chromium doc/diagrams/render.sh
# Run it after changing a diagram, and commit the .mmd and the .png together.
set -euo pipefail
cd "$(dirname "$0")/../.."

config=$(mktemp --suffix=.json)
trap 'rm -f "$config"' EXIT
if [ -n "${CHROME:-}" ]; then
  echo "{\"executablePath\": \"$CHROME\", \"args\": [\"--no-sandbox\"]}" > "$config"
else
  echo '{"args": ["--no-sandbox"]}' > "$config"
fi

for source in doc/diagrams/*.mmd; do
  name=$(basename "$source" .mmd)
  npx --yes @mermaid-js/mermaid-cli@11.4.2 -i "$source" -o "doc/images/$name.png" -p "$config" -s 2 -b white -q
  echo "doc/images/$name.png"
done
