# Capability: A static HTML report of an evidence bundle

<!-- Durable spec: it outlives the run. One capability per file; MyFlow injects the requirements a task
     references into the WorkOrder and the review pack. Format is OpenSpec-compatible. -->

A bundle is the record of a gate run, and `decision evidence` is how a reader checks it: one
line a problem, one payload at a time with `--artifact`. A person who opens a run to read it —
its claims, its checks, the summary written for the owner — had to ask for each artifact in a
terminal. ADR 0013 (E7) gives that person one file to open: `decision report` renders a bundle
into a static HTML page with no script and no external resource, and only a bundle that passes
`decision evidence`.

The page is a view of the bundle. It is not part of the bundle, it is never written into the
evidence directory, and it changes nothing the bundle says. The gate writes the same page of
its own run with `decision verify --html-report`, and the GitHub Action attaches it to the
workflow run when asked.

## Requirement: only a bundle that passes the check gets a report

`auto_bi decision report <evidence> --output <file> [--run <id>] [--expect-digest <digest>]
[--trust-key <pem> ...]` SHALL find the bundle as `decision evidence` finds it and inspect it as
`decision evidence` does, with the same `--run`, `--expect-digest` and `--trust-key`. It SHALL
write a report only when that inspection's verdict exits 0 (`pass` or `pass_with_advisory`).
Otherwise it SHALL write nothing and exit with the code `decision evidence` exits with on the
same bundle and options: 4 for a block, 3 for needs review, 2 for a bundle, a path or a key that
cannot be read. When the inspection took place (exit 3 or 4), its one line on standard error
SHALL name the verdict and each problem code and point to `auto_bi decision evidence` for the
details. When the bundle, the path or a key cannot be read (exit 2), there is no inspection:
the line SHALL be the one `decision evidence` gives. A file already at `--output` SHALL stay as
it was.

`render_run_report`, the renderer the command calls, SHALL refuse an inspection whose verdict
does not exit 0 with `UnverifiedBundleError`. It SHALL refuse with `ValueError`: an inspection
whose run id is not the run id of its manifest, or whose manifest, written as `BundleWriter`
writes `manifest.json` (`EvidenceBundle.canonical_bytes()`), does not hash to the manifest
digest it names; a payload that is missing or does not hash to its address; and a signed bundle
whose signature the inspection did not verify: `inspect_bundle` blocks such a bundle, so that
inspection is the caller's mistake, not a bundle to report on. It SHALL take each payload out of
the mapping it is given once, check that one and render only it, and SHALL accept only a value
whose type is exactly `bytes` or `WithheldPayload`: a subclass of `bytes` could hash one buffer
and decode to another text. `read_payloads` SHALL likewise end with `EvidenceReadError` when the
store gives anything but exactly `bytes`.

Before it takes the first payload, `render_run_report` SHALL make a snapshot of its own and
render only that: the manifest parsed back out of the canonical bytes it checked against the
digest — as `read_bundle` parses `manifest.json` — and the run id, digest, verdict, signature
mark and problems of the inspection copied into a mapping of the renderer's own, the digest
being the one it computed from those bytes, whatever the inspection's dump hands back. Canonical
bytes whose type is not exactly `bytes` end with `ValueError` before they are hashed or
decoded. A manifest object that gives the same canonical bytes in another form (an enum of
another class spelling `restricted`), or an inspection the mapping changes while it is read,
renders the report the unchanged inspection renders.

## Requirement: each payload is read once, after the check, and a restricted one never

After the inspection admitted the bundle, the command SHALL read each payload it shows from the
store once and SHALL check it against the digest the manifest gives it. A payload that changed,
went missing or that the filesystem refuses between the inspection and this read SHALL end the
command with exit 2 and one `error:` line, and no report. A payload classified `restricted`
SHALL NOT be read by the report at all — the store reads of the command are those of the
inspection plus one read of each artifact that is not restricted — and SHALL NOT appear in it;
the report names its id, class, kind, media type, size and digest.

The bytes of a payload the report does not embed — a media type it does not read, or more than
`PAYLOAD_CAP` bytes — SHALL be checked against their digest and then dropped: `read_payloads`
SHALL keep for such an artifact a `WithheldPayload` with the digest, the size and a `utf8`
mark, and the bytes of every other payload it may show. The `utf8` mark says whether the bytes
are UTF-8 only for text and JSON; for a media type the report does not read it is `false`, and
the bytes are not looked at. `render_run_report` SHALL
accept a `WithheldPayload` only for an artifact the manifest rules out of the report by its
media type or size, and only with the digest and the size the manifest gives it. Its `utf8`
mark is taken as given: the renderer has no bytes to check it against.

## Requirement: the report states the bundle in a fixed order

The report SHALL be one HTML document, in this order:

- a sentence that the report is a derived view of the bundle and not evidence, and that the
  bundle check is about the integrity of the bundle, not about the verdict of the release;
- the product, the run, its creation time, the verifier version, the manifest digest recomputed
  from the stored bytes and the integrity; for a signed bundle the key id, the time of signing
  and that the signature was verified against a trust key given to the check; the verdict of
  the bundle check with the number of its problems, and a table of the problems when there are
  any;
- «Reports»: each artifact of kind `report`, in manifest order;
- «Claims»: a table of the claims, each with its id, type, summary code, value, unit,
  comparison, evidence refs and caveats; an absent value or comparison is `(none)`;
- «Artifacts»: a table of every artifact in manifest order with its id, kind, media type, class,
  size, digest, path and whether it is redacted;
- «Artifact contents»: each artifact that is not a report, in manifest order;
- a foot that names the renderer version and the command that checks the bundle,
  `auto_bi decision evidence <evidence> --run <run> --expect-digest <digest>`; for a signed
  bundle `--trust-key <public.pem>` follows `--run <run>`, as a constant placeholder.

On success the command SHALL print one line, `wrote <file>  run <run>  digest <digest>  renderer
<version>`, and exit 0.

## Requirement: a payload is shown by its media type, its size and its encoding

A payload SHALL be shown as follows; a report artifact follows the same rules.

- A restricted one is not shown (above).
- A media type that is neither exactly `application/json` nor starts with `text/` — compared as
  written, case and parameters included — is named with the size: not shown.
- A text or JSON payload that is not UTF-8 is named with its size and media type, whatever its
  size: not shown.
- A text or JSON payload of more than `PAYLOAD_CAP` (262,144) bytes is not embedded: the report
  names its size, its digest and the command `auto_bi decision evidence <evidence> --run <run>
  --artifact <id>` that prints it (for a signed bundle with `--trust-key <public.pem>` after
  `--run <run>`). A payload of exactly `PAYLOAD_CAP` bytes is embedded. No other payload gets
  the command.
- `text/*` is preformatted text, as it is: Markdown is not rendered.
- `application/json` nested deeper than `DEPTH_CAP` (64) brackets outside its strings is shown
  as text with the note that it is nested deeper than 64 levels. The depth is counted in one
  pass over the text before any parser runs, so a payload nested 200,000 deep is text under any
  recursion limit. The structure of a payload up to 64 levels deep is written from a stack, not
  by recursion: it renders with the recursion limit set 50 frames above the frame that calls
  `render_run_report`. JSON that does not parse is shown as text with the note that it is not
  valid JSON.
- Other JSON is a structure, without a loss: an object is a table of its pairs in the order
  written, a repeated key once for each value; an array is a numbered list; a number is the
  spelling of its source (`1.10`, `1E2`, `-0`, `NaN`, 5,000 digits); `true`, `false`, `null`, an
  empty object, an empty array and an empty string are words of the renderer, told apart from
  strings that spell them by their class.

## Requirement: the text of the report is data

Every value the report reads out of the bundle — a field of the manifest, a key or a value of a
JSON payload, the text of a payload, a media type — SHALL be a text node. The tags of the report
SHALL be only `html head meta title style body h1 h2 h3 p table tr th td pre ol li span`, and its
attributes only `lang="en"` on `html`, a `class` out of `kv v s n lit note`, and the four `meta`
elements: `charset="utf-8"`, the Content-Security-Policy `default-src 'none'; style-src
'unsafe-inline'`, `referrer` `no-referrer`, and the generator. The one `style` element SHALL be
fixed and load nothing. The document SHALL hold no comment and no declaration but the doctype.

A character that is not printable SHALL be written as its Python escape (a line feed in a field
of the manifest as `\n`, CR as `\r`, NUL as `\x00`, U+2028 as `\u2028`, a lone surrogate as
`\ud800`); a line feed and a tab SHALL be kept in a payload's text and in a JSON string.
A literal backslash SHALL be written doubled (`\` as `\\`), in a field of the manifest, a
key or a string of JSON and a payload's text alike, so the spelling is reversible: two values
that differ are spelt differently. CR is `\r`, while a backslash followed by `r` is `\\r`.
`render_run_report` SHALL NOT show a restricted payload even when it is handed one. Read back
by an HTML parser, each text node SHALL be the spelling of its value.

## Requirement: the same bundle renders the same bytes

The report SHALL be a function of the bundle alone: two runs, a copy of the bundle in another
directory, and another working directory SHALL give the same bytes. The report SHALL be UTF-8
with LF line ends, end in `</html>` and one line feed, and hold no path of the evidence
directory, the output or the working directory. The command SHALL change nothing in the
evidence directory: after it `decision evidence` exits 0 on it.

## Requirement: the report is written whole, outside the evidence

`--output` is required: without it the command ends as any command with a missing argument
does — argparse prints its usage and an error, and exits 2. The one `error:` line of this spec
is the rule for every refusal after the arguments are parsed.

Before it reads the bundle, the command SHALL refuse with exit 2 and one `error: --output` line
an output that is a directory, that lies in a directory that does not exist, or that lies inside
the evidence directory it was given — however the path is spelled: through a link, or in another
case where the filesystem folds case. Both the file the path leads to and the place the file is
put — the path's own name in its resolved directory, which is where a link at the path lies —
SHALL lie outside the evidence directory: a link inside it is refused wherever it leads, for
`--output` and for `decision verify --pr-comment` alike. The temporary file SHALL be made in that
resolved directory and moved to that place, the one the check looked at, so a `..` after a link
does not land it in the directory that holds the link. When the path given is the directory of
one run, the evidence directory is that run directory: its parent is not one, and a report
beside the run directory SHALL be written. The report SHALL be written to a temporary file
beside the output and moved over it, so a reader gets all of it or the file that was there. A
filesystem that refuses the move SHALL end the command with exit 2 and one `error: cannot write
--output` line; the temporary file SHALL be removed and a file already at the output SHALL keep
its bytes.

### Scenario: the chart-impact pilot

- **GIVEN** the tracked bundle of `docs/pilot/2026-09-12-owner-review-chart-impact/evidence`, and
  a fresh run of the same pilot
- **WHEN** `decision report <evidence> --output report.html` runs on each
- **THEN** it exits 0 with its one line, and the report holds the run id, the manifest digest,
  the product, the text of `reports/summary.md` and the id of every artifact
- **AND** every file of the evidence directory is byte for byte as before, and
  `decision evidence` exits 0 on it

### Scenario: the same bytes

- **GIVEN** the tracked pilot bundle, its run directory, and a copy of it in another directory
- **WHEN** the report is rendered from each, the last from another working directory
- **THEN** the three reports are the same bytes, with no CR and no path of the machine

### Scenario: a bundle that does not pass

- **GIVEN** a bundle with a payload that changed, an artifact gone, a manifest that is not
  canonical, another `--expect-digest`, a signed manifest and no key or another key; or a run
  directory filed under another run id
- **WHEN** `decision report` runs
- **THEN** it exits 4 — 3 for the run id — as `decision evidence` does, with one `error:` line
  that holds each problem code, writes nothing to standard output, and the file at `--output` is
  as it was
- **AND** a path that does not exist or a trust key that is no key ends it with exit 2, as
  `decision evidence`
- **AND** a payload that changed together with another `--expect-digest` gives one line with
  both problem codes

### Scenario: which run, and an advisory

- **GIVEN** an evidence directory with two runs; and an inspection that finds an advisory problem
- **WHEN** `decision report` runs without `--run`, with `--run` of the second run, and on the
  advisory one
- **THEN** without `--run` it exits 2 and writes nothing, with `--run` it reports the second
  run, and the advisory one gets its report with `pass_with_advisory` and the problem

### Scenario: the renderer checks what it is handed

- **GIVEN** an admitted inspection, its manifest edited in memory or its run id changed; a
  mapping that counts each time a payload is taken out of it; and a bundle with a large
  `application/octet-stream`, a small `image/png`, text over `PAYLOAD_CAP` and JSON over it that
  is not UTF-8
- **WHEN** `read_payloads` and `render_run_report` run
- **THEN** the edited manifest and the other run id are refused with `ValueError`, each payload
  is taken out of the mapping once, `read_payloads` keeps a `WithheldPayload` for each of the
  four and the bytes of the rest, and the report is the one `report_for_bundle` renders
- **AND** a `WithheldPayload` for a payload the report embeds, or with another digest or
  another size, is refused with `ValueError`, and a withheld payload changed on disk after the
  check ends `read_payloads` with `EvidenceReadError`
- **AND** a subclass of `bytes` that decodes to other text is refused by `render_run_report`
  with `ValueError`, and a store that gives one ends `read_payloads` with `EvidenceReadError`

### Scenario: a signed bundle with its key

- **GIVEN** a bundle signed with Ed25519 and `--trust-key` with its public key
- **WHEN** the report is rendered
- **THEN** it names the key id and that the signature was verified against a trust key given to
  the check
- **AND** the same inspection marked as not verified is refused by `render_run_report` with
  `ValueError`
- **AND** with a text payload over `PAYLOAD_CAP`, both commands the report prints carry
  `--trust-key <public.pem>`; two `--trust-key`, the first of them the signing key's, admit it

### Scenario: a payload that changes after the check

- **GIVEN** a store whose read of a check returns other bytes, finds it missing or is refused,
  after the inspection read it
- **WHEN** `decision report` runs
- **THEN** it exits 2 with one `error:` line and no report

### Scenario: a restricted payload

- **GIVEN** a bundle with a restricted payload that holds a marker
- **WHEN** the report is rendered through a store that records each read
- **THEN** the reads are those of the inspection plus one of each artifact that is not
  restricted, the marker is in no report, and the report names the artifact's id, class, size
  and digest

### Scenario: hostile values

- **GIVEN** a bundle whose check payload holds `<script>`, `</pre>`, `</style>`, `</title>`,
  comments, character references, quotes, `javascript:`, links, `<img onerror>`, control
  characters, U+2028, U+202E and emoji in its keys and values, whose report and text payload
  hold them, whose verifier version, media types, claim unit and caveats hold them
- **WHEN** the report is rendered and read by `html.parser`
- **THEN** its tags and attributes are those of the lists, and each value reads back as its
  spelling
- **AND** everything up to and including `<body>` — the four `meta` elements, the title and the
  style — is the same bytes for two bundles with other runs and values
- **AND** so it is for 40 random values drawn from line breaks, TAB, NUL, NBSP, U+2028, U+202E, a
  lone surrogate, emoji, markup, character references, quotes and `javascript:`
- **AND** the keys `a<CR>b` and `a\rb` read as `a\rb` and `a\\rb`, and 10 sets of about 300
  random values drawn from the same pieces, a backslash and `\r`, `\x00`, `\u2028` get as
  many spellings as values, as JSON strings and as caveats

### Scenario: JSON payloads

- **GIVEN** JSON with a repeated key, numbers spelt `1.10`, `1E2`, `-0`, `1e400`, `NaN` and with
  5,000 digits, literals and strings that spell them, empty containers, brackets in strings,
  nesting of 64 and 65, nesting of 200,000 open brackets and of 130,000 balanced ones, JSON that
  does not parse, and bytes that are not UTF-8
- **WHEN** the report is rendered, the deep ones under a recursion limit lowered to the stack
  depth plus 150, and 64 nested arrays and 64 nested objects by `render_run_report` under the
  stack depth plus 50
- **THEN** each is shown as the requirement above says

### Scenario: payloads at the edges

- **GIVEN** a text payload of `PAYLOAD_CAP` bytes and one of a byte more; and payloads of media
  types `application/json; charset=utf-8`, `Text/plain`, `application/octet-stream` and
  `image/svg+xml`
- **WHEN** the report is rendered
- **THEN** the first is embedded, the second is named with its digest and the `--artifact`
  command, and the others are named, not shown
- **AND** text and JSON of a byte more than `PAYLOAD_CAP` that are not UTF-8 are named as not
  UTF-8, with no command

### Scenario: the renderer renders its own snapshot

- **GIVEN** an admitted inspection whose restricted artifact is given the classification
  `DataClassification.RESTRICTED` in place of `EvidenceClassification.RESTRICTED` (the same
  canonical bytes), with a mapping that hands its payload; and a mapping whose `get` adds a
  caveat, reverses the artifacts and adds a problem to the inspection it was handed with
- **WHEN** `render_run_report` renders each
- **THEN** each report is byte for byte the report of the unchanged inspection, and the
  restricted payload is in neither

### Scenario: the renderer takes neither the manifest nor its digest from the inspection's dump

- **GIVEN** an admitted inspection whose `model_dump` hands back a mapping that puts another
  valid manifest — the restricted artifact called internal — in place of the one set into it;
  and one whose `model_dump` names another manifest digest
- **WHEN** `render_run_report` renders each
- **THEN** each report is byte for byte the report of the unchanged inspection, the mapping's
  own setter is never called, and the restricted payload is in neither

### Scenario: canonical bytes of another type are not decoded

- **GIVEN** an admitted inspection whose bundle gives its canonical bytes as a subclass of
  `bytes` — the same buffer, decoding to a manifest that calls the restricted artifact internal
- **WHEN** `render_run_report` renders it
- **THEN** it ends with `ValueError`, and the subclass is neither hashed nor decoded

### Scenario: a report beside a run directory

- **GIVEN** a run directory copied to another directory, given as the path, and `--output` a
  file beside it
- **WHEN** `decision report` runs
- **THEN** it exits 0, the report is the one the bundle renders, and the run directory is byte
  for byte as before

### Scenario: a path the report cannot take

- **GIVEN** an `--output` that is a directory, the evidence directory itself, a file in a
  directory that does not exist, in the evidence directory, deep in a run of it, in the run the
  command was given, through a link into it, or in it spelt in another case; a link in the
  evidence directory to a file outside it, as `--output` and as `--pr-comment`; and a bundle
  that does not pass the check
- **WHEN** `decision report` runs
- **THEN** it exits 2 with one `error: --output` line before the bundle is read, and the evidence
  directory is as it was
- **AND** for `<run>/out/../written.html`, where `out` is a link in the run to a directory
  outside, as `--output` and as `--pr-comment`, no temporary file is made in the evidence
  directory at any time, and on POSIX the file is written outside it
- **AND** when the filesystem refuses the report (`No space left on device`), it exits 2 with one
  `error: cannot write --output` line and leaves no temporary file; a file already at the
  output keeps its bytes

## Requirement: the gate writes the report of its own run

`auto_bi decision verify … --html-report <file>` SHALL write, for a run that reaches a verdict,
the report `decision report` renders of the run's bundle: the bytes `decision report <evidence>
--run <run> --output <file>` writes, with `--trust-key` of the public half of the signing key
for a signed run. It SHALL read the bundle back from the evidence directory as `--pr-comment`
does — under the digest the run reported and, for a signed run, through the key that signed
it — and SHALL render nothing of its own. The verdict SHALL NOT decide whether the report is
written: a run that passes, needs review or blocks gets it and exits 0, 3 or 4 as it does
without the option. Standard output SHALL be the same, character for character, with the option
and without it — with `--json` the one JSON document — and so SHALL every byte of the bundle;
`verify` prints no `wrote` line.

Before the run, the command SHALL refuse with exit 2 and one `error: --html-report` line, and
write no evidence, no comment and no report: an empty path; a path that is a directory, that
lies in a directory that does not exist or that lies inside the evidence directory, by the rule
`--output` follows (through a link, in another case where the filesystem folds case); and a
path that names the file `--pr-comment` names. Two paths name one file when, each taken at the
file a link at it leads to and at its own name in its resolved directory, their names are equal
without case and without trailing dots and spaces — on every filesystem — and their directories
are one path or one directory. A comparison that raises — `resolve()`, or the identity of a
directory — refuses the path as one it cannot write: `error: cannot write --html-report …`.

A run that stops before a verdict SHALL write no report: a file at `--html-report` stays as it
was, and `--pr-comment` gets the comment of a run without a verdict, as it does without the
option.

After the verdict, the comment and the report SHALL both be rendered before either is written
— the comment first, so a comment that cannot be rendered ends the command as it does without
the option and no report is written — and the report SHALL be written first. A report that
cannot be rendered — the bundle read back does not pass the inspection, a payload changed after
the inspection, or the renderer refuses — SHALL end the command with exit 2 and the line
`error: cannot read the run's evidence back for --html-report: <reason>`; a report the
filesystem refuses to write, with exit 2 and the line `error: cannot write --html-report <path>:
<reason>`. Either way the file at `--html-report` stays as it was, no temporary file is left,
and `--pr-comment`, when given, gets the comment of a run without a verdict with that line's
reason in place of the verdict's comment: exit 2 says the run has no verdict, and the comment
says the same. When the filesystem refuses that comment too, a second line `error: cannot write
--pr-comment …` follows. A comment the filesystem refuses after the report was written ends the
command with exit 2 and one `error: cannot write --pr-comment` line; the report stays written.

### Scenario: the report of the pilot's run

- **GIVEN** the chart-impact pilot, which blocks; the same run signed with an Ed25519 key; and
  two small runs, one that passes with an advisory and one that needs review
- **WHEN** `decision verify --html-report run.html` runs on each
- **THEN** each exits by its verdict (4, 4, 0, 3), and `run.html` is byte for byte the report
  `decision report <evidence> --run <run>` writes of its bundle — with `--trust-key` of the public
  key for the signed one
- **AND** standard output, with `--json` and without it, and every file of the bundle are those
  of the run without `--html-report`, also when `--pr-comment` is given too

### Scenario: a path the gate's report cannot take

- **GIVEN** an `--html-report` that is a directory, the evidence directory, a file in a directory
  that does not exist, in the evidence directory, deep in it, through a link into it or in it
  spelt in another case; and an `--html-report` that names the `--pr-comment` file — the same
  path, through `sub/..`, in another case, through a link to its directory, as a link that
  leads to it, in its directory spelt in another case, as a link that leads elsewhere and is
  named as it in another case, or with a trailing dot or space, neither file there yet; and an
  empty `--html-report`
- **WHEN** `decision verify` runs
- **THEN** it exits 2 with one `error: --html-report` line, no evidence directory is made or
  changed, and no comment is written
- **AND** when the comparison of the two paths fails — `resolve()` or the identity of a
  directory raises — it exits 2 with one `error: cannot write --html-report` line, and no
  evidence directory is made
- **AND** `comment.md` and `comment.html` in one directory are two files: the run writes both

### Scenario: the report of a run in a directory of several

- **GIVEN** an evidence directory that already holds another run, given as it is, as a relative
  path or through a link
- **WHEN** `decision verify --html-report run.html` runs into it
- **THEN** `run.html` is byte for byte the report `decision report <evidence> --run <the new
  run>` writes

### Scenario: no verdict, no report

- **GIVEN** a base that is not there, or a signing key that is no key, and a report of yesterday at
  `--html-report`
- **WHEN** `decision verify --pr-comment comment.md --html-report run.html` runs
- **THEN** it exits 2 with one `error:` line, the comment is the one of a run without a verdict,
  and the report of yesterday keeps its bytes

### Scenario: a bundle that cannot be read back for the report

- **GIVEN** a run whose `reports/summary.md` changed after the bundle was sealed and before the
  report's inspection, or after the inspection and before the report's read; a renderer that
  refuses; a run that reports another digest than its manifest's; and a report of yesterday
- **WHEN** `decision verify --html-report run.html` runs, with `--pr-comment` and without it
- **THEN** it prints the verdict, exits 2 with one line `error: cannot read the run's evidence
  back for --html-report: …` that names the reason, and the report of yesterday keeps its bytes
- **AND** for the other digest with `--pr-comment`, on the pilot's run, whose checks name their
  evidence, the line is `error: cannot read the run's evidence back for --pr-comment: …`: the
  comment is rendered first and reads the bundle under that digest too
- **AND** with `--pr-comment` the comment is the one of a run without a verdict with the reason
  of that line
- **AND** when the filesystem then refuses that comment too, a second line `error: cannot write
  --pr-comment …` follows
- **AND** a comment that cannot be rendered ends the run with its own error, and no report is
  written

### Scenario: a write the filesystem refuses

- **GIVEN** a filesystem that refuses the report, or the comment (`No space left on device`)
- **WHEN** `decision verify --pr-comment comment.md --html-report run.html` runs
- **THEN** the report is written first, and it exits 2 with one `error: cannot write` line naming
  the option
- **AND** a refused report leaves no report and no temporary file, a report of yesterday keeps
  its bytes, and the comment is the one of a run without a verdict with the reason of that line
- **AND** a refused comment leaves the report written, no new comment and a comment of yesterday
  with its bytes
- **AND** when the filesystem refuses both, a second line `error: cannot write --pr-comment …`
  follows the one of the report

## Requirement: the action attaches the report

`action.yml` SHALL take an input `html-report`: `true` or `false` in any case, `false` unless
given; another value is refused before the gate runs, as `comment` is. It is off by default
because the report embeds the payloads of class `internal` and `confidential`, and an artifact of
a workflow run is read by everyone who can read the repository — on a public one, any signed-in
user.

With `true`, the module SHALL pass `--html-report=<work directory>/run-report.html` to the gate:
beside the comment, in the step's temporary work directory, outside the evidence also when the
`evidence` input names it. It SHALL write the output `html-report`: the path of that file when
the input is `true`, the gate exited 0, 3 or 4 and the file is there — a file the filesystem
refuses to look at is not —, and empty otherwise; and the output `html-report-artifact`, the
last of its outputs: `auto-bi-gate-report-<run id>-<hex of the bundle's digest>` when
`html-report` names a file, and empty otherwise. One run id can name bundles of other contents
— the same change checked against other results — and each gets an artifact name of its own.
The exit status, the other outputs, the job summary and the comment posted SHALL be those of the
same run with `false`. A gate that could not write the report exits 2, and the comment it wrote
— the one posted and set in the job summary — is the one of a run without a verdict.

After the gate step, `action.yml` SHALL have one step more, `Attach the run report`: it uploads
the file as the artifact the output `html-report-artifact` names with `actions/upload-artifact`
pinned to the commit the project's CI pins, under `if: !cancelled() &&
steps.gate.outputs.html-report != ''` — the gate step fails on a block, and the report is wanted
then too —, with `continue-on-error: true` — a failed upload does not change the gate's answer —,
`if-no-files-found: error` and `overwrite: true` — two calls of the action on one bundle in one
workflow, a matrix, replace the artifact rather than fail on its name, with the same bytes when
both render on one Python (see the boundary on printable characters). The
action SHALL NOT pass the `github-token` input to the step; the step inherits the job's
environment, as any step does.

### Scenario: the action with the report

- **GIVEN** the inputs of the chart-impact pilot with `html-report: true`
- **WHEN** the action runs the real gate in a child process
- **THEN** it exits 4, and the `html-report` output names `run-report.html` in its work directory,
  byte for byte the report `decision report` writes of the bundle the `evidence` output names,
  and `html-report-artifact` is `auto-bi-gate-report-<run id>-<hex of the evidence digest>`
- **AND** over a stand-in gate, both outputs are empty for the input `false` or left empty, for
  an exit other than 0, 3 or 4, when the file is not there and when the filesystem refuses to
  look at it, and everything else the action writes, posts and exits with — the gate's
  environment without a token among it — is that of `false`
- **AND** the stored `ch-control` and `ch-result-drift` pilots, one run id and two bundles, get
  two artifact names; one bundle twice gets one

### Scenario: the action over a gate that could not write the report

- **GIVEN** the inputs of the chart-impact pilot with `html-report: true`, and a filesystem that
  refuses the report
- **WHEN** the action runs the real `decision verify`
- **THEN** it exits 2, `exit-code` is 2, `html-report` and `html-report-artifact` are empty, and
  the comment posted and the job summary are the one of a run without a verdict that names the
  refused write

## Known boundaries

- The report embeds the payloads of class `internal` and `confidential` as they are: who gets
  the report gets them. Only `restricted` payloads are left out.
- A run directory given as the path is an address of its own, copied anywhere: the command
  does not know whether its parent holds other runs, so `--output` beside it is accepted even
  where that parent is an evidence directory. Give the evidence directory as the path to keep
  the report out of all of it.
- No browser renders the report in a test: an HTML parser (`html.parser`) stands in. The
  Content-Security-Policy and the absence of scripts and external resources are what a browser is
  asked to honour, not something a test saw it honour.
- The report is not evidence. It is not in the bundle and carries no signature of its own; the
  record is the bundle, checked with the command the report names.
- A literal backslash in a payload's text is shown doubled.
- Which characters are printable is decided by `str.isprintable`, that is by the Unicode
  database of the Python that renders the report. A character assigned in a later Unicode version
  can be printed by one Python and escaped by an older one, so the same bundle can render other
  bytes on Python 3.12 than on 3.14. Tests check byte identity within one Python.
- The report names a text or JSON payload over `PAYLOAD_CAP` and does not embed it; nesting is
  counted lexically, so a payload that does not parse can still be shown as nested too deep.
- The output is checked before the bundle is read and written after: a directory on the output's
  path swapped for a link into the evidence between the check and the write is not seen.
- When the filesystem refuses the move and then the removal of the temporary file too, the
  temporary file can remain beside the output.
- On Windows a path is compared without case: a path that differs from the evidence directory
  only by case is refused there even where that directory was made case-sensitive.
- The check compares the ancestors of the output with the evidence directory itself. A directory
  inside the evidence reached by a second path — a bind mount, a network share — is not seen as
  the evidence.
- The checks of `render_run_report` catch a caller's mistake — another manifest, another
  payload, a value of another type — not code in the same process that changes objects in ways
  Python does not forbid.
- A payload that is not shown is named by its size and media type, and for text or JSON that is
  not UTF-8 by that reason; its digest is in the table of artifacts. The report says nothing of
  what such a payload holds.
- The artifact the Action uploads is read by everyone who can read the repository — on a public
  one, any signed-in user — for as long as the workflow keeps its artifacts, and the report in
  it holds the `internal` and `confidential` payloads of the run. That is why `html-report` is
  `false` unless a workflow asks for it. The Action uploads no bundle either: a workflow that
  wants it kept uploads the `evidence` directory itself.
- The demo workflow (`.github/workflows/decisionops-gate-demo.yml`) pins a commit of the Action
  that has no `html-report` input, so it attaches no report yet; moving its pin is a step of its
  own.
- No test runs the upload step on GitHub. The metadata test checks its condition, its pin and its
  inputs; that `!cancelled()` runs it after a gate step that failed, that `continue-on-error`
  keeps the job's answer and that `overwrite` replaces an artifact of the same name is the
  behaviour GitHub documents for them.
- `--html-report` and `--pr-comment` are compared by their names without case and without
  trailing dots and spaces on every filesystem: `Out.md`, `out.md.` and `out.md ` in one
  directory are refused together even on POSIX, where they are three files. A filesystem that
  folds names in another way — Unicode normalization — is not seen, nor are the other names
  Windows gives one file: a short 8.3 name, a stream name (`::$DATA`), a device name. Each path
  is resolved before it is compared: a directory swapped for a link between the check and the
  write is not seen, as for `--output`. A directory the filesystem refuses to `stat` has no
  identity (`filesystem.file_identity` answers `None` and raises nothing): two such directories
  are one only when their resolved paths are one.
- When the filesystem refuses the action's own writes in its work directory — its copy of the
  comment, the job summary, the outputs —, the step ends with that error before it posts
  anything, with the input or without it; the action guards only the gate's writes.
- Byte equality with `decision report <evidence> --run <run>` is promised for an evidence
  directory that holds runs. An `--evidence` directory that is itself a run directory —
  `manifest.json` in it — is read by `decision report` as that run, and the promise does not
  cover it.
- A report that cannot be rendered after the verdict was printed ends the run with exit 2: the
  verdict line stays on standard output above the error, as it does for a comment that cannot be
  rendered.

## Usage

```bash
auto_bi decision report evidence --output report.html
auto_bi decision report evidence/run-a7c5f8da2860617b --output report.html \
  --expect-digest sha256:33c449a25462a742fe2288588b432c5b4c576b0bb3f4bfe694202ff572ca5808
auto_bi decision verify contracts --base base --candidate semantic --evidence evidence \
  --pr-comment comment.md --html-report report.html
```
