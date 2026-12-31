#!/bin/sh
set -eu
REPO=../example-project
[ "${CI:-}" = true ] || { echo "run only in CI: it writes projects.json, .venv, profiles/ and $REPO"; exit 2; }
[ -z "${LLMORCH_PROJECTS_FILE:-}" ] || { echo "LLMORCH_PROJECTS_FILE is set: plugin install would write to that file"; exit 2; }
[ ! -e "$REPO" ] && [ ! -e projects.json ] || { echo "$REPO or projects.json exists already"; exit 2; }

trap 'rm -rf .venv projects.json profiles/example-project "$REPO"' EXIT
cp -r examples/toy "$REPO"
git -C "$REPO" init -q
git -C "$REPO" add -A
git -C "$REPO" -c user.email=ci@example.invalid -c user.name=ci commit -qm fixture
mkdir -p "$REPO/docs"
printf '{"version": 1, "items": []}\n' > "$REPO/docs/roadmap.json"

command -v python3 >/dev/null || python3() { python "$@"; }
python3 -m venv .venv
if [ -f .venv/bin/activate ]; then . .venv/bin/activate; else . .venv/Scripts/activate; fi
pip install ".[mcp]"

cp examples/projects.example.json projects.json
python plugin install "$REPO"
python plugin check "$REPO"
python -m tasks dispatch plan --project example
