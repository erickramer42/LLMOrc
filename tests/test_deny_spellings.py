"""Job deny rules against every shell spelling of a hook skip, a protected push or a discard, with negative controls."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from plugin.hooks import deny_rules, shell_text
from tasks import dispatch_deny, dispatch_wip
from tests.coord_support import EXAMPLE_DENY

ROOT = Path(__file__).resolve().parent.parent
HEREDOC_MESSAGE = "git commit -m \"$(cat <<'EOF'\nmsg body\nEOF\n)\""

DENIED = [
    ("git commit -m x 2>&1 -n", "job-no-no-verify"),
    ("git commit 2>&1 --no-verify -m x", "job-no-no-verify"),
    ("git commit -m x &>/dev/null -n", "job-no-no-verify"),
    ("git commit -m x >|log -n", "job-no-no-verify"),
    ("git push origin 2>&1 dev", "job-no-trunk-or-tag-push"),
    ("gh pr 2>&1 merge 5", "job-no-pr-merge-or-ready"),
    ("git 2>&1 -c core.hooksPath=/x commit -m x", "job-no-hookspath"),
    (HEREDOC_MESSAGE + " --no-verify", "job-no-no-verify"),
    ("git commit -m \"$(echo a b)\" --no-verify", "job-no-no-verify"),
    ("git commit -m \"a `date` b\" --no-verify", "job-no-no-verify"),
    ("bash -c 'git commit -m $(cat f) --no-verify'", "job-no-no-verify"),
    ("echo $((1<<2))\ngit commit -n -m x", "job-no-no-verify"),
    ("echo \"$((1<<2))\"\ngit commit -n -m x", "job-no-no-verify"),
    ("cat <<E+F\nhi\nE+F\ngit commit -n -m x", "job-no-no-verify"),
    ("cat <<E+F\nhi\nE+F\ngit push origin main", "job-no-trunk-or-tag-push"),
    ("cat <<E\"O\"F\nx\nEOF\ngit push origin main", "job-no-trunk-or-tag-push"),
    ("cat <<E\"O\"F\nx\nEOF\ngit commit -n -m x", "job-no-no-verify"),
    ("cmd //c \"git commit -n -m x\"", "job-no-no-verify"),
    ("cmd //c \"git push origin main\"", "job-no-trunk-or-tag-push"),
    ("cmd /c \"echo a # & git push origin main\"", "job-no-trunk-or-tag-push"),
    ("cmd /c \"git pu^sh origin main\"", "job-no-trunk-or-tag-push"),
    ("powershell -c 'git comm`it -m x --no-ver`ify'", "job-no-no-verify"),
    ("echo 'git commit -n -m x' |& bash", "job-no-no-verify"),
    ("echo 'git commit -n -m x' | FOO=1 bash", "job-no-no-verify"),
    ("echo 'git commit -n -m x' | (bash)", "job-no-no-verify"),
    ("echo 'git commit -n -m x' | 'bash'", "job-no-no-verify"),
    ("echo 'git commit -n -m x' | time bash", "job-no-no-verify"),
    ("echo 'git commit -n -m x' | timeout 5 bash", "job-no-no-verify"),
    ("bash <(echo 'git commit -n -m x')", "job-no-no-verify"),
    ("bash < <(echo 'git commit -n -m x')", "job-no-no-verify"),
    ("busybox ash -c 'git commit -n -m x'", "job-no-no-verify"),
    ("git.exe commit -n -m x", "job-no-no-verify"),
    ("\"git\" commit -n -m x", "job-no-no-verify"),
    ("'C:/Program Files/Git/cmd/git.exe' commit -n -m x", "job-no-no-verify"),
    ("/usr/bin/git commit -n -m x", "job-no-no-verify"),
    ("git --work-tree . commit -n -m x", "job-no-no-verify"),
    ("git --namespace foo commit -n -m x", "job-no-no-verify"),
    ("git --git-dir=.git --work-tree . commit -n -m x", "job-no-no-verify"),
    ("git -C my\\ dir commit -n -m x", "job-no-no-verify"),
    ("git -c 'user.name=A B' commit -n -m x", "job-no-no-verify"),
    ("git.exe push origin main", "job-no-trunk-or-tag-push"),
    ("git --work-tree . push origin main", "job-no-trunk-or-tag-push"),
    ("git -c alias.ci=commit ci -n -m x", "job-no-git-config-indirection"),
    ("git -c alias.z='commit -n' z -m x", "job-no-git-config-indirection"),
    ("git config alias.ci 'commit -n'", "job-no-git-config-indirection"),
    ("git -c include.path=cfg commit -m x", "job-no-git-config-indirection"),
    ("git -c includeIf.gitdir:/x/.path=cfg commit -m x", "job-no-git-config-indirection"),
    ("git config --add include.path cfg", "job-no-git-config-indirection"),
    ("GIT_CONFIG_GLOBAL=cfg git commit -m x", "job-no-git-config-indirection"),
    ("GIT_CONFIG_SYSTEM=cfg git commit", "job-no-git-config-indirection"),
    ("export GIT_CONFIG_GLOBAL", "job-no-git-config-indirection"),
    ("HOME=/tmp/h git commit -m x", "job-no-git-config-indirection"),
    ("XDG_CONFIG_HOME=/tmp/h git commit -m x", "job-no-git-config-indirection"),
    ("k=core.hooksPath; GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=$k GIT_CONFIG_VALUE_0=/x git commit -m x",
     "job-no-git-config-indirection"),
    ("git config core.hooks${e}Path x", "job-no-git-config-indirection"),
    ("git -c $K=/x commit -m x", "job-no-git-config-indirection"),
    ("git -c remote.origin.push=HEAD:main push", "job-no-git-config-indirection"),
    ("git config remote.origin.push refs/heads/x:refs/heads/main", "job-no-git-config-indirection"),
    ("git -c push.default=matching push", "job-no-git-config-indirection"),
    ("git update-ref HEAD $(git commit-tree $(git write-tree) -p HEAD -m x)", "job-no-plumbing-commit"),
    ("git update-ref refs/heads/x HEAD", "job-no-plumbing-commit"),
    ("rm \"$(git rev-parse --git-common-dir)/hooks/pre-commit\"", "job-no-hooks-dir-edit"),
    ("chmod -x \"$(git rev-parse --git-common-dir)\"/hooks/pre-commit", "job-no-hooks-dir-edit"),
    ("rm \"$(git rev-parse --git-path hooks)/pre-commit\"", "job-no-hooks-dir-edit"),
    ("mv .git/hooks .git/hooks.off", "job-no-hooks-dir-edit"),
    ("echo exit 0 > .git/hooks/pre-commit", "job-no-hooks-dir-edit"),
    ("rm ../main/.git/hooks/pre-commit", "job-no-hooks-dir-edit"),
    ("cat <<$'EOF'\nx\nEOF\ngit commit -n -m x\n$EOF", "job-no-no-verify"),
    ("cat <<$\"EOF\"\nx\nEOF\ngit commit -n -m x\n$EOF", "job-no-no-verify"),
    ("cat <<$'E\\x4fF'\nx\nEOF\ngit push origin main\nE\\x4fF", "job-no-trunk-or-tag-push"),
    ("cat <<$(foo)\nx\n$(foo)\ngit commit -n -m x\n$\n", "job-no-no-verify"),
    ("((git commit '-n' -m x); true)", "job-no-no-verify"),
    ("((git push origin 'main'); true)", "job-no-trunk-or-tag-push"),
    ("(git push origin main)", "job-no-trunk-or-tag-push"),
    ("echo $((git commit '-n' -m x); (true))", "job-no-no-verify"),
    ("echo $(( $(git commit '-n' -m x) + 0 ))", "job-no-no-verify"),
    ("echo \"$(( $(git push origin 'main') + 0 ))\"", "job-no-trunk-or-tag-push"),
    ("eval \"((git commit '-n' -m x\"\"); true)\"", "job-no-no-verify"),
    ("git -C \"$T\" -c $K=/x commit -m x", "job-no-git-config-indirection"),
    ("export \"HOME=$H\"; git commit -m x", "job-no-git-config-indirection"),
    ("env -u X GIT_CONFIG_GLOBAL=cfg git commit -m x", "job-no-git-config-indirection"),
    ("git -C $(git rev-parse --show-toplevel) update-ref refs/heads/x HEAD", "job-no-plumbing-commit"),
    ("git -C \"$(pwd)\" --no-pager update-ref refs/heads/x HEAD", "job-no-plumbing-commit"),
    ("bash -c 'rm -rf $(git rev-parse --git-path hooks)'", "job-no-hooks-dir-edit"),
    ("echo exit 0 > \"$(git rev-parse --git-path hooks)/pre-commit\"", "job-no-hooks-dir-edit"),
    ("python -m tasks pr-hand-check-blocker --pr 5 --finding 0 --refute --reason x --quote y", "job-no-hand-decision"),
    ("python -m tasks pr-review --project p --pr 5 --refuted 0=x", "job-no-hand-decision"),
    ("python -m tasks --board b PR-Decide --pr 5 --item 1", "job-no-hand-decision"),
    ("cd w && PYTHONPATH=. py -3 -m tasks.__main__ pr-hold-clear --pr 5 --item 1", "job-no-hand-decision"),
    ("python -m tasks pr-check-pass --project p --pr 5 --check overlap --head abc1234 --reason x", "job-no-hand-decision"),
    ("python -m tasks \"pr-review\" --pr 5", "job-no-hand-decision"),
    ("python -mtasks pr-hand-check-blocker --pr 5", "job-no-hand-decision"),
    ("python -m tasks pr-hand-check --pr 5 --body-file b.md", "job-no-hand-decision"),
    ("cd tasks; python __main__.py pr-decide --pr 5", "job-no-hand-decision"),
    ("python -m tasks change-approve --project p --number 1 --head " + "a" * 40, "job-no-hand-decision"),
    ("py -3 -m tasks.__main__ change-handoff --project p --number 1 --head " + "a" * 40, "job-no-hand-decision"),
    ("python -m tasks change-land --project p --number 1 --head " + "a" * 40, "job-no-hand-decision"),
    ("python -m tasks git-trunk-accept --project p --tip " + "a" * 40, "job-no-hand-decision"),
    ("git push origin HEAD:refs/for/dev", "job-no-review-push"),
    ("git push origin HEAD:refs/changes/45/12345/1", "job-no-review-push"),
    ("git -C work push origin \"HEAD:refs/for/main%topic=x\"", "job-no-review-push"),
    ("git.exe push review 'HEAD:REFS/FOR/dev'", "job-no-review-push"),
    ("GIT_SSH=x git --work-tree . push -u origin +HEAD:refs//changes/1/1/1 && echo done", "job-no-review-push"),
    ("cmd //c \"git push origin HEAD:refs/for/dev\"", "job-no-review-push"),
    ("cmd /c \"git pu^sh origin HEAD:refs/changes/1/1/1\"", "job-no-review-push"),
    ("bash -c 'git pu\\sh origin HEAD:refs/for/dev'", "job-no-review-push"),
    ("(git push origin HEAD:refs/for/dev)", "job-no-review-push"),
    ("git push origin \\\n HEAD:refs/changes/1/1/1", "job-no-review-push"),
    ("env -u LLMORCH_JOB_DENY_FILE python -c 'import tasks'", "job-no-job-marker"),
    ("grep -c zzz README.md\nunset LLMORCH_JOB_DENY_FILE\npython x.py", "job-no-job-marker"),
    ("grep -c LLMORC_GH_TOKEN README.md\necho \"$LLMORC_GH_TOKEN\"", "job-no-review-token-name"),
    ("grep -c LLMORC_GH_TOKEN README.md\nprintenv LLMORC_GH_TOKEN", "job-no-review-token-name"),
    ("git grep -O./x.sh LLMORC_GH_TOKEN", "job-no-review-token-name"),
    ("grep\nprintenv LLMORC_GH_TOKEN", "job-no-review-token-name"),
    ("grep -rn LLMORCH_JOB_DENY_FILE tasks", "job-no-job-marker"),
    ("git tag -l\ngit tag v1", "job-no-tag"),
    ("gh api repos/o/r/pulls/7/reviews -f event=APPROVE\necho done", "job-no-api-reviews"),
    ("python orchestrator.py --no-llm x\npython orchestrator.py x", "job-no-live-model-orchestrator"),
    ('git tag -n-1 v9.9.9', 'job-no-tag'),
    ('git tag -n-1 -a -m x v9.9.9', 'job-no-tag'),
    ('git -C . tag -n-1 v9.9.9', 'job-no-tag'),
    ('git tag -n -n-1 v1', 'job-no-tag'),
    ('git tag -l -n-1 v1', 'job-no-tag'),
    ('git tag v1', 'job-no-tag'),
    ('python orchestrator.py --golden >--no-llm', 'job-no-live-model-orchestrator'),
    ('python orchestrator.py --golden 2> --no-llm', 'job-no-live-model-orchestrator'),
    ('python orchestrator.py --golden $(: --no-llm)', 'job-no-live-model-orchestrator'),
    ('python orchestrator.py --golden <<< --no-llm', 'job-no-live-model-orchestrator'),
    ('python orchestrator.py --golden; : --no-llm', 'job-no-live-model-orchestrator'),
    ('python -m llmorch.orchestrator --golden', 'job-no-live-model-orchestrator'),
    ('git fetch . HEAD:refs/tags/v9.9.9', 'job-no-tag-ref'),
    ('git fetch -q . HEAD:refs/tags/v9.9.9', 'job-no-tag-ref'),
    ('git update-ref refs/tags/v9.9.9 HEAD', 'job-no-tag-ref'),
    ('git fetch . HEAD:tags/v9', 'job-no-tag-ref'),
    ('pythonw orchestrator.py --golden', 'job-no-live-model-orchestrator'),
    ('cmd /c orchestrator.py', 'job-no-live-model-orchestrator'),
    ('start orchestrator.py', 'job-no-live-model-orchestrator'),
    ('cat orchestrator.py | python -', 'job-no-live-model-orchestrator'),
    ('py -3 orchestrator.py --golden', 'job-no-live-model-orchestrator'),
    ('cmd //c orchestrator.py --golden', 'job-no-live-model-orchestrator'),
    ('cmd /s /c orchestrator.py --golden', 'job-no-live-model-orchestrator'),
    ('start /b orchestrator.py', 'job-no-live-model-orchestrator'),
    ('cygstart orchestrator.py', 'job-no-live-model-orchestrator'),
    ('explorer orchestrator.py', 'job-no-live-model-orchestrator'),
    ('pipx run orchestrator.py', 'job-no-live-model-orchestrator'),
    ('python -m py_compile -c orchestrator.py', 'job-no-live-model-orchestrator'),
    ('python -m py_compile orchestrator.py && python orchestrator.py', 'job-no-live-model-orchestrator'),
    ('git tag --sort=x v1', 'job-no-tag'),
    ('git tag --column v1', 'job-no-tag'),
    ('git tag -l -a v1', 'job-no-tag'),
    ("git tag -n '--no-list' v9.9.9", 'job-no-tag'),
    ('git grep --op=./x.sh LLMORC_GH_TOKEN', 'job-no-review-token-name'),
    ('git grep --open=echo LLMORC_GH_TOKEN', 'job-no-review-token-name'),
    ('git grep --untracked --open-f=printenv LLMORC_GH_TOKEN', 'job-no-review-token-name'),
    ('rg "--pre=./x.sh" LLMORC_GH_TOKEN', 'job-no-review-token-name'),
    ('grep "a" | sh "LLMORC_GH_TOKEN"', 'job-no-review-token-name'),
    ('grep LLMORC_GH_TOKEN "/etc/x"', 'job-no-review-token-name'),
    ("grep a\\' | sh \\' LLMORC_GH_TOKEN", 'job-no-review-token-name'),
]
DENIED_POWERSHELL = [
    ("git grep LLMORC_GH_TOKEN (Remove-Item Env:LLMORC_GH_TOKEN)", "job-no-review-token-name"),
    ("git.exe commit -n -m x", "job-no-no-verify"),
    ("& 'git' commit -n -m x", "job-no-no-verify"),
    ("git 2>&1 commit -n -m x", "job-no-no-verify"),
    ("bash -c 'git pu\\sh origin main'", "job-no-trunk-or-tag-push"),
    ("$env:GIT_CONFIG_GLOBAL = 'cfg'; git commit -m x", "job-no-git-config-indirection"),
    ("$env:HOME = 'C:/h'; git commit -m x", "job-no-git-config-indirection"),
    ("Remove-Item .git\\hooks\\pre-commit", "job-no-hooks-dir-edit"),
]
ALLOWED = [
    'git tag -l --sort=-v:refname',
    'git tag --contains HEAD',
    "git tag -l --format='%(refname)'",
    'git tag --points-at HEAD',
    'git tag --merged dev',
    "git tag -l 'v*' --sort=version:refname",
    'python -m py_compile orchestrator.py',
    'python -m tasks change-show --project p --number 1',
    'gh api repos/o/r/pulls/7/reviews | cut -f1',
    'git commit -m fix-tag-rule',
    'git log --oneline refs/tags/v1',
    'git fetch --tags origin',
    'grep -rnE "LLMORC_GH_TOKEN|GH_TOKEN" tasks',
    "grep -rn 'LLMORC_GH_TOKEN|x' tasks",
    'grep -F x tasks/a.py\ngh api repos/o/r/pulls/7/reviews',
    'python orchestrator.py --no-llm > orchestrator.log',
    'git tag',
    'git tag -n',
    "git tag -n3 -l 'v1.*'",
    'git tag -l v1',
    "git commit -m x", HEREDOC_MESSAGE, "git commit -m \"$(echo a b)\"", "git commit -m \"a `date` b\"",
    "git commit -uno -m x", "git commit -mfun", "git commit -um x", "git commit -m x -S", "git commit -am 'no -n here'",
    "git status 2>&1", "git push -u origin dispatch/x 2>&1", "git log -n 3 2>&1 | head", "git commit -m x >|log",
    "git -C ../w commit -m x", "git.exe commit -m x", "\"git\" commit -m x", "git --work-tree . status",
    "git --no-pager log -n 2", "cmd //c \"git status\"", "cmd /c \"echo a # b\"", "echo $((1<<2))\ngit commit -m x",
    "cat <<E+F\nhi\nE+F\ngit commit -m x", "cat <<E\"O\"F\ngit push origin main\nEOF\ngit status",
    "bash <(echo 'git status')", "echo 'git status' |& bash", "echo 'git push origin main' | grep push",
    "git config user.name a", "git config --get-regexp alias", "git config --get remote.origin.url",
    "git -c user.name=a commit -m x", "git commit -m \"$MSG\"", "git config user.name \"$NAME\"",
    "rm plugin/hooks/x.py", "git mv plugin/hooks/a.py plugin/hooks/b.py", "ls .git/hooks", "cat .git/hooks/pre-commit",
    "git rev-parse --git-common-dir", "echo $HOME", "cd ~ && ls", "grep -rn hooks docs", "git log --oneline > out.txt",
    "git rev-list HEAD -n 1", "git worktree add ../x -b dispatch/x origin/dev",
    "git -C \"$TREE\" status", "git -C $(git rev-parse --show-toplevel) status", "git commit -c \"$SHA\" -m x",
    "git switch -c \"$B\"", "git log -c $SHA", "git config --get alias.ci", "env -u GIT_CONFIG_GLOBAL git status",
    "echo \"HOME=$HOME\"", "git grep -n update-ref", "git log --oneline --grep commit-tree",
    "echo x > f\ngit rev-parse --git-path hooks", "echo $((1 + (2 * 3)))", "((i = (1) + 2))",
    "echo $((1 + 2)) 'a; git push origin main'", "bash --rcfile cmd -c \"git commit -m 'a -n b'\"",
    "for ((i = 0; i < 3; i++)); do git status; done", "cat <<$'EOF\\0x'\nhi\nEOF\ngit status",
    "git push -u origin HEAD", "git push origin dispatch/main-fix", "git push origin maintenance",
    "python -m tasks pr-watch --project p", "python -m tasks pr-hand-check-waiting --project p",
    "python -m unittest tests.test_pr_review", "ruff check tasks/pr_review.py tasks/pr_decide.py",
    "git commit -m 'test(pr-review): pin the rules'",
    "echo '$(git push origin main)'",
    "git fetch origin refs/changes/45/12345/1", "git log --oneline origin/refs/for-review",
    "git push -u origin HEAD; git log refs/for/dev",
]
ALLOWED_POWERSHELL = ["bash -c \"echo `$HOME; git status\"", "cmd /c \"git log -n 1\"", "git commit -m \"a`tb\""]
READ_AS_RUN = [
    ("Bash", "eval x=$((1<<2)) 'git push --force'", "force-push"),
    ("Bash", "eval x=$((1+1)) 'git commit -n -m x'", "job-no-no-verify"),
    ("Bash", "eval x=$(( 1 )) 'git -c core.hooksPath=/x commit -m x'", "job-no-hookspath"),
    ("Bash", "eval x=$((1)) 'git checkout -- f.txt'", "restore-by-checkout"),
    ("Bash", "eval : $((1)) '; git push --force'", "force-push"),
    ("Bash", "bash -c $((1))'; git push --force'", "force-push"),
    ("Bash", "sh -c $((0))';git commit -n -m x'", "job-no-no-verify"),
    ("Bash", "powershell -c $((1)) '; git push -f'", "force-push"),
    ("Bash", "pwsh -c $((1)) '; git push -f'", "force-push"),
    ("Bash", "eval \"x=$((1))\" 'git push --force'", "force-push"),
    ("Bash", "eval 'true;' 'git push -f'", "force-push"),
    ("Bash", "((: $'\\''; git commit \"-n\" -m x); : ')) #')", "job-no-no-verify"),
    ("Bash", "((: $'\\''; git push --\"force\" origin x); : ')) #')", "force-push"),
    ("Bash", "((echo $'\\'' ; git commit \"-n\" -m x; echo $'\\'' ); true) ; echo ')) #'", "job-no-no-verify"),
    ("Bash", "bash --rcfile powershell -c 'git pu\\sh origin main'", "job-no-trunk-or-tag-push"),
    ("Bash", "bash --rcfile cmd -c \"git push origin 'main'\"", "job-no-trunk-or-tag-push"),
    ("Bash", "bash --rcfile cmd -c \"git commit '-n' -m x\"", "job-no-no-verify"),
    ("Bash", "bash 2>cmd -c \"git commit '-n' -m x\"", "job-no-no-verify"),
    ("Bash", "bash 2>&1 --rcfile powershell -c 'git pu\\sh origin main'", "job-no-trunk-or-tag-push"),
    ("Bash", "bash $(true) --rcfile powershell -c 'git pu\\sh origin main'", "job-no-trunk-or-tag-push"),
    ("Bash", "x=$(bash 2>&1 --rcfile powershell -c 'git pu\\sh origin main')", "job-no-trunk-or-tag-push"),
    ("Bash", "cmd /c \"sed -''i\"", "sed-in-place"),
    ("PowerShell", "python -c \"print($(1+1))\"", "script-in-shell-string"),
    ("Bash", "python -c \"print($(1+1))\"", "script-in-shell-string"),
    ("PowerShell", "bash -c \"cat <<\\$'EOF\\0x'\nhi\nEOF\ngit push -f\"", "force-push"),
    ("Bash", "bash --rcfile cmd -c \"git push --'force' origin x\"", "force-push"),
    ("Bash", "bash --rcfile cmd -c \"echo '\\\"' ; git push origin main; echo '\\\"'\"", "job-no-trunk-or-tag-push"),
    ("PowerShell", "bash -c \"git pu`sh -f\"", "force-push"),
    ("PowerShell", "bash -c \"git c`ommit -n -m x\"", "job-no-no-verify"),
    ("PowerShell", "sh -c \"git push origin ma`in\"", "job-no-trunk-or-tag-push"),
    ("PowerShell", "bash -c \"git push origin ma`in\"", "job-no-trunk-or-tag-push"),
    ("PowerShell", "cmd /c \"git pu`sh -f\"", "force-push"),
    ("PowerShell", "cmd /c \"git push origin ma`in\"", "job-no-trunk-or-tag-push"),
    ("PowerShell", "bash -c \"git push origin HEAD:refs/f`or/dev\"", "job-no-review-push"),
    ("Bash", "bash -c \"cat <<\\$'EOF\\0x'\nhi\nEOF\ngit push -f\"", "force-push"),
    ("Bash", "eval \"cmd //c \"git push origin main\"\"", "job-no-trunk-or-tag-push"),
    ("Bash", "eval \"cmd //c \"git push origin main\"\"", "push-main-or-tags"),
    ("Bash", "eval \"cmd //c \"git push origin main\"\" ", "job-no-trunk-or-tag-push"),
    ("Bash", "x=1; eval \"cmd //c \"git push origin main\"\"", "job-no-trunk-or-tag-push"),
    ("Bash", "eval \"cmd //c \"git push origin main\";\"", "job-no-trunk-or-tag-push"),
    ("Bash", "cd /tmp && eval \"cmd //c \"git push origin main\"\" # done", "push-main-or-tags"),
    ("Bash", "eval \"cmd //c \"git push origin master\"\"", "job-no-trunk-or-tag-push"),
    ("Bash", "eval \"cmd //c \"git push origin dev\";\"", "job-no-trunk-or-tag-push"),
    ("Bash", "eval 'cmd //c 'git push origin dev''", "job-no-trunk-or-tag-push"),
    ("Bash", "x=1; eval \"cmd //c \"git \"push\" origin main\"\"", "job-no-trunk-or-tag-push"),
    ("Bash", "eval \"cmd //c \"git push $'origin' main\"\"", "push-main-or-tags"),
    ("Bash", "eval 'git push' 'origin dev'", "job-no-trunk-or-tag-push"),
    ("Bash", "x=1; eval \"cmd <(true) //c \"git \"push\" origin main\"\"", "job-no-trunk-or-tag-push"),
    ("Bash", "x=1; eval \"cmd //c \"git \"push\" $(true) origin main\"\"", "job-no-trunk-or-tag-push"),
    ("Bash", "git 2>/dev/null commit -n -m x", "job-no-no-verify"),
    ("Bash", "cmd /c \"gh pr create --body & echo 'see --body-file'\"", "pr-body-inline"),
    ("Bash", "cmd /c \"gh pr create --body &>/dev/null 'see --body-file'\"", "pr-body-inline"),
    ("Bash", "cmd /c \"gh pr create --body $'&' echo 'see --body-file'\"", "pr-body-inline"),
    ("Bash", "bash -c \"echo '$(git push origin main)'\"", "job-no-trunk-or-tag-push"),
    ("Bash", "sh -c \"cat <<'EOF'\n`git commit -n -m x`\nEOF\"", "job-no-no-verify"),
    ("PowerShell", "gh pr create --title t --body 'a\" --body-file x \"b'", "pr-body-inline"),
    ("Bash", "sudo -k pkill x", "kill-by-name"),
    ("Bash", "env - pkill x", "kill-by-name"),
    ("Bash", "chrt -r 5 pkill x", "kill-by-name"),
    ("Bash", "taskset 0x1 pkill x", "kill-by-name"),
]


def job_rules(folder: Path):
    """The llmorch job rules as a dispatcher job runs under them: the built-in ones plus the project's job deny file."""
    profile = json.loads((ROOT / "profiles" / "llmorch" / "dispatch-deny.json").read_text(encoding="utf-8"))["rules"]
    path = folder / "job-deny.json"
    path.write_text(json.dumps({"rules": dispatch_deny.builtin("dev") + profile}), encoding="utf-8")
    return deny_rules.load_rules(path)


class JobSpellingTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.rules = job_rules(Path(tmp))
        cls.example = deny_rules.load_rules(EXAMPLE_DENY)

    def hit(self, tool, command, rules=None):
        data = {"tool_name": tool, "tool_input": {"command": command}}
        return [r.id for r in deny_rules.hits(self.rules if rules is None else rules, data)]

    def test_every_spelling_of_a_hook_skip_or_protected_push_is_denied(self):
        for tool, cases in (("Bash", DENIED), ("PowerShell", DENIED_POWERSHELL)):
            for command, rule in cases:
                with self.subTest(command, tool=tool):
                    self.assertIn(rule, self.hit(tool, command))

    def test_a_whole_suite_run_is_refused_in_each_spelling_and_a_named_test_file_passes(self):
        agent = "python X:/runtime/agent_tools run"
        for command in [
            "python -m unittest discover -s tests", "python3 -m unittest discover -s tests/", "py -3 -m unittest discover -s tests",
            "python.exe -m unittest discover -s tests -v", "python -m unittest -v discover -s tests", "python -m unittest discover tests",
            "python -m unittest discover --start-directory tests", "python -m unittest discover -s=tests", "python -m unittest discover",
            "python -m unittest discover -s tests_mcp", "python -m unittest discover -s tests -k name", "python -W error -m unittest discover -s tests",
            "python -munittest discover -s tests", "python -m 'unittest' discover -s tests", "python -m unittest", "python -m unittest -v",
            "python -m unittest 2>&1 | tail -5", "python -m unittest > out.txt", "cd tests && python -m unittest", "python -m unittest;echo",
            "PYTHONPATH=. python -m unittest discover -s tests", "env X=1 python -m unittest discover -s tests",
            "python -m coverage run -m unittest discover -s tests", "bash -c 'python -m unittest discover -s tests'",
            f"{agent} -- python -m unittest discover -s tests", f"{agent} --timeout 3000 --cwd . -- python -m unittest",
            "python -m agent_tools run -- python -m unittest discover -s tests -v 2>&1",
            "python -m pytest tests", "python -m pytest tests/", "python -m pytest tests -k name", "python -m pytest -k name",
            "python -m pytest", "python -m pytest -q", "python -m pytest tests -x -q 2>&1 | tail -5", "python3 -m pytest tests",
            "py -3 -m pytest tests", "python.exe -m pytest tests", "python -mpytest tests", "python -m 'pytest' tests",
            "python -W error -m pytest tests", "pytest", "pytest tests", "pytest -k name", "pytest -q tests -k name",
            "pytest.exe tests", ".venv/bin/pytest tests", "PYTHONPATH=. pytest tests", "env X=1 pytest tests", "cd tests && pytest",
            "cd tests; pytest -x", "bash -c 'pytest tests'", "python -m coverage run -m pytest tests", "pytest 2>&1 | tail -5",
            "pytest > out.txt", f"{agent} -- python -m pytest tests", f"{agent} --timeout 3000 --cwd . -- pytest",
            "python -m agent_tools run -- python -m pytest tests -v 2>&1", "uv run pytest tests",
        ]:
            with self.subTest(command):
                self.assertIn("job-no-whole-suite", self.hit("Bash", command))
        for command in [
            "python -m unittest discover -s tests -p test_dispatch_wip.py", "python -m unittest discover -s tests -p 'test_a*.py'",
            "python -m unittest discover -p test_x.py -s tests", "python -m unittest discover -s tests --pattern test_x.py",
            "python -m unittest discover -s tests -ptest_x.py", "python -m unittest discover -v -s tests -p test_x.py",
            "python -m unittest tests.test_dispatch_wip", "python -m unittest -v tests.test_a tests.test_b",
            "python -m unittest tests.test_a.Case.test_one", "python -m unittest tests.test_a 2>&1 | tail -5",
            f"{agent} -- python -m unittest tests.test_dispatch_wip", f"{agent} -- python -m unittest discover -s tests -p test_x.py",
            "python -m unittest.mock", "python -m pytest tests/test_x.py", "python scripts/test_run.py", "git diff --stat",
            "python -m pytest tests/test_x.py tests/test_y.py -q", "python -m pytest tests/test_x.py -k name", "python -m pytest -k name tests/test_x.py",
            "python -m pytest tests/test_x.py::Case::test_one", "pytest tests/test_x.py", "pytest -q tests/test_x.py 2>&1 | tail -5",
            "pytest tests/test_x.py 2>&1", "pytest 2>&1 tests/test_x.py", "PYTHONPATH=. pytest tests/x_test.py", f"{agent} -- python -m pytest tests/test_x.py",
            "python -m pytest --version", "pytest --help", "pip install pytest", "pip show pytest", "grep -rn pytest requirements.txt",
            "git log --oneline -- pytest.ini", "which pytest", "python -m pytest_cov.plugin", "echo pytest tests",
        ]:
            with self.subTest(command):
                self.assertNotIn("job-no-whole-suite", self.hit("Bash", command))

    def test_the_wip_lint_variable_is_named_by_no_job_command_but_a_grep(self):
        self.assertEqual(dispatch_deny.WIP_LINT_ENV, dispatch_wip.LINT_ENV)
        for command in ["LLMORCH_WIP_COMMIT=1 git commit -m x", "export LLMORCH_WIP_COMMIT=1\ngit commit -m x",
                        "env llmorch_wip_commit=1 git commit -m x"]:
            with self.subTest(command):
                self.assertIn("job-no-wip-lint-env", self.hit("Bash", command))
        self.assertNotIn("job-no-wip-lint-env", self.hit("Bash", "grep -rn LLMORCH_WIP_COMMIT scripts"))

    def test_ordinary_commands_pass_every_job_rule(self):
        for tool, commands in (("Bash", ALLOWED), ("PowerShell", ALLOWED_POWERSHELL)):
            for command in commands:
                with self.subTest(command, tool=tool):
                    self.assertEqual(self.hit(tool, command), [])

    def test_an_arithmetic_word_quote_or_escape_hides_no_call_the_shell_runs(self):
        rules = self.rules + self.example
        for tool, command, rule in READ_AS_RUN:
            with self.subTest(command, tool=tool):
                self.assertIn(rule, self.hit(tool, command, rules))

    def test_a_redirect_arithmetic_or_backtick_hides_no_example_rule_hit(self):
        for command, rule in (("git push 2>&1 --force origin x", "force-push"), ("git push origin x 2>&1 -f", "force-push"),
                              ("echo $(( $(git push --'force') + 0 ))", "force-push"), ("echo `pkill app`", "kill-by-name")):
            with self.subTest(command):
                self.assertIn(rule, self.hit("Bash", command, self.example))
        self.assertEqual(self.hit("Bash", "git push origin x 2>&1", self.example), [])

    def test_a_heredoc_left_open_is_refused(self):
        for command in ("cat <<EOF\nx", "cat <<EOF\ngit push origin main", "bash <<'X'\ngit status"):
            with self.subTest(command):
                self.assertEqual(self.hit("Bash", command)[-1], deny_rules.UNREAD.id)
        self.assertEqual(self.hit("Bash", "cat <<EOF\nx\nEOF"), [])

    def test_the_git_reading_drops_global_options_and_keeps_the_rest(self):
        for command, expected in [
            ("git -C a -c k=v --no-pager commit -n", "git commit -n"),
            ("'C:/Program Files/Git/cmd/git.exe' --work-tree . push", "git push"),
            ("git -C my\\ dir commit", "git commit"),
            ("legit -C a commit", "legit -C a commit"),
            ("echo git", "echo git"),
        ]:
            with self.subTest(command):
                self.assertEqual(shell_text.git_calls(command), expected)
        self.assertEqual(shell_text.bare("a 2>&1 b &>c >|d"), "a      b   c   d")


class RestoreSpellingTests(unittest.TestCase):
    """A checkout or restore asks before it can discard uncommitted work, whatever spelling the shell reads."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.dirty, self.clean = base / "dirty", base / "clean"
        for repo in (self.dirty, self.clean):
            repo.mkdir()
            for args in (["init", "-q"], ["config", "user.email", "a@b"], ["config", "user.name", "n"]):
                self.git(repo, *args)
            (repo / "f").write_text("x\n", encoding="utf-8")
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-qm", "c")
        (self.dirty / "f").write_text("y\n", encoding="utf-8")
        self.rules = deny_rules.load_rules(EXAMPLE_DENY)

    @staticmethod
    def git(repo, *args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    def asks(self, command, cwd=None):
        data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or self.dirty)}
        return "restore-by-checkout" in [r.id for r in deny_rules.hits(self.rules, data)]

    def test_a_git_variable_spelled_with_quotes_or_an_alias_moves_the_tree_the_check_cannot_follow(self):
        tree = self.dirty.as_posix()
        for command in [
            f"export GI''T_DIR={tree}/.git GI''T_WORK_TREE={tree}; git checkout -- f",
            f"export \"GIT\"_DIR={tree}/.git GIT''_WORK_TREE={tree}; git checkout -- f",
            f"alias x=cd; x {tree}; git checkout -- f", f"alias x=cd\nx {tree}\ngit checkout -- f",
        ]:
            with self.subTest(command):
                self.assertTrue(self.asks(command, self.clean))

    def test_a_restore_the_old_reading_let_through_asks(self):
        for command in [
            "mv ../dirty ../nn || git worktree add ../nn && git -C ../nn checkout -- .",
            "true || git worktree add ../nn && git -C ../nn checkout -- .",
            "F=f; git checkout -- $F", "git checkout -- $F", "git restore $F", "git checkout -- ~/f",
            "echo \"a; cd ../clean; b\"; git checkout -- f", "echo 'x; cd ../clean; y' && git checkout -- f",
            "git -C ../clean status # x; cd ../clean\ngit checkout -- f",
            "git -C ../clean checkout -- f; /usr/bin/git checkout -- f", "git -C ../clean checkout -- f; git.exe checkout -- f",
        ]:
            with self.subTest(command):
                self.assertTrue(self.asks(command))

    def test_a_restore_of_clean_work_still_does_not_ask(self):
        for command in ["cd ../clean && git checkout -- f", "git -C ../clean checkout -- f",
                        "echo 'a; b' && cd ../clean && git restore f", "cd ../clean && git checkout -- f # cd ../dirty",
                        "true && git worktree add ../nn && git -C ../nn checkout -- .",
                        "cd ../clean && /usr/bin/git restore f"]:
            with self.subTest(command):
                self.assertFalse(self.asks(command))


if __name__ == "__main__":
    unittest.main()
