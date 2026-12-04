"""Tests for recording print-day answers into trials."""

import json
from datetime import UTC, datetime

import pytest

from zcad.print_day import read_trial
from zcad.record_trial import AnswersError, record_answers, run_record_trial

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
    return record_answers(
        data,
        tmp_path / "trials",
        repository_root=tmp_path,
        core_answers=tmp_path / "answers-zcad-core",
        now=NOW,
    )


def test_an_answered_trial_gets_a_result_and_leaves_print_day(tmp_path):
    trials(tmp_path, "tray-001")

    done = record(tmp_path, answers(**{"trials/tray-001": answer()}))

    assert done.trials == ["trials/tray-001"] and done.skipped == []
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

    done = record(
        tmp_path,
        answers(**{"trials/tray-001": answer(), "trials/caddy-001": unfinished}),
    )

    assert done.trials == ["trials/tray-001"] and done.skipped == ["trials/caddy-001"]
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


def core_answer(disposition="measured", passed=True, value=4.42, fit=None):
    return {
        "candidate_id": "a1-mini-petg-01",
        "observations": {
            "printed_cleanly": {"passed": passed, "notes": ""},
            "tongue_1_percent": {"passed": None, "notes": ""},
        },
        "measurements": {
            "insert_pocket_1_diameter_mm": {"nominal_mm": 4.6, "value_mm": value},
            "screw_hole_1_diameter_mm": {"nominal_mm": 3.4, "value_mm": None},
        },
        "fit": fit,
        "disposition": disposition,
        "operator_notes": "",
    }


COUPON = "zcad-core/coupons/a1-mini-petg-01"


def test_a_zcad_core_answer_is_written_for_zcad_core_to_record(tmp_path):
    trials(tmp_path, "tray-001")
    boat = {**core_answer(), "candidate_id": "a1-mini-petg-01"}
    data = {
        **answers(**{"trials/tray-001": answer()}),
        "zcad_core": {COUPON: core_answer(), "zcad-core/boats/a1-mini-petg-01": boat},
    }

    done = record(tmp_path, data)

    # A coupon and a boat may share a folder name; each keeps its own file.
    assert [path.name for path in done.core_files] == [
        "boats--a1-mini-petg-01.json",
        "coupons--a1-mini-petg-01.json",
    ]
    assert json.loads(done.core_files[1].read_text()) == core_answer()
    assert done.trials == ["trials/tray-001"]


def test_a_zcad_core_answer_without_a_disposition_is_skipped(tmp_path):
    trials(tmp_path)
    data = {**answers(), "zcad_core": {COUPON: core_answer(disposition="")}}

    done = record(tmp_path, data)

    assert done.core_files == [] and done.skipped == [COUPON]


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (core_answer(passed="yes"), "check 'printed_cleanly' is not pass, fail or"),
        (core_answer(value=-1), "is not a positive number"),
        ({**core_answer(), "candidate_id": ""}, "names no candidate_id"),
        (
            core_answer(fit={"readings": {"detent_0_30": {"clicks_shut": True}}}),
            "neither a word nor a full set of readings",
        ),
    ],
)
def test_a_badly_shaped_zcad_core_answer_records_nothing(tmp_path, bad, message):
    trials(tmp_path, "tray-001")
    data = {**answers(**{"trials/tray-001": answer()}), "zcad_core": {COUPON: bad}}

    with pytest.raises(AnswersError, match=message):
        record(tmp_path, data)

    assert not (tmp_path / "answers-zcad-core").exists()
    assert read_trial(tmp_path / "trials/tray-001")["open"] is True


def test_rungs_read_as_a_word_or_a_full_set_of_readings_are_handed_on(tmp_path):
    trials(tmp_path)
    snap = dict.fromkeys(("clicks_shut", "holds_shake", "lets_go", "whitened"), True)
    fit = {"readings": {"in_layer_0_05": "slides", "detent_0_30": snap}}
    data = {**answers(), "zcad_core": {COUPON: core_answer(fit=fit)}}

    (path,) = record(tmp_path, data).core_files

    assert json.loads(path.read_text())["fit"] == fit


def test_record_trial_shows_zcad_cores_plan_before_anything_is_recorded(
    tmp_path, capsys
):
    trials(tmp_path)
    data = {**answers(), "zcad_core": {COUPON: core_answer()}}
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(data))
    asked = []

    def plan(core, folder):
        asked.append((core, folder))
        return [{"print": "a1-mini-petg-01", "kind": "coupon", "action": "record"}]

    run_record_trial(
        [str(path), "--trials", str(tmp_path / "trials"), "--core", str(tmp_path)],
        repository_root=tmp_path,
        plan=plan,
    )

    printed = capsys.readouterr().out
    assert asked == [(tmp_path.resolve(), tmp_path.resolve() / "answers-zcad-core")]
    assert "a1-mini-petg-01 (coupon): record" in printed
    assert "scripts/record-print-day.py" in printed and "--dry-run" not in printed


def test_a_result_records_the_compensation_its_trial_was_printed_with(tmp_path):
    trials(tmp_path, "tray-001")
    profile = {"profile_id": "bambu-lab-a1-mini-petg", "version": 1}
    changes = [{"parameter": "mounting_hole_diameter", "from": 3.2, "to": 3.4}]
    data = answers(**{"trials/tray-001": answer()})
    data["compensation"] = {
        "profile": profile,
        "hole_mm": 0.2,
        "side_gap_mm": 0.0,
        "changes": {"trials/tray-001": changes},
    }

    record(tmp_path, data)

    result = json.loads((tmp_path / "trials/tray-001/result.json").read_text())
    assert result["print_day"]["compensation"] == {
        "profile": profile,
        "hole_mm": 0.2,
        "side_gap_mm": 0.0,
        "changes": changes,
    }


def test_a_result_printed_without_compensation_says_so(tmp_path):
    trials(tmp_path, "tray-001")

    record(tmp_path, answers(**{"trials/tray-001": answer()}))

    result = json.loads((tmp_path / "trials/tray-001/result.json").read_text())
    assert result["print_day"]["compensation"] is None
