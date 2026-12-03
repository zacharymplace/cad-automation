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
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from zcad.print_day import read_trial

ANSWERS_KIND = "zcad-print-day-answers"
RESULT_SCHEMA_VERSION = "1.0"


class AnswersError(ValueError):
    """The answers cannot be recorded as they are."""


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


def record_answers(answers, trials_root, *, repository_root, now=None):
    """Write each answered trial's result; return (recorded, skipped) ids."""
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
    if problems:
        raise AnswersError("\n".join(problems))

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
    return [plan[0] for plan in plans], skipped


def run_record_trial(arguments, *, repository_root):
    parser = argparse.ArgumentParser(prog="zcad record-trial", description=__doc__)
    parser.add_argument("answers", type=Path, help="JSON from Copy answers")
    parser.add_argument("--trials", type=Path, default=Path("trials"))
    args = parser.parse_args(arguments)
    try:
        answers = json.loads(args.answers.read_text(encoding="utf-8"))
        recorded, skipped = record_answers(
            answers, args.trials, repository_root=Path(repository_root).resolve()
        )
    except (OSError, json.JSONDecodeError, AnswersError) as error:
        print(f"Nothing recorded:\n{error}", file=sys.stderr)
        raise SystemExit(2) from None
    for trial_id in recorded:
        print(f"Recorded {trial_id}")
    for trial_id in skipped:
        print(f"Skipped {trial_id}: no outcome yet")
    if not recorded:
        print("No trial had an outcome to record.")
