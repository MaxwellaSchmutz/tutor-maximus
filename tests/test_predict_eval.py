"""Prediction scoring against baselines. Every sequence here is synthetic: no learner data."""
import importlib.util
import json
import math
import sqlite3
from collections import namedtuple
from pathlib import Path

import pytest

from tutor import predict_eval
from tutor.predict_eval import MIN_SCORED, PREDICTORS, brier, log_loss, replay, report

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["fixed_half", "running_rate", "last_outcome", "beta", "beta_recency_shadow", "bkt_fixed"]
# The section 3 Observation shape, so the same rows work with learner_model.weight.
Obs = namedtuple("Obs", "obs_id course_id skill_id dimension facet source source_id family outcome condition phase level "
                 "grader grader_model rubric_version quote reason detail created prior voided void_reason")


def obs(i, outcome, *, skill="syn.skill", dimension="overall", family=None, condition="independent_unfamiliar",
        created="auto", voided=False, course="synthetic"):
    return Obs(f"demo:{i}:{skill}:{dimension}:", course, skill, dimension, "", "demo", str(i), family or f"fam:{i}", outcome,
               condition, None, "standard", "deterministic", None, "synthetic-1", "SYNTHETIC-QUOTE-CANARY", "", None,
               1000.0 + i * 3600 if created == "auto" else created, None, voided, "")


def synthetic(pattern, **kw):
    return [obs(i, {"S": "success", "G": "gap", "U": "unknown"}[ch], **kw) for i, ch in enumerate(pattern)]


def test_six_predictors_are_replayed_in_a_fixed_order():
    assert list(PREDICTORS) == NAMES and report([])["predictors"] == NAMES
    row = replay(synthetic("S"))[0]
    assert list(row["q"]) == NAMES and set(row["q"].values()) == {0.5} and row["y"] == 1


def test_each_prediction_uses_only_earlier_outcomes():
    rows = replay(synthetic("SGS"))
    assert [r["y"] for r in rows] == [1, 0, 1]
    assert [r["obs_id"] for r in rows] == [f"demo:{i}:syn.skill:overall:" for i in range(3)]
    assert [r["q"]["running_rate"] for r in rows] == [0.5, 1.0, 0.5]
    assert [r["q"]["last_outcome"] for r in rows] == [0.5, 1.0, 0.0]
    assert [r["q"]["beta"] for r in rows] == pytest.approx([1 / 2, 2 / 3, 2 / 4])
    # history [1, 0]: the older success is discounted once, the newer gap not at all
    assert rows[2]["q"]["beta_recency_shadow"] == pytest.approx(1.8 / 3.8)
    assert rows[1]["q"]["beta_recency_shadow"] == pytest.approx(2 / 3)


def test_constant_synthetic_learner_matches_hand_computed_scores():
    rows = replay(synthetic("SSSS"))
    pairs = lambda name: [(r["q"][name], r["y"]) for r in rows]
    assert [p for p, _ in pairs("beta")] == pytest.approx([1 / 2, 2 / 3, 3 / 4, 4 / 5])
    assert brier(pairs("beta")) == pytest.approx((1 / 4 + 1 / 9 + 1 / 16 + 1 / 25) / 4)
    assert log_loss(pairs("beta")) == pytest.approx(-(math.log(1 / 2) + math.log(2 / 3) + math.log(3 / 4) + math.log(4 / 5)) / 4)
    assert brier(pairs("fixed_half")) == pytest.approx(0.25)
    assert log_loss(pairs("fixed_half")) == pytest.approx(math.log(2))
    assert brier(pairs("running_rate")) == pytest.approx(0.25 / 4) == brier(pairs("last_outcome"))
    # a certain and correct prediction is clamped to 1 - eps, not scored as exactly zero loss
    assert log_loss(pairs("last_outcome")) == pytest.approx((math.log(2) - 3 * math.log(1 - 1e-6)) / 4)


def test_brier_and_log_loss_on_literal_pairs():
    pairs = [(0.8, 1), (0.3, 0), (0.6, 0)]
    assert brier(pairs) == pytest.approx((0.04 + 0.09 + 0.36) / 3)
    assert log_loss(pairs) == pytest.approx(-(math.log(0.8) + math.log(0.7) + math.log(0.4)) / 3)
    assert log_loss([(0.0, 1)]) == pytest.approx(-math.log(1e-6))
    assert log_loss([(1.0, 0)], eps=1e-3) == pytest.approx(-math.log(1e-3))
    assert brier(iter([(1.0, 1)])) == 0.0
    for score in (brier, log_loss):
        with pytest.raises(ValueError):
            score([])


def test_constant_synthetic_learner_report_ranks_beta_above_the_coin():
    n = MIN_SCORED
    out = report(synthetic("S" * n))
    assert out["n"] == n and out["insufficient_data"] is False and out["calibrated"] is False
    assert list(out["scores"]) == NAMES
    assert out["scores"]["beta"]["brier"] == pytest.approx(sum((1 - (1 + k) / (2 + k)) ** 2 for k in range(n)) / n)
    assert out["scores"]["beta"]["log_loss"] == pytest.approx(-sum(math.log((1 + k) / (2 + k)) for k in range(n)) / n)
    assert out["scores"]["fixed_half"] == {"brier": pytest.approx(0.25), "log_loss": pytest.approx(math.log(2))}
    assert out["scores"]["running_rate"]["brier"] == pytest.approx(0.25 / n)
    assert out["scores"]["beta"]["brier"] < out["scores"]["fixed_half"]["brier"]
    assert out["shadow_beats_beta"] is False  # discounting only throws away agreeing evidence here
    assert "not a prediction of exam performance" in out["note"]


def test_alternating_synthetic_learner_punishes_last_outcome():
    n = MIN_SCORED
    out = report(synthetic("SG" * (n // 2)))
    scores = out["scores"]
    assert out["n"] == n and not out["insufficient_data"]
    # after the first 0.5 guess, last_outcome is confidently wrong every time
    assert scores["last_outcome"]["brier"] == pytest.approx((0.25 + (n - 1)) / n)
    assert scores["last_outcome"]["log_loss"] == pytest.approx((math.log(2) - (n - 1) * math.log(1e-6)) / n)
    assert scores["fixed_half"]["brier"] == pytest.approx(0.25)
    # running_rate before observation k (0-based): 0.5, 1, 1/2, 2/3, 1/2, 3/5, ...
    expected, s = [], 0
    for k in range(n):
        p, y = (s / k if k else 0.5), 1 - k % 2
        expected.append((p - y) ** 2)
        s += y
    assert scores["running_rate"]["brier"] == pytest.approx(sum(expected) / n)
    assert scores["fixed_half"]["brier"] < scores["beta"]["brier"] < scores["last_outcome"]["brier"]
    assert out["shadow_beats_beta"] is False


def test_all_unknown_ledger_scores_nothing():
    rows = synthetic("U" * 30)
    assert replay(rows) == []
    out = report(rows)
    assert out["n"] == 0 and out["insufficient_data"] is True and out["scores"] is None
    assert out["shadow_beats_beta"] is None and out["predictors"] == NAMES
    assert report([])["n"] == 0 and report([])["scores"] is None


def test_below_min_scored_reports_no_scores():
    assert MIN_SCORED == 20
    short = report(synthetic("SG" * 9 + "S"))
    assert short["n"] == 19 and short["insufficient_data"] is True and short["scores"] is None
    assert "19 scored predictions" in short["note"] and "at least 20" in short["note"]
    assert report(synthetic("S"))["note"].startswith("1 scored prediction;")
    enough = report(synthetic("SG" * 10))
    assert enough["n"] == 20 and enough["insufficient_data"] is False and enough["scores"] is not None
    json.dumps(short), json.dumps(enough)


def test_only_counted_observations_are_scored():
    rows = [
        obs(0, "success"),
        obs(1, "success", condition="assisted"),
        obs(2, "gap", condition="guided"),
        obs(3, "gap", condition="homework"),
        obs(4, "gap", condition="independent_repeat"),
        obs(5, "gap", family="fam:0"),            # repeat of a family already counted
        obs(6, "unknown"),
        obs(7, "gap", voided=True),
        obs(8, "gap"),
    ]
    scored = replay(rows)
    assert [r["obs_id"].split(":")[1] for r in scored] == ["0", "8"]
    assert scored[1]["q"]["beta"] == pytest.approx(2 / 3) and scored[1]["q"]["last_outcome"] == 1.0
    assert report(rows)["n"] == 2


def test_streams_are_separate_per_skill_and_dimension():
    rows = [
        obs(0, "success", skill="syn.a"),
        obs(1, "gap", skill="syn.b"),
        obs(2, "gap", skill="syn.a", dimension="notation", family="fam:0"),   # same family, other channel: counted
        obs(3, "success", skill="syn.a"),
    ]
    scored = replay(rows)
    assert [r["y"] for r in scored] == [1, 0, 0, 1]
    assert [r["q"]["beta"] for r in scored] == pytest.approx([0.5, 0.5, 0.5, 2 / 3])


def test_unknown_timestamps_sort_first_and_dict_rows_are_accepted():
    rows = [obs(0, "gap"), obs(1, "success", created=None), obs(2, "success", created=None)]
    assert [r["obs_id"].split(":")[1] for r in replay(rows)] == ["1", "2", "0"]
    assert replay([r._asdict() for r in rows]) == replay(rows)
    assert replay(rows) == replay(rows)


def test_custom_predictors_replace_the_defaults():
    rows = replay(synthetic("SGG"), {"count": lambda history: len(history) / 10})
    assert [r["q"] for r in rows] == [{"count": 0.0}, {"count": 0.1}, {"count": 0.2}]


def test_predictors_cannot_change_the_history_they_are_given():
    def greedy(history):
        history.append(1)
        return 0.5
    rows = replay(synthetic("GGG"), {"greedy": greedy, "beta": predict_eval.beta})
    assert [r["q"]["beta"] for r in rows] == pytest.approx([1 / 2, 1 / 3, 1 / 4])


# ---- the command line tool, on a synthetic database ----

LEDGER = """
CREATE TABLE lm_observations(
  obs_id TEXT PRIMARY KEY, learner_id TEXT NOT NULL DEFAULT 'owner', course_id TEXT NOT NULL, skill_id TEXT NOT NULL,
  dimension TEXT NOT NULL DEFAULT 'overall', facet TEXT NOT NULL DEFAULT '', source TEXT NOT NULL, source_id TEXT NOT NULL,
  family TEXT NOT NULL, outcome TEXT NOT NULL, condition TEXT NOT NULL, phase TEXT, level TEXT NOT NULL DEFAULT 'standard',
  grader TEXT NOT NULL, grader_model TEXT, rubric_version TEXT, quote TEXT, reason TEXT, detail TEXT, prior TEXT,
  created REAL, recorded REAL NOT NULL);
CREATE TABLE lm_events(id TEXT PRIMARY KEY, obs_id TEXT NOT NULL, kind TEXT NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL);
"""


@pytest.fixture(scope="module")
def cli():
    spec = importlib.util.spec_from_file_location("eval_predictions_under_test", ROOT / "scripts" / "eval_predictions.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def synthetic_db(path, rows, events=()):
    c = sqlite3.connect(path)
    c.executescript(LEDGER)
    for o in rows:
        c.execute("INSERT INTO lm_observations(obs_id,course_id,skill_id,dimension,facet,source,source_id,family,outcome,condition,"
                  "grader,quote,reason,created,recorded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (o.obs_id, o.course_id, o.skill_id, o.dimension, o.facet, o.source, o.source_id, o.family, o.outcome, o.condition,
                   o.grader, o.quote, "SYNTHETIC-REASON-CANARY", o.created, 0.0))
    for i, (obs_id, kind) in enumerate(events):
        c.execute("INSERT INTO lm_events VALUES (?,?,?,?,?)", (f"e{i}", obs_id, kind, "SYNTHETIC-EVENT-CANARY", float(i)))
    c.commit()
    c.close()
    return path


def test_cli_prints_aggregates_only_and_leaves_the_file_untouched(cli, tmp_path, capsys):
    rows = synthetic("SG" * 10, course="syn.one") + [obs(100 + i, "success", course="syn.two", skill="syn.other") for i in range(3)]
    path = synthetic_db(tmp_path / "synthetic.sqlite3", rows)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert cli.main([str(path)]) == 0
    printed = capsys.readouterr().out
    out = json.loads(printed)
    assert out["ledger"] is True and out["observations"] == 23 and out["overall"]["n"] == 23
    assert out["courses"]["syn.one"] == json.loads(json.dumps(report(synthetic("SG" * 10))))
    assert out["courses"]["syn.two"]["n"] == 3 and out["courses"]["syn.two"]["scores"] is None
    for private in ("CANARY", "demo:", "fam:", "syn.skill", "syn.other"):
        assert private not in printed
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["synthetic.sqlite3"]  # no journal, no wal

    assert cli.main([str(path), "--course", "syn.two"]) == 0
    only = json.loads(capsys.readouterr().out)
    assert list(only["courses"]) == ["syn.two"] and only["overall"]["n"] == 3


def test_cli_connection_is_read_only(cli, tmp_path, monkeypatch):
    path = synthetic_db(tmp_path / "synthetic.sqlite3", synthetic("S"))
    real, opened = sqlite3.connect, []

    def spy(target, *args, **kwargs):
        opened.append((target, kwargs))
        return real(target, *args, **kwargs)
    monkeypatch.setattr(cli.sqlite3, "connect", spy)
    cli.load(path)
    assert len(opened) == 1 and opened[0][0].startswith("file:") and opened[0][0].endswith("?mode=ro") and opened[0][1] == {"uri": True}
    c = real(opened[0][0], uri=True)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        c.execute("INSERT INTO lm_events VALUES ('x','y','void','z',0)")
    c.close()


def test_cli_applies_the_latest_ledger_event(cli, tmp_path):
    rows = synthetic("SSSS")
    ids = [o.obs_id for o in rows]
    path = synthetic_db(tmp_path / "synthetic.sqlite3", rows, [(ids[0], "void"), (ids[1], "void"), (ids[1], "restore"), (ids[2], "downgrade_assisted")])
    loaded = cli.load(path)
    assert [o.voided for o in loaded] == [True, False, False, False]
    assert [o.condition for o in loaded] == ["independent_unfamiliar"] * 2 + ["assisted", "independent_unfamiliar"]
    assert cli.summary(path)["overall"]["n"] == 2


def test_cli_handles_a_database_without_a_ledger_and_a_missing_file(cli, tmp_path, capsys):
    bare = tmp_path / "bare.sqlite3"
    sqlite3.connect(bare).close()
    assert cli.main([str(bare)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ledger"] is False and out["overall"]["n"] == 0 and out["overall"]["insufficient_data"] is True

    missing = tmp_path / "absent.sqlite3"
    with pytest.raises(SystemExit) as stop:
        cli.main([str(missing)])
    assert stop.value.code == 2 and not missing.exists()
    assert str(tmp_path) not in capsys.readouterr().err
