"""`decision verify --html-report`: the gate writes the report of its own run (ADR 0013, E7).

Durable spec: docs/specs/run-report.md. The report the gate writes is the one `decision report`
renders of the run's bundle, byte for byte; it is written only for a run that reached a verdict,
whatever the verdict, and only after the bundle was read back. A path it cannot take is refused
before the run, and a report that cannot be rendered or written turns the run into one without a
verdict.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from auto_bi.cli import main
from auto_bi.decision import use_cases
from auto_bi.decision.impact import ImpactReport
from auto_bi.decision.use_cases import VerifyRequest
from auto_bi.evidence.store import FilesystemArtifactStore
from auto_bi.verification import pull_request, run_report
from auto_bi.verification.pull_request import render_pull_request_failure
from auto_bi.verification.release_gate import GateReport
from tests.test_decision_cli import _verify_argv
from tests.test_decision_verify import Case
from tests.test_evidence_signing import _key_files
from tests.test_pull_request_comment import SOURCE, _link, pilot_argv
from tests.test_unreadable_run_inputs import ROWS

PREFIX = "error: cannot read the run's evidence back for --html-report: "
SUMMARY = "reports/summary.md"


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _rendered(evidence: Path, run_id: str, output: Path, *extra: str) -> bytes:
    """The report `decision report` writes of *run_id*: the bytes the gate's must equal."""
    argv = ["decision", "report", str(evidence), "--run", run_id, "--output", str(output)]
    assert main([*argv, *extra]) == 0
    return output.read_bytes()


def _ran(capsys: pytest.CaptureFixture[str]) -> GateReport:
    return GateReport.model_validate_json(capsys.readouterr().out)


# --- the report of the run ------------------------------------------------------------------


def test_the_gate_writes_the_report_decision_report_renders_of_its_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The chart-impact pilot blocks: the report is written all the same, exit 4."""
    out = tmp_path / "out"
    out.mkdir()
    evidence = tmp_path / "evidence"

    assert main(pilot_argv(evidence, "--json", f"--html-report={out / 'run.html'}")) == 4

    report = _ran(capsys)
    assert report.verdict.value == "block"
    assert sorted(path.name for path in out.iterdir()) == ["run.html"]
    written = (out / "run.html").read_bytes()
    assert written == _rendered(evidence, report.run_id, tmp_path / "rendered.html")
    assert f"{report.run_id}".encode() in written
    assert main(["decision", "evidence", str(evidence)]) == 0


def test_a_signed_run_writes_the_report_its_public_key_admits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    private, public, _ = _key_files(tmp_path, "gate")
    evidence = tmp_path / "evidence"
    argv = pilot_argv(
        evidence, f"--signing-key={private}", "--json", f"--html-report={tmp_path / 'run.html'}"
    )

    assert main(argv) == 4

    report = _ran(capsys)
    written = (tmp_path / "run.html").read_bytes()
    rendered = _rendered(
        evidence, report.run_id, tmp_path / "rendered.html", f"--trust-key={public}"
    )
    assert written == rendered
    assert b"verified against a trust key given to the check" in written


@pytest.mark.parametrize(("verdict", "code"), [("pass_with_advisory", 0), ("needs_review", 3)])
def test_a_run_of_any_verdict_gets_its_report_and_exits_by_the_verdict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], verdict: str, code: int
) -> None:
    case = Case(tmp_path / "case").with_candidate().with_asset()
    if verdict == "pass_with_advisory":
        case.with_results(ROWS)
    output = tmp_path / "run.html"

    assert main(_verify_argv(case, "--json", f"--html-report={output}")) == code

    report = _ran(capsys)
    assert report.verdict.value == verdict
    evidence = case.root / "evidence"
    assert output.read_bytes() == _rendered(evidence, report.run_id, tmp_path / "rendered.html")


@pytest.mark.parametrize("given", ["as it is", "relative", "through a link"])
def test_the_report_is_the_one_of_this_run_in_a_root_of_several(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    given: str,
) -> None:
    """The run is the one the gate reported, not the one a root of a single run would name."""
    root = tmp_path / "evidence"
    case = Case(tmp_path / "case").with_candidate().with_asset()
    assert main(_verify_argv(case, "--json", f"--evidence={root}")) == 3
    first = _ran(capsys)
    evidence = str(root)
    if given == "relative":
        monkeypatch.chdir(tmp_path)
        evidence = "evidence"
    if given == "through a link":
        _link(tmp_path / "link", root)
        evidence = str(tmp_path / "link")
    page = tmp_path / "run.html"

    assert main(pilot_argv(Path(evidence), "--json", f"--html-report={page}")) == 4

    second = _ran(capsys)
    assert second.run_id != first.run_id
    assert sorted(path.name for path in root.iterdir()) == sorted([first.run_id, second.run_id])
    assert page.read_bytes() == _rendered(root, second.run_id, tmp_path / "rendered.html")


@pytest.mark.parametrize("json_flag", [["--json"], []], ids=["json", "text"])
def test_the_option_changes_no_character_of_standard_output_and_no_byte_of_the_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], json_flag: list[str]
) -> None:
    runs = {}
    for name, extra in (
        ("plain", []),
        ("reported", [f"--html-report={tmp_path / 'r.html'}"]),
        ("both", [f"--html-report={tmp_path / 'b.html'}", f"--pr-comment={tmp_path / 'b.md'}"]),
    ):
        assert main(pilot_argv(tmp_path / name, *json_flag, *extra)) == 4
        captured = capsys.readouterr()
        runs[name] = (captured.out, captured.err, _tree(tmp_path / name))

    assert runs["plain"] == runs["reported"] == runs["both"]
    assert runs["plain"][1] == ""
    if json_flag:
        json.loads(runs["plain"][0])
    else:
        assert "wrote" not in runs["plain"][0]
    assert (tmp_path / "r.html").read_bytes() == (tmp_path / "b.html").read_bytes()
    assert (tmp_path / "b.md").is_file()


# --- a path the report cannot take ----------------------------------------------------------


@pytest.mark.parametrize(
    ("where", "said"),
    [
        ("a directory", "is a directory"),
        ("no directory", "there is no directory"),
        ("in the evidence", "is inside the evidence directory, and the report is no evidence"),
        ("deep in the evidence", "is inside the evidence directory, and the report is no"),
        ("the evidence", "is inside the evidence directory, and the report is no evidence"),
        ("the evidence in another case", "is inside the evidence directory, and the report is no"),
        ("through a link", "is inside the evidence directory, and the report is no evidence"),
    ],
)
def test_a_report_path_the_report_cannot_take_is_refused_before_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], where: str, said: str
) -> None:
    evidence = tmp_path / "evidence"
    if where in (
        "in the evidence",
        "deep in the evidence",
        "the evidence in another case",
        "through a link",
    ):
        (evidence / "run").mkdir(parents=True)
    if where == "through a link":
        _link(tmp_path / "link", evidence / "run")
    target = {
        "a directory": tmp_path,
        "no directory": tmp_path / "missing" / "run.html",
        "in the evidence": evidence / "run.html",
        "deep in the evidence": evidence / "run" / "run.html",
        "the evidence": evidence,
        "the evidence in another case": tmp_path / "EVIDENCE" / "run" / "run.html",
        "through a link": tmp_path / "link" / "run.html",
    }[where]
    if where == "the evidence in another case" and not (tmp_path / "EVIDENCE").is_dir():
        said = "there is no directory"  # a filesystem that keeps case: no such directory
    held = _tree(evidence) if evidence.exists() else None
    comment = tmp_path / "comment.md"

    assert main(pilot_argv(evidence, f"--pr-comment={comment}", f"--html-report={target}")) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: --html-report ") and captured.err.count("\n") == 1
    assert said in captured.err
    assert (_tree(evidence) if evidence.exists() else None) == held
    assert not comment.exists()


def test_an_empty_report_path_is_refused_before_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--html-report="$REPORT"` with the variable unset asks for a report nowhere."""
    evidence, comment = tmp_path / "evidence", tmp_path / "comment.md"

    assert main(pilot_argv(evidence, f"--pr-comment={comment}", "--html-report=")) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "error: --html-report names no file\n"
    assert not evidence.exists() and not comment.exists()


def _file_link(link: Path, target: Path) -> None:
    """A symbolic link to the file *target*; skips where the account may not make one."""
    try:
        link.symlink_to(target)
    except OSError as exc:
        if sys.platform == "win32" and exc.winerror == 1314:
            pytest.skip("Windows symbolic-link privilege is unavailable")
        raise


ONE_FILE = [
    "the same path",
    "another spelling",
    "another case",
    "through a link to its directory",
    "a link that leads to the comment",
    "a directory in another case",
    # Where the filesystem keeps case only the link's own name meets the comment's.
    "a link elsewhere named as the comment in another case",
    # Win32 drops trailing dots and spaces; neither file is there yet.
    "a trailing dot",
    "a trailing space",
]


@pytest.mark.parametrize("spelling", ONE_FILE)
def test_a_report_path_that_names_the_comment_file_is_refused_before_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], spelling: str
) -> None:
    folder = tmp_path / "out"
    (folder / "sub").mkdir(parents=True)
    comment = folder / "comment.md"
    said = "names the file --pr-comment names, and one would replace the other"
    if spelling == "through a link to its directory":
        _link(tmp_path / "link", folder)
    if spelling == "a link that leads to the comment":
        _file_link(folder / "run.html", comment)
    if spelling == "a link elsewhere named as the comment in another case":
        _file_link(folder / "run.html", tmp_path / "elsewhere.html")
        comment = folder / "RUN.html"
    target = {
        "the same path": str(comment),
        "another spelling": str(folder / "sub" / ".." / "comment.md"),
        "another case": str(folder / "COMMENT.md"),
        "through a link to its directory": str(tmp_path / "link" / "comment.md"),
        "a link that leads to the comment": str(folder / "run.html"),
        "a directory in another case": str(tmp_path / "OUT" / "comment.md"),
        "a link elsewhere named as the comment in another case": str(folder / "run.html"),
        "a trailing dot": str(folder / "comment.md."),
        "a trailing space": str(folder / "comment.md "),
    }[spelling]
    if spelling == "a directory in another case" and not (tmp_path / "OUT").is_dir():
        said = "there is no directory"  # a filesystem that keeps case: no such directory
    evidence = tmp_path / "evidence"

    assert main(pilot_argv(evidence, f"--pr-comment={comment}", f"--html-report={target}")) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: --html-report ") and captured.err.count("\n") == 1
    assert said in captured.err
    assert not evidence.exists()
    assert not comment.exists()


@pytest.mark.parametrize("fault", ["resolve", "file_identity"])
def test_a_comparison_the_filesystem_cannot_answer_refuses_the_report_before_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Both paths passed their own checks; the comparison of the two is what fails."""
    from auto_bi import cli, filesystem

    checked: list[str] = []
    check = cli._check_output_target

    def check_then_count(option: str, value: str, evidence: str, noun: str) -> None:
        check(option, value, evidence, noun)
        checked.append(option)

    monkeypatch.setattr(cli, "_check_output_target", check_then_count)
    if fault == "resolve":
        resolve = Path.resolve

        def failing_resolve(self: Path, strict: bool = False) -> Path:
            if len(checked) == 2:
                raise RuntimeError("Symlink loop from 'out'")
            return resolve(self, strict)

        monkeypatch.setattr(Path, "resolve", failing_resolve)
    else:
        identity = filesystem.file_identity

        def failing_identity(path: Path) -> object:
            if len(checked) == 2:
                raise OSError(5, "Input/output error")
            return identity(path)

        monkeypatch.setattr(filesystem, "file_identity", failing_identity)
    # One name in two directories: only `file_identity` can tell them apart.
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    evidence, comment = tmp_path / "evidence", tmp_path / "a" / "out.md"

    argv = pilot_argv(
        evidence, f"--pr-comment={comment}", f"--html-report={tmp_path / 'b' / 'out.md'}"
    )
    assert main(argv) == 2

    captured = capsys.readouterr()
    assert checked == ["--pr-comment", "--html-report"]
    assert captured.out == ""
    assert captured.err.startswith("error: cannot write --html-report ")
    assert captured.err.count("\n") == 1
    assert ("Symlink loop" if fault == "resolve" else "Input/output error") in captured.err
    assert not evidence.exists() and not comment.exists()


def test_two_files_in_one_directory_are_two_outputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    comment, page = tmp_path / "comment.md", tmp_path / "comment.html"

    assert (
        main(pilot_argv(tmp_path / "evidence", f"--pr-comment={comment}", f"--html-report={page}"))
        == 4
    )

    assert comment.read_bytes().startswith(b"### Auto_BI release gate: block\n")
    assert page.read_bytes().startswith(b"<!DOCTYPE html>\n")


# --- a run that stops, a bundle that cannot be read back --------------------------------------


@pytest.mark.parametrize("stop", ["a base that is not there", "a key that is no key"])
def test_a_run_that_stops_before_a_verdict_writes_no_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], stop: str
) -> None:
    comment, page = tmp_path / "comment.md", tmp_path / "run.html"
    page.write_bytes(b"the report of yesterday\n")
    argv = pilot_argv(tmp_path / "evidence", f"--pr-comment={comment}", f"--html-report={page}")
    if stop == "a base that is not there":
        argv[argv.index(f"--base={SOURCE / 'base'}")] = f"--base={tmp_path / 'missing'}"
    else:
        (tmp_path / "key.pem").write_bytes(b"no key\n")
        argv.append(f"--signing-key={tmp_path / 'key.pem'}")

    assert main(argv) == 2

    err = capsys.readouterr().err
    assert err.startswith("error: ") and err.count("\n") == 1
    reason = err.removeprefix("error: ").rstrip("\n")
    assert comment.read_bytes().decode("utf-8") == render_pull_request_failure(reason)
    assert page.read_bytes() == b"the report of yesterday\n"


def _seal_then(monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    """After the run sealed its bundle, make the report of it fail the way *change* names."""
    sealed = use_cases.verify

    def verify_then_change(request: VerifyRequest) -> GateReport:
        report = sealed(request)
        if change == "a payload changed before the check":
            path = Path(request.evidence_dir) / report.run_id / SUMMARY
            path.write_bytes(path.read_bytes() + b" ")
        if change == "another digest":
            return report.model_copy(update={"evidence_digest": "sha256:" + "0" * 64})
        return report

    monkeypatch.setattr(use_cases, "verify", verify_then_change)
    if change == "a payload changed after the check":
        reading = {"now": False}
        read_payloads, get = run_report.read_payloads, FilesystemArtifactStore.get

        def read_after_the_check(*args: object) -> object:
            reading["now"] = True
            return read_payloads(*args)  # type: ignore[arg-type]

        def changing(self: FilesystemArtifactStore, run_id: str, path: str) -> bytes:
            payload = get(self, run_id, path)
            return payload + b" " if reading["now"] and path == SUMMARY else payload

        monkeypatch.setattr(run_report, "read_payloads", read_after_the_check)
        monkeypatch.setattr(FilesystemArtifactStore, "get", changing)
    if change == "the renderer refuses":

        def refuse(*args: object) -> str:
            raise ValueError("the renderer refuses")

        monkeypatch.setattr(run_report, "render_run_report", refuse)


CHANGES = [
    ("a payload changed before the check", "does not pass decision evidence"),
    ("a payload changed after the check", "the bundle changed after it was checked"),
    ("the renderer refuses", "the renderer refuses"),
]


@pytest.mark.parametrize("commented", [True, False], ids=["comment", "no comment"])
@pytest.mark.parametrize(("change", "said"), CHANGES)
def test_a_report_that_cannot_be_rendered_ends_the_run_without_a_verdict(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    said: str,
    commented: bool,
) -> None:
    _seal_then(monkeypatch, change)
    comment, page = tmp_path / "comment.md", tmp_path / "run.html"
    page.write_bytes(b"the report of yesterday\n")
    extra = [f"--pr-comment={comment}"] if commented else []
    replace = os.replace
    moved: list[str] = []

    def recording(source: str, target: str) -> None:
        moved.append(Path(target).name)
        replace(source, target)

    monkeypatch.setattr(os, "replace", recording)

    assert main(pilot_argv(tmp_path / "evidence", *extra, f"--html-report={page}")) == 2

    # Both texts are rendered before either is written: the verdict's comment never lands.
    written = [name for name in moved if name in ("comment.md", "run.html")]
    assert written == (["comment.md"] if commented else [])
    captured = capsys.readouterr()
    assert "verdict: block" in captured.out
    assert captured.err.startswith(PREFIX) and captured.err.count("\n") == 1
    assert said in captured.err
    reason = captured.err.removeprefix("error: ").rstrip("\n")
    if commented:
        assert comment.read_bytes().decode("utf-8") == render_pull_request_failure(reason)
    else:
        assert not comment.exists()
    assert page.read_bytes() == b"the report of yesterday\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(
        ["evidence", "run.html", *(["comment.md"] if commented else [])]
    )


@pytest.mark.parametrize("commented", [True, False], ids=["comment", "no comment"])
def test_a_report_read_under_another_digest_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    commented: bool,
) -> None:
    """The bundle is read back under the digest the run reported, as the comment reads it;
    the comment is read first, so with one its error is the one said."""
    _seal_then(monkeypatch, "another digest")
    comment, page = tmp_path / "comment.md", tmp_path / "run.html"
    extra = [f"--pr-comment={comment}"] if commented else []

    assert main(pilot_argv(tmp_path / "evidence", *extra, f"--html-report={page}")) == 2

    err = capsys.readouterr().err
    option = "--pr-comment" if commented else "--html-report"
    assert err.startswith(f"error: cannot read the run's evidence back for {option}: ")
    assert err.count("\n") == 1
    assert "evidence.digest_unexpected" in err
    reason = err.removeprefix("error: ").rstrip("\n")
    if commented:
        assert comment.read_bytes().decode("utf-8") == render_pull_request_failure(reason)
    else:
        assert not comment.exists()
    assert not page.exists()


def test_a_comment_that_cannot_be_rendered_leaves_the_report_unwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class CutShort:
        @staticmethod
        def model_validate_json(payload: bytes) -> ImpactReport:
            return ImpactReport.model_validate_json(payload[:-1])

    monkeypatch.setattr(pull_request, "ImpactReport", CutShort)
    comment, page = tmp_path / "comment.md", tmp_path / "run.html"

    assert (
        main(pilot_argv(tmp_path / "evidence", f"--pr-comment={comment}", f"--html-report={page}"))
        == 2
    )

    err = capsys.readouterr().err
    assert err.startswith("error: cannot read the run's evidence back for --pr-comment: ")
    assert err.count("\n") == 1
    reason = err.removeprefix("error: ").rstrip("\n")
    assert comment.read_bytes().decode("utf-8") == render_pull_request_failure(reason)
    assert not page.exists()


# --- a write the filesystem refuses ---------------------------------------------------------


def _refusing(monkeypatch: pytest.MonkeyPatch, *refused: str) -> list[str]:
    """Make the filesystem refuse to move a file onto each name of *refused*; the moves onto
    `run.html` and `comment.md` asked for, in order, are recorded in the list returned."""
    replace = os.replace
    asked: list[str] = []

    def refuse(source: str, target: str) -> None:
        if Path(target).name in ("run.html", "comment.md"):
            asked.append(Path(target).name)
        if Path(target).name in refused:
            raise OSError(28, "No space left on device")
        replace(source, target)

    monkeypatch.setattr(os, "replace", refuse)
    return asked


def test_a_refused_report_turns_the_comment_into_one_without_a_verdict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report is written first: exit 2 and the comment say the same thing."""
    asked = _refusing(monkeypatch, "run.html")
    comment, page = tmp_path / "comment.md", tmp_path / "run.html"

    assert (
        main(pilot_argv(tmp_path / "evidence", f"--pr-comment={comment}", f"--html-report={page}"))
        == 2
    )

    captured = capsys.readouterr()
    assert "verdict: block" in captured.out
    assert captured.err.startswith(f"error: cannot write --html-report {page}: ")
    assert "No space left on device" in captured.err and captured.err.count("\n") == 1
    reason = captured.err.removeprefix("error: ").rstrip("\n")
    assert comment.read_bytes().decode("utf-8") == render_pull_request_failure(reason)
    assert asked == ["run.html", "comment.md"]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["comment.md", "evidence"]


@pytest.mark.parametrize("yesterday", [False, True])
def test_a_refused_comment_after_the_report_ends_with_exit_two_and_the_report_written(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    yesterday: bool,
) -> None:
    """No new comment is written: a comment of yesterday keeps its bytes."""
    comment, page = tmp_path / "comment.md", tmp_path / "run.html"
    if yesterday:
        comment.write_bytes(b"previous verdict: pass\n")
    asked = _refusing(monkeypatch, "comment.md")

    assert (
        main(pilot_argv(tmp_path / "evidence", f"--pr-comment={comment}", f"--html-report={page}"))
        == 2
    )

    captured = capsys.readouterr()
    assert "verdict: block" in captured.out
    assert captured.err.startswith(f"error: cannot write --pr-comment {comment}: ")
    assert "No space left on device" in captured.err and captured.err.count("\n") == 1
    assert asked == ["run.html", "comment.md"]
    assert page.read_bytes().startswith(b"<!DOCTYPE html>\n")
    left = ["comment.md", "evidence", "run.html"] if yesterday else ["evidence", "run.html"]
    assert sorted(path.name for path in tmp_path.iterdir()) == left
    if yesterday:
        assert comment.read_bytes() == b"previous verdict: pass\n"


@pytest.mark.parametrize("first", ["not rendered", "not written"])
def test_a_comment_refused_after_a_report_that_failed_is_a_second_error_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    if first == "not rendered":
        _seal_then(monkeypatch, "the renderer refuses")
        _refusing(monkeypatch, "comment.md")
    else:
        _refusing(monkeypatch, "run.html", "comment.md")
    comment, page = tmp_path / "comment.md", tmp_path / "run.html"
    page.write_bytes(b"the report of yesterday\n")

    assert (
        main(pilot_argv(tmp_path / "evidence", f"--pr-comment={comment}", f"--html-report={page}"))
        == 2
    )

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 2
    if first == "not rendered":
        assert lines[0] == PREFIX + "the renderer refuses"
    else:
        assert lines[0].startswith(f"error: cannot write --html-report {page}: ")
    assert lines[1].startswith(f"error: cannot write --pr-comment {comment}: ")
    assert page.read_bytes() == b"the report of yesterday\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["evidence", "run.html"]


def test_a_refused_report_leaves_the_file_it_would_replace_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _refusing(monkeypatch, "run.html")
    page = tmp_path / "run.html"
    page.write_bytes(b"the report of yesterday\n")

    assert main(pilot_argv(tmp_path / "evidence", f"--html-report={page}")) == 2

    assert capsys.readouterr().err.startswith("error: cannot write --html-report ")
    assert page.read_bytes() == b"the report of yesterday\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["evidence", "run.html"]
