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

zcad-core calibration coupons on the page are recorded by zcad-core itself,
whose scripts/record-print-day.py completes the coupon trial and says what
the compensation profile becomes. This writes one answer document per
answered coupon in the form that script reads, into a folder beside the
answers file, and prints the command to run in the zcad-core checkout. A
coupon's answer is refused, with nothing written, if one of its two checks is
unanswered, its disposition is not "measured" or "fail", or it is "measured"
with neither a reading nor a tested tongue, or with a reading that is not a
positive number. A tongue left unanswered is recorded by zcad-core as skipped.
"""

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from zcad.print_day import REQUIRED_COUPON_CHECKS, core_evidence_root, read_trial

ANSWERS_KIND = "zcad-print-day-answers"
RESULT_SCHEMA_VERSION = "1.0"


class AnswersError(ValueError):
    """The answers cannot be recorded as they are."""


@dataclass
class Recorded:
    """What record_answers wrote, and what it left for later."""

    trials: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    coupon_files: list = field(default_factory=list)


def check_coupon(candidate_id, answer):
    """Why a coupon's answer cannot be handed to zcad-core, as a list."""
    problems = []
    if answer.get("candidate_id") != candidate_id:
        problems.append("its candidate_id does not match")
    if answer["disposition"] not in ("measured", "fail"):
        problems.append(
            f"disposition {answer['disposition']!r} is not measured or fail"
        )
    observations = answer.get("observations", {})
    for name in sorted(REQUIRED_COUPON_CHECKS):
        if not isinstance(observations.get(name, {}).get("passed"), bool):
            problems.append(f"check {name!r} is not answered")
    tested = []
    for name, entry in observations.items():
        passed = entry.get("passed")
        if name not in REQUIRED_COUPON_CHECKS and passed is not None:
            if not isinstance(passed, bool):
                problems.append(f"tongue {name!r} is not pass, fail or skipped")
            tested.append(name)
    readings = {
        name: entry.get("value_mm")
        for name, entry in answer.get("measurements", {}).items()
        if entry.get("value_mm") is not None
    }
    for name, value in readings.items():
        if not isinstance(value, int | float) or isinstance(value, bool) or value <= 0:
            problems.append(f"reading {name!r} is not a positive number")
    if answer["disposition"] == "measured" and not readings and not tested:
        problems.append("measured, but no reading was taken and no tongue tested")
    return [f"zcad-core/coupons/{candidate_id}: {problem}" for problem in problems]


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
    """Write each answered trial's result and each answered coupon's answer
    document (into ``core_answers``); return what was written."""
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
    coupons = []
    for candidate_id, answer in sorted(answers.get("coupons", {}).items()):
        if not answer.get("disposition"):
            skipped.append(f"zcad-core/coupons/{candidate_id}")
            continue
        found = check_coupon(candidate_id, answer)
        if found:
            problems.extend(found)
            continue
        coupons.append((candidate_id, answer))
    if coupons and core_answers is None:
        problems.append("coupon answers need a folder to write them to")
    if problems:
        raise AnswersError("\n".join(problems))

    done = Recorded(skipped=skipped)
    for candidate_id, answer in coupons:
        core_answers.mkdir(parents=True, exist_ok=True)
        path = core_answers / f"{candidate_id}.json"
        path.write_text(json.dumps(answer, indent=2) + "\n", encoding="utf-8")
        done.coupon_files.append(path)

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
        done.trials.append(trial_id)
    return done


def run_record_trial(arguments, *, repository_root):
    parser = argparse.ArgumentParser(prog="zcad record-trial", description=__doc__)
    parser.add_argument("answers", type=Path, help="JSON from Copy answers")
    parser.add_argument("--trials", type=Path, default=Path("trials"))
    parser.add_argument(
        "--core-answers",
        type=Path,
        help="Folder for the coupons' zcad-core answer documents "
        "(default: <answers>-zcad-core beside the answers file)",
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
    for path in done.coupon_files:
        print(f"Wrote zcad-core's answer for {path.stem}: {path}")
    for item in done.skipped:
        print(f"Skipped {item}: no outcome yet")
    if not done.trials and not done.coupon_files:
        print("Nothing had an outcome to record.")
    if done.coupon_files:
        core = core_evidence_root().parent
        print(
            "\nRecord the coupons in zcad-core (check the plan, then drop "
            "--dry-run):\n"
            f"  cd {core} && {sys.executable} scripts/record-print-day.py "
            f"{core_answers} --dry-run"
        )
