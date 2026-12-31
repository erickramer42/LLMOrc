#!/bin/sh
tip=${TIP:-HEAD}
all() {
  printf 'code=true\nimage=true\ndashboard=true\nportability=true\n' >> "$GITHUB_OUTPUT"
  echo "every job runs: $1"
  exit 0
}
if [ "$EVENT" = push ] && [ "$REF" = refs/heads/main ]; then all "a push to main"; fi
case "$BASE" in ''|0000000000000000000000000000000000000000) all "no base commit" ;; esac
git cat-file -e "$BASE^{commit}" 2>/dev/null || all "base $BASE is not in the clone"
git cat-file -e "$tip^{commit}" 2>/dev/null || all "tip $tip is not in the clone"
git merge-base --is-ancestor "$BASE" "$tip" || all "base $BASE is not an ancestor of $tip"
files=$(git diff --name-only "$BASE" "$tip") || all "git diff $BASE $tip failed"
[ -n "$files" ] || all "no changed paths"
echo "$files"
code=false image=false dashboard=false portability=false
while IFS= read -r f; do
  case "$f" in
    .github/*) all "$f changed" ;;
    docs/fixtures/*) code=true ;;
    docs/*.md) ;;
    README.md) code=true ;;
    */*) code=true ;;
    *.md) ;;
    *) code=true ;;
  esac
  case "$f" in
    deploy/*|mcp_server/*|tests_mcp/*|web/*|pyproject.toml|.dockerignore) image=true ;;
  esac
  case "$f" in
    web/*) dashboard=true ;;
  esac
  case "$f" in
    agent_tools/schedule_os.py|agent_tools/tidy_schedule.py|agent_tools/reap*|agent_tools/build_paths.py|agent_tools/push_notice.py|agent_tools/lane_launch.json|agent_tools/precheck_hook.py|llmorch/gpu_*|plugin/hooks/*|plugin/commit_msg_hook.py|scripts/scheduler_smoke.py|scripts/*.sh|scripts/*.ps1|scripts/pr_watch_alert.py|scripts/aag_launch.py|docs/portability_guide.md|docs/fixtures/shell_probes.json|tasks/dispatch_push_guard.py|tasks/profile_init.py|agent_tools/conflicts.py|plugin/install.py|mcp_server/lifecycle.py|tests/clean_env.py) portability=true ;;
    *.py)
      if git diff -U0 "$BASE" "$tip" -- "$f" | grep -E '^[+-][^+-]' | grep -qE 'sys\.platform|os\.name|realpath|signal\.|killpg|start_new_session|/bin/sh|case .* in'; then portability=true; fi ;;
  esac
done <<EOF
$files
EOF
printf 'code=%s\nimage=%s\ndashboard=%s\nportability=%s\n' "$code" "$image" "$dashboard" "$portability" | tee -a "$GITHUB_OUTPUT"
