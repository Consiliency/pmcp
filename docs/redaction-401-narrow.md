# Escaped URL tails after redaction (Consiliency/pmcp#401)

In this document "main" means the redactor as it was before the change that the
section describes, not the current `main` branch. For the residuals pinned by
tests it is the frozen copy in `tests/_main_redactor.py`, from before the
additive rules.

These rules run on a tool result only when redaction is on. `gateway.invoke`
redacts when `options.redact_secrets` is true, or when no `options` are given
and the call returned a task. `gateway.tasks_result` redacts unless `options`
are given without `redact_secrets: true`. Resource text gets the exact-value step,
the output budget and the patterns a policy file configures, and none of the
built-in rules. Auth diagnostics are always redacted, by
`sanitize_auth_diagnostic`.

## Order of the steps

1. `process_output` and `sanitize_auth_diagnostic` withhold the exact values (8
   characters or longer) of registered secrets, whether redaction is on or not:
   values resolved from 1Password references, the 1Password service-account token
   and a modern peer's `credential_ref`. Other keys, such as one from the user
   store or `${ENV_VAR}`, are not registered.
2. `process_output` cuts the text to the output budget.
3. The base pass: URLs, Authorization, Bearer, keywords, JWTs.
4. The policy patterns (`redact_secrets` only).
5. The additive rules, with what they found in the decoded views of the input.
6. What earlier steps only spelled differently is put back: URL tails
   (Consiliency/pmcp#401) and, in a structured result, text after a URL
   (Consiliency/pmcp#410) and quote escapes (Consiliency/pmcp#290).
7. What the patterns and the fixed token forms match in decoded text is withheld
   (Consiliency/pmcp#482), and so is the word after a keyword and escaped white
   space.
8. `sanitize_auth_diagnostic` cuts to `max_length`. `process_output` returns
   only a truncation notice if the markers made the text longer than the budget.
   Otherwise it parses a structured result again, unless the text was cut. If
   that result, measured as indented JSON, no longer fits the budget, the result
   is an empty string marked as truncated.

## The problem

The redactor's URL pass (`pmcp.auth._sanitize_base`) matches
`https?://[^\s"'<>]+`, strips a trailing `).,;` run and rewrites the rest with
`redact_auth_url`. Inside JSON text a URL runs into the `\"` that escapes its
closing quote. The URL pass then encodes that backslash as `%5C` (and `)`, `,`,
`;` before it as `%29`, `%2C`, `%3B`). The result is no longer valid JSON, so
`process_output` falls back to a string and a benign search result such as

```text
<Card href="https://www.youtube.com/watch?v=kQmXtrmQ5Zg">
```

came back damaged.

## What changed

Restoration runs after the base pass, the policy patterns and the additive pass,
in the two public entry points only: `sanitize_auth_diagnostic` and
`PolicyManager.redact_secrets`. One step follows it, which only writes markers:
withholding what decoded text shows (Consiliency/pmcp#482, below). Each call
uses a fresh per-call record held in a `ContextVar` that is reset in a
`finally`. `_sanitize_base` returns exactly main's text. While it runs, it
records:

- the exact text after the URL pass (the snapshot);
- the edits the base pass makes, and in a structured result the URL parts it
  spells differently;
- for each eligible URL match, its span in that snapshot, the bytes the URL pass
  emitted there, and the original matched text.

A direct caller of `_sanitize_base` without a record gets main's output and
nothing is restored. If `_sanitize_base` runs twice under one record, the
record is poisoned and nothing is restored.

### Eligibility

A URL match `whole` is recorded only when all of these hold:

- `core = whole.rstrip(").,;\\")` differs from `whole`. Main strips only
  `).,;`; the backslash is added deliberately, because it is the JSON escape of
  the closing quote.
- The URL pass changed the match.
- `core` fully matches this ASCII grammar:

  ```text
  https?://[A-Za-z0-9.-]+(?:/[A-Za-z0-9._~/-]*)?(?:\?[A-Za-z0-9._~=&-]*)?
  ```

  This is a conservative proof boundary, not a URL grammar. No `%`, `+`,
  userinfo, port or fragment reaches restoration.
- `redact_auth_url(core) == core`: the core is unchanged by URL redaction and
  normalization. This rejects secret query keys, dropped pairs and altered
  hosts.
- The URL pass's output starts with `core`.

The only difference a restore can make is therefore the original trailing
`).,;\` run. No query value or other core byte is recovered.

### The survival certificate

Restoration happens only if the text, after the Authorization, Bearer, keyword,
JWT, operator-pattern and additive passes, equals the snapshot byte-for-byte.
Then no later pass changed anything and every recorded offset is exact. At each
recorded span the canonical bytes must still be present; the raw match replaces
them through an ordered slice/join. There is no `str.replace` and no search, so
a literal canonical `%5C` URL elsewhere in the text is never touched.

This includes the redactions added for Consiliency/pmcp#478 (escaped views,
carried through the base pass's recorded edits, and the Authorization
credential): they are applied by the additive pass, after the snapshot, so
they cancel the restore; they never re-expose anything. Recording the base
pass's edits does not change its output.

Any change made by a **post-URL pass** listed above, anywhere in the text,
cancels the restore of every URL tail in it. Redactions made by the URL pass
itself (a secret query value, userinfo, a fragment) are part of the snapshot.
They do not cancel restoration of other, eligible URLs in the same text; the
redacted URL itself is ineligible.

### Truncation

`sanitize_auth_diagnostic` cuts to `max_length` characters: 400 by default, no
cut for `None`. It checks the certificate against the full, uncut text. With a
nonnegative `max_length` it then rebuilds only the first `max_length` characters
of the unrestored text and restores only spans wholly inside them. A span the
cut reaches into keeps its partial encoded bytes (for example `…abc%` or
`…abc%5`), so a cut diagnostic is not always a prefix of the uncut one. A
negative `max_length` restores nothing before the slice.

When decoded text holds a token with a fixed form (Consiliency/pmcp#482, below),
the whole text is restored first, the token is withheld, and the cut is taken
last. The result is then a prefix of the uncut one. A restore shortens the text,
so a few more characters of the finished, redacted text can fit.

## Why secrecy cannot decrease

Every pass before the restore sees and produces exactly what it did without it.
The only step after it writes markers and puts nothing back. The certificate
allows no recovery if any pass between the URL pass and the restore changed
anything. An eligible core is unchanged by URL redaction and is already printed
in clear by main. A restore can only put back the punctuation/backslash run main
itself encoded at the end of that core. It never recovers a removed value, a
marker, surrounding text or a literal URL elsewhere. An operator pattern that
changes the text as it stands runs before the certificate and cancels it. A
match that only decoded text shows is withheld after the restore and does not
cancel it (Consiliency/pmcp#482, below).

This patch preserves main's secrecy decisions. It does not claim that main
identifies every possible secret: an input on which main already leaks is a
baseline defect, not something this change fixes.

## Known limitations

- Values with `%XX` escapes or `+` keep main's output (for example
  `q=a+b` becomes `q=a%20b%5C`). So do secret keys, userinfo, ports, fragments
  and encoded delimiters.
- A text with any change by a post-URL pass keeps every URL tail as the URL pass
  printed it, even where a benign URL elsewhere survived unchanged. Restoring
  through a changed snapshot would need separate, reviewed provenance tracking.
  The two repairs for structured results below (Consiliency/pmcp#410,
  Consiliency/pmcp#290) do survive such changes.
- Such texts can still fall back from JSON to a string in `process_output`.
- **The dict-to-string trade (Consiliency/pmcp#478, accepted; follow-up
  Consiliency/pmcp#483).** When a structured result holds both an eligible URL
  tail and a value that a post-URL pass redacts, the restore is cancelled, the
  `%5C"` stays, the document no longer parses and the result is a *string*, with
  the secret withheld. So callers must handle `str`. Measured on 324 structured
  cells (12 forms in a `{"t": …}` field, 9 keys, depths 0-2): a dict in 279
  before Consiliency/pmcp#478, in 252 after it, and in 297 since
  Consiliency/pmcp#290. The 27 that are still strings are the form
  `{"<key>": "https://example.test/a?v=1\\", "b": "c"}` as text in that field;
  the same object as the result itself stays a dict. The trade is pinned by tests
  (`tests/test_redaction_478_escaped.py`, which also show the dict when the
  Consiliency/pmcp#478 spans are removed), so a provenance-tracked restore has
  to flip them on purpose.

## Escaped text and Authorization credentials (Consiliency/pmcp#478)

The additive context rules (keyword, keyword list, Authorization, Bearer, URL
query) also read up to four decoded layers of JSON string escapes of the
**raw** input, so `\"token\": \"…\"` is read as `"token": "…"`. They read the
raw input, not the base pass's output, because the URL pass runs over escapes
in escaped text and re-encodes or drops the next line's key
(`?q=1\ntoken:` becomes `%5Cntoken%3A`). Each span maps back over whole
escapes and is carried to the final text through the edits every earlier pass
recorded (the base pass's, then each policy pattern's). An
Authorization-credential rule reads the raw text and every view.

The credential rule takes a token68 credential after the scheme word, or an
auth-param list: two or more comma-joined `name=value` parameters (not when the
first value is single-quoted, see Consiliency/pmcp#494 below), or a run of
parameters with known Digest, OAuth, AWS4 or HTTP Signatures names in which one
parameter counts on its own. A parameter counts when its value is double-quoted
under one of those known names, or when it is bare or single-quoted under a
credential name (`response`, `Credential`, `Signature`, `oauth_signature`,
`oauth_token`) and its value is credential-shaped: not a number, date or time,
not a run without a letter or digit, not a URL, and not a single-case or
Titlecase all-letter word (`signature=mismatch` is a log's status). The run may
be joined by commas or, as hand-written logs and some clients do (not RFC 7616),
by spaces on the same line; it stops at the first space-joined parameter with
another name (Consiliency/pmcp#485). A bare value may hold `;` (AWS4's
`SignedHeaders=host;x-amz-date`), and a comma may have one obs-fold on either
side (RFC 7616 lays out one parameter per line).

This partly addresses Consiliency/pmcp#417: its repro (a secret-named query
key in a URL spelled with `\/` inside a JSON string) is withheld at every
depth, and the document stays a document. Other spellings in that issue are
not covered here.

What stays out, by design:

- runs that only look random (the scored part of `_shape_spans`), which are read
  in the base output. The policy patterns and the tokens with a fixed form were
  left out too, until Consiliency/pmcp#482 (see "Patterns on escaped text"
  below). As at depth 0, the URL query rule also asks the patterns about a
  percent-decoded query value of a URL found in a view;
- escape depth 5 and more, counted from the raw input of a public entry point,
  and non-JSON escape dialects (`\'`, `\xNN`, `\U0001F600`, `\u{…}`). A
  structured result is serialized first, which uses one layer: text inside it is
  read up to three layers deep.

Residuals. Each item is pinned by a test in
`tests/test_redaction_478_escaped.py` on every entry point at depths 0-2
(`test_disclosed_residuals`, `test_disclosed_over_redactions`), except where
noted, so a fix has to flip it on purpose. Main keeps every kept value too:

- an all-letter, single-case or Titlecase credential of 8 or more letters
  followed by another word on its line
  (`Authorization: Basic qzhunterwombat was rejected`), and one of 7 letters
  or fewer (`Authorization: Basic qzhuntr`) (owner decision: the narrow
  prose guard);
- a credential that is a number, a date or a time (`Authorization: Pin
  12345678`, `2026-11-07`, `10:30:15`);
- a malformed token68 split by a comma (`Basic Zm9v,OmJhcg`: `OmJhcg` reads
  as the next list item);
- a single bare auth-param under a credential name whose value is one
  single-case all-letter word (`Authorization: Digest
  response=qzhunterwombat`), so that `signature=mismatch` stays a status;
- space-joined auth-params after a parameter with another name
  (`username="bob" x-trace=…`: the run stops there), and space-joined
  parameters on the next line after an obs-fold without a comma;
- over-redaction: a token68-shaped word after the scheme is redacted even in
  prose (`Authorization: denied user_id`), and so are two or more
  comma-joined `name=value` fields after it
  (`authorization=none user=bob, retry=2`), one double-quoted field with a known
  auth-param name (`authorization=none realm="internal"`), one bare
  credential-named field with a credential-shaped value
  (`authorization=ok signature=ab12cd34ef`), and the known-name fields
  space-joined with a field that counts, before or after it
  (`authorization=denied username=bob response=ab12cd34ef` withholds `bob`);
- inside the depth cap, two contrived shapes are withheld at depth 0 but not
  at depth 1, as on main (`test_disclosed_escaped_residuals`): a second
  `Authorization` key read as the first one's quoted value
  (`Authorization: Basic "Authorization": Basic keyid:…, x`), and a Bearer
  value that opens with `\\"`, where the view rules stop;
- a URL as a credential: a token68 run holding `://` is not taken;
- applying a redactor twice is idempotent on the tested corpora
  (`test_idempotent_on_the_named_corpora`), but not in general: a second pass
  can merge `[REDACTED][REDACTED]` or re-encode a marker inside a URL.
  Nothing is re-exposed.

Cost: work and memory are linear, counted (the work counter) and measured
(`tracemalloc` peaks) to 256 KiB. Peak memory per character is flat with
size; on the adversarial shapes measured for Consiliency/pmcp#478 it stayed
under 90 bytes (main, on the same shapes: under 60). Long auth-param lists use
more: about 140-215 bytes per character at 256 KiB, for single-quoted,
double-quoted and bare lists (174 for a double-quoted one before
Consiliency/pmcp#494 as well). CPU stays within the slow tier's ratio canary:
6x the pre-Consiliency/pmcp#478 pipeline on the same input, at 256 KiB. A
separate probe at 1 MiB measured about 0.9-2.6x on every shape it tried.

Broader percent/`+` normalization and structured redaction are separate work
(Consiliency/pmcp#407, Consiliency/pmcp#423).

## Shapes the rules used to miss (Consiliency/pmcp#494, #411, #422, #421)

These only add redaction, in the additive pass; the base pass is unchanged.
They hold on raw text and at JSON-escape depths 1 and 2, and are pinned in
`tests/test_redaction_missed_shapes.py`.

- **Single-quoted auth-params (#494).** `Authorization: Digest
  response='ab12cd34ef'` is withheld. A single-quoted parameter counts under
  the same names and value test as a bare one, and not when its value holds a
  space. Several single-quoted parameters are not a credential by their number
  alone, so `authorization=none user='bob', retry='2'` is unchanged. Once one
  parameter counts, the whole run is withheld.
- **Signed URLs (#411).** The values of `Signature`, `X-Signature`,
  `X-<vendor>-Signature` (AWS, Google Cloud Storage, Alibaba OSS, Volcengine
  TOS), `q-signature`, `sig`, `hdnea`, `hdnts`, `hdntl` and `__gda__` are
  withheld in a URL query, in any case, percent-encoded or after an HTML `&amp;`.
  All are read with an index too (`sig[]`), and most with other joiners
  (`X_Amz_Signature`, `__hdnea__`).
  Whatever the value is, it is withheld: `sig=1` too. A name ending in `hmac`
  or `sign`, or in `signature` after any other word, counts only over a hex
  digest (32 digits or more), so `hmac=sha256` and `sign=leo` are kept.
- **Relative URLs (#411).** All of these names, and those below, are also read
  in a query without `http(s)://`: `/a?sig=...`, `//host/a?...`, `wss://...` and
  a query on its own (`?sig=...`). The `?` must start its word or follow a path
  with a `/` in it, `mailto:`, or a file or host name (`page.html?sig=...`), or
  two pairs must follow it (`download?page=2&sig=...`). So `ready?sig=1` is
  prose. It must not follow a quantifier, and a bracket only where a path ends in
  one (`/items(5)?sig=...`), not as in a regular expression (`/v1/(?:token)=`).
  A known limit: a value runs to the next `&`, `#`, white space, quote, `<`, `>` or backtick,
  less any `).,;\` at its end, so in `path=/a?sig=1,status=500` and
  `|/a?sig=1|200|` the text after the `,` or `|` goes with it. Neither can end a
  value: a password or an Akamai token can hold both, and the rest of it would
  show.
- **Where a name can stand.** After a `?` or a `&`, and after a `;` that a name
  and a `=` follow; any other `;` belongs to the value before it. After a `;` in
  an `http(s)://` URL the base pass's own names (`code`, `key`, ...) count too.
  The fragment of a relative URL is read as its query is (`/a#sig=...`); that of
  an `http(s)://` one is dropped, as before. What stands in quotes
  right behind a name with a keyword and its `=` (`?token="..."`) is that name's
  value.
- **A URL that is encoded as a whole.** In a text, a path or a form
  (`https%3A%2F%2Fh.test%2Ff%3F...`, `%2Ff%3F...`, `mailto%3A...`) it is read as one
  in a query value is, by the next rule, and withheld whole when it holds a
  secret. It ends at white space, a quote or one of `<>&\|,;?#]}` and a backtick.
- **A URL in a query value.** A URL is encoded again each time it is put into
  another one, so a query value is percent-decoded until it stops changing, up
  to three times, and read each time. When a URL in it has one of these names
  with a value, the outer value is withheld whole; the outer name and the other
  parameters stay. This holds in a proxy link too, where a URL is the whole query
  of another one (`https://p.test/?https://h.test/f?...`), encoded or not. In an
  encoded URL the plain names `token`, `api_key`,
  `password`, `passwd`, `pwd`, `secret`, `jwt` and `private_key` count too, alone
  or as a part of a name, by the rules below, but not over a number
  (`max_tokens=512`). The whole names `session` and `sid` count over any value,
  and `code` over three characters or more; and in an inner `http(s)://` URL,
  whatever the value, a login in the address and all of the base pass's names
  (`code`, `key`, `ticket`, ...). A value
  that would still change after the third time is withheld, whatever it holds, so
  an ordinary link that was encoded four times is too.
- **Query names with other joiners (#422).** A name is percent-decoded up to
  three times (`token%252Ex`), an index (`[0]`, `[]`) is dropped, and any run
  of characters other than letters and digits is read as `_`. Then:
  - `token`, `api_key`, `password`, `passwd` and `secret` as a whole word:
    `api.key=` is read as `api_key=` and `user[password]=` as
    `user_password=`, whose values are withheld whatever they are. A name with
    a suffix (`token.x=`, `secret.name=`) counts only when its value looks like
    a credential: `secret.name=prod-database` is withheld and `token.x=quokka`
    is kept. After an `id` or `key` suffix and for a plural (`token.id=`,
    `tokens=`) any value is withheld. That is narrower than the `_` spelling,
    which the base pass withholds for any value of three characters or more
    (`token_x=quokka`);
  - `pwd`, `jwt` and `private_key` as the last word: any value.
    `private.key.path=` and `jwt.issuer=` are kept;
  - `access_key`, `session_id` and `credential` as the last word: a value that
    looks like a credential. `access_key=readonly`, `session[id]=12` and
    `credentials[]=include` are kept. No rule read `access_key` before, so it
    counts in its plain spellings (`access_key`, `accessKey`) too. The plain
    spellings of `session_id` (`sessionId`, `session-id`) are withheld whatever
    the value, as before.
- **Where a named value ends (#411, #422).** At the end of its URL or
  parameter, or at a JSON escape (`\n`, `\t`, `\"`, `\\`) when a double quote
  has opened a string before the URL in that layer of the text. That string
  can be a sibling field's. So this rule leaves the text after a URL alone:
  `...?sig=1\nERROR: disk full` in a JSON result loses `1` alone. The older
  shape rule does not stop there. For a value that looks random to it, such as
  a base64 signature, it reads on past the escaped line break to the next
  space, as before: of several Azure or CloudFront URLs, one per line, only the
  first survives. Hex signatures (AWS, GCS) are not affected. Where no
  string is open, or before a character that no JSON escape has (`\Q`), a
  backslash is part of the value and is withheld with it.
- **`+` in a query value (#421).** The base pass prints a literal `+` as `%20`,
  which split a secret into pieces too short to judge. The raw value is now
  judged with its `+`, by shape and by the policy patterns, and withheld whole;
  the other parameters keep the base pass's text. A run whose pieces all read as
  search words (`q=iPhone+15+Pro+Max+256GB`) is not taken by this rule. A piece
  reads as one when it has four characters or fewer, or at most one number and
  two cased words, so a query the shape rule takes is withheld when one word has
  more (`q=DDR5+6000MHz+32GB+2x16GB`). Two cases beside that one:
  - a secret can be the query's name: `?BNVOQ9Al+x7Kp2QzR=` is one base64
    token whose padding reads as the `=` of a pair. A name with a `+` or `%2B`
    is judged like a value;
  - the digits of `%20` can make the shape rule take one piece of a secret it
    does not take whole (`tI+OIyy9DwcB` came out as `tI%[REDACTED]`). The value
    then goes whole, unless it is not base64 (`version=1.2.3.dev4+g3f9ab12c`) or
    a piece of it is a lowercase word of three letters or more
    (`q=order+A1b2C3d4` keeps `order`), a capitalized one of four or more, or a
    commit id, or every piece reads as a search word. In these
    cases the shape rule can still withhold one piece: `q=my+iPhone15` keeps
    only `my`. This applies only to the `http(s)://` URLs the base pass
    rewrites. A `+` does not split a value in `GET /a?version=...`, but an
    encoded one can: `/a?state=BNVOQ9Al%2Bx7Kp2QzR%3D` still shows `BNVOQ9Al`.

Left visible on purpose:

- `AWSAccessKeyId`, `OSSAccessKeyId`, `Key-Pair-Id`, `Policy` and `Expires`:
  they name a key, a policy or a time, and grant nothing without the
  signature. A value that has a credential's own shape (a real `AKIA…` id) is
  still withheld by the shape rules. `GoogleAccessId` is of the same kind, but
  the base pass withholds it (it reads the `sid` in the name), as before;
- weak names with other joiners or an index: `x-key`, `sort-key`, `key[0]`,
  `code[0]`, `session[0]`, `ticket[0]`, `sid[0]`, `auth[0]`, `tenant.id`. They
  often hold ordinary data (`code[]=SKU-12345`, `ticket[0]=OPS-12345`);
- generic names that a CDN or server can be set up to sign with: `md5`,
  `hash`, `verify`, `st`. A checksum has the same shape;
- a suffixed strong name whose value is a plain word (`token.x=quokka`);
- a single-quoted value that is one single-case or Titlecase word
  (`response='qzhunterwombat'`), as for a bare one;
- the end of a named value that holds a literal `\t`, `\n` or another JSON
  escape in a URL after a double quote (`href="…?sig=fake\tail9"`): it reads
  as JSON text. A valid URL holds no bare backslash; a `%5C` is part of the
  value;
- a `+`-joined secret that the shape rule would not take outside a URL either
  (fewer than 16 letters and digits, for example), and a short one whose
  pieces all read as search words.

These spans are mapped through the base pass's re-quoting one value at a time,
so these rules keep the name, the other parameters and the text after the URL
at every depth (the shape rule above can still take that text). Text after a URL that sits in no double-quoted string but still spells
its line breaks as `\n` (a Python `repr`, for example) is withheld up to the
next space. The older Consiliency/pmcp#478 spans are not: in escaped text, a
`token=` value, userinfo or a fragment in a URL the base pass rewrote in
several places can still take its other parameters with it. That over-redaction
is unchanged.

A new redaction cancels the restore of an escaped URL tail, so the
dict-to-string trade above (Consiliency/pmcp#483) now also applies to results
holding one of these shapes. No second URL is needed: a signed URL in an
attribute (`<img src="…&Signature=…">`) is enough on its own, because its own
closing `\"` is the tail that is not restored.

## Text after a URL in a structured result (Consiliency/pmcp#410)

`process_output` redacts a structured result as serialized JSON. There a URL
match runs over JSON escapes: over the `\n` after a URL into the next line, and
over the `\u00e9` of a query. The URL pass printed `?v=1\nTitle: foo` as
`?v=1%5CnTitle%3A foo` and `?q=caf\u00e9` as `?q=caf%5Cu00e9`.

Every pass still reads and replaces exactly what it did. Afterwards, for a
structured result only, the original spelling is put back for:

- each JSON escape of a control character or a `\uXXXX` in a URL's query (not
  `\\`, `\/` or `\"`), and the `=` after an escaped `&`
  (`\u0026`, as Go writes it);
- everything in the query from the first escaped white space, `<`, `>` or `'` on
  (it ends the URL), and a run of `).,;` just before it.

Each of these is one piece. Nothing else of the URL's own query is: the `+` in
`?q=a+caf\u00e9` stays `%20`. Two checks decide, line by line, what goes back.

**1. The URL pass must have spelled the piece out.** Its form of the piece,
percent-decoded once, must be exactly the original serialized piece. `%5Cn`,
`%3A` and `%5Cu00e9` qualify. In the text the URL ran into, a `+` printed as
`%20`, a dropped `#` or a dropped empty parameter does not, and then the whole
line keeps the form the pass printed. What the pass changed inside the URL
itself (a `+`, the case of its host or of a percent escape) is not a piece: it
stays as printed and holds nothing back. So the only thing this section does to
the text is to decode the pass's own percent escapes: no character comes back
that was not already in the output, whatever the rules below make of it. A value
that a pass replaced is not a piece, and a piece that a later pass changed is
dropped (the pieces are carried through each pass's recorded edits).

**2. No rule may want anything of the line.** A rule may not know a respelled secret: an
operator pattern for `PIN:QWE123` does not match `PIN%3AQWE123`. So the output is
read again with every piece put back, those that fail check 1 included, in two
ways: as the serialized document, and as each string in it that holds a piece,
decoded once for each document it is nested in. Each of these texts is read on
its own by each base rule other than the URL rule, by every default and operator
pattern, and by the additive rules. Each line of a string that holds no document
is also read by all rules in their order, the URL rule first, because the
additive rules know some values only as that rule prints them. A line, line break
included, that a pattern's match touches, or of which another rule would withhold
something, keeps the form the URL pass printed. What was
withheld before is `[REDACTED]` in these readings too, so a pattern that needs a
withheld word does not match.

If the output is not a JSON document even with every piece put back, its strings
cannot be read, and nothing is put back. The result is then a string, as before.

Check 2 adds no redaction. What the passes print respelled or in clear stays as
they print it. Unlike the restore above, this one survives redactions on other
lines.

A URL is **not** ended at an escaped quote. The backslash before the quote that
ends a URL stays `%5C` unless the restore above applies, so the dict-to-string
trade (Consiliency/pmcp#483) is unchanged.

What is still lost, as before:

- the spelling of a word right after a URL that has only a host. The URL pass
  reads `https://a.test\nTitle:` as one host, lower-cases it and drops the colon,
  or a port `:0`;
- the spelling of a line of which the URL pass lost anything else **after the
  URL's end**: a real `+` in the text it ran into (`\nC++`, `\na+b`), a `#`, so
  a Markdown heading right after a URL too, an empty parameter (`&&`), the case
  of a percent escape, or the `=` it adds when the URL's last parameter has no
  value (`?debug\nTitle: x` is `?debug%5CnTitle%3A= x`);
- the spelling of a line that check 2 holds back;
- everything, in a result that comes back as a string because a URL right before
  a quote broke the document (Consiliency/pmcp#483);
- the rest of the line's first word when a secret value, userinfo or a `#`
  directly touches the line break (`?code=abc\nTitle: x` is
  `?code=%5BREDACTED%5D x`, and the `#482` in `?v=1\n#482` is dropped);
- a word that only looks random with the escape's letters before it
  (`?page=2\u0026per_page=5` in nested JSON);
- half of a surrogate pair in a query, which stays `%5Cud83d`;
- string results and `redact_secrets` on JSON text, which are unchanged.

## The `raw` of a task

A task's `raw` withholds what a tool result with the same content does, but value
by value, so its objects and lists stay what they are:

- a string under a key that holds a keyword is judged with that key, in the JSON
  text that a result would have, as a value or as an item of a list. Under such a
  key of more than 128 characters every string is withheld;
- keys are judged together, as the keys of one JSON object, so an ID that is a key
  stays, as in a result;
- the configured patterns read the whole text of `raw`. A match inside one string
  withholds that part only, where the patterns find it in the string on its own
  too. Where they do not, because a pattern reads the JSON around the string or its
  escapes, the whole string is withheld. So is each number that a match reaches,
  and each name inside an object that a match takes.

This does not depend on `options.redact_secrets`, as before. The time grows with
the size of `raw`. It is more than before where many keys are read: a small task
took 0.4 ms rather than 0.2 ms, an object with 400 IDs as keys 16 ms rather than
0.1 ms, records whose strings mostly stand under keys with a keyword about four
times as long, and a list of short strings under a key of 100 characters about nine
times.

## Quoted values in a structured result (Consiliency/pmcp#290)

The default pattern for `password="x"` matches up to the backslash that escapes
the opening quote in serialized JSON. Replacing it left a bare quote, so the
result no longer parsed and came back as a string.

The patterns still replace what they did. Afterwards, for a structured result
only, that backslash is put back when the quote after it survived every later
pass. An odd run of backslashes before a quote always escapes it in valid JSON.
For an opening quote the whole run is put back, so a document inside the result
stays a document too. After a value (`password=x"`) only one backslash is put
back: the others can be the value's own. The result is then an object, but a
document inside it that quoted the value does not parse.

A key with no space between it and a URL with a query before it is not covered
(`?v=1\npassword="x"`): the URL pass takes the backslash with the line, and the
result is a string, as before. After a URL without a query it is an object. The result is also still a string when something
else in it breaks the document, such as a URL with a query right before a quote
(Consiliency/pmcp#483), wherever that stands.

The value then shows two markers: `password= [REDACTED]"[REDACTED]"`. Because
the later rules still read the text without the backslash, they can withhold
more beside such a value than in a result without one: a key that looks random,
for example. Not covered: a bare number or a nested object under a secret key
(`{"password": 12345678}`, `{"password": {"nested": "x"}}`), which are left
visible, and a `Bearer` value, or an `Authorization` value without a scheme, at
the end of a string or key (`Authorization: Bearer x`), where the base pass takes
the closing quote and the result comes back as a string.

## Patterns on escaped text (Consiliency/pmcp#482)

A policy pattern used to read serialized text only as it stands, where a quote is
`\"` and a line break is `\n`. So a pattern such as `"pin": "\w+"` did not match
in JSON text, although it did in the same text on its own. The default patterns
had a gap of the same kind.

The patterns now also read each decoded view of the raw input, up to four layers.
So do the tokens with a fixed form (`fixed_shape_spans`: JWTs, vendor tokens,
prefixed tokens). `sanitize_auth_diagnostic` has these forms, but no patterns. Both
also read the word after a keyword and white space, see below. In a view:

- the value after the match's separator is withheld, or the whole match if it has
  none, as `_additive_spans` does. The quotes around a value stay. Of the default
  pattern for `bearer x` and `token x` only the word after the keyword goes, and
  a list bullet does not count as a word;
- a character escaped as a surrogate pair is one character;
- a configured pattern with an anchor or a lookaround (`^`, `$`, `\A`, `\Z`,
  `(?=`, `(?!`, `(?<=`, `(?<!`) also reads each string of a JSON document on its
  own, because in a view a quote stands where the string begins and ends.

**This step comes last.** Everything else decides, restores and prints exactly what
it did. Then the matches are carried through every recorded edit, the ones that
put a spelling back included, and withheld in the finished text. So it can only
write markers over text that would have been returned, and:

- it does not cancel the restore of a URL tail (Consiliency/pmcp#483, whose hold is
  unchanged: any other redaction still cancels it). A result that was an object
  stays one;
- in a JSON document only the contents of strings are replaced. The patterns
  read keys too, as they do unescaped, and equal keys are numbered. This step
  leaves a token with a fixed form in a key of the result itself, as the additive
  rules do unescaped; the base pass still withholds a JWT there, and the default
  patterns `sk-`, `ghp_` and `github_pat_` tokens. In a key of a document inside
  a string it is withheld;
- a marker is never cut or replaced. Beside one, punctuation is left.

**A keyword and escaped white space.** The base pass withholds the word after a
keyword and white space in plain text. In a view the same is read for `password`,
`secret`, `secret_key`, `api_key` (`apikey`, `api-key`), `token` and `bearer`, alone
or at the end of a name (`db_password`): an escaped tab, space or line break counts like the
character itself. The word has three characters or more of `A-Za-z0-9._~+/=-`, one
of them a letter or a digit. This does not depend on the policy's patterns, and it
is read in keys too. As in plain text, it takes the first word of the next line
when a line ends in such a keyword (`Enter your password`, a line break, `Then`).
Kept, although the base pass takes it in plain text:

- the word after a name that only contains a keyword (`passwords`, `secretary`,
  `secret_name`), and after `code`, `session`, `sid`, `cookie` and the like;
- the text after a URL whose path ends in a keyword
  (`https://h.test/reset-password`, a line break, `Open it`);
- a word right after a folder that is named like a keyword (`C:\app\secret\temp`).
  The backslash before `secret` is no escape, so the one after it is none either.
  After any other character a literal `\t` or `\n` still reads as an escape
  (`my secret\notes`).

`redact_configured_patterns` (resource text) reads the views in the same way, with
the configured patterns alone.

**More is withheld in JSON text**, namely what plain text already lost: the word
after `token` or `bearer` on the next line, for example. Decoding replaces an
escape by its character and never removes one, so it joins no words. But it does
not know how deep a text is nested. In plain text or JSON that holds literal
backslashes (`C:\new`, a regular expression), a `\n` or `\t` that is no escape is
decoded as well, and a pattern can match there.

**Cost.** One pattern used to read a text twice. It now also reads each view: one
for each layer of escapes the text has, at most four. A pattern with an anchor or
a lookaround reads the strings once more for each level of nesting, and the
number of levels grows only with the logarithm of the size. Text without
a backslash costs what it did, except for such a pattern on a JSON document. CPU
grows linearly for the default patterns: from 32 KiB to 128 KiB each shape tried
took 3.8 to 4.2 times as long. Against the version before, `redact_secrets` took
8 to 14% longer on ordinary JSON text at 128 KiB, and up to about 45% on text
made of nothing but matches or backslashes. An anchored pattern on text escaped
three times added about 30%. The rule for a keyword and white space and the
reads of nested URLs added 4 to 5% on ordinary JSON text, up to about 20% on text
made of keywords, up to about 40% on a value made of nothing but nested queries or
on parameters that each hold an encoded URL, and up to about 75% on text made of
nothing but encoded URLs as bare parameters. The names after a `;`, in fragments
and in lone encoded URLs added about 0 to 2% on ordinary JSON text, and up to about
95% on text made of nothing but such names or short encoded URLs. Peak memory was
11 bytes per character on ordinary JSON text, and up to about 120 with an anchored pattern.
**pmcp does not limit how long an operator's own pattern backtracks**: one that is
slow on a text is slow on each of its views.

Not covered:

- a run that only looks random, when an escape hides its beginning or splits it
  (base64 with `\/`);
- a number or a structure outside strings that only a view's reading of a pattern
  would take: replacing it would break the document;
- an anchored pattern at the edge of a string, in text that is not one whole JSON
  document (a cut result, or JSON inside a log line);
- a configured pattern whose match takes in the quotes of a field of the result
  itself (`"pin": "\w+"`): the value is withheld, but the marker replaces its
  quotes, so the result comes back as a string;
- escape depth 5 and more, except for a pattern with an anchor or a lookaround in
  a whole JSON document, which reads every level; and escapes that JSON does not
  have.

## Keys that redaction makes equal (Consiliency/pmcp#409, #502)

A key can be withheld whole or in part. When two keys of one object end up
equal, the later ones are numbered: `[REDACTED]`, `[REDACTED] (2)`. The number
counts equal keys in the order they stand and skips names the object already
has, so it says nothing about the value. The exact redaction of resolved
secrets knows which keys it changed: a key it did not change always keeps its
name. A structured result is parsed again from redacted text, where that is not
known, so there a real key that is literally `[REDACTED]` gets the number when it
stands after a withheld one. Text results are not parsed and keep both keys as
they are.
