# Web UI mockups

Static mockups of the pages `factory web` serves. They are the reference every web task matches. The look is planned in [docs/plans/polish.md](../../plans/polish.md); the pages themselves come from [webui](../../plans/webui.md), [plan-pages](../../plans/plan-pages.md), [thoughts](../../plans/thoughts.md), [steer](../../plans/steer.md) and [thought-timeline](../../plans/thought-timeline.md).

Open them straight from a checkout: each one links the real stylesheet, `factory/web/static/style.css`, so what you see is what the server will serve.

| Page | Shows |
|---|---|
| [board.html](board.html) | The board: what needs you, what's running, landing and next, and every open plan |
| [board-quiet.html](board-quiet.html) | The same board when nothing needs you, just after Check GitHub was pressed |
| [task.html](task.html) | One failed task: what to do, why it failed, what happened in each build |
| [task-running.html](task-running.html) | A task while it builds: its progress, the box that tells its agent something, and what became of your messages |
| [transcript.html](transcript.html) | One agent run, step by step: what it thought, said and ran, and what you told it |
| [thoughts.html](thoughts.html) | What a task's agents thought, across its runs |
| [run.html](run.html) | The form that starts a run, with one value it can't accept |
| [confirm.html](confirm.html) | The page before Stop or Remove worktree |
| [activity.html](activity.html) | Commands you ran from the page, with their output |
| [plans.html](plans.html) | Every plan doc: open ones, then the finished ones folded |
| [fleet.html](fleet.html) | Every factory you run: what needs you, which agents are running, and each factory's state. Planned in [fleet](../../plans/fleet.md) |
| [plan.html](plan.html) | One plan, rendered: its contents, its contracts as task lines, and its task ids linked |

The data is made up. Links between the pages work, and the forms and buttons do nothing.

Change a page's look by changing its mockup and `style.css` together. The pages `factory web` renders use the same classes and structure. Don't use `style=` attributes: the server's content security policy blocks them.
