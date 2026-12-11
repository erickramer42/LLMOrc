# ADR-0065: The Comment Check Covers TypeScript, PowerShell and YAML, ASCII Comments and Module Docstrings

Date: 2026-12-11
Status: Accepted

## Context

`scripts/comment_check.py` refused an added comment line that is not a
directive or a `trap:` line, in Python and shell files only. The tree also
holds TypeScript under `web/`, PowerShell scripts and YAML (CI, compose,
Kubernetes), where a comment went in unchecked. The check did not look at
characters in a comment, and the one-line module docstring rule had no
check.

## Decision

- **Languages.** `.ts` and `.tsx` (`//` and `/* */`; a string, a template
  literal with its `${}` expressions and a regex literal are not comments),
  `.ps1` (`#`, `<# #>`; single, double and here-strings are not comments)
  and `.yml` and `.yaml` (`#` at the start of a token; a quoted scalar and
  the body of a `|` or `>` block scalar are not comments). A `trap:` line is
  `// trap:` in TypeScript and `# trap:` elsewhere.
- **Directives.** `eslint-`, `@ts-expect-error`, `@ts-ignore`,
  `prettier-ignore` and the triple-slash `/// <reference` line join the
  existing set, in every language.
- **ASCII.** An added comment line, a directive or `trap:` line included,
  with a character above ASCII is refused. The message names the fix: a
  keyboard character.
- **Module docstrings.** A changed Python module is refused when its module
  docstring is more than one line and the docstring text differs from the
  base. An unchanged docstring, in a module the diff touches or not, is
  left alone, so no old file is swept. A new module is judged against no
  docstring.
- **Exit contract.** `check` and `staged` exit 1 on any of the three
  refusals and print one line per hit and one advice line per kind. `count`
  also prints `non_ascii_comment_lines` and `multi_line_module_docstrings`,
  the existing tree's debt in the two new rules; it still exits 0.

## Consequences

- A comment added in `web/`, a PowerShell script or a workflow file is
  refused like one in Python.
- A comment inside a block scalar (a `run: |` body) is data to this check,
  not a comment; the check does not read shell inside YAML.
- A JSX text node that holds an apostrophe followed by `//` on one line can
  read as a comment; a string never runs past its line, so one line is the
  most affected.
- `selftest` pins each language and each rule, and was seen to fail with
  each one's code removed.
