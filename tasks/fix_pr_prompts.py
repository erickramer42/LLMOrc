"""fix-pr --apply's model-facing text: one prompt per model step and the JSON each reply holds (ADR-0059)."""

FIX_PR_PROMPT_VERSION = "fp1"

PREAMBLE = """\
You have no tools. Everything you need is below, each part under its own
header. Reply with one JSON object and nothing else.
"""

HUNK = PREAMBLE + """
A pull request's branch is being merged with {trunk}, and one block of
{path} conflicts. BASE is the block before either side changed it, PULL
REQUEST is the branch's version of it, and {trunk_upper} is {trunk}'s.
Write the block as {trunk}'s version with the pull request's change
carried into it: keep every change {trunk} made, add what the pull
request added, and change what it changed, in {trunk}'s current wording
and layout. Do not add anything else. Lines marked ... in the context
are cut for length.

The pull request's last commit on the file: {head_subject}
{trunk}'s last commit on the file: {onto_subject}

=== CONTEXT BEFORE (as merged) ===
{before}
=== BASE ===
{base}
=== PULL REQUEST ===
{head}
=== {trunk_upper} (your answer replaces this block) ===
{onto}
=== CONTEXT AFTER (as merged) ===
{after}
=== REPLY ===
{{"merged": "the block's lines, each ending in \\n", "why": "one sentence"}}
"""

WHOLE_FILE = PREAMBLE + """
A pull request's branch is being merged with {trunk}, and {path} conflicts
as a whole: {why}. BASE is the file before either side changed it, PULL
REQUEST is the branch's version and {trunk_upper} is {trunk}'s. Write the
merged file: every change {trunk} made and every change the pull request
made, nothing else.

=== BASE ===
{base}
=== PULL REQUEST ===
{head}
=== {trunk_upper} ===
{onto}
=== REPLY ===
{{"merged": "the whole merged file", "why": "one sentence"}}
"""

EDITS = """{{"edits": [{{"file": "a path below", "old": "text copied exactly from that file,
found once in it", "new": "its replacement"}}], "why": "one sentence"}}
An empty edits list means no change is needed; say why."""

DELETED = PREAMBLE + """
A pull request's branch is being merged with {trunk}. {trunk} deleted
{path} in the commit "{onto_subject}", and the pull request changed it.
The pull request's diff of the file is below. Either drop the change
(reply {{"drop": true, "why": "one sentence"}}), or carry it into the file
that now holds that text, as edits to a file listed below: each holds a
line the pull request changed, shown around it as it is after the merge.

=== THE PULL REQUEST'S DIFF OF {path} ===
{diff}
{files}
=== REPLY ===
""" + EDITS

REVIEW = PREAMBLE + """
A review of a pull request {event_text} at {where}. Fix what it names
with the smallest change that answers it, as edits to {file} (its lines
below are as they are after merging {trunk}). If the claim is wrong,
reply with no edits and say why.

=== THE REVIEW'S ITEM ===
{claims}
=== THE QUOTE IT CITES ===
{quote}
=== {where}, {lines} LINES EITHER SIDE, AFTER THE MERGE ===
{excerpt}
=== THE PULL REQUEST'S DIFF OF {file} ===
{diff}
=== REPLY ===
""" + EDITS

CI = PREAMBLE + """
A pull request's CI job {job} failed. Its failing step, first error and
context lines are below, with the pull request's changed files. Fix the
failure with the smallest change, as edits to the files below.

=== THE FAILURE ===
{excerpt}
{files}
=== REPLY ===
""" + EDITS

FILE = "=== FILE {path} ===\n{text}"
NO_FILE = "No file at {trunk} holds a line the pull request changed."
