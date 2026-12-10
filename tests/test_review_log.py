"""The step-1 review log: lines go into the table, and the count says when the stop number is hit."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("review_log", ROOT / "scripts" / "review_log.py")
review_log = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review_log)


def test_a_line_round_trips_with_a_pipe_in_the_note(tmp_path):
    log = tmp_path / "log.md"
    log.write_text("# Review log\n\nIntro.\n\n" + review_log.HEADER, encoding="utf-8")
    review_log.add(log, "https://github.com/pallets/flask/pull/5918", True, False, "caller in a | b\nnext")
    [row] = review_log.rows(log)
    assert row[1] == "[pallets/flask#5918](https://github.com/pallets/flask/pull/5918)"
    assert row[2:4] == ["yes", "no"]
    assert row[4] == "caller in a \\| b next"
    assert log.read_text(encoding="utf-8").startswith("# Review log\n\nIntro.")


def test_the_same_pr_is_not_counted_twice(tmp_path):
    log = tmp_path / "log.md"
    review_log.add(log, "https://github.com/o/r/pull/1", False, False, "")
    with pytest.raises(SystemExit):
        review_log.add(log, "https://github.com/o/r/pull/1", True, False, "")
    assert len(review_log.rows(log)) == 1


@pytest.mark.parametrize("helped, logged, expected", [
    (0, 0, "Needs 4 more helped in the next 20"),
    (3, 17, "Needs 1 more helped in the next 3"),
    (1, 18, "Below the bar"),  # 1 helped and 2 left cannot reach 4
    (4, 5, "Past the bar"),
    (3, 20, "Below the bar"),
])
def test_the_count_against_the_stop_number(tmp_path, helped, logged, expected):
    log = tmp_path / "log.md"
    for i in range(logged):
        review_log.add(log, f"o/r#{i}", i < helped, i == 0, f"pr {i}")
    out = review_log.tally(log)
    assert expected in out, out
