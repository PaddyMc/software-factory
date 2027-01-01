# Plan: Deploy every app with an agent flow

**Status:** Planned (2027-01-01). Workstream scoped; awaiting kickoff. Roadmap: [NEXT.md item 36](../../NEXT.md#36-nothing-deploys-what-the-factory-builds).

## Plan at a Glance

**Problem:** The factory stops when a promotion reaches the release branch. Publishing a package, updating a server or sending a build to an app store is done by hand, and nobody checks whether this release needs something special. A release that can't read the old data folder needs a different deploy from one that can.

**Goal:** When this workstream is complete, `factory deploy` takes each app in a repository to staging, and to production once you approve. Agents plan, carry out and review every deploy.

**In scope:** any number of apps in one repository, each with its own written instructions, credentials and checks; staging and production; approval; rollback; a shared record of what is deployed; this repository's own releases.

**Out of scope:** starting deploys automatically, choosing version numbers in code, creating servers, and setting up any other project.

**Approach:**
1. Describe each app in the settings.
2. Give a deploy agent network access and one environment's credentials, and hide their values from everything it prints.
3. Plan, deploy to staging, check and review.
4. Add approval, production and rollback.
5. Prove it on a repository with three different apps, then release this project with it.

**First task:** `app-deploy-t01`, which frees the name `factory deploy`. Today that command builds a worker machine.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Who runs the commands | **A deploy agent.** It has network access and the credentials of one environment, and decides which commands to run from the plan and the app's instructions. It is the only agent that ever holds a credential, and `docs/security.md` changes to say so |
| Going to production | **You approve each one.** The flow stops after staging. `factory deploy --approve APP` takes the exact commit that was tested to production |
| What starts a deploy | **You run `factory deploy`.** Nothing starts one by itself |
| What it can deploy | **Anything, described per app.** The factory knows no cloud, store or registry. A repository lists its apps, and each app has its own instructions, credentials and checks. An app with nowhere to test first leaves staging out |
| Timing | **After the work already planned.** `app-deploy-t01` waits for `polish-t12` and `wiki-t07`, which edit the same settings, commands and docs |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | `factory deploy` is free for apps, and a repository can describe its apps | The renamed `tests/test_devbox.py` and `tests/test_deploys_settings.py` pass | — |
| **M2** | Commands can use one environment's credentials without showing them, and boards share what is deployed | `tests/test_deploys_sandbox.py` and `tests/test_deploys_record.py` pass | — |
| **M3** | `factory deploy` plans, deploys to staging, checks, reviews and waits for you | `tests/test_deploys_plan.py`, `tests/test_deploys_staging.py` and `tests/test_deploys_review.py` pass | — |
| **M4** | An approved deploy reaches production, and a bad one can be rolled back | `tests/test_deploys_production.py` and `tests/test_deploys_rollback.py` pass | — |
| **M5** | You can see what is deployed and what waits for you, and three different apps deploy from one repository | `tests/test_deploys_board.py` and `tests/test_deploys_three_apps.py` pass | — |
| **M6** | It is documented, and this repository publishes a release with it | `test_the_docs_describe_app_deploys` and `tests/test_deploys_self.py` pass, and the t14 session entry records a published release | — |

**Sequence:** `[polish-t12, wiki-t07 →] M1 → M2 → M3 → M4 → M5 → M6`. The tasks run one after another, because most of them change `factory/cli.py` and `factory/deploys.py`.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `app-deploy-t01`, `app-deploy-t02` | The worker machine's command and settings move to `factory devbox`; the `deploy:` settings for apps |
| **M2** | `app-deploy-t03`, `app-deploy-t04` | The sandbox with credentials, hidden values and name lookup; the shared record and lock |
| **M3** | `app-deploy-t05`, `app-deploy-t06`, `app-deploy-t07` | The planner; the deploy agent and checks on staging; the reviewer, the second try and waiting for approval |
| **M4** | `app-deploy-t08`, `app-deploy-t09` | Approval and production; rollback |
| **M5** | `app-deploy-t10`, `app-deploy-t11` | `--status` and Needs you; the three-app test |
| **M6** | `app-deploy-t12`, `app-deploy-t13`, `app-deploy-t14` | Docs and skill; this repository's own settings; one live release |

```yaml
- id: app-deploy-t01
  goal: "The command that builds a worker machine is `factory devbox` and its settings key is `devbox:`, with no other change, so `factory deploy` and `deploy:` are free for apps"
  spec_refs:
    - "docs/plans/app-deploy.md#the-renamed-command"
    - "docs/architecture.md#deploying-a-devbox"
    - "factory/deploy.py"
  depends_on: [polish-t12, wiki-t07]
  non_goals:
    - "Any change to what the command does, its flags, its module, or its messages beyond the name"
    - "An alias that keeps the old command working"
    - "App settings or the new factory deploy (app-deploy-t02 and later)"
    - "Edits to docs/plans/deploy.md, docs/plans/devbox.md or earlier session logs: they are history"
  acceptance:
    - "factory/deploy.py is factory/devbox.py, DeployConfig is DevboxConfig, DeployError is DevboxError, factory/templates/deploy is factory/templates/devbox, and tests/test_deploy.py is tests/test_devbox.py with its tests following the new names"
    - "factory devbox provisions, plans with --dry-run and destroys with --destroy --yes as factory deploy did; the box's default name, its working directory under the board folder and FACTORY_DEPLOY_GH_TOKEN are unchanged, so an existing box still updates in place"
    - "A config whose `deploy:` has a `provider` key raises ConfigError saying the worker machine's settings moved to `devbox:`; factory deploy exits 2 and says the worker machine's command is now `factory devbox`"
    - "README.md, docs/architecture.md, docs/reference.md, docs/spec/07-spec.txt, the config template and the factory-ops skill (template and installed copy) use the new names, and the tests in tests/test_templates.py that pin the old ones are updated"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_devbox.py"
    - "uv run pytest -q tests/test_config.py tests/test_templates.py"
  risk: medium

- id: app-deploy-t02
  goal: "`deploy:` in .factory/config.yaml describes each app in the repository: its paths, its instructions, the apps it comes after, and for staging and production the names of its credentials and its checks"
  spec_refs:
    - "docs/plans/app-deploy.md#settings"
    - "factory/config.py"
    - "factory/land.py"
  depends_on: [app-deploy-t01]
  non_goals:
    - "Reading any credential, running any agent or command, or a working factory deploy (app-deploy-t03 and later)"
    - "Environments other than staging and production"
    - "Changing this repository's .factory/config.yaml"
  acceptance:
    - "Config has a `deploy` field, None when the key is absent, holding max_cost (default 5) and the apps with every key in the plan's Settings table; an unknown key, a missing production, an environment without a check, an unknown app in `after`, or a cycle raises ConfigError naming the key"
    - "A credential's value must look like the name of an environment variable; anything else raises ConfigError that names the key and never prints the value, so a pasted secret is refused without being shown"
    - "The same host variable or file under both environments of one app is refused, except a file named known_hosts"
    - "factory config prints the apps, and factory land leaves a pull request that changes an app's runbook to a person, with the reason it already gives for guidance files"
    - "The config template carries a commented example with two apps"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_settings.py"
    - "uv run pytest -q tests/test_config.py tests/test_land.py"
  risk: medium

- id: app-deploy-t03
  goal: "The factory can run a command in its sandbox with network access and one environment's credentials, and none of the credentials' values reaches another process's view, a log, a transcript or a model"
  spec_refs:
    - "docs/plans/app-deploy.md#the-deploy-sandbox"
    - "docs/security.md#trust-boundaries"
    - "factory/sandbox.py"
  depends_on: [app-deploy-t02]
  non_goals:
    - "Any agent, prompt or command line for deploys (app-deploy-t05 and later)"
    - "Limiting which hosts a command can reach"
    - "The Docker sandbox, or running without a sandbox"
    - "Changing what task agents or gates can read, run or reach, apart from name lookup when they already have network access"
  acceptance:
    - "New factory/deploysandbox.py builds a sandbox for one app and one environment from the values of the host variables its settings name; a missing variable or file raises an error listing every missing name before anything runs"
    - "Credential values are passed to bubblewrap through a file descriptor, so they are in no process's command line; credential files are mounted read-only at the path the settings give; nothing of the other environment is present"
    - "Every sandbox with network access can read the host's name-lookup file when /etc/resolv.conf points under /run, which an empty /run hides today"
    - "A filter replaces each credential value, its base64 form and each line of 16 or more characters in a credential file with the credential's name in brackets; values shorter than 8 characters are refused, because they can't be hidden safely"
    - "A rule list for deploy commands allows gh, terraform apply and pushing a tag, and refuses sudo, factory, any forced or deleting push, pushing a branch to origin, and the project's denied_commands"
    - "docs/security.md says deploy agents are the one exception to agents never holding credentials, when they hold them, what limits them, and what those limits don't stop"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_sandbox.py"
    - "uv run pytest -q tests/test_sandbox.py"
  risk: high

- id: app-deploy-t04
  goal: "Every board of a repository knows which commit of each app is on staging and production, and only one deploy of an app runs at a time"
  spec_refs:
    - "docs/plans/app-deploy.md#the-shared-record"
    - "docs/architecture.md#shared-land-state"
    - "factory/landstate.py"
  depends_on: [app-deploy-t03]
  non_goals:
    - "GitHub's own Deployments feature, labels or comments"
    - "Running a deploy or adding a command (app-deploy-t05 and later)"
    - "Changing land's records, beyond moving git helpers both can use"
  acceptance:
    - "New factory/deploystate.py keeps one record per app at refs/factory/deploy/ followed by the app's name, with the fields in the plan's record table, written with a lease as land's task records are"
    - "Starting a deploy takes the app's lock in that record with the board, host and a heartbeat; a second board is refused with the holder's host and start time, and a lock silent for 30 minutes can be taken over"
    - "When two boards take a free lock at the same time, exactly one succeeds"
    - "A record that can't be read is reported with its name and is never treated as never deployed"
    - "No credential value and no command output is in a record"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_record.py"
    - "uv run pytest -q tests/test_landstate.py"
  risk: medium

- id: app-deploy-t05
  goal: "`factory deploy --plan` has a read-only agent write the deploy plan of each app that changed since production, from the change itself and the app's instructions, ending READY or BLOCKED"
  spec_refs:
    - "docs/plans/app-deploy.md#choosing-what-to-deploy"
    - "docs/plans/app-deploy.md#the-planner"
    - "factory/releaser.py"
  depends_on: [app-deploy-t04]
  non_goals:
    - "Running any deploy command or reading any credential"
    - "Changing a version number or any file in the repository"
    - "Giving the planner a shell or network access"
  acceptance:
    - "factory deploy [APP ...] --plan uses the tip of the release branch, or a commit on it given with --ref, and refuses with the reason while that commit's checks are missing, running or failing, under land.require_checks as land does"
    - "Without names it takes every app whose paths changed since its production commit, in `after` order, and prints nothing to deploy when there are none; a named app is always planned; --since gives the starting commit for an app with no record"
    - "The planner's prompt ships as factory/prompts/deploy-planner.md; `deploy_plan` is a key of models and max_steps; its message has the app's settings with credential names only, the runbook as it is at that commit, the commits and the last deploy's outcome; it can read files and the diff and nothing else"
    - "A plan has the sections in the plan's planner table and ends VERDICT: READY or VERDICT: BLOCKED; a missing verdict counts as BLOCKED, and BLOCKED exits 1 with the planner's reason"
    - "Tables `deploys` and `deploy_runs` are added to existing boards on open, each agent run is recorded with its report, model and cost, and that cost counts in the day's spend"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_plan.py"
    - "uv run pytest -q tests/test_config.py tests/test_releaser.py"
  risk: medium

- id: app-deploy-t06
  goal: "`factory deploy` has a deploy agent take a planned app to staging with staging's credentials, then the factory itself runs staging's checks"
  spec_refs:
    - "docs/plans/app-deploy.md#the-deploy-agent"
    - "docs/plans/app-deploy.md#checks"
    - "factory/tools.py"
  depends_on: [app-deploy-t05]
  non_goals:
    - "Production, approval or rollback (app-deploy-t08, app-deploy-t09)"
    - "The reviewer and a second try (app-deploy-t07)"
    - "Keeping any change the agent makes to the files"
  acceptance:
    - "The agent works in a fresh clone at the deploy's commit under the board folder, never in the main checkout or its git store, and the clone is removed at the end; its origin follows the plan's deploy sandbox section, with no token in any file; its tools are reading files and a run command in the deploy sandbox, for up to 3600 seconds a command"
    - "The prompt ships as factory/prompts/deployer.md, `deploy` is a key of models and max_steps, and the report ends RESULT: DEPLOYED or RESULT: FAILED; anything else counts as FAILED"
    - "Each command is written to the deploy's command log before it starts, and its exit code, time and filtered output after; a command that isn't in the approved plan's list for that environment is marked unplanned"
    - "The factory runs every check itself, in the same sandbox and with DEPLOY_APP, DEPLOY_ENV, DEPLOY_COMMIT and DEPLOY_VERSION set, after the agent reports DEPLOYED; one that exits other than 0 fails the environment whatever the agent said"
    - "A repository with sandbox.image is refused before any agent runs; an app without staging skips this step; a failure, a missing credential, the spend cap (deploy.max_cost, or --max-cost for one run) or Ctrl-C ends the deploy with a status that says which, releases the lock and records the last command started"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_staging.py"
    - "uv run pytest -q tests/test_deploys_sandbox.py tests/test_deploys_plan.py"
  risk: high

- id: app-deploy-t07
  goal: "A reviewer that never holds a credential judges each staging deploy from its evidence, a failed one gets one more try, and a good one waits for your approval"
  spec_refs:
    - "docs/plans/app-deploy.md#the-reviewer"
    - "docs/plans/app-deploy.md#statuses"
  depends_on: [app-deploy-t06]
  non_goals:
    - "Deploying to production (app-deploy-t08)"
    - "More than two tries on staging"
    - "Letting a verdict overrule a failed check"
  acceptance:
    - "The prompt ships as factory/prompts/deploy-reviewer.md and `deploy_review` is a key of models and max_steps; the reviewer reads the plan, the command log, the check results, the unplanned commands and the change, with no shell, network or credentials, and ends VERDICT: GO or VERDICT: HOLD"
    - "A failed check, RESULT: FAILED or HOLD sends the evidence back to the deploy agent for one second try on staging; a second failure ends the deploy as held or failed, with the reviewer's findings"
    - "GO with every check passing sets waiting, and the command prints the version, what will run on production, the risks, how to roll back and the approve command; a missing verdict counts as HOLD"
    - "An app without staging has its plan reviewed instead, then waits in the same way"
    - "Starting a new deploy of an app replaces one that is waiting; apps that come after a failed or held app are skipped and named, and the others continue"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_review.py"
    - "uv run pytest -q tests/test_deploys_staging.py"
  risk: medium

- id: app-deploy-t08
  goal: "`factory deploy --approve APP` takes the exact commit that was reviewed to production, once, with production's credentials, then checks and reviews it"
  spec_refs:
    - "docs/plans/app-deploy.md#approval-and-production"
  depends_on: [app-deploy-t07]
  non_goals:
    - "Approval from the web page, GitHub or another board"
    - "A second try on production, or an automatic rollback"
    - "Refusing commands that aren't in the plan: they are marked for you instead"
  acceptance:
    - "--approve shows the app, version, commit, production commands and risks and asks before starting; without a terminal it refuses unless --yes is given; it refuses an app that isn't waiting, one waiting on another board, and one whose `after` apps aren't finished"
    - "No production credential is read, and no production sandbox is made, before approval"
    - "The approved commit is deployed even when the release branch has moved on, and the command says how many commits are newer"
    - "The deploy agent gets the plan and the staging command log; production is tried once; the spend cap is checked before the step starts and never stops it halfway"
    - "Passing checks and GO set deployed and update the shared record; anything else sets failed, leaves the last good commit in the record, marks production's state as unknown there, and prints the findings and the rollback command"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_production.py"
    - "uv run pytest -q tests/test_deploys_review.py tests/test_deploys_record.py"
  risk: high

- id: app-deploy-t09
  goal: "`factory deploy --rollback APP` returns production to the last good commit the way the deploy's own plan says, or refuses when the plan says it can't be undone"
  spec_refs:
    - "docs/plans/app-deploy.md#rollback"
  depends_on: [app-deploy-t08]
  non_goals:
    - "Rolling back by itself after a failure"
    - "Going back further than the last good commit, or rolling back staging"
  acceptance:
    - "It shows what will be undone and asks as --approve does, then runs the deploy agent with production's credentials in a clone at the last good commit, with the plan's rollback section and the failed deploy's command log"
    - "Production's checks and the reviewer run afterwards; success sets rolled_back and the record shows the last good commit as live"
    - "It refuses with the planner's reason when the plan says rollback isn't possible, and refuses an app with no earlier good commit"
    - "A failed rollback sets failed, is not retried, and prints the last command that ran"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_rollback.py"
    - "uv run pytest -q tests/test_deploys_production.py"
  risk: high

- id: app-deploy-t10
  goal: "`factory deploy --status` shows what is on staging and production for every app, and a deploy that waits for you or failed is under Needs you in the terminal and on the web page"
  spec_refs:
    - "docs/plans/app-deploy.md#what-you-see"
    - "factory/board.py"
  depends_on: [app-deploy-t09]
  non_goals:
    - "A deploy page, or buttons that approve or roll back"
    - "Changing how needs are drawn"
  acceptance:
    - "--status lists each app with its version, commit and time on each environment, how many commits production is behind, and any deploy in progress with its host; it reads the shared records, so it is the same on every board"
    - "--status APP prints that app's last deploy in full: plan, commands with unplanned ones marked, checks and reviews"
    - "board.load adds a need for a deploy that is waiting, held, failed or interrupted, with its reason and the command to paste; it goes away when a newer deploy of that app finishes"
    - "A repository without `deploy:` prints and shows exactly what it does today"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_board.py"
    - "uv run pytest -q tests/test_board.py tests/test_status_view.py"
  risk: medium

- id: app-deploy-t11
  goal: "One test repository with three apps that deploy in different ways, a library to a registry, a web service to two servers and a mobile app to a store, goes through the whole command with scripted agents"
  spec_refs:
    - "docs/plans/app-deploy.md#the-three-app-repository"
    - "tests/fake_model.py"
  depends_on: [app-deploy-t10]
  non_goals:
    - "Real registries, servers or stores, and any network beyond this machine"
    - "New behaviour in the command: a fault found here is fixed only as far as this test needs"
  acceptance:
    - "tests/fixtures/three_apps/ holds the repository's files, three runbooks and three check scripts; local stand-ins for the registry, the service's two servers and the store each accept only their own credential and remember what they received"
    - "One run without names plans and stages all three in `after` order, the library without staging; approving each puts the right version on the right stand-in and nowhere else"
    - "The test also covers a service whose new version can't read the old data: the planner's scripted plan resets staging's data, and its rollback section says it can't be undone, so --rollback refuses"
    - "No credential value is in any file under the board folder, any record, or any message a scripted model received"
    - "tests/fake_model.py plays the three deploy roles"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_three_apps.py"
  risk: medium

- id: app-deploy-t12
  goal: "The docs explain how to set up, run, approve and roll back a deploy for any app, with a worked example each for a library, a web service and a mobile app"
  spec_refs:
    - "docs/plans/app-deploy.md#design"
    - "docs/architecture.md"
    - "docs/reference.md"
  depends_on: [app-deploy-t11]
  non_goals:
    - "Changing behaviour, prompts or settings"
    - "This repository's own app (app-deploy-t13)"
  acceptance:
    - "New docs/deploying.md says what a runbook must cover, shows the settings and a runbook for each of the three kinds of app, advises short-lived credentials limited to one environment, and lists every status with what to do"
    - "docs/architecture.md has a section on app deploys with the flow, the roles, the shared record and the limits; docs/reference.md lists the settings, commands and the three model keys; README.md links docs/deploying.md"
    - "AGENTS.md, the agents section template and the factory-ops skill (template and installed copy) say that only a deploy agent holds credentials, that approving and rolling back are the user's, and answer how to deploy, approve, roll back and read a failure"
    - "NEXT.md's item 36 links the docs and says what stays open: automatic starts, other environments and limiting hosts"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_templates.py::test_the_docs_describe_app_deploys"
    - "uv run pytest -q tests/test_templates.py"
  risk: low

- id: app-deploy-t13
  goal: "This repository describes itself as one app whose production is a GitHub release, with a runbook and a check that the release was published"
  spec_refs:
    - "docs/plans/app-deploy.md#this-repositorys-own-app"
    - "README.md#run-the-tag-gate"
    - ".github/workflows/release.yml"
  depends_on: [app-deploy-t12]
  non_goals:
    - "Publishing anything (app-deploy-t14)"
    - "Changing the version, the release workflow or the tag gate"
  acceptance:
    - ".factory/config.yaml has one app, `factory`, with no staging and the credential GH_TOKEN read from FACTORY_RELEASE_GH_TOKEN; a comment says the tag gate on the commit takes staging's place"
    - "docs/deploy/factory.md tells the agents to stop when the version is already tagged, when pyproject.toml and uv.lock disagree, or when the tag gate hasn't passed; otherwise to make an annotated tag on the commit and push only that tag"
    - "scripts/deploy/release_published.py waits for the release of DEPLOY_VERSION, up to 30 minutes, and exits 0 only when it is published with the wheel, the source archive and SHA256SUMS"
    - "A test loads this repository's settings, finds the runbook, and runs the script against a stand-in for gh that answers published, missing and incomplete"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_deploys_self.py"
  risk: medium

- id: app-deploy-t14
  goal: "One real release of this repository is planned, approved and published with factory deploy, and what happened is recorded"
  spec_refs:
    - "docs/plans/app-deploy.md#this-repositorys-own-app"
  depends_on: [app-deploy-t13]
  non_goals:
    - "Fixing what the run finds: each problem becomes its own task"
  acceptance:
    - "docs/sessions/ has this task's entry with the version, the release's link, the plan's verdict, every command that ran and whether it was planned, the time and the cost"
    - "The entry says whether any credential value appears in the deploy's folder, found by searching for it"
  verification:
    - "gh release list --limit 1"
  risk: high
```

Planned test additions: one new file for each of t02 to t11 and t13, named in its contract; `tests/test_devbox.py` in t01 is `tests/test_deploy.py` renamed; `test_the_docs_describe_app_deploys` in `tests/test_templates.py` for t12. A filter that selects no test is a failure.

`app-deploy-t14` is done by hand: it publishes a release and needs your token. Its verification runs `gh`, so `factory run` and the worker refuse it, and `factory validate-plan` warns about it.

Prerequisite for `app-deploy-t14`: a new version merged to the release branch through a promotion, its tag gate green, and a fine-grained token for this repository only, with Contents read and write, exported as `FACTORY_RELEASE_GH_TOKEN`.

### Risks

1. **A deploy agent with real credentials can damage what they reach.** It can be wrong, or be misled by text it reads. **Action:** it gets one environment's credentials, never production's before you approve. Settings refuse one credential for both. The docs tell you to limit each credential to one app and one environment, because that limit holds whatever the agent does.
2. **An agent can send a credential elsewhere.** Hiding values stops accidents, not an agent that encodes one or posts it to another host. **Action:** `docs/security.md` says so plainly, and advises short-lived credentials. Limiting hosts is left open in NEXT.md.
3. **The approved plan isn't exactly what runs.** The agent may run something else when a step fails. **Action:** you see the planned commands before approving, each unplanned command is marked in the log and given to the reviewer, and production is tried once.
4. **Staging doesn't show a production problem.** **Action:** the planner must name what differs between the two, and you read it before you approve.
5. **A command finishes but the machine stops before recording it.** **Action:** every command is logged before it starts. An interrupted deploy is never resumed: its last command is shown, and the next planner is told production's state is unknown.
6. **Long builds outlast a command's limit.** **Action:** a deploy command may take 3600 seconds, four times a task's default. The docs show starting longer builds elsewhere and waiting in a check.

---

## Background and Evidence

- **Nothing follows a promotion.** `factory promote` reviews the release branch's next state and writes release notes (`factory/releaser.py`). Publishing is then a list of manual steps in [README.md](../../README.md#run-the-tag-gate): wait for the tag gate, tag the exact commit, push the tag. `main` still has version 0.1.0, which is already tagged, and nothing says so until the release workflow fails.
- **Releases differ in ways a script doesn't see.** In one project built with the factory, a dependency upgrade changed the storage format: new servers exit at startup on an old data folder, and there is no migration. Updating the servers one at a time, the normal way, would stop each of them. The change's own notes say so, and a planner that reads the change can choose another way.
- **`factory deploy` already means something else.** It builds a Hetzner machine for the worker (`factory/deploy.py`, [deploy](deploy.md)). In an app's repository the name promises the opposite. No tagged release has the command yet, so renaming it breaks nobody who installed a release.
- **Agents can't deploy today, on purpose.** `factory/tools.py` refuses `gh`, `git push`, `git tag` and `terraform apply`. The sandbox has an empty home folder and no credentials, and [docs/security.md](../security.md) says agents must not read them.
- **The sandbox needs two fixes first.** Checked on 2027-01-01 on Ubuntu with systemd-resolved:
  - With network access on, name lookup fails inside the sandbox. `/etc/resolv.conf` points to a file under `/run`, which the sandbox replaces with an empty folder. Mounting that one file fixes it.
  - Environment values are on bubblewrap's command line (`Bwrap.argv`), where other users of the machine can read them. Passing them with `--args` and a file descriptor works with the installed version.

## Design

### The flow

```
factory deploy [APP ...]                                      factory deploy --approve APP
 │                                                             │
 ├─ plan ──► staging ──► checks ──► review ──► waiting for you ┴─► production ──► checks ──► review ──► deployed
 │  agent    agent       factory    agent                          agent          factory    agent
 │  no       staging's              no                             production's              no
 │  creds    creds                  creds                          creds, once               creds
 │              ▲                     │                                                        │
 │              └── one more try ◄────┘ HOLD or a failed check                     failed ◄─────┘
 └─ BLOCKED: stop and say why                                                         └─► factory deploy --rollback APP
```

The factory's rule stays: an agent's word never decides. Checks are commands the factory runs, and a failed check can't be overruled by a verdict. New code is in `factory/deploys.py` (the flow), `factory/deploysandbox.py` and `factory/deploystate.py`.

### The renamed command

| Before | After |
|---|---|
| `factory deploy`, `--dry-run`, `--destroy --yes` | `factory devbox` with the same flags |
| `deploy: {provider: hetzner, …}` | `devbox: {provider: hetzner, …}` |
| `factory/deploy.py`, `factory/templates/deploy/hetzner/` | `factory/devbox.py`, `factory/templates/devbox/hetzner/` |

`FACTORY_DEPLOY_GH_TOKEN` and the `deploy/` folder under the board folder keep their names, so a machine that exists still updates in place.

### Settings

```yaml
deploy:
  max_cost: 5                                  # USD for the agents of one deploy
  apps:
    client-library:
      paths: ["crates/client/**"]
      runbook: docs/deploy/client-library.md
      production:                              # no staging: a registry has no test copy
        credentials: {CARGO_REGISTRY_TOKEN: CRATES_IO_TOKEN}
        checks: ["scripts/deploy/crate_published.sh"]
    rest-api:
      paths: ["services/api/**", "crates/client/**"]
      runbook: docs/deploy/rest-api.md
      after: [client-library]
      staging:
        credentials: {FLY_API_TOKEN: FLY_STAGING_TOKEN}
        checks: ["scripts/deploy/smoke.sh https://staging.example.com"]
      production:
        credentials: {FLY_API_TOKEN: FLY_PRODUCTION_TOKEN}
        checks: ["scripts/deploy/smoke.sh https://api.example.com"]
```

| Key | Meaning |
|---|---|
| `paths` | Which files belong to the app. A change under them makes it need a deploy |
| `runbook` | How to deploy the app, in words, read at the commit being deployed. Like the guidance files, only a person merges changes to it |
| `after` | Apps that must reach each environment first |
| `staging`, `production` | The two environments. `production` is required |
| `credentials` | The variable's name in the sandbox, then the name of the variable on your machine that holds the value. Never a value |
| `files` | A path in the sandbox's home folder, then the file on your machine, such as an SSH key |
| `checks` | Commands the factory runs afterwards. At least one. They get `DEPLOY_APP`, `DEPLOY_ENV`, `DEPLOY_COMMIT` and `DEPLOY_VERSION` |

App names are 1 to 40 lowercase letters, digits and hyphens, starting with a letter. A credential can't be called `HOME`, `PATH`, `LANG`, `TERM` or start with `DEPLOY_`.

### The deploy sandbox

The sandbox agents already use, with these differences:

| | A task agent | A deploy agent |
|---|---|---|
| Network | off unless asked for | on |
| Credentials | none | one environment's |
| Files | the task's worktree, on the repository's own git store | a separate clone, removed afterwards |
| Refused commands | `git push`, `git tag`, `gh`, `terraform apply`, … | `sudo`, `factory`, pushing a branch to origin, forced or deleting pushes, the project's own list |

When `GH_TOKEN` is among the credentials, the clone's origin is the repository's HTTPS address and git asks `gh` for the login, so the token is in no file. Otherwise origin is the checkout's own address, which an SSH key in `files` can use.

Output is filtered before anything else sees it: the model, the transcript, the saved output, the command log and the terminal. The refused commands catch mistakes. They aren't a wall: what really limits an agent is what its credentials can do.

A repository that uses `sandbox.image` (Docker) can't deploy in this version, and the command says so.

### The shared record

`refs/factory/deploy/` plus the app's name holds one JSON record on GitHub, written with a lease like [land's records](../architecture.md#shared-land-state).

| Field | Meaning |
|---|---|
| `staging`, `production` | The last good deploy there: commit, version, time, host and deploy id |
| `production_unknown` | The commit of a production deploy that failed or stopped since then, or empty |
| `lock` | The deploy in progress: id, board, host, start and heartbeat, or empty |

Plans, logs and reports stay on the board that ran the deploy, so only that board can approve it.

### Choosing what to deploy

The release branch is `land.release`, else `trunk`, else the checkout's branch. The command fetches it and takes its tip, or `--ref` when that commit is on the branch. The commit must have passed CI.

An app needs a deploy when a file under its `paths` differs between its production commit and the new one. An app with no record is always included, and its planner is told it is the first deploy. `--since` says what production runs today when that was deployed some other way.

### The planner

It reads the runbook, the diff since production and the commits. Its plan has these sections, in this order:

| Section | Says |
|---|---|
| `## What changes` | What users of the app will notice, and anything that isn't compatible: data, protocol, settings |
| `## Version` | The version being deployed, on its first line |
| `## Staging` | The commands, one per line in a code block, and what to look for |
| `## Production` | The same for production, and what differs from staging |
| `## Rollback` | How to undo it, or `Not possible:` and why |
| `## Risks` | What could go wrong, and how you'd notice |

It ends `VERDICT: READY` or `VERDICT: BLOCKED`. It blocks when the runbook doesn't cover what this change needs, when the version is already published, or when a credential or check it needs isn't in the settings.

### The deploy agent

It gets the plan, the runbook, the environment's name, and on a second try the evidence of the first. It follows the plan, may look into a failure, and stops rather than inventing a new approach. Commands are compared with the plan's list for that environment, with spaces normalized. The ones not on it are marked unplanned, not refused.

The factory writes `commands.jsonl` in the deploy's folder under the board folder: one line before each command starts, one after it ends.

### Checks

Each check runs with a limit of 1800 seconds, in order, with the environment's credentials, and the first failure stops the rest. A check that must wait, such as for a store to process a build, does its own waiting.

### The reviewer

It sees the plan, every command with its output, the check results and the change. It answers three questions: did staging end up as the plan says, does the output show a problem the checks missed, and is production's plan still right after what staging showed? `HOLD` lists findings the deploy agent can act on.

### Statuses

| Status | Means | What you do |
|---|---|---|
| `planning`, `staging`, `reviewing`, `production`, `rolling_back` | In progress | Nothing |
| `blocked` | The planner found something missing | Fix it on the trunk, promote, run again |
| `waiting` | Staging passed, or there is none | Read it, then `--approve` |
| `held`, `failed` | Staging failed twice, or production failed | Read `--status APP`; for production, `--rollback` |
| `interrupted` | It was stopped or the machine went down | Check the last command, then run again |
| `deployed`, `rolled_back` | Done | Nothing |
| `replaced` | A newer deploy of the app started while this one waited | Nothing |

### Approval and production

`--approve` prints the version, commit, production commands, risks and rollback, then asks. `--yes` answers for scripts you write yourself. Agents can't run it: every rule list refuses the `factory` command.

The deploy agent gets the staging log too, so it repeats what worked there. Production is never tried twice by itself, because a half-finished deploy is a state the plan didn't describe.

### Rollback

The plan's own `## Rollback` section says how. It was written before anything changed, and you read it when you approved. When it says `Not possible:`, the command refuses, and the way forward is a new release.

### What you see

```
$ factory deploy --status
client-library   production 1.4.0  3fa9c1d  2 days ago
rest-api         staging    1.9.0  8be1f02  12 minutes ago   waiting for you: factory deploy --approve rest-api
                 production 1.8.2  3fa9c1d  2 days ago, 14 commits behind
mobile           staging    3.1.0  3fa9c1d  2 days ago
                 production never
```

The waiting deploy is also under Needs you in `factory status` and on the web page, through `board.load`.

### The three-app repository

| App | Staging | Production | What it proves |
|---|---|---|---|
| `client-library` | none | a stand-in registry that refuses a version it already has | No staging, and a deploy that can't be undone |
| `rest-api` | a local server with a data folder | a second local server | Two environments, `after`, and a release that can't read old data |
| `mobile` | the stand-in store's test track | its public track | A build that is uploaded once and then moved forward, not rebuilt |

### This repository's own app

Production is a GitHub release. The [tag gate](../architecture.md#the-tag-gate) already runs the whole factory with real models on each new `main`, so it takes staging's place and the app has none. The agent makes the annotated tag and pushes it, the release workflow publishes, and the check waits for the published files. A version that is already tagged blocks the plan, which is how you find out it needs raising before anything is pushed.

## Files Changed

| File | Change |
|---|---|
| `factory/devbox.py`, `factory/templates/devbox/` | Renamed from `deploy` (t01) |
| `factory/config.py`, `factory/templates/config.yaml` | `devbox:`, and `deploy:` for apps (t01, t02) |
| `factory/land.py` | Runbooks are merged by a person (t02) |
| `factory/sandbox.py`, new `factory/deploysandbox.py` | Name lookup, credentials, filtering and the deploy rule list (t03) |
| new `factory/deploystate.py` | The shared record and lock (t04) |
| new `factory/deploys.py`, `factory/db.py`, `factory/cli.py` | The flow, its tables and the command (t05 to t10) |
| `factory/agents.py`, `factory/prompts/deploy-planner.md`, `deployer.md`, `deploy-reviewer.md` | The three roles (t05 to t07) |
| `factory/board.py` | Needs for deploys (t10) |
| `docs/security.md`, `docs/deploying.md`, the other docs and the factory-ops skill | The exception and the instructions (t03, t12) |
| `.factory/config.yaml`, `docs/deploy/factory.md`, `scripts/deploy/release_published.py` | This repository's app (t13) |

## Test Plan

### Unit tests

Each task's file covers its acceptance list with scripted models and local stand-ins. The ones that matter most:

- `test_deploys_sandbox.py`: a command can use a credential; the value is in no process's command line, no output and no saved file; the other environment's is absent; the resolver file is readable with network access on.
- `test_deploys_record.py`: two boards race for one lock and one wins; a silent lock is taken over.
- `test_deploys_staging.py`: an agent that says DEPLOYED while a check fails doesn't pass; the command log has a command that never finished.
- `test_deploys_production.py`: nothing reads a production credential before approval; the reviewed commit is deployed after the branch moved.

### End-to-end tests

`test_deploys_three_apps.py` drives the real command through planning, staging, approval, production and a refused rollback for three apps.

## Verification

```bash
uv run pytest -q tests/test_devbox.py tests/test_templates.py
uv run pytest -q tests/test_deploys_settings.py tests/test_deploys_sandbox.py tests/test_deploys_record.py
uv run pytest -q tests/test_deploys_plan.py tests/test_deploys_staging.py tests/test_deploys_review.py
uv run pytest -q tests/test_deploys_production.py tests/test_deploys_rollback.py tests/test_deploys_board.py
uv run pytest -q tests/test_deploys_three_apps.py tests/test_deploys_self.py
```

Then the live release in `app-deploy-t14`.

## Cross-Workstream Coordination

- **Depends on:**
  - [polish](polish.md). `app-deploy-t01` waits for `polish-t12`: t10 adds needs to the board model that plan is moving every page to.
  - [wiki](wiki.md). `app-deploy-t01` waits for `wiki-t07`, which edits the same docs and skill.
- **Builds on, all shipped:** [release-review](release-review.md) (a role that runs outside a task), [land-handoffs](land-handoffs.md) (shared records written with a lease), [tag-gate](tag-gate.md) (the check in front of this repository's releases) and [security-review](security-review.md) (the threat model t03 changes).
- **Renames:** [deploy](deploy.md), which built the worker machine's command. Its plan stays as history.
- **Required by:** none yet. Each other project adds its own settings and runbooks in its own repository.

## Notes / Out of Scope

- **Starting by itself.** The worker or a GitHub workflow could start staging after each promotion. Revisit once several deploys have gone through by hand.
- **Limiting which hosts a deploy can reach.** It would close most of risk 2. It needs a proxy outside the sandbox.
- **More environments**, such as one per customer or region, and gradual rollouts run by the factory. A runbook can describe a gradual rollout today.
- **Version numbers.** The planner says when one must be raised; a task or a person raises it.
- **Approval from the web page or GitHub.**
- **iOS builds on this machine.** The sandbox needs Linux, so an iOS app uses a build service that the runbook starts.
