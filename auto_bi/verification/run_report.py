"""The static HTML report of one evidence bundle (ADR 0013, E7; docs/specs/run-report.md).

A bundle is read by a program: `decision evidence` re-verifies it and prints what the manifest
says. A person who was handed one — a reviewer, an auditor, the owner of a release — wants to
look at it. This module renders that look: one HTML file with no external resource, built only
from a bundle that passes `decision evidence`, and adding nothing to it.

Four rules hold the report to the bundle:

* admission — a report exists only for a bundle `decision evidence` would exit 0 for, with the
  same run, expected digest and trust keys; a damaged bundle is an error, not a report;
* no interpretation — the payloads are shown as they are stored: the summary is not parsed, the
  gate's verdict is not restated, no payload is validated against a model of this verifier
  (the bundle may have been written by any version of it);
* the text is data — every value read out of the bundle reaches the document as a text node,
  each character that is not printable spelled by its escape and then HTML-escaped; tags and
  attributes come from fixed lists with constant values;
* reproducible bytes — the same bundle renders the same bytes wherever and whenever it is
  rendered, so the report carries no path, host, clock or package version, and names the
  version of this renderer instead.

The report is no evidence: it is not in the manifest and not written into the bundle.
"""

from __future__ import annotations

import html
import json
from collections.abc import Mapping
from dataclasses import dataclass

from auto_bi.evidence.canonical import digest_bytes
from auto_bi.evidence.inspect import (
    BundleInspection,
    EvidenceReadError,
    _unread,
    inspect_bundle,
)
from auto_bi.evidence.model import (
    ArtifactKind,
    EvidenceArtifact,
    EvidenceBundle,
    EvidenceClassification,
    EvidenceIntegrity,
)
from auto_bi.evidence.signing import EvidenceVerifier
from auto_bi.evidence.store import ArtifactRefusalError, ArtifactStore, ArtifactStoreError
from auto_bi.verification.model import exit_code_for

#: The version of this renderer, written into every report it renders.
REPORT_RENDERER_VERSION = "1"
#: Bytes of the largest payload embedded in a report; a larger one is named, not shown.
PAYLOAD_CAP = 262_144
#: Levels of nesting of the deepest JSON payload shown as a structure; a deeper one is text.
DEPTH_CAP = 64

TITLE = "Auto_BI evidence run report"
GENERATOR = f"auto_bi run report {REPORT_RENDERER_VERSION}"
CONTENT_SECURITY_POLICY = "default-src 'none'; style-src 'unsafe-inline'"

_STYLE = (
    "body{margin:0 auto;max-width:76rem;padding:1.5rem;background:#fff;color:#1f2328;"
    "font:14px/1.45 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}"
    "h1{font-size:1.4rem;margin:0 0 .5rem}"
    "h2{font-size:1.1rem;margin:1.75rem 0 .5rem;padding-bottom:.25rem;"
    "border-bottom:1px solid #d0d7de}"
    "h3{font-size:.95rem;margin:1.25rem 0 .35rem;overflow-wrap:anywhere}"
    "p{margin:.35rem 0}"
    "table{border-collapse:collapse;width:100%;margin:.25rem 0}"
    "th,td{border:1px solid #d0d7de;padding:.2rem .45rem;text-align:left;vertical-align:top;"
    "overflow-wrap:anywhere}"
    "th{background:#f6f8fa;font-weight:600}"
    "table.kv>tbody>tr>th,table.kv>tr>th{width:12rem}"
    "pre,.v,.s,.n,.lit{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;"
    "font-size:12.5px}"
    "pre{margin:0;padding:.5rem;background:#f6f8fa;border:1px solid #d0d7de;"
    "white-space:pre-wrap;overflow-wrap:anywhere}"
    ".v,.s,.n{white-space:pre-wrap;overflow-wrap:anywhere}"
    ".n{color:#0550ae}"
    ".lit{color:#6e7781;font-style:italic}"
    ".note{color:#57606a}"
    "ol{margin:0;padding-left:1.6rem}"
)


class UnverifiedBundleError(Exception):
    """The bundle does not pass `decision evidence`, so it gets no report.

    Carries the inspection: the command exits with the code `decision evidence` would.
    """

    def __init__(self, inspection: BundleInspection) -> None:
        self.inspection = inspection
        codes = list(dict.fromkeys(problem.code for problem in inspection.problems))
        super().__init__(
            f"run {inspection.run_id} does not pass decision evidence "
            f"({inspection.verdict.value}: {', '.join(codes) or 'no problem named'}), so it "
            "gets no report; run `auto_bi decision evidence` for the details"
        )


@dataclass(frozen=True)
class RunReport:
    """A rendered report and the inspection it was admitted by."""

    inspection: BundleInspection
    text: str


@dataclass(frozen=True)
class WithheldPayload:
    """A payload that hashed to its address and was not kept: the report does not embed it.

    Only an artifact the manifest already rules out of the report takes one — a media type the
    report does not read, or more than `PAYLOAD_CAP` bytes. *utf8* says whether the bytes of
    text or JSON decode as UTF-8; it is false for a media type the report does not read.
    """

    digest: str
    size: int
    utf8: bool


#: What `read_payloads` gives and `render_run_report` takes for one artifact.
Payload = bytes | WithheldPayload


def report_for_bundle(
    store: ArtifactStore,
    run_id: str,
    *,
    expected_digest: str | None = None,
    verifier: EvidenceVerifier | None = None,
) -> RunReport:
    """Inspect the bundle of *run_id*, admit it, read its payloads once and render them.

    Raises `UnverifiedBundleError` for a bundle `decision evidence` would not exit 0 for and
    `EvidenceReadError` for one that cannot be read, or whose payload changed after the
    inspection.
    """
    inspection = inspect_bundle(store, run_id, expected_digest=expected_digest, verifier=verifier)
    bundle = _admitted(inspection)
    payloads = read_payloads(store, run_id, bundle)
    return RunReport(inspection=inspection, text=render_run_report(inspection, payloads))


def read_payloads(store: ArtifactStore, run_id: str, bundle: EvidenceBundle) -> dict[str, Payload]:
    """Each payload the report may show, read once and only if it hashes to its address.

    A `restricted` payload is not read at all (§10.2). What the store gives must be exactly
    `bytes`. The bytes of a payload the report does not embed — its media type is not read, or
    it is larger than `PAYLOAD_CAP` — are checked and dropped: a `WithheldPayload` keeps their
    digest, size and, for text and JSON, whether they are UTF-8 (false, unchecked, for a media
    type the report does not read).
    """
    payloads: dict[str, Payload] = {}
    for artifact in bundle.artifacts:
        if artifact.classification is EvidenceClassification.RESTRICTED:
            continue
        try:
            payload = store.get(run_id, artifact.path)
        except ArtifactRefusalError as exc:
            raise _unread(exc) from exc
        except ArtifactStoreError as exc:
            raise EvidenceReadError(
                f"{artifact.artifact_id}: {artifact.path} is not in the store any more"
            ) from exc
        if type(payload) is not bytes:
            raise EvidenceReadError(
                f"{artifact.artifact_id}: the store gave a {type(payload).__name__}, not bytes"
            )
        actual = digest_bytes(payload)
        if actual != artifact.digest:
            raise EvidenceReadError(
                f"{artifact.artifact_id} no longer hashes to the address the manifest gives it "
                f"({actual} != {artifact.digest}): the bundle changed after it was checked"
            )
        if not _readable(artifact.media_type):
            payloads[artifact.artifact_id] = WithheldPayload(actual, len(payload), utf8=False)
        elif len(payload) > PAYLOAD_CAP:
            payloads[artifact.artifact_id] = WithheldPayload(
                actual, len(payload), utf8=_decodes(payload)
            )
        else:
            payloads[artifact.artifact_id] = payload
    return payloads


def render_run_report(inspection: BundleInspection, payloads: Mapping[str, Payload]) -> str:
    """The report of an admitted bundle — no filesystem, clock or environment is read.

    *payloads* holds, by artifact id, the bytes (exactly `bytes`) of every artifact that is not
    restricted, or a `WithheldPayload` for one the manifest rules out of the report. Each is
    taken out of the mapping once and checked against its address; a restricted payload is
    never shown, even when given. The manifest of the inspection must hash to the digest it
    names. The report is built from a snapshot of its own — the manifest parsed back out of
    those canonical bytes, as `read_bundle` parses `manifest.json`, and the fields of the
    inspection copied — taken before any payload is, so neither the objects handed in nor the
    mapping can change what is rendered.
    """
    inspection = _snapshot(inspection)
    bundle = _admitted(inspection)
    if bundle.run_id != inspection.run_id:
        raise ValueError(
            f"the manifest names run {bundle.run_id}, the inspection {inspection.run_id}"
        )
    if bundle.integrity is EvidenceIntegrity.SIGNED and not inspection.signature_verified:
        # `inspect_bundle` blocks a signature no trust key verified: such an inspection is a
        # caller's mistake, not a bundle to report on.
        raise ValueError(f"the signature of {inspection.run_id} was not verified")
    checked: dict[str, Payload] = {}
    for artifact in bundle.artifacts:
        if artifact.classification is EvidenceClassification.RESTRICTED:
            continue
        payload = payloads.get(artifact.artifact_id)
        if payload is None:
            raise ValueError(f"no payload of {artifact.artifact_id} to render")
        # Exactly these types: a subclass of `bytes` could hash one buffer and decode to
        # another text.
        if type(payload) is not bytes and type(payload) is not WithheldPayload:
            raise ValueError(
                f"the payload of {artifact.artifact_id} is a {type(payload).__name__}, "
                "not bytes or WithheldPayload"
            )
        if isinstance(payload, WithheldPayload):
            if _readable(artifact.media_type) and artifact.size_bytes <= PAYLOAD_CAP:
                raise ValueError(f"the payload of {artifact.artifact_id} is embedded, not withheld")
            if payload.size != artifact.size_bytes:
                raise ValueError(
                    f"the payload of {artifact.artifact_id} is not of the size the manifest names"
                )
            digest = payload.digest
        else:
            digest = digest_bytes(payload)
        if digest != artifact.digest:
            raise ValueError(f"the payload of {artifact.artifact_id} is not the one addressed")
        checked[artifact.artifact_id] = payload

    lines = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta http-equiv="Content-Security-Policy" '
        f'content="{html.escape(CONTENT_SECURITY_POLICY, quote=True)}">',
        '<meta name="referrer" content="no-referrer">',
        f'<meta name="generator" content="{html.escape(GENERATOR, quote=True)}">',
        f"<title>{html.escape(TITLE)}</title>",
        f"<style>{_STYLE}</style>",
        "</head>",
        "<body>",
        f"<h1>{html.escape(TITLE)}</h1>",
        *_head(inspection, bundle),
        *_reports(inspection, bundle, checked),
        *_claims(bundle),
        *_artifact_table(bundle),
        *_contents(inspection, bundle, checked),
        *_foot(inspection, bundle),
        "</body>",
        "</html>",
    ]
    return "\n".join(lines) + "\n"


def _snapshot(inspection: BundleInspection) -> BundleInspection:
    """An inspection of the renderer's own: its fields copied, and its manifest parsed back out
    of the canonical bytes that hash to the digest it names — that digest computed here, not
    taken back from the inspection's dump.

    Only an admitted inspection is copied; another is refused as it is.
    """
    bundle = _admitted(inspection)
    raw = bundle.canonical_bytes()
    # Exactly `bytes`, before the digest: a subclass could hash one manifest and decode to
    # another.
    if type(raw) is not bytes:
        raise ValueError(
            f"the manifest of {inspection.run_id} came back as a {type(raw).__name__}, not bytes"
        )
    digest = digest_bytes(raw)
    if digest != inspection.manifest_digest:
        raise ValueError(
            f"the manifest of {inspection.run_id} does not hash to {inspection.manifest_digest}, "
            "the digest its inspection names"
        )
    # A mapping of its own: what the dump hands back may be an object of the caller's, and
    # neither the manifest nor its digest is taken from it.
    fields = dict(inspection.model_dump(mode="json", exclude={"bundle"}))
    fields["manifest_digest"] = digest
    fields["bundle"] = json.loads(raw.decode("utf-8"))
    return BundleInspection.model_validate(fields)


def _admitted(inspection: BundleInspection) -> EvidenceBundle:
    """The bundle of *inspection*, only when `decision evidence` would exit 0 for it."""
    if exit_code_for(inspection.verdict) != 0 or inspection.bundle is None:
        raise UnverifiedBundleError(inspection)
    return inspection.bundle


# --- spelling ----------------------------------------------------------------------------


def _spelled(text: str, *, keep_breaks: bool = False) -> str:
    """*text* as a text node: a backslash doubled, each character that is not printable by
    its escape, then HTML-escaped. A line feed and a tab are kept only where *keep_breaks*
    says so. Doubling the backslash makes the spelling reversible: CR is `\\r`, while a
    backslash followed by `r` is `\\\\r`."""
    return html.escape("".join(_spelled_char(char, keep_breaks) for char in text), quote=True)


def _spelled_char(char: str, keep_breaks: bool) -> str:
    if char == "\\":
        return "\\\\"
    if char.isprintable() or (keep_breaks and char in "\n\t"):
        return char
    return ascii(char)[1:-1]


def _value(text: str) -> str:
    """One value of the manifest: monospace, on one line; an empty one is `(empty)`."""
    if not text:
        return _literal("(empty)")
    return f'<span class="v">{_spelled(text)}</span>'


def _literal(word: str) -> str:
    """A word of the renderer's own (never data): `true`, `null`, `{}`, `(empty)`, `(none)`."""
    return f'<span class="lit">{html.escape(word)}</span>'


def _note(text: str) -> str:
    return f'<p class="note">{text}</p>'


def _pre(text: str) -> str:
    # A line feed right after `<pre>` is dropped by an HTML reader: the one written here is
    # that one, so a payload that opens with a line feed keeps it.
    return f"<pre>\n{_spelled(text, keep_breaks=True)}</pre>"


def _row(label: str, cell: str) -> str:
    return f"<tr><th>{html.escape(label)}</th><td>{cell}</td></tr>"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    head = "".join(f"<th>{html.escape(label)}</th>" for label in header)
    return [
        "<table>",
        f"<tr>{head}</tr>",
        *("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows),
        "</table>",
    ]


# --- sections ----------------------------------------------------------------------------


def _head(inspection: BundleInspection, bundle: EvidenceBundle) -> list[str]:
    rows = [
        _row("Product", _value(bundle.product_ref)),
        _row("Run", _value(bundle.run_id)),
        _row("Created at", _value(bundle.created_at)),
        _row("Verifier version", _value(bundle.verifier_version)),
        _row("Manifest digest", _value(inspection.manifest_digest)),
        _row("Integrity", _value(bundle.integrity.value)),
    ]
    signature = bundle.signature
    if bundle.integrity is EvidenceIntegrity.SIGNED and signature is not None:
        # `render_run_report` admitted only a verified signature: no other is shown.
        rows += [
            _row("Signature key id", _value(signature.key_id)),
            _row("Signed at", _value(signature.signed_at)),
            _row("Signature", "verified against a trust key given to the check"),
        ]
    count = len(inspection.problems)
    rows.append(
        _row(
            "Bundle check",
            f"{_value(inspection.verdict.value)} ({count} problem{'' if count == 1 else 's'})",
        )
    )
    lines = [
        _note(
            "This report is a derived view of the evidence bundle below, not evidence: it is "
            "not part of the bundle and adds nothing to it. The bundle check is about the "
            "integrity of the bundle, not about the verdict of the release it records."
        ),
        '<table class="kv">',
        *rows,
        "</table>",
    ]
    if inspection.problems:
        lines += _table(
            ["severity", "code", "detail"],
            [
                [_value(problem.severity.value), _value(problem.code), _value(problem.detail)]
                for problem in inspection.problems
            ],
        )
    return lines


def _reports(
    inspection: BundleInspection, bundle: EvidenceBundle, payloads: Mapping[str, Payload]
) -> list[str]:
    reports = [artifact for artifact in bundle.artifacts if artifact.kind is ArtifactKind.REPORT]
    lines = ["<h2>Reports</h2>"]
    if not reports:
        return [*lines, _note("The bundle holds no artifact of kind report.")]
    for artifact in reports:
        lines += _payload_section(inspection, bundle, artifact, payloads.get(artifact.artifact_id))
    return lines


def _claims(bundle: EvidenceBundle) -> list[str]:
    lines = ["<h2>Claims</h2>"]
    if not bundle.claims:
        return [*lines, _note("The manifest holds no claim.")]
    rows = []
    for claim in bundle.claims:
        caveats = (
            "<ol>" + "".join(f"<li>{_value(caveat)}</li>" for caveat in claim.caveats) + "</ol>"
            if claim.caveats
            else _literal("(none)")
        )
        rows.append(
            [
                _value(claim.claim_id),
                _value(claim.claim_type.value),
                _value(claim.summary_code),
                _literal("(none)") if claim.value is None else _value(claim.value),
                _value(claim.unit),
                _literal("(none)") if claim.comparison is None else _value(claim.comparison.value),
                ", ".join(_value(ref) for ref in claim.evidence_refs),
                caveats,
            ]
        )
    header = ["id", "type", "summary code", "value", "unit", "comparison", "evidence", "caveats"]
    return [*lines, *_table(header, rows)]


def _artifact_table(bundle: EvidenceBundle) -> list[str]:
    lines = ["<h2>Artifacts</h2>"]
    if not bundle.artifacts:
        return [*lines, _note("The manifest holds no artifact.")]
    rows = [
        [
            _value(artifact.artifact_id),
            _value(artifact.kind.value),
            _value(artifact.media_type),
            _value(artifact.classification.value),
            _value(str(artifact.size_bytes)),
            _value(artifact.digest),
            _value(artifact.path),
            _literal("true" if artifact.redacted else "false"),
        ]
        for artifact in bundle.artifacts
    ]
    header = ["id", "kind", "media type", "class", "bytes", "digest", "path", "redacted"]
    return [*lines, *_table(header, rows)]


def _contents(
    inspection: BundleInspection, bundle: EvidenceBundle, payloads: Mapping[str, Payload]
) -> list[str]:
    lines = ["<h2>Artifact contents</h2>"]
    others = [artifact for artifact in bundle.artifacts if artifact.kind is not ArtifactKind.REPORT]
    if not others:
        return [*lines, _note("The bundle holds no artifact other than its reports.")]
    for artifact in others:
        lines += _payload_section(inspection, bundle, artifact, payloads.get(artifact.artifact_id))
    return lines


def _evidence_command(inspection: BundleInspection, bundle: EvidenceBundle, option: str) -> str:
    """A `decision evidence` command for this run; a signed bundle needs its trust key."""
    trust = " --trust-key <public.pem>" if bundle.integrity is EvidenceIntegrity.SIGNED else ""
    return f"auto_bi decision evidence <evidence> --run {inspection.run_id}{trust} {option}"


def _foot(inspection: BundleInspection, bundle: EvidenceBundle) -> list[str]:
    command = _evidence_command(inspection, bundle, f"--expect-digest {inspection.manifest_digest}")
    return [
        "<h2>About this report</h2>",
        f"<p>Rendered by the run report renderer, version {REPORT_RENDERER_VERSION}. "
        f"Check the bundle with {_value(command)}.</p>",
    ]


# --- one payload -------------------------------------------------------------------------


def _readable(media_type: str) -> bool:
    """Whether the report reads a payload of *media_type*: exactly JSON, or any `text/`."""
    return media_type == "application/json" or media_type.startswith("text/")


def _decodes(payload: bytes) -> bool:
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _payload_section(
    inspection: BundleInspection,
    bundle: EvidenceBundle,
    artifact: EvidenceArtifact,
    payload: Payload | None,
) -> list[str]:
    """One artifact: by its class, then its media type, its encoding and its size."""
    heading = f"<h3>{_spelled(artifact.artifact_id)}</h3>"
    if artifact.classification is EvidenceClassification.RESTRICTED:
        return [
            heading,
            _note(
                f"Not shown: this artifact is classified {_value(artifact.classification.value)} "
                f"and its payload is never printed (§10.2). Kind {_value(artifact.kind.value)}, "
                f"media type {_value(artifact.media_type)}, {artifact.size_bytes} bytes, "
                f"digest {_value(artifact.digest)}."
            ),
        ]
    if payload is None:  # pragma: no cover - render_run_report checked every one
        raise ValueError(f"no payload of {artifact.artifact_id} to render")
    media_type = artifact.media_type
    size = payload.size if isinstance(payload, WithheldPayload) else len(payload)
    if not _readable(media_type):
        return [heading, _note(f"Not shown: {size} bytes of {_value(media_type)}.")]
    text: str | None = None
    if isinstance(payload, WithheldPayload):
        utf8 = payload.utf8
    else:
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        utf8 = text is not None
    if not utf8:
        said = f"Not shown: {size} bytes of {_value(media_type)} that are not UTF-8 text."
        return [heading, _note(said)]
    if size > PAYLOAD_CAP or text is None:
        command = _evidence_command(inspection, bundle, f"--artifact {artifact.artifact_id}")
        return [
            heading,
            _note(
                f"Not embedded: {size} bytes, more than {PAYLOAD_CAP}; digest "
                f"{_value(artifact.digest)}. Read it with {_value(command)}."
            ),
        ]
    structured = media_type == "application/json"
    if not structured:
        return [heading, _pre(text)]
    if _deeper_than(text, DEPTH_CAP):
        said = f"Shown as text: nested deeper than {DEPTH_CAP} levels."
        return [heading, _note(said), _pre(text)]
    try:
        document = json.loads(
            text,
            object_pairs_hook=_Object,
            parse_float=_Number,
            parse_int=_Number,
            parse_constant=_Number,
        )
    except ValueError:
        return [heading, _note("Shown as text: not valid JSON."), _pre(text)]
    return [heading, _json(document)]


class _Number(str):
    """A JSON number as its source spells it: `1.10`, `1E2`, `-0`, `NaN` are not recomputed."""


class _Object(list[tuple[str, object]]):
    """A JSON object as its pairs, in the order written, a repeated key with each value."""


def _deeper_than(text: str, cap: int) -> bool:
    """Whether the brackets of *text* outside its strings nest deeper than *cap*.

    A lexical pass with a counter, before any parser runs: no recursion, so a payload nested
    200,000 deep is answered in one scan whatever the interpreter's recursion limit.
    """
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > cap:
                return True
        elif char in "]}":
            depth = max(depth - 1, 0)
    return False


class _Markup(str):
    """Markup of the renderer's own, queued among the JSON values still to be written."""


def _json(document: object) -> str:
    """One parsed JSON document, written without recursion: a stack of what is left to write.

    A container pushes its closing markup, then each item with the markup around it, in
    reverse, so the items come off the stack in the order written.
    """
    parts: list[str] = []
    pending: list[object] = [document]
    while pending:
        value = pending.pop()
        if isinstance(value, _Markup):
            parts.append(value)
        elif isinstance(value, _Object):
            if not value:
                parts.append(_literal("{}"))
                continue
            parts.append("<table>")
            pending.append(_Markup("</table>"))
            for key, item in reversed(value):
                pending += [
                    _Markup("</td></tr>"),
                    item,
                    _Markup(f"<tr><th>{_json_string(key)}</th><td>"),
                ]
        elif isinstance(value, list):
            if not value:
                parts.append(_literal("[]"))
                continue
            parts.append("<ol>")
            pending.append(_Markup("</ol>"))
            for item in reversed(value):
                pending += [_Markup("</li>"), item, _Markup("<li>")]
        else:
            parts.append(_json_scalar(value))
    return "".join(parts)


def _json_scalar(value: object) -> str:
    if isinstance(value, _Number):
        return f'<span class="n">{_spelled(value)}</span>'
    if isinstance(value, str):
        return _json_string(value)
    if value is True:
        return _literal("true")
    if value is False:
        return _literal("false")
    if value is None:
        return _literal("null")
    raise TypeError(f"no JSON value: {type(value).__name__}")  # pragma: no cover - json.loads


def _json_string(text: str) -> str:
    if not text:
        return _literal("(empty)")
    return f'<span class="s">{_spelled(text, keep_breaks=True)}</span>'


__all__ = [
    "DEPTH_CAP",
    "PAYLOAD_CAP",
    "REPORT_RENDERER_VERSION",
    "Payload",
    "RunReport",
    "UnverifiedBundleError",
    "WithheldPayload",
    "read_payloads",
    "render_run_report",
    "report_for_bundle",
]
