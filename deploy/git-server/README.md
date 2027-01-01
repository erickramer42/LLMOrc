# The server hook behind `server_guard: hook`

A plain git project's host block may say `"server_guard": "hook"` (ADR-0229): a hook on the server refuses any push a
job may not make. This folder ships that hook, `pre-receive`. The llmorc repository never installs it on a server: the
owner does, once per bare repository, and then proves it from a client with `git-hook-probe` (ADR-0230). Until a probe of
the remote has passed, dispatch and host-mode local CI refuse the project and name the command.

## What the hook allows

- A push **without** the owner's good push certificate may only create or fast-forward `refs/heads/dispatch/<name>`.
  A tag, a deletion, a non-fast-forward, a new object that is not a commit or any other ref refuses the whole push.
- The trunk (`llmorc.trunk`) moves **only** by fast-forward, in a push whose certificate status is `G`, nonce status
  `OK` and key the configured landing key (`llmorc.landingKey`). A push never creates or deletes the trunk.
- A setting the hook needs that is missing, false or empty refuses every push, and so does a push into a namespace.

Each refusal prints `llmorc-pre-receive: refused <ref or the push>: <why>`, which the pusher sees as a `remote:` line.

## Install it (on the server, in the bare repository)

```sh
cd /srv/git/widget.git
cp /path/to/llmorc/deploy/git-server/pre-receive hooks/pre-receive
chmod 755 hooks/pre-receive
git config receive.denyDeletes true
git config receive.denyNonFastForwards true
git config receive.fsckObjects true
git config receive.certNonceSeed "$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
git config llmorc.trunk refs/heads/main
git config llmorc.landingKey '<the landing key, exactly as GIT_PUSH_CERT_KEY shows it>'
```

`receive.certNonceSeed` makes `git receive-pack` ask a signed push for a nonce and check it (the hook takes only nonce
status `OK`; leave `receive.certNonceSlop` unset). The landing key is what `git receive-pack` exports as
`GIT_PUSH_CERT_KEY`: the long key id of a GPG key, or the `SHA256:...` fingerprint of an SSH key
(`ssh-keygen -l -f key.pub`) when the landing side signs with `gpg.format ssh`. For an SSH key the server verifies
the certificate against `gpg.ssh.allowedSignersFile`; a key not in that file never reads as status `G`. The landing
side pushes the trunk with `git push --signed`.

## Prove it (from a client)

```sh
python -m tasks git-hook-probe --project <name>
```

The probe pushes from a throwaway repository to the host block's `remote`, never naming the trunk: a branch outside
`refs/heads/dispatch/`, a tag and a push mixing a dispatch branch with a refused ref (each must be refused with the
hook's own line), one new `refs/heads/dispatch/llmorc-probe-<time>-<id>` branch (which must be taken: it shows the
settings above are in place), then a non-fast-forward and a deletion of that branch (each refused). It writes
`<records>/hook_probes/<digest of the remote>.json`, bound to the remote's exact address and the time; dispatch takes
only a passing record of its own remote that is at most 30 days old. A failed, missing, stale or other remote's record
refuses, so probe again after any change on the server.

No push can delete the probe's branch (`receive.denyDeletes` and the hook both refuse). It is listed under `left` in
the record and in the command's output; delete it on the server:

```sh
git -C /srv/git/widget.git update-ref -d refs/heads/dispatch/llmorc-probe-<time>-<id>
```
