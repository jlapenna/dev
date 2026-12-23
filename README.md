# dev

Reusable development skills and tools for coding agents.

| Skill | Purpose |
| --- | --- |
| [model-evaluation](skills/model-evaluation/SKILL.md) | Compare model quality, inference performance, context/concurrency, and real clients; finish with a measured recommendation. |
| [fork-pane](skills/fork-pane/SKILL.md) | Fork the current coding-agent conversation into a new Herdr pane. |
| [fork-tab](skills/fork-tab/SKILL.md) | Fork the current coding-agent conversation into a new Herdr tab. |
| [handoff](skills/handoff/SKILL.md) | Write a concise handoff for a successor. |
| [takeover](skills/takeover/SKILL.md) | Reconstruct intent, verify live state, and continue another session. |
| [github-issue-workflow](skills/github-issue-workflow/SKILL.md) | Carry issue work through ownership checks, isolated implementation, and delivery. |
| [external-pr-checkin](skills/external-pr-checkin/SKILL.md) | Inspect upstream PR gates and complete authorized author follow-ups. |
| [revive-tmux-session](skills/revive-tmux-session/SKILL.md) | Recover Linux tmux sessions from live processes or saved transcripts; needs `takeover` installed beside it. |
| [herdr-overview](skills/herdr-overview/SKILL.md) | Show a scoped grid of coding agents. |

Skills use the standard `SKILL.md` layout. Install the desired directories with
your coding agent's skill installer. The root `.claude-plugin` marketplace also
exposes these skills as the `dev` plugin. Environment-specific hosts, credentials,
model recipes, and deployment procedures belong to the consuming environment.

## Session-fork helper

The fork skills use [bin/agent-fork](bin/agent-fork). Put `bin` on your `PATH`,
or install it with its sibling `fork-receipt.py`. It requires Bash, Python 3,
`jq`, and the corresponding Antigravity, Claude Code, Codex, OpenCode, or Pi executable. On the
older Herdr multiplexer it also requires `herdr`; inside a herdr-core terminal
(`hc`, `HC_TERMINAL_ID` set) it uses `hc` and resolves the session from the
agent's own session records. Run it from an existing coding-agent pane or
terminal:

```bash
agent-fork tab 'Investigate cache misses' <<'TASK'
Investigate the cache misses in this repository.
TASK
```

It preserves the caller's cwd and focus, resolves the live session/pane even
after a workspace move, and starts a separate fork. Background forks launch
with the corresponding agent's unattended permission flags; use it only in
an environment where that execution mode is authorized. A failed startup leaves
the new pane open for inspection and returns the actual failure.

Forks use the caller's live session ID. On herdr-core the sources are
`CODEX_THREAD_ID`, `CLAUDE_CODE_SESSION_ID`, `ANTIGRAVITY_CONVERSATION_ID`,
`OPENCODE_SESSION_ID` (or the OpenCode command hook), and Pi's saved
session. Classic Herdr also supplies a pane session record. Missing or
conflicting identities stop the launch. A nearby session in the same
directory is never a substitute.

Success requires a live child and one complete copy of the launch notice
in a distinct session's user input. A unique reference distinguishes repeat
requests for identical work. The helper reads local agent records for up to
60 seconds after submission and prints the child ID. This confirms input
delivery, not completion of the task. If creation or delivery is uncertain,
inspect the named destination before taking any further action. The helper
does not repeat an ambiguous launch or submission.

In Pi, run `/skill:fork-tab Investigate the cache misses` or use
`/skill:fork-pane` for a split. Use a saved session and a Pi version that
exposes `PI_SESSION_FILE` and `PI_SESSION_ID` to shell tools. The helper
checks the session header against that ID before creating anything. It passes
the exact file to Pi's `--fork`, retains the active provider, model and
reasoning level when supplied, and sets the title with `--name`. The new
session receives the task once. Ephemeral or mismatched sessions fail
without guessing from neighboring sessions.

User-facing sessions stay open for review and continuation until the user asks
to close them. Agent-spawned workers doing delegated work exit automatically
only after completing and verifying their task, stopping their background work,
cleaning up their task checkout, and successfully delivering their summary and
verification results to the identified parent session. A reply in the worker's
own pane is not delivery to the parent. If delivery fails or cannot be confirmed,
the worker stays open and reports the blocker. A fork is not necessarily a worker.

After successful delivery, a worker runs `agent-fork exit`. It returns at once
and leaves a detached waiter. When the current turn ends, the waiter sends
`/exit` (`/quit` for Pi) and closes the pane. It stands down if the session is busy again by then.
The helper supplies these lifecycle instructions to each fork; it does not
itself verify task completion or delivery to the parent.

## Herdr integrations

[Overview](herdr/overview/README.md) is the native Herdr plugin, installed with
`herdr plugin install jlapenna/dev/herdr/overview`. Its Linux launcher requires
Bash 4+, jq, GNU readlink, setsid/nohup, and timeout (plus SSH for remote hosts).

[bin/herdr-session-titles](bin/herdr-session-titles) copies Codex's session-index
titles to matching panes in Herdr's default local session. It requires Python 3
and Herdr, reads no conversation transcripts, rechecks session identity before
updates, and leaves scheduling to the consuming environment. Its metadata
producer key remains `homegit:session-title` for existing consumers.

With a local herdr-core (`hc`), the helper also follows Antigravity, Claude
Code, Codex, OpenCode, and Pi session titles for standalone tabs in Ovis's
Other terminals, including forked or slug-named `hc` terminals. Ovis otherwise
uses the terminal address or slug name as a fixed tab name. The pane already
shows the native title. The helper prefers `status.title` over the raw terminal
title so status prefixes do not leak into the tab name, and falls back to
`records` and `foreground` when an agent does not publish a root `status`. It
records its last automatic tab label alongside `ovis.tab`, yields to manual
`ovis.tab` names, and clears its own label when the agent exits or the terminal
joins a workspace. It never moves terminals or edits layouts.

Run `herdr-session-titles --watch core` for the herdr-core event stream, or
`--watch herdr` for the classic default session. Each subscribes before applying
the initial state, then blocks until changes arrive. Core heartbeats never
trigger a scan. Restart a disconnected listener to get a fresh snapshot.
With no arguments the command still performs one synchronization and exits.

## Development

Development checks require Python 3, Bash, `jq`, `uv`, and the public
[repo-tools](https://github.com/jlapenna/repo-tools) commands on `PATH`.
Run `make setup`, then `make check` before opening a pull request. Fixture tests use mocked CLIs and synthetic transcripts; they create no live
panes, agents, or model requests.
Model-evaluation behavioral prompts live beside the skill; generated evaluation
runs belong outside the discoverable `skills/` tree.

MIT licensed. The public repository starts from selected source files; private
configuration and repository history are not included.
