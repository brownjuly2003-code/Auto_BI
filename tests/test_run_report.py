"""The static HTML report of an evidence bundle (ADR 0013, E7).

Durable spec: docs/specs/run-report.md. `decision report` renders one HTML file with no external
resource out of a bundle that passes `decision evidence`, and out of nothing else: a damaged
bundle is an error with the code `decision evidence` gives it. Every value read out of the
bundle is a text node, the tags and attributes come from fixed lists, and the same bundle
renders the same bytes wherever it is rendered.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import traceback
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, ClassVar

import pytest

from auto_bi.cli import main
from auto_bi.decision.use_cases import VerifyRequest, verify
from auto_bi.evidence.inspect import BundleInspection, EvidenceReadError, inspect_bundle
from auto_bi.evidence.manifest import BundleProblem, BundleWriter
from auto_bi.evidence.model import (
    ClaimType,
    ComparisonSemantics,
    EvidenceBundle,
    EvidenceClassification,
)
from auto_bi.evidence.signing import load_ed25519_signer, load_ed25519_trust_store
from auto_bi.evidence.store import (
    ArtifactRefusalError,
    ArtifactStoreError,
    FilesystemArtifactStore,
)
from auto_bi.semantic.model import DataClassification
from auto_bi.severity import Severity
from auto_bi.verification import run_report
from auto_bi.verification.model import Verdict
from auto_bi.verification.release_gate import GateReport
from auto_bi.verification.run_report import (
    DEPTH_CAP,
    PAYLOAD_CAP,
    REPORT_RENDERER_VERSION,
    UnverifiedBundleError,
    WithheldPayload,
    read_payloads,
    render_run_report,
    report_for_bundle,
)
from tests.test_evidence_signing import _key_files
from tests.test_pull_request_comment import (
    CREATED_AT,
    OVERLAY,
    PRODUCT,
    SOURCE,
    _link,
    pilot_argv,
)

REPO = Path(__file__).resolve().parents[1]
TRACKED = OVERLAY / "evidence"
TRACKED_RUN = "run-a7c5f8da2860617b"

RUN = "run-report-01"
PRODUCT_REF = "decision://sales/weekly_margin@1"
CREATED = "2026-11-19T10:00:00Z"
SUMMARY = "# Summary\n\n**Verdict:** pass\n\n- a [link](https://example.com) and <b>tag</b>\n"
NOTE = "0.412 -> 0.377\n"

BACKSLASH = chr(92)
CSP = "default-src 'none'; style-src 'unsafe-inline'"
#: The only tags a report may hold, and the only attributes, each with its one value.
TAGS = frozenset(
    {
        "html",
        "head",
        "meta",
        "title",
        "style",
        "body",
        "h1",
        "h2",
        "h3",
        "p",
        "table",
        "tr",
        "th",
        "td",
        "pre",
        "ol",
        "li",
        "span",
    }
)
CLASSES = frozenset({"kv", "v", "s", "n", "lit", "note"})
METAS = [
    [("charset", "utf-8")],
    [("http-equiv", "Content-Security-Policy"), ("content", CSP)],
    [("name", "referrer"), ("content", "no-referrer")],
    [("name", "generator"), ("content", "auto_bi run report 1")],
]

#: What a value read out of a bundle might hold that HTML, a browser or a terminal acts on.
HOSTILE = [
    "<script>alert(1)</script>",
    "</pre><script>x()</script>",
    "</style><img src=x onerror=y>",
    "</title><base href=//x>",
    "<!-- comment --> ]]> <![CDATA[x]]>",
    "&amp; &#x3c; &lt; &#60",
    "\"double\" 'single' `tick`",
    "javascript:alert(1)",
    "<a href=x>link</a> <svg onload=x> <math> <iframe src=x>",
    "<meta http-equiv=refresh content=0;url=//x>",
    "line\nbreak\ttab\rcr\x00nul nbsp ls‮rlo\x1b[31m",
    "\U0001f600 emoji",
]
ALPHABET = [
    "\n",
    "\t",
    "\r",
    "\x00",
    " ",
    " ",
    "‮",
    "\ud800",
    "\U0001f600",
    "<script>",
    "</pre>",
    "</style>",
    "</title>",
    "<!--",
    "-->",
    "]]>",
    "&amp;",
    "&#x3c;",
    '"',
    "'",
    "javascript:",
    "<a href=x>",
    "<img src=x onerror=y>",
    "a",
    " ",
]


# --- reading a report back, said without the code under test ------------------------------


def _spelled(text: str, *, keep_breaks: bool = False) -> str:
    """A value as the spec spells it: a backslash doubled, each character that is not
    printable by its escape."""
    return "".join(
        (
            BACKSLASH * 2
            if char == BACKSLASH
            else (
                char
                if char.isprintable() or (keep_breaks and char in "\n\t")
                else ascii(char)[1:-1]
            )
        )
        for char in text
    )


class _Document(HTMLParser):
    """A report as an HTML reader takes it: tags with their attributes, and text nodes."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, list[tuple[str, str | None]]]] = []
        self.nodes: list[str] = []
        self.styles: list[str] = []
        self.decls: list[str] = []
        self.other: list[tuple[str, str]] = []
        self._in_style = False
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, attrs))
        self._in_style = tag == "style"

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.other.append(("self-closing", tag))

    def handle_endtag(self, tag: str) -> None:
        self._in_style = False

    def handle_data(self, data: str) -> None:
        (self.styles if self._in_style else self.nodes).append(data)

    def handle_decl(self, decl: str) -> None:
        self.decls.append(decl)

    def handle_comment(self, data: str) -> None:
        self.other.append(("comment", data))

    def handle_pi(self, data: str) -> None:
        self.other.append(("pi", data))

    def unknown_decl(self, data: str) -> None:
        self.other.append(("decl", data))


def assert_inert(text: str) -> _Document:
    """Only the fixed tags, each attribute one of the fixed ones with its constant value, one
    fixed style that loads nothing, and no comment, processing instruction or declaration but
    the doctype."""
    document = _Document(text)
    assert document.decls == ["DOCTYPE html"]
    assert document.other == []
    for tag, attrs in document.tags:
        assert tag in TAGS, tag
        for name, value in attrs:
            if tag == "meta":
                continue
            allowed = (tag, name, value) == ("html", "lang", "en") or (
                name == "class" and value in CLASSES
            )
            assert allowed, (tag, name, value)
    assert [attrs for tag, attrs in document.tags if tag == "meta"] == METAS
    assert [tag for tag, _ in document.tags].count("style") == 1
    assert len(document.styles) == 1
    style = document.styles[0].lower()
    assert "url(" not in style and "@" not in style and "//" not in style
    return document


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _report_argv(path: Path, output: Path, *extra: str) -> list[str]:
    return ["decision", "report", str(path), "--output", str(output), *extra]


# --- bundles ----------------------------------------------------------------------------


def _writer(root: Path, **options: Any) -> BundleWriter:
    return BundleWriter(
        store=FilesystemArtifactStore(root),
        run_id=options.pop("run_id", RUN),
        product_ref=PRODUCT_REF,
        verifier_version=options.pop("verifier_version", "139"),
        created_at=CREATED,
        **options,
    )


def _bundle(
    root: Path,
    extra: Callable[[BundleWriter], None] | None = None,
    **options: Any,
) -> Path:
    """A small bundle that passes `decision evidence`: a check, a note, a summary, a claim."""
    builder = _writer(root, **options)
    builder.add_check(
        "freshness",
        {"status": "pass", "summary_code": "freshness.within_max_age", "detail": "fresh"},
    )
    builder.add_blob("note", kind="raw_payload", payload=NOTE.encode(), media_type="text/plain")
    builder.add_report("summary.md", SUMMARY)
    builder.add_claim(
        claim_id="margin",
        claim_type=ClaimType.OBSERVATION,
        summary_code="margin.candidate_differs",
        evidence_refs=["check-freshness", "note"],
        value="0.412",
        unit="ratio",
        caveats=["checked by hand"],
    )
    if extra is not None:
        extra(builder)
    builder.write()
    return root


def _rendered(root: Path, run_id: str = RUN) -> str:
    return report_for_bundle(FilesystemArtifactStore(root), run_id).text


def _payload_html(tmp_path: Path, payload: bytes, media_type: str = "application/json") -> str:
    """The report of a bundle holding *payload*, from its heading to the next one."""
    root = tmp_path / "payload"

    def add(builder: BundleWriter) -> None:
        builder.add_blob("probe", kind="raw_payload", payload=payload, media_type=media_type)

    text = _rendered(_bundle(root, add))
    assert_inert(text)
    start = text.index("<h3>probe</h3>")
    return text[start : text.index("<h2>", start)]


@pytest.fixture(scope="module")
def pilot(tmp_path_factory: pytest.TempPathFactory) -> tuple[GateReport, Path]:
    evidence = tmp_path_factory.mktemp("pilot") / "evidence"
    report = verify(
        VerifyRequest(
            contract_paths=[SOURCE / "contracts"],
            base=SOURCE / "base",
            candidate=SOURCE / "candidate",
            evidence_dir=evidence,
            created_at=CREATED_AT,
            dashboards_dir=OVERLAY / "dashboards",
            assets_dir=SOURCE / "assets",
            results_file=SOURCE / "results.yaml",
            environment_ref="synthetic-offline",
            product_id=PRODUCT,
        )
    )
    return report, evidence


# --- the pilot ----------------------------------------------------------------------------


def _assert_pilot_report(text: str, run_dir: Path, run_id: str) -> None:
    manifest = (run_dir / "manifest.json").read_bytes()
    digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
    document = assert_inert(text)
    nodes = document.nodes
    assert run_id in nodes
    assert digest in nodes
    assert "decision://sales/weekly_margin@1" in nodes
    summary = (run_dir / "reports" / "summary.md").read_text(encoding="utf-8")
    assert "\n" + _spelled(summary, keep_breaks=True) in nodes
    for artifact in json.loads(manifest)["artifacts"]:
        assert artifact["artifact_id"] in nodes
    assert f"auto_bi decision evidence <evidence> --run {run_id} --expect-digest {digest}" in nodes


def test_the_tracked_pilot_bundle_gets_its_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "report.html"
    before = _tree(TRACKED)

    assert main(_report_argv(TRACKED, output)) == 0

    manifest = (TRACKED / TRACKED_RUN / "manifest.json").read_bytes()
    digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
    assert capsys.readouterr() == (
        f"wrote {output}  run {TRACKED_RUN}  digest {digest}  renderer 1\n",
        "",
    )
    raw = output.read_bytes()
    _assert_pilot_report(raw.decode("utf-8"), TRACKED / TRACKED_RUN, TRACKED_RUN)
    assert _tree(TRACKED) == before
    assert main(["decision", "evidence", str(TRACKED)]) == 0


def test_a_fresh_run_of_the_pilot_gets_its_report(
    tmp_path: Path, pilot: tuple[GateReport, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    report, evidence = pilot
    output = tmp_path / "report.html"
    before = _tree(evidence)

    assert main(_report_argv(evidence, output, f"--expect-digest={report.evidence_digest}")) == 0

    out = capsys.readouterr().out
    assert f"  digest {report.evidence_digest}  " in out
    text = output.read_bytes().decode("utf-8")
    _assert_pilot_report(text, evidence / report.run_id, report.run_id)
    assert _tree(evidence) == before
    assert main(["decision", "evidence", str(evidence)]) == 0


def test_the_same_bundle_renders_the_same_bytes_wherever_it_lies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = tmp_path / "elsewhere" / "deeper" / TRACKED_RUN
    shutil.copytree(TRACKED / TRACKED_RUN, copy)

    assert main(_report_argv(TRACKED, tmp_path / "first.html")) == 0
    assert main(_report_argv(TRACKED / TRACKED_RUN, tmp_path / "second.html")) == 0
    monkeypatch.chdir(tmp_path / "elsewhere")
    assert main(_report_argv(copy, tmp_path / "third.html")) == 0

    first = (tmp_path / "first.html").read_bytes()
    assert first == (tmp_path / "second.html").read_bytes()
    assert first == (tmp_path / "third.html").read_bytes()
    assert b"\r" not in first
    assert first.endswith(b"</html>\n") and not first.endswith(b"\n\n")
    for place in (str(tmp_path), tmp_path.name, str(REPO), "elsewhere"):
        assert place.encode("utf-8") not in first


# --- admission ----------------------------------------------------------------------------


def _signed(root: Path, keys: Path) -> Path:
    private, _, _ = _key_files(keys, "gate")
    return _bundle(root, signer=load_ed25519_signer(private))


DAMAGES: dict[str, tuple[int, str]] = {
    "a payload that changed": (4, "evidence.digest_mismatch"),
    "an artifact gone": (4, "evidence.artifact_missing"),
    "a manifest not canonical": (4, "evidence.manifest_not_canonical"),
    "another expected digest": (4, "evidence.digest_unexpected"),
    "a signed bundle without a key": (4, "evidence.signature_untrusted"),
    "a signed bundle with another key": (4, "evidence.signature_"),
    "a bundle filed under another run": (3, "evidence.run_id_mismatch"),
}


def _damaged(tmp_path: Path, damage: str) -> tuple[Path, list[str]]:
    """A bundle `decision evidence` does not exit 0 for, and the options it is read with."""
    root = tmp_path / "evidence"
    run = root / RUN
    if damage.startswith("a signed bundle"):
        _signed(root, tmp_path)
    else:
        _bundle(root)
    options: list[str] = []
    if damage == "a payload that changed":
        (run / "checks" / "check-freshness.json").write_bytes(b'{"status":"block"}')
    elif damage == "an artifact gone":
        (run / "reports" / "summary.md").unlink()
    elif damage == "a manifest not canonical":
        document = json.loads((run / "manifest.json").read_bytes())
        (run / "manifest.json").write_bytes(json.dumps(document, indent=2).encode() + b"\n")
    elif damage == "another expected digest":
        options = ["--expect-digest", "sha256:" + "0" * 64]
    elif damage == "a signed bundle with another key":
        _, other, _ = _key_files(tmp_path, "other")
        options = ["--trust-key", str(other)]
    elif damage == "a bundle filed under another run":
        moved = root / "run-elsewhere"
        run.rename(moved)
        return moved, options
    return root, options


@pytest.mark.parametrize("damage", DAMAGES)
def test_a_bundle_that_does_not_pass_evidence_gets_no_report_and_its_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], damage: str
) -> None:
    path, options = _damaged(tmp_path, damage)
    code, problem = DAMAGES[damage]
    assert main(["decision", "evidence", str(path), "--json", *options]) == code
    inspection = json.loads(capsys.readouterr().out)
    codes = [item["code"] for item in inspection["problems"]]
    assert any(item.startswith(problem) for item in codes)
    out = tmp_path / "out"
    out.mkdir()
    (out / "report.html").write_bytes(b"the report of yesterday\n")
    bundle = _tree(path)

    assert main(_report_argv(path, out / "report.html", *options)) == code

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ") and captured.err.count("\n") == 1
    assert all(item in captured.err for item in codes)
    assert f"({inspection['verdict']}: " in captured.err
    assert "auto_bi decision evidence" in captured.err
    assert _tree(out) == {"report.html": b"the report of yesterday\n"}
    assert _tree(path) == bundle


@pytest.mark.parametrize("refusal", ["no such path", "a key that is no key"])
def test_a_bundle_or_a_key_that_cannot_be_read_ends_with_exit_two_as_evidence_does(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], refusal: str
) -> None:
    root = _bundle(tmp_path / "evidence")
    path, options = root, []
    if refusal == "no such path":
        path = tmp_path / "missing"
    else:
        (tmp_path / "key.pem").write_bytes(b"not a key\n")
        options = ["--trust-key", str(tmp_path / "key.pem")]
    assert main(["decision", "evidence", str(path), *options]) == 2
    capsys.readouterr()

    assert main(_report_argv(path, tmp_path / "report.html", *options)) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ") and captured.err.count("\n") == 1
    assert not (tmp_path / "report.html").exists()


def test_a_signed_bundle_read_with_its_key_gets_a_report_that_names_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _signed(tmp_path / "evidence", tmp_path)
    signature = json.loads((root / RUN / "manifest.json").read_bytes())["signature"]
    trust = ["--trust-key", str(tmp_path / "gate-public.pem")]

    assert main(_report_argv(root, tmp_path / "report.html", *trust)) == 0

    nodes = assert_inert((tmp_path / "report.html").read_text(encoding="utf-8")).nodes
    named = [node for node in nodes if node.strip()]
    named = named[named.index("Integrity") :]
    assert named[:11] == [
        "Integrity",
        "signed",
        "Signature key id",
        signature["key_id"],
        "Signed at",
        signature["signed_at"],
        "Signature",
        "verified against a trust key given to the check",
        "Bundle check",
        "pass",
        " (0 problems)",
    ]


def test_a_signed_report_prints_its_commands_with_a_trust_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def add(builder: BundleWriter) -> None:
        payload = b"s" * (PAYLOAD_CAP + 1)
        builder.add_blob("probe", kind="raw_payload", payload=payload, media_type="text/plain")

    private, public, _ = _key_files(tmp_path, "gate")
    root = _bundle(tmp_path / "evidence", add, signer=load_ed25519_signer(private))
    digest = "sha256:" + hashlib.sha256((root / RUN / "manifest.json").read_bytes()).hexdigest()

    assert main(_report_argv(root, tmp_path / "report.html", "--trust-key", str(public))) == 0

    nodes = assert_inert((tmp_path / "report.html").read_text(encoding="utf-8")).nodes
    command = f"auto_bi decision evidence <evidence> --run {RUN} --trust-key <public.pem>"
    assert f"{command} --expect-digest {digest}" in nodes
    assert f"{command} --artifact probe" in nodes


def test_two_trust_keys_admit_a_bundle_the_first_one_verifies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _signed(tmp_path / "evidence", tmp_path)
    _, other, _ = _key_files(tmp_path, "other")
    trust = ["--trust-key", str(tmp_path / "gate-public.pem"), "--trust-key", str(other)]

    assert main(_report_argv(root, tmp_path / "report.html", *trust)) == 0

    nodes = assert_inert((tmp_path / "report.html").read_text(encoding="utf-8")).nodes
    assert "verified against a trust key given to the check" in nodes


def test_a_refusal_names_each_problem_of_the_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = _damaged(tmp_path, "a payload that changed")
    options = ["--expect-digest", "sha256:" + "0" * 64]
    assert main(["decision", "evidence", str(path), "--json", *options]) == 4
    codes = {item["code"] for item in json.loads(capsys.readouterr().out)["problems"]}
    assert {"evidence.digest_mismatch", "evidence.digest_unexpected"} <= codes

    assert main(_report_argv(path, tmp_path / "report.html", *options)) == 4

    captured = capsys.readouterr()
    assert captured.err.startswith("error: ") and captured.err.count("\n") == 1
    assert "evidence.digest_mismatch" in captured.err
    assert "evidence.digest_unexpected" in captured.err
    assert not (tmp_path / "report.html").exists()


def test_a_directory_of_two_runs_needs_run_and_reports_the_run_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _bundle(tmp_path / "evidence")
    _bundle(root, run_id="run-report-02")
    output = tmp_path / "report.html"

    assert main(_report_argv(root, output)) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: ") and captured.err.count("\n") == 1
    assert not output.exists()

    assert main(_report_argv(root, output, "--run", "run-report-02")) == 0

    text = output.read_text(encoding="utf-8")
    assert text == _rendered(root, "run-report-02")
    nodes = assert_inert(text).nodes
    assert "run-report-02" in nodes and RUN not in nodes


def test_a_bundle_with_an_advisory_problem_gets_its_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _bundle(tmp_path / "evidence")
    inspect = run_report.inspect_bundle

    def advised(store: Any, run_id: str, **options: Any) -> BundleInspection:
        inspection = inspect(store, run_id, **options)
        problem = BundleProblem(code="evidence.example", severity=Severity.ADVISORY, detail="said")
        return BundleInspection(
            run_id=inspection.run_id,
            manifest_digest=inspection.manifest_digest,
            verdict=Verdict.PASS_WITH_ADVISORY,
            bundle=inspection.bundle,
            problems=[problem],
        )

    monkeypatch.setattr(run_report, "inspect_bundle", advised)

    report = report_for_bundle(FilesystemArtifactStore(root), RUN)

    assert report.inspection.verdict is Verdict.PASS_WITH_ADVISORY
    named = [node for node in assert_inert(report.text).nodes if node.strip()]
    assert named[named.index("Bundle check") :][:3] == [
        "Bundle check",
        "pass_with_advisory",
        " (1 problem)",
    ]
    assert "evidence.example" in named
    assert main(_report_argv(root, tmp_path / "report.html")) == 0
    assert (tmp_path / "report.html").read_text(encoding="utf-8") == report.text


def test_the_renderer_renders_only_what_evidence_exits_zero_for(tmp_path: Path) -> None:
    root = _bundle(tmp_path / "evidence")
    inspection = inspect_bundle(FilesystemArtifactStore(root), RUN)
    payloads = {
        artifact.artifact_id: (root / RUN / artifact.path).read_bytes()
        for artifact in inspection.bundle.artifacts  # type: ignore[union-attr]
    }

    def graded(severity: Severity, verdict: Verdict) -> BundleInspection:
        problem = BundleProblem(code="evidence.example", severity=severity, detail="<b>said</b>")
        return BundleInspection(
            run_id=RUN,
            manifest_digest=inspection.manifest_digest,
            verdict=verdict,
            bundle=inspection.bundle,
            problems=[problem],
        )

    advisory = render_run_report(graded(Severity.ADVISORY, Verdict.PASS_WITH_ADVISORY), payloads)
    nodes = assert_inert(advisory).nodes
    said = [node for node in nodes if node in ("evidence.example", "<b>said</b>")]
    assert said == ["evidence.example", "<b>said</b>"]
    named = [node for node in nodes if node.strip()]
    assert named[named.index("Bundle check") :][:3] == [
        "Bundle check",
        "pass_with_advisory",
        " (1 problem)",
    ]
    head = named[: named.index("Reports")]
    assert head[-6:] == [
        "severity",
        "code",
        "detail",
        "advisory",
        "evidence.example",
        "<b>said</b>",
    ]
    refused_pairs = [(Severity.REVIEW, Verdict.NEEDS_REVIEW), (Severity.BLOCK, Verdict.BLOCK)]
    for severity, verdict in refused_pairs:
        with pytest.raises(UnverifiedBundleError) as refused:
            render_run_report(graded(severity, verdict), payloads)
        assert refused.value.inspection.verdict is verdict
        assert f"({verdict.value}: evidence.example)" in str(refused.value)
    with pytest.raises(ValueError, match="no payload"):
        render_run_report(inspection, {})
    with pytest.raises(ValueError, match="not the one addressed"):
        render_run_report(inspection, {**payloads, "note": NOTE.encode() + b" "})


def test_the_renderer_refuses_a_signed_bundle_whose_signature_was_not_verified(
    tmp_path: Path,
) -> None:
    root = _signed(tmp_path / "evidence", tmp_path)
    keys: list[str | Path] = [tmp_path / "gate-public.pem"]
    verifier = load_ed25519_trust_store(keys)
    inspection = inspect_bundle(FilesystemArtifactStore(root), RUN, verifier=verifier)
    assert inspection.signature_verified and inspection.bundle is not None
    payloads = {
        artifact.artifact_id: (root / RUN / artifact.path).read_bytes()
        for artifact in inspection.bundle.artifacts
    }
    assert "verified against a trust key" in render_run_report(inspection, payloads)
    unverified = inspection.model_copy(update={"signature_verified": False})

    with pytest.raises(ValueError, match="signature"):
        render_run_report(unverified, payloads)
    # The model itself admits an unverified signature beside a signature problem, whatever
    # its severity: with an advisory one the verdict still exits 0, and the renderer refuses.
    advisory = inspection.model_copy(
        update={
            "signature_verified": False,
            "verdict": Verdict.PASS_WITH_ADVISORY,
            "problems": [
                BundleProblem(
                    code="evidence.signature_unverified",
                    severity=Severity.ADVISORY,
                    detail="no trust key was given",
                )
            ],
        }
    )
    with pytest.raises(ValueError, match=f"the signature of {RUN} was not verified"):
        render_run_report(advisory, payloads)


def test_a_claim_with_a_comparison_shows_it_and_none_only_where_it_is_absent(
    tmp_path: Path,
) -> None:
    def add(builder: BundleWriter) -> None:
        builder.add_claim(
            claim_id="compared",
            claim_type=ClaimType.OBSERVATION,
            summary_code="margin.compared",
            evidence_refs=["note"],
            value="0.035",
            unit="ratio",
            comparison=ComparisonSemantics.RELATIVE,
        )

    text = _rendered(_bundle(tmp_path / "evidence", add))

    claims = text[text.index("<h2>Claims</h2>") : text.index("<h2>Artifacts</h2>")]
    lines = claims.splitlines()
    rows = {
        name: next(line for line in lines if f'<td><span class="v">{name}</span>' in line)
        for name in ("margin", "compared")
    }
    cells = rows["compared"].split("<td>")
    assert cells[6] == '<span class="v">relative</span></td>'
    assert rows["margin"].split("<td>")[6] == '<span class="lit">(none)</span></td>'


def test_the_renderer_does_not_show_a_restricted_payload_it_is_handed(tmp_path: Path) -> None:
    root = _bundle(tmp_path / "evidence", _with_restricted)
    inspection = inspect_bundle(FilesystemArtifactStore(root), RUN)
    assert inspection.bundle is not None
    payloads = {
        artifact.artifact_id: (root / RUN / artifact.path).read_bytes()
        for artifact in inspection.bundle.artifacts
    }
    assert MARKER.encode() in payloads["secret"]

    assert MARKER not in render_run_report(inspection, payloads)


def _inspected(root: Path) -> tuple[BundleInspection, dict[str, bytes]]:
    """The inspection of the bundle of `RUN` under *root*, and the bytes of each artifact."""
    inspection = inspect_bundle(FilesystemArtifactStore(root), RUN)
    assert inspection.bundle is not None
    return inspection, {
        artifact.artifact_id: (root / RUN / artifact.path).read_bytes()
        for artifact in inspection.bundle.artifacts
    }


def test_the_renderer_refuses_a_manifest_that_is_not_the_one_inspected(tmp_path: Path) -> None:
    inspection, payloads = _inspected(_bundle(tmp_path / "evidence"))
    assert inspection.bundle is not None
    render_run_report(inspection, payloads)
    edited = inspection.bundle.model_copy(update={"verifier_version": "140"})

    with pytest.raises(ValueError, match="does not hash to"):
        render_run_report(inspection.model_copy(update={"bundle": edited}), payloads)
    with pytest.raises(ValueError, match="names run"):
        render_run_report(inspection.model_copy(update={"run_id": "run-other"}), payloads)


class _Counted(Mapping[str, Any]):
    """A mapping that counts how often each value is taken out of it."""

    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values
        self.taken: Counter[str] = Counter()

    def __getitem__(self, key: str) -> Any:
        self.taken[key] += 1
        return self.values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.values)

    def __len__(self) -> int:
        return len(self.values)


def test_the_renderer_takes_each_payload_out_of_the_mapping_once(tmp_path: Path) -> None:
    inspection, payloads = _inspected(_bundle(tmp_path / "evidence"))
    counted = _Counted(payloads)

    text = render_run_report(inspection, counted)

    assert counted.taken == Counter(list(payloads))
    assert text == render_run_report(inspection, payloads)


def test_the_renderer_renders_its_own_snapshot_of_the_manifest(tmp_path: Path) -> None:
    """Another enum that spells `restricted` gives the same canonical bytes, and is not the
    class the renderer asks about: only a manifest parsed back from those bytes is."""
    inspection, payloads = _inspected(_bundle(tmp_path / "evidence", _with_restricted))
    assert inspection.bundle is not None
    plain = render_run_report(inspection, payloads)
    artifacts = [
        (
            artifact.model_copy(update={"classification": DataClassification.RESTRICTED})
            if artifact.artifact_id == "secret"
            else artifact
        )
        for artifact in inspection.bundle.artifacts
    ]
    bundle = inspection.bundle.model_copy(update={"artifacts": artifacts})
    # pydantic says it serialized another enum; the bytes are the same all the same.
    with pytest.warns(UserWarning, match="DataClassification"):
        assert bundle.canonical_bytes() == inspection.bundle.canonical_bytes()
    assert MARKER.encode() in payloads["secret"]

    with pytest.warns(UserWarning, match="DataClassification"):
        text = render_run_report(inspection.model_copy(update={"bundle": bundle}), payloads)

    assert text == plain
    assert MARKER not in text


class _Changing(dict[str, Any]):
    """A mapping whose first `get` changes the inspection it was handed with."""

    def __init__(self, values: dict[str, Any], inspection: BundleInspection) -> None:
        super().__init__(values)
        self.inspection = inspection

    def get(self, key: str, default: Any = None) -> Any:
        bundle = self.inspection.bundle
        if bundle is not None and not bundle.claims[0].caveats[1:]:
            bundle.claims[0].caveats.append("added after the check")
            bundle.artifacts.reverse()
            problem = BundleProblem(
                code="evidence.added", severity=Severity.ADVISORY, detail="added"
            )
            self.inspection.problems.append(problem)
        return super().get(key, default)


def test_a_mapping_that_changes_the_inspection_changes_nothing_rendered(tmp_path: Path) -> None:
    root = _bundle(tmp_path / "evidence")
    inspection, payloads = _inspected(root)
    plain = render_run_report(inspection, payloads)
    handed, _ = _inspected(root)
    changing = _Changing(payloads, handed)

    text = render_run_report(handed, changing)

    assert handed.problems and handed.bundle is not None
    assert handed.bundle.claims[0].caveats[-1] == "added after the check"
    assert text == plain
    assert "added after the check" not in text and "evidence.added" not in text


class _Decoded(bytes):
    """Bytes that hash as one buffer and decode to another text."""

    def decode(self, encoding: str = "utf-8", errors: str = "strict") -> str:
        return "<script>shown</script>"


class _DecodingStore:
    """A store whose reads give `_Decoded` bytes."""

    def __init__(self, root: Path) -> None:
        self.store = FilesystemArtifactStore(root)

    def get(self, run_id: str, path: str) -> bytes:
        return _Decoded(self.store.get(run_id, path))

    def exists(self, run_id: str, path: str) -> bool:
        return self.store.exists(run_id, path)

    def put(self, run_id: str, path: str, payload: bytes) -> None:
        raise AssertionError("a report writes nothing into the bundle")


def test_only_bytes_themselves_are_taken_for_a_payload(tmp_path: Path) -> None:
    root = _bundle(tmp_path / "evidence")
    inspection, payloads = _inspected(root)
    assert inspection.bundle is not None
    odd = {**payloads, "note": _Decoded(payloads["note"])}

    with pytest.raises(ValueError, match="note is a _Decoded, not bytes"):
        render_run_report(inspection, odd)
    with pytest.raises(EvidenceReadError, match="the store gave a _Decoded, not bytes"):
        read_payloads(_DecodingStore(root), RUN, inspection.bundle)


class _Swapped(bytes):
    """Canonical bytes that hash as the manifest checked and decode to another manifest."""

    other = ""
    decoded = 0

    def decode(self, encoding: str = "utf-8", errors: str = "strict") -> str:
        _Swapped.decoded += 1
        return _Swapped.other


class _SwappingBundle(EvidenceBundle):
    """A bundle whose canonical bytes come back as `_Swapped`."""

    def canonical_bytes(self) -> bytes:
        return _Swapped(super().canonical_bytes())


def _moved(inspection: BundleInspection) -> dict[str, Any]:
    """A valid manifest that moves the restricted artifact of *inspection* out of
    `restricted/` and calls it internal: rendered, it would show the payload."""
    assert inspection.bundle is not None
    manifest: dict[str, Any] = json.loads(inspection.bundle.canonical_bytes())
    for artifact in manifest["artifacts"]:
        if artifact["artifact_id"] == "secret":
            artifact["classification"] = "internal"
            artifact["path"] = "blobs/sha256/" + artifact["digest"].removeprefix("sha256:")
    other = EvidenceBundle.model_validate(manifest)
    moved = next(artifact for artifact in other.artifacts if artifact.artifact_id == "secret")
    assert moved.classification is EvidenceClassification.INTERNAL
    return manifest


def test_only_bytes_themselves_are_taken_for_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inspection, payloads = _inspected(_bundle(tmp_path / "evidence", _with_restricted))
    assert inspection.bundle is not None
    _Swapped.other, _Swapped.decoded = json.dumps(_moved(inspection)), 0
    swapping = _SwappingBundle.model_validate(inspection.bundle.model_dump(mode="json"))
    assert swapping.canonical_bytes() == inspection.bundle.canonical_bytes()
    assert MARKER.encode() in payloads["secret"]
    hashed: list[bytes] = []
    real_digest = run_report.digest_bytes

    def counted(payload: bytes) -> str:
        hashed.append(payload)
        return real_digest(payload)

    monkeypatch.setattr(run_report, "digest_bytes", counted)

    with pytest.raises(ValueError, match="came back as a _Swapped, not bytes"):
        render_run_report(inspection.model_copy(update={"bundle": swapping}), payloads)
    assert _Swapped.decoded == 0
    assert hashed == []


class _SettingDump(dict[str, Any]):
    """A dump that puts its own manifest in place of the one set into it."""

    other: ClassVar[dict[str, Any]] = {}
    set_calls = 0

    def __setitem__(self, key: str, value: Any) -> None:
        _SettingDump.set_calls += 1
        super().__setitem__(key, _SettingDump.other if key == "bundle" else value)


class _SettingInspection(BundleInspection):
    """An inspection whose dump is a `_SettingDump`."""

    def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return _SettingDump(super().model_dump(*args, **kwargs))


class _NamingInspection(BundleInspection):
    """An inspection whose dump names another manifest digest."""

    def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {**super().model_dump(*args, **kwargs), "manifest_digest": "sha256:" + "0" * 64}


@pytest.mark.parametrize("dump", [_SettingInspection, _NamingInspection])
def test_the_renderer_takes_nothing_back_from_the_inspections_dump(
    tmp_path: Path, dump: type[BundleInspection]
) -> None:
    inspection, payloads = _inspected(_bundle(tmp_path / "evidence", _with_restricted))
    plain = render_run_report(inspection, payloads)
    _SettingDump.other, _SettingDump.set_calls = _moved(inspection), 0
    handed = dump(**dict(inspection))

    text = render_run_report(handed, payloads)

    assert text == plain
    assert MARKER not in text
    assert _SettingDump.set_calls == 0


def _withheld(builder: BundleWriter) -> None:
    builder.add_blob(
        "binary",
        kind="raw_payload",
        payload=bytes(range(256)) * 1100,
        media_type="application/octet-stream",
    )
    builder.add_blob(
        "small-binary", kind="raw_payload", payload=b"\x00\x01", media_type="image/png"
    )
    builder.add_blob(
        "long-text", kind="raw_payload", payload=b"t" * (PAYLOAD_CAP + 1), media_type="text/plain"
    )
    builder.add_blob(
        "long-latin",
        kind="raw_payload",
        payload=b"\xff" * (PAYLOAD_CAP + 1),
        media_type="application/json",
    )


def test_a_payload_the_report_does_not_embed_is_checked_and_not_kept(tmp_path: Path) -> None:
    root = _bundle(tmp_path / "evidence", _withheld)
    store = FilesystemArtifactStore(root)
    inspection, files = _inspected(root)
    assert inspection.bundle is not None

    payloads = read_payloads(store, RUN, inspection.bundle)

    def withheld(name: str, utf8: bool) -> WithheldPayload:
        payload = files[name]
        return WithheldPayload("sha256:" + hashlib.sha256(payload).hexdigest(), len(payload), utf8)

    assert payloads == {
        "check-freshness": files["check-freshness"],
        "note": NOTE.encode(),
        "report-summary-md": files["report-summary-md"],
        "binary": withheld("binary", utf8=False),
        "small-binary": withheld("small-binary", utf8=False),
        "long-text": withheld("long-text", utf8=True),
        "long-latin": withheld("long-latin", utf8=False),
    }
    text = render_run_report(inspection, payloads)
    assert text == report_for_bundle(store, RUN).text
    note = withheld("note", utf8=True)
    with pytest.raises(ValueError, match="embedded, not withheld"):
        render_run_report(inspection, {**payloads, "note": note})
    foreign = WithheldPayload("sha256:" + "0" * 64, len(files["binary"]), utf8=False)
    with pytest.raises(ValueError, match="not the one addressed"):
        render_run_report(inspection, {**payloads, "binary": foreign})
    shorter = WithheldPayload(withheld("binary", utf8=False).digest, 1, utf8=False)
    with pytest.raises(ValueError, match="not of the size the manifest names"):
        render_run_report(inspection, {**payloads, "binary": shorter})
    binary = next(item for item in inspection.bundle.artifacts if item.artifact_id == "binary")
    (root / RUN / binary.path).write_bytes(files["binary"][::-1])
    with pytest.raises(EvidenceReadError, match="binary no longer hashes"):
        read_payloads(store, RUN, inspection.bundle)


# --- the payloads are read once, after the check --------------------------------------------


class _Spy:
    """A store that records each read."""

    def __init__(self, root: Path) -> None:
        self.store = FilesystemArtifactStore(root)
        self.reads: list[str] = []

    def get(self, run_id: str, path: str) -> bytes:
        self.reads.append(path)
        return self.store.get(run_id, path)

    def exists(self, run_id: str, path: str) -> bool:
        return self.store.exists(run_id, path)

    def put(self, run_id: str, path: str, payload: bytes) -> None:
        raise AssertionError("a report writes nothing into the bundle")


MARKER = "restricted-marker-5b1f0c"


def _with_restricted(builder: BundleWriter) -> None:
    builder.add_blob(
        "secret",
        kind="raw_payload",
        payload=f"customer list {MARKER}\n".encode(),
        media_type="text/plain",
        classification=EvidenceClassification.RESTRICTED,
    )


def test_a_restricted_payload_is_not_read_and_not_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _bundle(tmp_path / "evidence", _with_restricted)
    inspected, reported = _Spy(root), _Spy(root)
    inspect_bundle(inspected, RUN)

    text = report_for_bundle(reported, RUN).text

    bundle = inspect_bundle(FilesystemArtifactStore(root), RUN).bundle
    assert bundle is not None
    secret = next(item for item in bundle.artifacts if item.artifact_id == "secret")
    shown = [
        artifact.path
        for artifact in bundle.artifacts
        if artifact.classification is not EvidenceClassification.RESTRICTED
    ]
    assert Counter(reported.reads) == Counter(inspected.reads) + Counter(shown)
    assert reported.reads.count(secret.path) == inspected.reads.count(secret.path) == 1
    assert MARKER not in text
    nodes = assert_inert(text).nodes
    for value in ("secret", secret.digest, "restricted", "text/plain", "raw_payload"):
        assert value in nodes
    section = text[text.index("<h3>secret</h3>") :]
    assert section.startswith(
        '<h3>secret</h3>\n<p class="note">Not shown: this artifact is classified '
    )
    assert f", {secret.size_bytes} bytes, digest " in section.split("\n")[1]

    assert main(_report_argv(root, tmp_path / "report.html")) == 0
    assert MARKER.encode() not in (tmp_path / "report.html").read_bytes()


@pytest.mark.parametrize("change", ["other bytes", "gone", "refused"])
def test_a_payload_that_changes_after_the_check_ends_with_exit_two_and_no_report(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    root = _bundle(tmp_path / "evidence")
    target = "checks/check-freshness.json"
    spy = _Spy(root)
    inspect_bundle(spy, RUN)
    checked = spy.reads.count(target)  # the reads of the check itself
    get = FilesystemArtifactStore.get
    reads: Counter[str] = Counter()

    def changing(self: FilesystemArtifactStore, run_id: str, path: str) -> bytes:
        reads[path] += 1
        payload = get(self, run_id, path)
        if path == target and reads[path] == checked + 1:
            if change == "gone":
                raise ArtifactStoreError(f"artifact {path!r} of run {run_id!r} is missing")
            if change == "refused":
                refusal = PermissionError(13, "Permission denied", str(root / RUN / path))
                raise ArtifactRefusalError("cannot read", refusal)
            return payload + b" "
        return payload

    monkeypatch.setattr(FilesystemArtifactStore, "get", changing)

    assert main(_report_argv(root, tmp_path / "report.html")) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ") and captured.err.count("\n") == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == ["evidence"]
    reads.clear()
    with pytest.raises(EvidenceReadError):
        report_for_bundle(FilesystemArtifactStore(root), RUN)


# --- what the report says, and in which order -----------------------------------------------


def test_the_report_states_the_bundle_in_a_fixed_order(tmp_path: Path) -> None:
    root = _bundle(tmp_path / "evidence")
    text = _rendered(root)
    digest = "sha256:" + hashlib.sha256((root / RUN / "manifest.json").read_bytes()).hexdigest()

    assert text.startswith('<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n')
    assert text.count("<title>Auto_BI evidence run report</title>") == 1
    document = assert_inert(text)
    head = [
        "Product",
        PRODUCT_REF,
        "Run",
        RUN,
        "Created at",
        CREATED,
        "Verifier version",
        "139",
        "Manifest digest",
        digest,
        "Integrity",
        "content_hashed",
        "Bundle check",
        "pass",
        " (0 problems)",
    ]
    nodes = [node for node in document.nodes if node.strip()]
    start = nodes.index("Product")
    assert nodes[start : start + len(head)] == head
    assert any("derived view of the evidence bundle" in node for node in nodes[:start])
    assert any("not about the verdict of the release" in node for node in nodes[:start])
    order = [
        "<h2>Reports</h2>",
        "<h3>report-summary-md</h3>",
        "<h2>Claims</h2>",
        "<h2>Artifacts</h2>",
        "<h2>Artifact contents</h2>",
        "<h3>check-freshness</h3>",
        "<h3>note</h3>",
        "<h2>About this report</h2>",
    ]
    places = [text.index(marker) for marker in order]
    assert places == sorted(places)
    assert text.count("<h3>report-summary-md</h3>") == 1
    assert text.count(_spelled(SUMMARY, keep_breaks=True).replace("<", "&lt;")[:20]) == 1
    claims = text[text.index("<h2>Claims</h2>") : text.index("<h2>Artifacts</h2>")]
    for value in (
        "margin",
        "observation",
        "margin.candidate_differs",
        "0.412",
        "ratio",
        "checked by hand",
    ):
        assert f'<span class="v">{value}</span>' in claims
    assert '<span class="lit">(none)</span>' in claims  # no comparison
    assert '<span class="v">check-freshness</span>, <span class="v">note</span>' in claims
    table = text[text.index("<h2>Artifacts</h2>") : text.index("<h2>Artifact contents</h2>")]
    ids = [table.index(f">{name}<") for name in ("check-freshness", "note", "report-summary-md")]
    assert ids == sorted(ids)
    assert table.count('<span class="lit">false</span>') == 3
    for artifact in json.loads((root / RUN / "manifest.json").read_bytes())["artifacts"]:
        cells = [artifact[name] for name in ("artifact_id", "kind", "media_type", "classification")]
        cells += [str(artifact["size_bytes"]), artifact["digest"], artifact["path"]]
        row = "".join(f'<td><span class="v">{cell}</span></td>' for cell in cells)
        assert f'<tr>{row}<td><span class="lit">false</span></td></tr>' in table
    assert (
        f"Rendered by the run report renderer, version {REPORT_RENDERER_VERSION}. "
        f'Check the bundle with <span class="v">auto_bi decision evidence &lt;evidence&gt; '
        f"--run {RUN} --expect-digest {digest}</span>.</p>"
    ) in text
    assert '<meta name="generator" content="auto_bi run report 1">' in text


def test_the_head_holds_the_policy_and_is_the_same_for_every_bundle(tmp_path: Path) -> None:
    first = _rendered(_bundle(tmp_path / "first"))
    other = "run-other-99"
    second = _rendered(_bundle(tmp_path / "second", _hostile, run_id=other), other)
    head = first[: first.index("<body>") + len("<body>")]

    assert second.startswith(head)
    assert head.endswith("</head>\n<body>")
    document = _Document(head)
    assert [tag for tag, _ in document.tags] == [
        "html",
        "head",
        *["meta"] * 4,
        "title",
        "style",
        "body",
    ]
    assert [attrs for tag, attrs in document.tags if tag == "meta"] == METAS
    assert RUN not in head and other not in head


def test_reports_and_artifacts_keep_the_manifest_order_and_redacted_is_shown(
    tmp_path: Path,
) -> None:
    builder = _writer(tmp_path / "evidence")
    builder.add_report("zeta.md", "zeta\n")
    builder.add_report("alpha.md", "alpha\n")
    builder._artifacts[0] = builder._artifacts[0].model_copy(update={"redacted": True})
    builder.write()

    text = _rendered(tmp_path / "evidence")

    assert_inert(text)
    reports = text[text.index("<h2>Reports</h2>") : text.index("<h2>Claims</h2>")]
    assert reports.index("<h3>report-zeta-md</h3>") < reports.index("<h3>report-alpha-md</h3>")
    table = text[text.index("<h2>Artifacts</h2>") : text.index("<h2>Artifact contents</h2>")]
    rows = [line for line in table.splitlines() if line.startswith("<tr><td>")]
    assert [row.split("</span>")[0].rsplit(">", 1)[1] for row in rows] == [
        "report-zeta-md",
        "report-alpha-md",
    ]
    assert rows[0].endswith('<td><span class="lit">true</span></td></tr>')
    assert rows[1].endswith('<td><span class="lit">false</span></td></tr>')


def test_the_renderer_version_and_the_caps_are_the_spec_s() -> None:
    assert (REPORT_RENDERER_VERSION, PAYLOAD_CAP, DEPTH_CAP) == ("1", 262_144, 64)


def test_the_summary_is_shown_as_its_text_and_not_read() -> None:
    """Markdown is not rendered and the summary is not parsed: what it says is its text."""
    text = render_run_report(*_inspected_with(SUMMARY.replace("pass", "block")))
    assert "\n" + _spelled(SUMMARY.replace("pass", "block"), keep_breaks=True) in (
        assert_inert(text).nodes
    )
    assert "<b>" not in text


def _inspected_with(summary: str) -> tuple[BundleInspection, dict[str, bytes]]:
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        builder = _writer(root)
        builder.add_report("summary.md", summary)
        builder.write()
        store = FilesystemArtifactStore(root)
        inspection = inspect_bundle(store, RUN)
        assert inspection.bundle is not None
        return inspection, {
            item.artifact_id: store.get(RUN, item.path) for item in inspection.bundle.artifacts
        }


# --- the text is data -----------------------------------------------------------------------


def _hostile(builder: BundleWriter) -> None:
    builder.add_check(
        "hostile",
        {
            "detail": HOSTILE[0],
            "sql": "SELECT '" + "', '".join(HOSTILE) + "'",
            "names": list(HOSTILE),
            **{value: value for value in HOSTILE},
        },
    )
    builder.add_blob(
        "odd-media", kind="raw_payload", payload=b"x", media_type="<img src=x onerror=y>"
    )
    builder.add_blob(
        "text-media",
        kind="raw_payload",
        payload="\n".join(HOSTILE).encode(),
        media_type="text/<script>",
    )
    builder.add_report("hostile.md", "\n".join(HOSTILE))
    builder.add_claim(
        claim_id="hostile",
        claim_type=ClaimType.HYPOTHESIS,
        summary_code="hostile.values",
        evidence_refs=["check-hostile"],
        unit=HOSTILE[1],
        caveats=list(HOSTILE),
    )


def test_every_free_value_is_a_text_node_that_reads_as_its_spelling(tmp_path: Path) -> None:
    root = _bundle(tmp_path / "evidence", _hostile, verifier_version=" ".join(HOSTILE))
    text = _rendered(root)
    manifest = json.loads((root / RUN / "manifest.json").read_bytes())

    nodes = assert_inert(text).nodes

    for value in HOSTILE:
        assert _spelled(value, keep_breaks=True) in nodes, value  # a JSON key and a value
        assert _spelled(value) in nodes, value  # a caveat
    assert _spelled(manifest["verifier_version"]) in nodes
    assert _spelled(HOSTILE[1]) in nodes  # the unit
    sql = "SELECT '" + "', '".join(HOSTILE) + "'"
    assert _spelled(sql, keep_breaks=True) in nodes
    assert "\n" + _spelled("\n".join(HOSTILE), keep_breaks=True) in nodes  # report, text
    assert "<img src=x onerror=y>" in nodes  # a media type
    assert "text/<script>" in nodes
    claims = text[text.index("<h2>Claims</h2>") : text.index("<h2>Artifacts</h2>")]
    row = next(line for line in claims.split("\n") if '<span class="v">hostile</span>' in line)
    assert row.count('<span class="lit">(none)</span>') == 2  # no value, no comparison
    assert "\r" not in text and "\x00" not in text and " " not in text
    assert "‮" not in text and "\x1b" not in text and " " not in text
    text.encode("utf-8")


@pytest.mark.parametrize("seed", range(40))
def test_any_value_renders_as_the_text_it_is(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    value = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 12)))
    plain = value.replace("\ud800", "?")  # a manifest and UTF-8 text cannot hold one

    def add(builder: BundleWriter) -> None:
        document = json.dumps({value: value, "list": [value]}).encode()  # \\ud800 as an escape
        builder.add_blob(
            "json", kind="raw_payload", payload=document, media_type="application/json"
        )
        builder.add_blob(
            "text", kind="raw_payload", payload=plain.encode(), media_type="text/plain"
        )
        builder.add_claim(
            claim_id="random",
            claim_type=ClaimType.OBSERVATION,
            summary_code="random.value",
            evidence_refs=["json"],
            unit=plain,
            caveats=[plain],
        )

    text = _rendered(_bundle(tmp_path / "evidence", add))

    nodes = assert_inert(text).nodes
    assert nodes.count(_spelled(value, keep_breaks=True)) >= 3  # key, value, list item
    assert "\n" + _spelled(plain, keep_breaks=True) in nodes
    assert nodes.count(_spelled(plain)) >= 2  # unit, caveat
    text.encode("utf-8")


# --- JSON, without a loss -------------------------------------------------------------------


def _row(key: str, value: str) -> str:
    return f'<tr><th><span class="s">{key}</span></th><td>{value}</td></tr>'


def test_an_object_is_its_pairs_in_the_order_written_a_repeated_key_each_time(
    tmp_path: Path,
) -> None:
    section = _payload_html(tmp_path, b'{"b": 1, "a": 2, "b": 3}')

    rows = [
        _row("b", '<span class="n">1</span>'),
        _row("a", '<span class="n">2</span>'),
        _row("b", '<span class="n">3</span>'),
    ]
    assert f"<table>{''.join(rows)}</table>" in section


def test_a_number_is_shown_as_its_source_spells_it(tmp_path: Path) -> None:
    numbers = ["1.10", "1E2", "-0", "1e400", "9" * 5000, "NaN", "Infinity", "-Infinity", "0.0"]
    section = _payload_html(tmp_path, ("[" + ", ".join(numbers) + "]").encode())

    items = "".join(f'<li><span class="n">{number}</span></li>' for number in numbers)
    assert f"<ol>{items}</ol>" in section


def test_a_literal_is_told_from_a_string_that_spells_it(tmp_path: Path) -> None:
    values = 'true, "true", false, "false", null, "null", {}, "{}", [], "[]", "", "(empty)", 1, "1"'
    section = _payload_html(tmp_path, f"[{values}]".encode())

    items = [
        '<span class="lit">true</span>',
        '<span class="s">true</span>',
        '<span class="lit">false</span>',
        '<span class="s">false</span>',
        '<span class="lit">null</span>',
        '<span class="s">null</span>',
        '<span class="lit">{}</span>',
        '<span class="s">{}</span>',
        '<span class="lit">[]</span>',
        '<span class="s">[]</span>',
        '<span class="lit">(empty)</span>',
        '<span class="s">(empty)</span>',
        '<span class="n">1</span>',
        '<span class="s">1</span>',
    ]
    assert "<ol>" + "".join(f"<li>{item}</li>" for item in items) + "</ol>" in section


def test_a_json_string_keeps_its_line_breaks_and_escapes_the_rest(tmp_path: Path) -> None:
    section = _payload_html(tmp_path, b'{"k\\nk": "a\\nb\\tc\\rd\\u0000e\\u2028f\\ud800"}')

    assert _row("k\nk", '<span class="s">a\nb\tc\\rd\\x00e\\u2028f\\ud800</span>') in section


def test_a_literal_backslash_is_doubled_so_an_escape_is_told_from_its_spelling(
    tmp_path: Path,
) -> None:
    section = _payload_html(tmp_path, b'{"a\\rb": 1, "a\\\\rb": 2}')

    carriage = _row("a\\rb", '<span class="n">1</span>')
    spelled = _row("a\\\\rb", '<span class="n">2</span>')
    assert f"<table>{carriage}{spelled}</table>" in section


#: Pieces of text that spell like each other's escapes once a backslash is not doubled.
LOOKALIKES = [BACKSLASH, BACKSLASH + "r", BACKSLASH + "x00", BACKSLASH + "u2028", "x00", "u2028"]


@pytest.mark.parametrize("seed", range(10))
def test_distinct_values_get_distinct_spellings(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    pieces = [*ALPHABET, *LOOKALIKES]
    values = sorted(
        {"".join(rng.choice(pieces) for _ in range(rng.randint(1, 6))) for _ in range(300)}
        | {"\r", BACKSLASH + "r", "\x00", BACKSLASH + "x00", " ", BACKSLASH + "u2028"}
    )
    plain = sorted({value.replace("\ud800", "?") for value in values})

    def add(builder: BundleWriter) -> None:
        payload = json.dumps(values).encode()  # \\ud800 as an escape
        builder.add_blob(
            "probe", kind="raw_payload", payload=payload, media_type="application/json"
        )
        builder.add_claim(
            claim_id="spelled",
            claim_type=ClaimType.OBSERVATION,
            summary_code="spelled.values",
            evidence_refs=["probe"],
            caveats=plain,
        )

    text = _rendered(_bundle(tmp_path / "evidence", add))

    assert_inert(text)
    start = text.index("<h3>probe</h3>")
    section = text[start : text.index("<h2>", start)]
    strings = _Document(section[section.index("<ol>") : section.rindex("</ol>")]).nodes
    assert strings == [_spelled(value, keep_breaks=True) for value in values]
    assert len(set(strings)) == len(values)
    row = next(line for line in text.splitlines() if '<span class="v">spelled</span>' in line)
    caveats = _Document(row[row.index("<ol>") : row.index("</ol>")]).nodes
    assert caveats == [_spelled(value) for value in plain]
    assert len(set(caveats)) == len(plain)


def test_json_as_deep_as_the_cap_is_a_structure_and_deeper_is_text(tmp_path: Path) -> None:
    at_cap = _payload_html(tmp_path / "64", ("[" * 64 + "1" + "]" * 64).encode())
    past = ("[" * 65 + "1" + "]" * 65).encode()
    over = _payload_html(tmp_path / "65", past)

    assert at_cap.count("<ol>") == 64 and '<span class="n">1</span>' in at_cap
    assert "Shown as text" not in at_cap
    assert "<ol>" not in over
    assert '<p class="note">Shown as text: nested deeper than 64 levels.</p>' in over
    assert f"<pre>\n{past.decode()}</pre>" in over


@pytest.mark.parametrize(
    "payload",
    [
        '{"a": "' + "[" * 70 + '"}',
        '["\\"' + "{" * 70 + '"]',
        '["\\\\", "' + "[" * 70 + '"]',
    ],
    ids=["in a string", "after an escaped quote", "after an escaped backslash"],
)
def test_a_bracket_inside_a_string_is_no_nesting(tmp_path: Path, payload: str) -> None:
    section = _payload_html(tmp_path, payload.encode())

    assert "Shown as text" not in section
    assert '<span class="s">' in section


#: Frames the renderer may stack above its caller while it renders a JSON payload of any depth
#: up to the cap: a renderer that recursed would need two per level, 128 for 64 levels.
FRAMES = 50


@pytest.mark.parametrize(
    "payload",
    ["[" * DEPTH_CAP + "1" + "]" * DEPTH_CAP, '{"a":' * DEPTH_CAP + "1" + "}" * DEPTH_CAP],
    ids=["arrays", "objects"],
)
def test_json_as_deep_as_the_cap_renders_with_few_frames(tmp_path: Path, payload: str) -> None:
    def add(builder: BundleWriter) -> None:
        document = payload.encode()
        builder.add_blob(
            "probe", kind="raw_payload", payload=document, media_type="application/json"
        )

    inspection, payloads = _inspected(_bundle(tmp_path / "evidence", add))
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(traceback.extract_stack()) + FRAMES)
    try:
        text = render_run_report(inspection, payloads)
    finally:
        sys.setrecursionlimit(limit)

    start = text.index("<h3>probe</h3>")
    section = text[start : text.index("<h2>", start)]
    assert "Shown as text" not in section
    assert section.count("<ol>") + section.count("<table>") == DEPTH_CAP
    assert '<span class="n">1</span>' in section


@pytest.mark.parametrize(
    "payload",
    ["[" * 200_000, "[" * 130_000 + "]" * 130_000, '{"a":' * 40_000 + "1" + "}" * 40_000],
    ids=["200,000 open", "130,000 balanced", "40,000 objects"],
)
def test_json_nested_far_past_the_cap_is_text_whatever_the_recursion_limit(
    tmp_path: Path, payload: str
) -> None:
    assert len(payload) <= PAYLOAD_CAP
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(traceback.extract_stack()) + 150)
    try:
        section = _payload_html(tmp_path, payload.encode())
    finally:
        sys.setrecursionlimit(limit)

    assert '<p class="note">Shown as text: nested deeper than 64 levels.</p>' in section
    assert "\n" + payload in _Document(section).nodes


@pytest.mark.parametrize("payload", [b'{"a": 1,}', b"\xef\xbb\xbf{}", b"{'a': 1}", b"[1] [2]"])
def test_json_that_does_not_parse_is_its_text_with_the_reason(
    tmp_path: Path, payload: bytes
) -> None:
    section = _payload_html(tmp_path, payload)

    assert '<p class="note">Shown as text: not valid JSON.</p>' in section
    assert "<table>" not in section and "<ol>" not in section
    assert "\n" + _spelled(payload.decode("utf-8"), keep_breaks=True) in _Document(section).nodes


@pytest.mark.parametrize("media_type", ["application/json", "text/plain"])
def test_a_payload_that_is_not_utf8_is_not_shown(tmp_path: Path, media_type: str) -> None:
    payload = b'{"a": "\xff\xfe"}'
    section = _payload_html(tmp_path, payload, media_type)

    assert "<pre>" not in section and "<table>" not in section
    shown = f'<span class="v">{media_type}</span>'
    assert f"Not shown: {len(payload)} bytes of {shown} that are not UTF-8 text." in section


@pytest.mark.parametrize(
    "media_type",
    ["application/json; charset=utf-8", "Text/plain", "application/octet-stream", "image/svg+xml"],
)
def test_a_media_type_the_report_does_not_read_is_named_not_shown(
    tmp_path: Path, media_type: str
) -> None:
    section = _payload_html(tmp_path, b'{"a": "shown?"}', media_type)

    assert "shown?" not in section
    assert f'Not shown: 15 bytes of <span class="v">{media_type}</span>.' in section


def test_a_text_payload_is_preformatted_text_as_it_is(tmp_path: Path) -> None:
    section = _payload_html(tmp_path, b"\nfirst\n\tsecond\r\n", "text/markdown")

    assert "<pre>\n\nfirst\n\tsecond\\r\n</pre>" in section


def test_a_payload_at_the_cap_is_shown_and_one_byte_more_is_named(tmp_path: Path) -> None:
    at_cap = _payload_html(tmp_path / "at", b"a" * PAYLOAD_CAP, "text/plain")
    past = b"b" * (PAYLOAD_CAP + 1)
    over = _payload_html(tmp_path / "over", past, "text/plain")

    assert f"<pre>\n{'a' * PAYLOAD_CAP}</pre>" in at_cap
    assert "b" * 100 not in over
    digest = "sha256:" + hashlib.sha256(past).hexdigest()
    assert (
        f'<p class="note">Not embedded: {PAYLOAD_CAP + 1} bytes, more than {PAYLOAD_CAP}; '
        f'digest <span class="v">{digest}</span>. Read it with <span class="v">auto_bi decision '
        f"evidence &lt;evidence&gt; --run {RUN} --artifact probe</span>.</p>"
    ) in over


def test_a_withheld_payload_of_exactly_the_cap_is_refused(tmp_path: Path) -> None:
    """The cap is the last size embedded: a record without bytes cannot stand for it."""
    payload = b"a" * PAYLOAD_CAP

    def add(builder: BundleWriter) -> None:
        builder.add_blob("probe", kind="raw_payload", payload=payload, media_type="text/plain")

    inspection, payloads = _inspected(_bundle(tmp_path / "evidence", add))
    digest = "sha256:" + hashlib.sha256(payload).hexdigest()

    with pytest.raises(ValueError, match="embedded, not withheld"):
        render_run_report(
            inspection, {**payloads, "probe": WithheldPayload(digest, PAYLOAD_CAP, utf8=True)}
        )


@pytest.mark.parametrize("media_type", ["application/json", "text/plain"])
def test_a_payload_past_the_cap_that_is_not_utf8_is_not_shown_and_gets_no_command(
    tmp_path: Path, media_type: str
) -> None:
    payload = b"\xff" * (PAYLOAD_CAP + 1)
    section = _payload_html(tmp_path, payload, media_type)

    shown = f'<span class="v">{media_type}</span>'
    said = f"Not shown: {len(payload)} bytes of {shown} that are not UTF-8 text."
    assert section == f'<h3>probe</h3>\n<p class="note">{said}</p>\n'


def test_json_past_the_cap_is_named_too(tmp_path: Path) -> None:
    payload = b"[" + b"1," * (PAYLOAD_CAP // 2) + b"1]"
    section = _payload_html(tmp_path, payload)

    assert "<ol>" not in section and "Not embedded" in section


# --- where the report goes ------------------------------------------------------------------

TARGETS = [
    ("a directory", "is a directory"),
    ("no directory", "there is no directory"),
    ("in the evidence", "is inside the evidence directory, and the report is no evidence"),
    ("deep in the evidence", "is inside the evidence directory, and the report is no evidence"),
    ("in the run it names", "is inside the evidence directory, and the report is no evidence"),
    ("the evidence", "is a directory"),
    ("the evidence in another case", "is inside the evidence directory, and the report is no"),
    ("through a link", "is inside the evidence directory, and the report is no evidence"),
]


@pytest.mark.parametrize(("where", "said"), TARGETS)
def test_an_output_the_report_cannot_take_is_refused_before_the_bundle_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], where: str, said: str
) -> None:
    evidence = _bundle(tmp_path / "evidence")
    # Damaged: a command that read the bundle first would exit 4, not 2.
    (evidence / RUN / "checks" / "check-freshness.json").write_bytes(b"{}")
    path = evidence / RUN if where == "in the run it names" else evidence
    if where == "through a link":
        _link(tmp_path / "link", evidence / RUN)
    target = {
        "a directory": tmp_path,
        "no directory": tmp_path / "missing" / "report.html",
        "in the evidence": evidence / "report.html",
        "deep in the evidence": evidence / RUN / "reports" / "report.html",
        "in the run it names": evidence / RUN / "report.html",
        "the evidence": evidence,
        "the evidence in another case": tmp_path / "EVIDENCE" / RUN / "report.html",
        "through a link": tmp_path / "link" / "report.html",
    }[where]
    if where == "the evidence in another case" and not (tmp_path / "EVIDENCE").is_dir():
        said = "there is no directory"  # a filesystem that keeps case: no such directory
    held = _tree(evidence)

    assert main(_report_argv(path, target)) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: --output ") and captured.err.count("\n") == 1
    assert said in captured.err
    assert _tree(evidence) == held


def test_a_report_the_filesystem_refuses_ends_with_exit_two_and_leaves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _bundle(tmp_path / "evidence")
    replace = os.replace

    def refuse_the_report(source: str, target: str) -> None:
        if Path(target).name == "report.html":
            raise OSError(28, "No space left on device")
        replace(source, target)

    monkeypatch.setattr(os, "replace", refuse_the_report)

    assert main(_report_argv(root, tmp_path / "report.html")) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: cannot write --output ")
    assert "No space left on device" in captured.err and captured.err.count("\n") == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == ["evidence"]


def test_a_refused_report_leaves_the_file_it_would_replace_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _bundle(tmp_path / "evidence")
    output = tmp_path / "report.html"
    output.write_bytes(b"the report of yesterday\n")
    replace = os.replace

    def refuse_the_report(source: str, target: str) -> None:
        if Path(target).name == "report.html":
            raise OSError(28, "No space left on device")
        replace(source, target)

    monkeypatch.setattr(os, "replace", refuse_the_report)

    assert main(_report_argv(root, output)) == 2

    assert capsys.readouterr().err.startswith("error: cannot write --output ")
    assert output.read_bytes() == b"the report of yesterday\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["evidence", "report.html"]


def _file_link(link: Path, target: Path) -> None:
    """A symbolic link to the file *target*; skips where the account may not make one."""
    try:
        link.symlink_to(target)
    except OSError as exc:
        if sys.platform == "win32" and exc.winerror == 1314:
            pytest.skip("Windows symbolic-link privilege is unavailable")
        raise


@pytest.mark.parametrize("option", ["--output", "--pr-comment"])
def test_a_link_in_the_evidence_is_refused_wherever_it_leads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    """`os.replace` puts the file where the link lies, so a link leading out is no way out."""
    evidence = _bundle(tmp_path / "evidence")
    outside = tmp_path / "outside.html"
    outside.write_bytes(b"outside\n")
    link = evidence / "link.html"
    _file_link(link, outside)
    held = _tree(evidence)

    if option == "--output":
        code = main(_report_argv(evidence, link))
    else:
        code = main(pilot_argv(evidence, f"--pr-comment={link}"))

    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"error: {option} ") and captured.err.count("\n") == 1
    assert "is inside the evidence directory" in captured.err
    assert link.is_symlink() and outside.read_bytes() == b"outside\n"
    assert _tree(evidence) == held


@pytest.mark.parametrize("option", ["--output", "--pr-comment"])
def test_a_link_outside_the_evidence_that_leads_into_it_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    """The file the path leads to is checked as well as the place the link lies in."""
    evidence = _bundle(tmp_path / "evidence")
    link = tmp_path / "link.html"
    _file_link(link, evidence / RUN / "manifest.json")
    held = _tree(evidence)

    if option == "--output":
        code = main(_report_argv(evidence, link))
    else:
        code = main(pilot_argv(evidence, f"--pr-comment={link}"))

    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"error: {option} ") and captured.err.count("\n") == 1
    assert "is inside the evidence directory" in captured.err
    assert link.is_symlink()
    assert _tree(evidence) == held


@pytest.mark.parametrize("option", ["--output", "--pr-comment"])
def test_a_link_and_a_parent_step_put_no_file_in_the_evidence_even_for_a_while(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    option: str,
) -> None:
    """`tempfile` folds `out/..` away by its spelling, `resolve()` through the link: the
    temporary file goes where the check looked, not into the run that holds the link."""
    evidence = tmp_path / "evidence"
    if option == "--output":
        _bundle(evidence)
    else:
        (evidence / RUN).mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    _link(evidence / RUN / "out", tmp_path / "outside")
    target = evidence / RUN / "out" / ".." / "written.html"
    held = _tree(evidence)
    folders: list[str] = []
    mkstemp = tempfile.mkstemp

    def recorded(*args: Any, **options: Any) -> tuple[int, str]:
        folders.append(os.path.abspath(options["dir"]))
        return mkstemp(*args, **options)

    monkeypatch.setattr(tempfile, "mkstemp", recorded)

    if option == "--output":
        main(_report_argv(evidence, target))
        assert _tree(evidence) == held
    else:
        main(pilot_argv(evidence, f"{option}={target}"))
    capsys.readouterr()

    if sys.platform != "win32":  # Windows folds `..` before the link: refused, nothing written
        assert folders and (tmp_path / "written.html").is_file()
    for folder in folders:
        assert not Path(folder).is_relative_to(evidence)
        assert not Path(folder).is_relative_to(evidence.resolve())
    assert not any(path.name.startswith(".written.html.") for path in evidence.rglob("*"))
    assert not (evidence / RUN / "written.html").exists()


def test_a_report_beside_a_run_directory_given_as_the_path_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run directory copied anywhere is an address of its own: its parent is no evidence."""
    run = tmp_path / "downloads" / RUN
    _bundle(tmp_path / "evidence")
    shutil.copytree(tmp_path / "evidence" / RUN, run)
    held = _tree(run)
    output = run.parent / "report.html"

    assert main(_report_argv(run, output)) == 0

    assert capsys.readouterr().out.startswith(f"wrote {output}  run {RUN}  ")
    assert output.read_bytes() == _rendered(tmp_path / "evidence").encode("utf-8")
    assert _tree(run) == held


def test_a_report_replaces_a_file_whole(tmp_path: Path) -> None:
    root = _bundle(tmp_path / "evidence")
    output = tmp_path / "report.html"
    output.write_bytes(b"x" * 1_000_000)

    assert main(_report_argv(root, output)) == 0

    assert output.read_bytes() == _rendered(root).encode("utf-8")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["evidence", "report.html"]


def test_the_output_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["decision", "report", "evidence"])

    assert stopped.value.code == 2
    assert "--output" in capsys.readouterr().err
