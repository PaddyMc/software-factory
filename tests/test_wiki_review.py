"""The knowledge crew's wiki reviewer (wiki-t05).

Every change that passes the wiki check goes to the wiki reviewer before the crew commits it: it
reads the worktree and the diff against the commit the ingest started from, with SCHEMA.md in its
system prompt and the same source message the ingester got. Its verdict is read with
`parse_verdict`, so a report without one counts as CHANGES: APPROVE commits the change, and CHANGES
sends the reviewer's report back to the ingester as feedback for another attempt, within the same
three attempts the check's failures get. An ingest no review approves is recorded `rejected` with
the reviewer's report, its changes are dropped, and the next source starts from the last commit."""

import re
from pathlib import Path

import factory
from conftest import DEMO_CONFIG
from fake_model import WIKI_APPROVE, ScriptedModel, call
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from factory import agents
from factory import config as C
from factory.cli import main

from test_wiki_ingest import (TODAY, WIKI, _events, _index, _ingest_script, _log, _page, _runs,
                              crew)

FACTORY = Path(factory.__file__).resolve().parent

# The wiki reviewer's reports: an approving one (its first line is the PR's to carry), one that asks
# for changes (a finding the ingester's next attempt must be given), and one that ends without a
# VERDICT line, which counts as CHANGES. All three name the thing page, so whichever review a
# rejection records, the row carries the reviewer's report.
APPROVE = ("The change is grounded in the source and the index and the log match it.\n\n"
           "VERDICT: APPROVE")
CHANGES = ("The thing page's summary is not grounded in what the source says.\n\n"
           "[blocker] docs/wiki/modules/thing.md — the summary is not grounded in the source; "
           "quote what the code does.\n\nVERDICT: CHANGES")
NO_VERDICT = "The thing page's summary still needs grounding in the source."


class Reviewing(ScriptedModel):
    """The crew's model on review days: per source the ingester plays one script per attempt, in
    order (the last one again when a run outlasts them), and the wiki reviewer plays fake_model's
    review script, one report from `_wiki_reports` per review, in run order."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        system = next((m.content for m in messages if isinstance(m, SystemMessage)), "")
        if "You are the WIKI REVIEWER" not in system:
            self.plays["INGESTER"] = self._attempt_script(messages)
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    def _attempt_script(self, messages) -> list:
        """The script for the ingester's current attempt of the source its message names."""
        text = "\n".join(str(m.content) for m in messages)
        for source, attempts in self.plays.get("_scripts") or []:
            if source in text or Path(source).name in text:
                if not any(isinstance(m, AIMessage) for m in messages):   # a new attempt begins
                    taken = self.plays.setdefault("_taken", {})
                    taken[source] = taken.get(source, 0) + 1
                n = self.plays["_taken"][source]
                return attempts[min(n, len(attempts)) - 1]
        return [AIMessage("Nothing to file.")]


def _review_model(monkeypatch, scripts: dict[str, list], reviews: list[str] = ()) -> dict:
    """The scripted model the crew's runs use: one INGESTER script per attempt of each source, in
    order, and one WIKI REVIEWER report per review in run order (fake_model approves a review no
    report is left for)."""
    plays = {"_scripts": list(scripts.items()), "_wiki_reports": list(reviews), "_calls": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: Reviewing(plays=plays))
    return plays


def _ingest(monkeypatch, scripts: dict[str, list], *args: str, reviews: list[str] = ()):
    """Run `factory wiki ingest` with the ingester scripted per attempt of each source and the
    reviewer's reports per review, returning the plays sink and the command's exit code."""
    return (_review_model(monkeypatch, scripts, reviews),
            main(["wiki", "ingest", "--model", "fake:ingester", *args]))


def _agent_runs(events) -> list[dict]:
    """The crew's transcript runs, in order: each agent run opens with its system prompt, and the
    events it recorded follow — its message first, then its tool calls and answers."""
    runs, current = [], None
    for e in events:
        if e.get("type") == "system":
            current = {"system": str(e.get("content", "")), "events": []}
            runs.append(current)
        elif current is not None:
            current["events"].append(e)
    return runs


def _with(opening: str, runs) -> list[dict]:
    """The runs whose system prompt opens with `opening`: the ingester's attempts, or the wiki
    reviewer's reviews."""
    return [r for r in runs if opening in r["system"]]


def _message(run: dict) -> str:
    """The message the run was given — the source message the ingester, or the reviewer, got."""
    return "\n".join(str(e.get("content", "")) for e in run["events"] if e.get("type") == "human")


def _told(run: dict) -> str:
    """What one agent run was told: its system prompt and its own messages joined."""
    return "\n".join([run["system"]] +
                     [str(e.get("content", "")) for e in run["events"]
                      if e.get("type") in ("human", "ai")])


def _tool_output(run: dict, name: str) -> list[str]:
    """The outputs the run's tools returned, for the tool named."""
    return [str(e.get("content", "")) for e in run["events"]
            if e.get("type") == "tool" and e.get("name") == name]


def test_an_approved_ingest_is_committed(crew, home, monkeypatch, capsys):
    """A change that passes the check goes to the wiki reviewer, whose APPROVE commits it: the
    reviewer judged the change once, the commit is the standing branch's, the run is recorded
    committed with its PR, and the standing PR's entry for the commit carries the first line of the
    reviewer's report."""
    assert _ingest(monkeypatch, {"src/thing.py": [_ingest_script("src/thing.py", crew.base)]},
                   "src/thing.py", reviews=[APPROVE])[1] == 0, capsys.readouterr()
    crew.fetch()

    # the reviewer judged the change once, after the check passed
    runs = _agent_runs(_events(home))
    assert len(_with("You are the WIKI REVIEWER", runs)) == 1
    assert len(_with("You are the INGESTER", runs)) == 1

    # APPROVE commits the change, and the run says so with the pushed sha and the PR
    assert crew.subjects("origin/factory-wiki", "origin/main") == ["wiki: ingest src/thing.py"]
    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py"]
    row = rows[0]
    assert row["outcome"] == "committed" and row["attempts"] == 1
    assert row["sha"] == crew.ref("origin/factory-wiki") and row["pr_url"] == crew.prs()["factory-wiki"]["url"]

    # the standing PR's entry for the commit carries the first line of the reviewer's report
    assert APPROVE.splitlines()[0] in crew.prs()["factory-wiki"]["body"]


def test_reviewer_changes_go_back_to_the_ingester_as_feedback(crew, home, monkeypatch, capsys):
    """A CHANGES verdict sends the reviewer's report back to the ingester as feedback for another
    attempt, and the reviews share the check's three attempts: a change the check refuses is never
    reviewed, then a review's CHANGES, then the APPROVE that commits — three attempts, the third
    carrying the reviewer's findings."""
    bad = _page("Thing", "module", ["src/thing.py"], "deadbeef" * 5, "The Thing module.\n")
    first = [call("write_file", path=f"{WIKI}/modules/thing.md", content=bad),
             call("write_file", path=f"{WIKI}/index.md", content=_index(["src/thing.py"])),
             call("write_file", path=f"{WIKI}/log.md", content=_log(["src/thing.py"])),
             AIMessage("Filed the thing page.")]
    good = _ingest_script("src/thing.py", crew.base)
    assert _ingest(monkeypatch, {"src/thing.py": [first, good]}, "src/thing.py",
                   reviews=[CHANGES, APPROVE])[1] == 0, capsys.readouterr()
    crew.fetch()

    # three ingester attempts in all, and only the two changes that passed the check were reviewed
    runs = _agent_runs(_events(home))
    attempts = _with("You are the INGESTER", runs)
    reviews = _with("You are the WIKI REVIEWER", runs)
    assert len(attempts) == 3 and len(reviews) == 2

    # the failed check's errors went to the second attempt, the reviewer's findings to the third
    assert "does not exist" in _told(attempts[1])
    assert "the summary is not grounded in the source" in _told(attempts[2])
    assert "the summary is not grounded in the source" not in _told(attempts[1])

    # the third attempt's change was approved and committed, within the same three attempts
    assert crew.subjects("origin/factory-wiki", "origin/main") == ["wiki: ingest src/thing.py"]
    assert f"verified: {crew.base}" in crew.at("origin/factory-wiki", f"{WIKI}/modules/thing.md")
    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py"]
    row = rows[0]
    assert row["outcome"] == "committed" and row["attempts"] == 3
    assert row["sha"] == crew.ref("origin/factory-wiki") and row["pr_url"]


def test_an_ingest_never_approved_is_rejected_and_dropped(crew, home, monkeypatch, capsys):
    """An ingest no review approves is recorded `rejected` with the reviewer's report — a report
    without a VERDICT line counts as CHANGES, and the reviews share the check's three attempts —
    and its changes are dropped: nothing is committed, no PR opens. The next source starts from the
    last commit, so nothing of the rejected change reaches the branch."""
    good = _ingest_script("src/thing.py", crew.base)
    code = _ingest(monkeypatch, {"src/thing.py": [good]}, "src/thing.py",
                   reviews=[CHANGES, CHANGES, NO_VERDICT])[1]
    assert code != 2, capsys.readouterr()                    # 2 is the no-wiki and usage refusal

    crew.fetch()
    if crew.ref("origin/factory-wiki"):
        assert crew.subjects("origin/factory-wiki", "origin/main") == []
    assert crew.prs() == {}
    assert not (home / "worktrees" / "factory-wiki").exists()

    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py"]
    row = rows[0]
    assert row["outcome"] == "rejected" and row["attempts"] == 3
    assert row["sha"] in (None, "") and row["pr_url"] in (None, "")
    assert "the thing page" in (row["report"] or "")       # recorded with the reviewer's report

    # the rejected source again, then the next source, which starts from the last commit
    assert _ingest(monkeypatch, {"src/thing.py": [good],
                                 "src/other.py": [_ingest_script("src/other.py", crew.base)]},
                   "src/thing.py", "src/other.py",
                   reviews=[CHANGES, CHANGES, NO_VERDICT])[1] != 2, capsys.readouterr()
    crew.fetch()
    assert crew.subjects("origin/factory-wiki", "origin/main") == ["wiki: ingest src/other.py"]
    assert crew.ref("origin/factory-wiki^") == crew.base    # it started from the last commit
    assert sorted(crew.changed("origin/main")) == [f"{WIKI}/index.md", f"{WIKI}/log.md",
                                                   f"{WIKI}/modules/other.md"]
    assert "- [Thing](" not in crew.at("origin/factory-wiki", f"{WIKI}/index.md")
    log = crew.at("origin/factory-wiki", f"{WIKI}/log.md")
    assert log.count("## [") == 2 and f"## [{TODAY}] ingest | src/other.py" in log

    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py", "src/thing.py", "src/other.py"]
    assert [r["outcome"] for r in rows] == ["rejected", "rejected", "committed"]
    assert [r["attempts"] for r in rows] == [3, 3, 1]
    assert rows[2]["sha"] == crew.ref("origin/factory-wiki") and rows[2]["pr_url"]


def test_the_wiki_reviewer_gets_the_diff_and_the_sources(crew, home, monkeypatch, capsys):
    """The reviewer gets read tools over the worktree and a diff tool against the commit the ingest
    started from — not against the run's base, so one ingest's review does not see the commits
    before it — with SCHEMA.md in its system prompt and the same source message the ingester got."""
    assert _ingest(monkeypatch, {"src/thing.py": [_ingest_script("src/thing.py", crew.base)]},
                   "src/thing.py")[1] == 0, capsys.readouterr()          # a first ingest, committed
    first = len(_events(home))
    plays = _review_model(monkeypatch, {"src/other.py": [_ingest_script("src/other.py", crew.base)]})
    # This second ingest builds on the first: its fixture must retain Thing's index and log entries.
    plays["_scripts"] = [("src/other.py", [_ingest_script("src/other.py", crew.base,
                                                           done=["src/thing.py"])])]
    assert main(["wiki", "ingest", "--model", "fake:ingester", "src/other.py"]) == 0
    crew.fetch()

    runs = _agent_runs(_events(home)[first:])
    reviews = _with("You are the WIKI REVIEWER", runs)
    assert len(reviews) == 1                       # the second ingest's change, reviewed once
    review = reviews[0]

    # its tools: reads over the worktree and the diff tool — and no writes, and no run tool
    kits = [set(k) for k in plays["_tools"]]
    kit = next(k for k in kits if "git_diff" in k)  # the reviewer's kit: the ingester has no diff
    assert {"read_file", "list_dir", "grep", "git_diff"} <= kit
    assert "write_file" not in kit and "run" not in kit

    # its diff: against the commit the ingest started from, so it names the change under review
    # and not the first ingest's commit
    diff = "".join(_tool_output(review, "git_diff"))
    assert "modules/other.md" in diff and "modules/thing.md" not in diff

    # its prompt: the wiki's schema; its message: the same source message the ingester got
    assert "Every page carries the frontmatter the check asks for" in review["system"]
    assert _message(_with("You are the INGESTER", runs)[0]) in _message(review)


def test_the_wiki_reviewer_prompt_ships_and_can_be_configured(repo, monkeypatch, capsys):
    """factory/prompts/wiki-reviewer.md ships as the WIKI REVIEWER's prompt with the plan's rules;
    a repository overrides it with .factory/agents/wiki-reviewer.md; `wiki_review` is a role for
    models and max_steps; `factory prompt wiki_review` prints the prompt in effect; and `factory
    run`'s model and provider-key checks still cover only its flow's steps."""
    shipped = FACTORY / "prompts" / "wiki-reviewer.md"
    assert shipped.is_file()
    body = shipped.read_text()
    assert "You are the WIKI REVIEWER" in body
    for rule in ("VERDICT: APPROVE", "VERDICT: CHANGES", "blocker", "index.md", "log.md", "SCHEMA.md"):
        assert rule in body, rule                      # the plan's wiki reviewer rules
    assert agents.prompt_source(repo, "wiki_review") == shipped
    meta, _ = agents.load_role(repo, "wiki_review")
    assert re.match(r"^openrouter:[\w.-]+/[\w.:-]+$", meta["model"]) and int(meta["max_steps"]) > 0

    monkeypatch.chdir(repo)
    assert main(["prompt", "wiki_review"]) == 0
    assert "You are the WIKI REVIEWER" in capsys.readouterr().out
    assert main(["prompt", "wiki-reviewer"]) == 0       # the prompt file's stem answers too
    capsys.readouterr()                                 # the next capture is for the override alone

    override = repo / ".factory" / "agents" / "wiki-reviewer.md"
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text("---\nmodel: openrouter:a/wiki-review\nmax_steps: 9\n---\nYou are our WIKI REVIEWER.\n")
    (repo / ".factory/config.yaml").write_text(DEMO_CONFIG + f"\nwiki: {WIKI}\n"
                                                "models:\n  wiki_review: openai:nope\nmax_steps:\n  wiki_review: 4\n")
    assert "wiki_review" in C.ROLES
    cfg = C.load(repo)
    assert cfg.models == {"wiki_review": "openai:nope"} and cfg.max_steps == {"wiki_review": 4}
    assert agents.role_model(repo, "wiki_review", cfg) == "openai:nope"    # the config's model over the prompt's
    assert main(["prompt", "wiki_review"]) == 0
    out = capsys.readouterr().out
    assert "You are our WIKI REVIEWER." in out and "You are the WIKI REVIEWER" not in out
    assert "openai:nope" in out

    # `factory run` checks the models and keys of its flow's steps, and never the wiki reviewer's
    models = agents.flow_models(repo, cfg.flow_for(None, None), cfg)
    assert "wiki_review" not in models
    assert agents.missing_keys(models, {"OPENROUTER_API_KEY": "x"}) == []


def test_the_scripted_model_plays_the_wiki_reviewer():
    """ScriptedModel plays the WIKI REVIEWER by its prompt's opening line, with a script and a
    report queue of its own, apart from the task REVIEWER's — and a review no script covers opens
    with the diff and approves, so the crew's runs stay green unless a test scripts its reports."""
    plays = {"_wiki_reports": ["First report.\n\nVERDICT: CHANGES"], "_calls": []}
    model = ScriptedModel(plays=plays)
    answer = model.invoke([SystemMessage("You are the WIKI REVIEWER.\n"), HumanMessage("Review it")])
    assert answer.tool_calls and answer.tool_calls[0]["name"] == "git_diff"
    answer = model.invoke([SystemMessage("You are the WIKI REVIEWER.\n"), HumanMessage("Review it"),
                          AIMessage(""), HumanMessage("the diff")])
    assert answer.text == "First report.\n\nVERDICT: CHANGES"          # the queued report, in run order
    assert model.invoke([SystemMessage("You are the WIKI REVIEWER.\n"), HumanMessage("Review it"),
                         AIMessage(""), HumanMessage("")]).text == WIKI_APPROVE   # none left: approve
