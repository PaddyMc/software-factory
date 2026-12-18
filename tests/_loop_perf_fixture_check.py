"""Recreate the agent-loop-perf-t04 test fixtures and prove they work, without the runner.

Run: uv run --offline python tests/_loop_perf_fixture_check.py

Builds the driver checkout the acceptance tests drive (the two arm revisions, the pinned
three-case suite, the per-role config), prices every fixture model through factory's
cached OpenRouter table, installs the fixture bench executable, then invokes it the way
the runner will -- from a worktree of one arm revision, with the native one-cell
interface -- and checks the record a real cell leaves behind: the log line (arm, case,
flow, repeat, cost limit, the builder model resolved from the arm's own revision), the
cell.json the runner will read, and the per-step role runs in the cell database that the
saved time breakdown comes from.  The candidate arm's scripted rule fires on its third
repeat, proving the repeat counter and the rule matching.
"""

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_loop_perf_run as T  # noqa: E402  (the fixture builders live in the test module)


def run_bench(bench, cwd, env, *, flow, directory, cost_limit="9.000000", case="loop-spec"):
    suite = Path(__file__).resolve().parent.parent / "benchmarks/agent-loop/cases"
    return subprocess.run(
        [str(bench), "--case", case, "--cases", str(suite),
         "--flow", flow, "--dir", str(directory), "--max-attempts", "3",
         "--cost-limit", cost_limit],
        cwd=cwd, env=env, capture_output=True, text=True, check=True)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="loop-perf-fixture-") as tmp:
        root = Path(tmp)

        # the driver checkout, with the runner itself when agent-loop-perf-t04 has landed
        driver, base_sha, candidate_sha = T.build_driver(root)
        if not T.RUNNER.is_file():
            print("note: benchmarks/agent-loop/run.py is not present yet "
                  "(expected before agent-loop-perf-t04 lands)")
        suite = driver / "benchmarks/agent-loop/cases"
        assert sorted(p.name for p in suite.iterdir() if p.is_dir()) == list(T.CASE_IDS)
        for case in T.CASE_IDS:
            assert (suite / case / "case.yaml").is_file(), case

        # the two pinned revisions differ exactly in the build role's model and prompt
        base_agent = subprocess.run(["git", "show", f"{base_sha}:.factory/agents/builder.md"],
                                    cwd=driver, capture_output=True, text=True,
                                    check=True).stdout
        cand_agent = subprocess.run(["git", "show", f"{candidate_sha}:.factory/agents/builder.md"],
                                    cwd=driver, capture_output=True, text=True,
                                    check=True).stdout
        assert "model: " + T.BASELINE_BUILDER in base_agent, base_agent
        assert "model: " + T.CANDIDATE_BUILDER in cand_agent, cand_agent
        assert base_agent != cand_agent
        for ref, sha in ((T.BASE_REF, base_sha), (T.CAND_REF, candidate_sha)):
            resolved = subprocess.run(["git", "rev-parse", ref], cwd=driver, capture_output=True,
                                      text=True, check=True).stdout.strip()
            assert resolved == sha, (ref, resolved, sha)

        # every model the arms may call is priced through factory's cached table
        home = root / "factory-home"
        home.mkdir()
        T.seed_prices(home)
        from factory import prices
        for model in T.ALL_MODELS:
            assert prices.per_token(model) is not None, model
        assert prices.per_token("openrouter:agentloop-unknown") is None

        # the fixture bench, invoked from each arm's own worktree the way the runner will
        bench = T.write_bench(root)
        assert os.access(bench, os.X_OK)
        script = root / "bench-script.json"
        script.write_text(json.dumps({
            "defaults": {"outcome": "solved", "cost_usd": 1.0, "seconds": T.WALL_SECONDS, "failure": None},
            "rules": [{"arm": "candidate", "flow": "strict", "case": "loop-spec", "repeat": 3,
                       "outcome": "failed", "failure": "hidden tests"}]}))
        log = root / "bench-log.jsonl"
        env = os.environ.copy()
        env.update(FACTORY_HOME=str(home), AGENT_LOOP_BENCH_LOG=str(log),
                   AGENT_LOOP_BENCH_SCRIPT=str(script))

        for arm, sha in (("baseline", base_sha), ("candidate", candidate_sha)):
            subprocess.run(["git", "worktree", "add", str(root / "arms" / arm), sha],
                           cwd=driver, capture_output=True, check=True)

        # one baseline cell: the log line and the record a real cell leaves behind
        directory = root / "state/baseline/cells/default/loop-spec/r1"
        run_bench(bench, root / "arms/baseline", env, flow="default", directory=directory)
        rows = T.read_log(log)
        assert len(rows) == 1, rows
        row = rows[0]
        assert (row["arm"], row["case"], row["flow"], row["repeat"]) == \
            ("baseline", "loop-spec", "default", 1), row
        assert row["cost_limit"] == 9.0 and row["t1"] is not None, row
        assert row["builder_model"] == T.BASELINE_BUILDER, row
        for arg in ("--case", "--cases", "--flow", "--dir", "--max-attempts", "--cost-limit"):
            assert arg in row["argv"], row["argv"]
        assert "--model" not in row["argv"]
        cell = json.loads((directory / "cell.json").read_text())
        assert (cell["outcome"], cell["cost_usd"], cell["seconds"]) == ("solved", 1.0, T.WALL_SECONDS)
        assert (cell["variant"], cell["case"], cell["repeat"]) == ("child", "child", 0)

        from factory.db import open_db
        db = open_db(directory, readonly=True)
        runs = db.conn.execute("SELECT step, started_at, ended_at FROM runs ORDER BY id").fetchall()
        db.close()
        assert [run["step"] for run in runs] == ["plan", "build", "gates", "review", "verify"]
        spans = [int((dt.datetime.fromisoformat(run["ended_at"])
                      - dt.datetime.fromisoformat(run["started_at"])).total_seconds())
                 for run in runs]
        assert spans == [30, 70, 10, 5, 5], spans
        assert sum(span for span, run in zip(spans, runs) if run["step"] != "gates") == int(T.MODEL_SECONDS)
        assert spans[2] == int(T.GATES_SECONDS)

        # the candidate arm's scripted rule fires on the third repeat of its strict case
        for repeat in (1, 2, 3):
            run_bench(bench, root / "arms/candidate", env, flow="strict",
                      directory=root / f"state/candidate/cells/strict/loop-spec/r{repeat}")
        rows = T.read_log(log)
        candidate_rows = [r for r in rows if r["arm"] == "candidate"]
        assert [r["repeat"] for r in candidate_rows] == [1, 2, 3], candidate_rows
        assert all(r["builder_model"] == T.CANDIDATE_BUILDER for r in candidate_rows)
        outcomes = []
        for r in candidate_rows:
            record = json.loads((Path(r["dir"]) / "cell.json").read_text())
            outcomes.append((record["outcome"], record.get("failure")))
        assert outcomes == [("solved", None), ("solved", None), ("failed", "hidden tests")], outcomes

        print("fixture check ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
