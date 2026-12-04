"""Record print-day answers into their trials.

Takes the JSON the print-day page's Copy answers button gives and, for each
trial in it with an outcome, writes trials/<id>/result.json (the printer,
slicer profile and commit the page was built from, which plates were
printed, every observation, the outcome and any notes) and replaces the
"Pending" line of the trial's Decision section with the outcome and date.
A decided trial is no longer open, so it leaves the next print-day page.

Refused, with nothing written for any trial: an answers file of another
kind, a trial that is not in trials/ or is already decided, an outcome the
trial does not allow, an observation the trial does not ask for, and one it
asks for left blank. A trial in the file with no outcome yet is skipped and
listed, so a half-filled print day can be recorded as far as it goes.

zcad-core's prints on the page are recorded by zcad-core itself, whose
scripts/record-print-day.py completes each trial and says what the
compensation profile becomes. This writes one answer document per answered
zcad-core print, in the form that script reads, into a folder beside the
answers file; runs that script on it with --dry-run, which writes nothing, to
show what zcad-core will record and what it will skip and why; and prints the
command that records them. A zcad-core answer of the wrong shape (a check
that is not pass, fail or skipped, a reading that is not a positive number, a
rung read as something other than a word or a full set of readings) is
refused, with nothing written; whether it is finished is zcad-core's to say.
"""

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from zcad.print_day import core_root, read_trial

ANSWERS_KIND = "zcad-print-day-answers"
RESULT_SCHEMA_VERSION = "1.0"


class AnswersError(ValueError):
    """The answers cannot be recorded as they are."""


@dataclass
class Recorded:
    """What record_answers wrote, and what it left for later."""

    trials: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    core_files: list = field(default_factory=list)


SNAP_READINGS = ("clicks_shut", "holds_shake", "lets_go", "whitened")


def positive(value):
    return isinstance(value, int | float) and not isinstance(value, bool) and value > 0


def check_core_answer(print_id, answer):
    """Why a zcad-core print's answer is not of the shape zcad-core's recorder
    reads, as a list (empty if it is)."""
    problems = []
    if not isinstance(answer.get("candidate_id"), str) or not answer["candidate_id"]:
        problems.append("it names no candidate_id")
    for name, entry in answer.get("observations", {}).items():
        if entry.get("passed") not in (True, False, None):
            problems.append(f"check {name!r} is not pass, fail or skipped")
    for name, entry in answer.get("measurements", {}).items():
        value = entry.get("value_mm")
        if value is not None and not positive(value):
            problems.append(f"reading {name!r} is not a positive number")
    for name, reading in ((answer.get("fit") or {}).get("readings") or {}).items():
        if isinstance(reading, str):
            continue
        if not isinstance(reading, dict) or not all(
            isinstance(reading.get(field), bool) for field in SNAP_READINGS
        ):
            problems.append(
                f"rung {name!r} is neither a word nor a full set of readings"
            )
        elif reading.get("pull_force_n") is not None and not positive(
            reading["pull_force_n"]
        ):
            problems.append(f"rung {name!r}'s pull force is not a positive number")
    return [f"{print_id}: {problem}" for problem in problems]


def check(trial_id, trial, answer):
    """Why a trial's answer cannot be recorded, as a list (empty if it can)."""
    problems = []
    if not trial["open"]:
        problems.append(f"already decided: {trial['decision']}")
    if answer["outcome"] not in trial["outcomes"]:
        allowed = ", ".join(trial["outcomes"])
        problems.append(f"outcome {answer['outcome']!r} is not one of {allowed}")
    given = answer.get("observations", {})
    for name in sorted(set(given) - set(trial["observations"])):
        problems.append(f"the trial does not ask for {name!r}")
    for name in trial["observations"]:
        if not str(given.get(name, "")).strip():
            problems.append(f"{name!r} is not answered")
    return [f"{trial_id}: {problem}" for problem in problems]


def decided(markdown, outcome, day):
    """trial.md with the Decision section's Pending line replaced."""
    lines = markdown.splitlines(keepends=True)
    in_decision = False
    for index, line in enumerate(lines):
        if line.startswith("## "):
            in_decision = line[3:].strip().lower() == "decision"
        elif in_decision and line.strip().lower().startswith("pending"):
            lines[index] = (
                f"Decided: {outcome} on {day}, at a print day; see result.json.\n"
            )
            return "".join(lines)
    raise AnswersError("trial.md has no Pending line under Decision")


def record_answers(
    answers, trials_root, *, repository_root, core_answers=None, now=None
):
    """Write each answered trial's result and each answered zcad-core print's
    answer document (into ``core_answers``); return what was written."""
    if answers.get("kind") != ANSWERS_KIND:
        raise AnswersError(f"not print-day answers (kind {answers.get('kind')!r})")
    now = now or datetime.now(UTC)
    plans, skipped, problems = [], [], []
    for trial_id, answer in sorted(answers.get("trials", {}).items()):
        folder = (repository_root / trial_id).resolve()
        if (
            folder.parent != trials_root.resolve()
            or not (folder / "trial.md").is_file()
        ):
            problems.append(f"{trial_id}: no such trial in {trials_root}")
            continue
        if not answer.get("outcome"):
            skipped.append(trial_id)
            continue
        trial = read_trial(folder)
        found = check(trial_id, trial, answer)
        if found:
            problems.extend(found)
            continue
        plans.append((trial_id, folder, trial, answer))
    core = []
    for print_id, answer in sorted(answers.get("zcad_core", {}).items()):
        if not answer.get("disposition"):
            skipped.append(print_id)
            continue
        found = check_core_answer(print_id, answer)
        if found:
            problems.extend(found)
            continue
        core.append((print_id, answer))
    if core and core_answers is None:
        problems.append("zcad-core answers need a folder to write them to")
    if problems:
        raise AnswersError("\n".join(problems))

    done = Recorded(skipped=skipped)
    for print_id, answer in core:
        core_answers.mkdir(parents=True, exist_ok=True)
        # By print, not candidate id: a coupon and a boat may share a folder name.
        name = print_id.removeprefix("zcad-core/").replace("/", "--")
        path = core_answers / f"{name}.json"
        path.write_text(json.dumps(answer, indent=2) + "\n", encoding="utf-8")
        done.core_files.append(path)

    for trial_id, folder, trial, answer in plans:
        result = {
            "schema_version": RESULT_SCHEMA_VERSION,
            "trial": trial_id,
            "title": trial["title"],
            "outcome": answer["outcome"],
            "observations": {
                name: answer["observations"][name].strip()
                for name in trial["observations"]
            },
            "notes": answer.get("notes", "").strip(),
            "printed": answer.get("printed", {}),
            "answered_at": answer.get("updated_at"),
            "recorded_at": now.isoformat(timespec="seconds"),
            "print_day": {
                "generated_at": answers.get("generated_at"),
                "source_commit": answers.get("source_commit"),
                "printer_profile_id": answers.get("printer_profile_id"),
                "slicer_profile_id": answers.get("slicer_profile_id"),
                "compensation": compensation_of(answers, trial_id),
            },
        }
        (folder / "result.json").write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf-8"
        )
        markdown = (folder / "trial.md").read_text(encoding="utf-8")
        (folder / "trial.md").write_text(
            decided(markdown, answer["outcome"], now.date().isoformat()),
            encoding="utf-8",
        )
        done.trials.append(trial_id)
    return done


def compensation_of(answers, trial_id):
    """The compensation profile a trial was printed with and the sizes it
    changed on that trial, from the page's answers; None when there was
    none, so a passed fit is never read as the uncompensated model's."""
    page = answers.get("compensation")
    if not page:
        return None
    return {
        "profile": page.get("profile"),
        "hole_mm": page.get("hole_mm"),
        "side_gap_mm": page.get("side_gap_mm"),
        "changes": (page.get("changes") or {}).get(trial_id),
    }


def plan_in_core(core, core_answers):
    """What zcad-core's recorder would do with the answer documents: its
    --dry-run plan, which writes nothing."""
    run = subprocess.run(
        [
            sys.executable,
            str(core / "scripts" / "record-print-day.py"),
            str(core_answers),
            "--evidence-root",
            str(core / "evidence"),
            "--dry-run",
        ],
        cwd=core,
        capture_output=True,
        text=True,
    )
    if run.returncode != 0:
        raise RuntimeError(f"zcad-core's record-print-day.py failed:\n{run.stderr}")
    return json.loads(run.stdout)


def run_record_trial(arguments, *, repository_root, plan=plan_in_core):
    parser = argparse.ArgumentParser(prog="zcad record-trial", description=__doc__)
    parser.add_argument("answers", type=Path, help="JSON from Copy answers")
    parser.add_argument("--trials", type=Path, default=Path("trials"))
    parser.add_argument(
        "--core-answers",
        type=Path,
        help="Folder for zcad-core's answer documents "
        "(default: <answers>-zcad-core beside the answers file)",
    )
    parser.add_argument(
        "--core",
        type=Path,
        help="The zcad-core checkout that records them "
        "(default: the one zcad_core is installed from)",
    )
    args = parser.parse_args(arguments)
    core_answers = (
        args.core_answers or args.answers.with_name(f"{args.answers.stem}-zcad-core")
    ).resolve()
    try:
        answers = json.loads(args.answers.read_text(encoding="utf-8"))
        done = record_answers(
            answers,
            args.trials,
            repository_root=Path(repository_root).resolve(),
            core_answers=core_answers,
        )
    except (OSError, json.JSONDecodeError, AnswersError) as error:
        print(f"Nothing recorded:\n{error}", file=sys.stderr)
        raise SystemExit(2) from None
    for trial_id in done.trials:
        print(f"Recorded {trial_id}")
    for path in done.core_files:
        print(f"Wrote zcad-core's answer: {path}")
    for item in done.skipped:
        print(f"Skipped {item}: no outcome yet")
    if not done.trials and not done.core_files:
        print("Nothing had an outcome to record.")
    if not done.core_files:
        return
    core = (args.core or core_root()).resolve()
    command = (
        f"cd {core} && {sys.executable} scripts/record-print-day.py {core_answers}"
    )
    try:
        steps = plan(core, core_answers)
    except (OSError, RuntimeError, json.JSONDecodeError) as error:
        print(f"\nCould not ask zcad-core for its plan: {error}")
        print(f"See it with:\n  {command} --dry-run")
        return
    print("\nzcad-core's plan for them (nothing written yet):")
    for step in steps:
        print(f"  {step['print']} ({step['kind']}): {step['action']}")
    print(f"\nRecord them in zcad-core:\n  {command}")
