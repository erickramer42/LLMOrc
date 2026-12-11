# Repo Process

How this repository records decisions and checks itself.

## ADR-0067: ADRs Are Entries in Area Files, and One Check Accepts Both Forms

Status: Accepted
Date: 2026-12-11
Supersedes: ADR-0018

A decision is an entry in an area file under `docs/decisions/`, not a file of
its own. The numbered files stay until later lanes fold them into area files,
so `scripts/adr_check.py` accepts both forms during the move.

The format is the header of `docs/decisions/README.md`. An area file is
`# <Area>`, one scope line, then entries `## ADR-NNNN: <title>`, each with a
`Status:` line and a `Date:` line. A changed decision is rewritten in place;
git holds the old text. Measurements live in `measurements*.md` as
`## M-NN: <title>` with a `Registered: <full sha>` line.

`adr_check.py` fails, and each message names the fix, when:

- **Number.** An ADR or measurement number appears more than once across the
  numbered files and the area entries.
- **Status.** An entry or numbered file has no `Status:` line.
- **Supersede link.** A `Supersedes: ADR-NNNN` line has no matching
  `Status: Superseded by ADR-NNNN` on the old ADR, or the reverse, or names an
  ADR that does not exist. The two sides may be in either form.
- **Registration.** A measurement's `Registered:` sha is not a full sha, is not
  a commit, or is not an ancestor of HEAD (`git merge-base --is-ancestor`).
  That commit is the proof the prediction came before the first sample, so the
  CI jobs that run the tests fetch full history.
- **Index.** A numbered file lacks its table row, an area file lacks its
  section, an entry lacks its bullet, or an index row, section or bullet names
  something that does not exist. A row's Status matches the file's.

The 200-line cap and its ratchet in ADR-0018 are gone: `scripts/docs_size.py`
owns sizes, at 300 lines per Markdown file (ADR-0066). The supersede-link rule
of ADR-0018 holds as above.
