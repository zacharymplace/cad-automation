"""Tests for recording print-day answers into trials."""

import json
from datetime import UTC, datetime

import pytest

from zcad.print_day import read_trial
from zcad.record_trial import AnswersError, record_answers

TRIAL = """# Drip Tray Physical Fit Trial 001

## Required observations

- material
- basin-to-grid fit

## Decision

Pending physical test.

Allowed outcomes:

- accept
- revise
- reject

## Boundary

No production-readiness claim is permitted from this trial.
"""
NOW = datetime(2026, 12, 5, 18, 30, tzinfo=UTC)


def trials(tmp_path, *names):
    for name in names:
        folder = tmp_path / "trials" / name
        folder.mkdir(parents=True)
        (folder / "trial.md").write_text(TRIAL)
    return tmp_path / "trials"


def answers(**trials_):
    return {
        "kind": "zcad-print-day-answers",
        "generated_at": "2026-12-03T21:30:00+00:00",
        "source_commit": "abc1234",
        "printer_profile_id": "bambu-lab-a1-mini",
        "slicer_profile_id": "bambu-studio-a1-mini-petg-catalog",
        "trials": trials_,
    }


def answer(outcome="revise", **observations):
    return {
        "printed": {"basin": True, "grid": True},
        "observations": {
            "material": "PETG",
            "basin-to-grid fit": "rocks 1 mm",
            **observations,
        },
        "outcome": outcome,
        "notes": " grid corners lift ",
        "updated_at": "2026-12-05T18:00:00Z",
    }


def record(tmp_path, data):
    return record_answers(data, tmp_path / "trials", repository_root=tmp_path, now=NOW)


def test_an_answered_trial_gets_a_result_and_leaves_print_day(tmp_path):
    trials(tmp_path, "tray-001")

    recorded, skipped = record(tmp_path, answers(**{"trials/tray-001": answer()}))

    assert recorded == ["trials/tray-001"] and skipped == []
    folder = tmp_path / "trials/tray-001"
    result = json.loads((folder / "result.json").read_text())
    assert result["outcome"] == "revise"
    assert result["observations"] == {
        "material": "PETG",
        "basin-to-grid fit": "rocks 1 mm",
    }
    assert result["notes"] == "grid corners lift"
    assert result["recorded_at"] == "2026-12-05T18:30:00+00:00"
    assert result["print_day"]["source_commit"] == "abc1234"
    trial = read_trial(folder)
    assert trial["open"] is False
    assert (
        trial["decision"]
        == "Decided: revise on 2026-12-05, at a print day; see result.json."
    )
    assert trial["outcomes"] == ["accept", "revise", "reject"]


def test_a_trial_without_an_outcome_is_skipped(tmp_path):
    trials(tmp_path, "tray-001", "caddy-001")
    unfinished = {**answer(), "outcome": None}

    recorded, skipped = record(
        tmp_path,
        answers(**{"trials/tray-001": answer(), "trials/caddy-001": unfinished}),
    )

    assert recorded == ["trials/tray-001"] and skipped == ["trials/caddy-001"]
    assert read_trial(tmp_path / "trials/caddy-001")["open"] is True


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (answer(outcome="ship it"), "is not one of accept, revise, reject"),
        (answer(colour="red"), "does not ask for 'colour'"),
        (answer(material=" "), "'material' is not answered"),
    ],
)
def test_a_bad_answer_records_nothing_for_any_trial(tmp_path, bad, message):
    trials(tmp_path, "tray-001", "caddy-001")

    with pytest.raises(AnswersError, match=message):
        record(
            tmp_path, answers(**{"trials/tray-001": answer(), "trials/caddy-001": bad})
        )

    assert not (tmp_path / "trials/tray-001/result.json").exists()
    assert read_trial(tmp_path / "trials/tray-001")["open"] is True


def test_a_decided_trial_is_not_recorded_twice(tmp_path):
    trials(tmp_path, "tray-001")
    data = answers(**{"trials/tray-001": answer()})
    record(tmp_path, data)

    with pytest.raises(AnswersError, match="already decided"):
        record(tmp_path, data)


def test_unknown_trials_and_other_files_are_refused(tmp_path):
    trials(tmp_path, "tray-001")

    with pytest.raises(AnswersError, match="no such trial"):
        record(tmp_path, answers(**{"trials/../evidence": answer()}))
    with pytest.raises(AnswersError, match="not print-day answers"):
        record(tmp_path, {"kind": "something-else", "trials": {}})
