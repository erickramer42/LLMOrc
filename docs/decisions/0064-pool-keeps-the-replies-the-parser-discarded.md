# ADR-0064: The Pool Keeps the Replies the Parser Discarded

Date: 2026-12-11
Status: Accepted

## Context

From 2026-12-03 to 2026-12-06 the pool's cost ledger holds 9 reads that
ended in an error after the model call was paid for: $17.8 of $412. The
claim lapsed and the read ran again in full about an hour later. The pool
log gives the cause of each: 8 were "the reply is not one JSON object" and
1 was "the note must be text of at most 2000 characters" (a read that
cost $6.38 over two calls).

`worker_pool.parse` accepted a reply only when the whole reply, or the
whole reply inside one fence, was a JSON object. A reply with a sentence
before or after the object, or a fence in the middle of prose, raised, and
the items in it were lost. `submit_result` refuses a note over
`MAX_NOTE` (2,000 characters), so an over-long note lost the items beside
it.

## Decision

**One object, found anywhere.** `parse` decodes every top-level JSON
object in the reply, bare, fenced or among prose, and takes the one that
holds an `items` list. Two objects with an `items` list, the same one
twice included, is an error (`the reply holds more than one JSON object
with an items list`): the pool never chooses between them. An object
without an `items` list is not a candidate. No object at all keeps `the
reply is not one JSON object`; objects but no `items` list keeps `the
reply has no items list`. A reply cut off mid-object gives the second
error, and no inner item is taken from it.

**An over-long note is cut in the pool.** A note longer than `MAX_NOTE`
is cut to `MAX_NOTE` characters ending in ` [note cut]`, and the items are
sent with it. The board's limit and `kinds.note` stay as they are, so a
caller of `submit_result` still gets the refusal.

**Fail closed.** A reply with no usable answer still sends nothing and
leaves the claim to lapse. Nothing is made up from a failed parse, and the
prompt, the model's output shape and the judge do not change.

**Versions.** No prompt, kind, board or judge version changes.

## Consequences

- A paid reply whose object is surrounded by prose or fences is sent
  instead of read again. Replies like the 8 above no longer lapse.
- An answer the pool cannot tell apart from a second one costs the read as
  before.
- A cut note can drop a file mention the board's note check looks for;
  the board's retry then asks for it, as for any note.
