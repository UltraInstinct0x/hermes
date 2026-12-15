import runpy
from pathlib import Path


def test_wake_eval_meets_precision_recall_and_restraint_bars():
    runner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "eval_wakes.py"))
    result = runner["evaluate"]()
    assert runner["passes"](result), result
    assert (result["correct_interventions"] + result["correct_silences"] +
            result["false_wakes"] + result["missed_interventions"]) == result["cases"]
