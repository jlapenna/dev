---
name: fork-pane
description: "Fork the current Antigravity, Claude Code, Codex, OpenCode, or Pi conversation into a new session in a herdr pane to the right. Use when the user asks to /fork-pane, $fork-pane, or /skill:fork-pane, or to fork this conversation into a new pane. Only works when the calling agent is running inside a herdr terminal (Herdr pane or herdr-core terminal)."
---

# fork-pane

In Pi, use the built-in shell tool from a saved session so the launcher receives the current session file and ID.

The fork task is the text the user supplied with the request, minus the part asking to fork (it may be empty).

Write a short title (3 to 8 words, no single quotes) naming the fork's task; it becomes the fork's session title and herdr agent name (a herdr-core terminal name). If the fork task is empty, drop the title argument. Then run exactly this one shell command, with the fork task between the heredoc markers unchanged (it may be empty):

```bash
agent-fork pane '<title>' <<'FORK_TASK_EOF'
<fork task>
FORK_TASK_EOF
```

Report its output in one or two lines. If it fails, report the error output and stop; do not retry, resend, or improvise herdr commands. `agent-fork` (on `PATH`) detects this agent's kind and session (from herdr on Herdr, or from the live pane and the agent's session records on herdr-core), opens the pane, and starts the fork with unattended flags where supported, because nobody answers them in a background pane.
