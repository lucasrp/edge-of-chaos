# Codex for conversation rationalization

This optional adapter is for the background conversation worker. It requires a
worker with support for `routers.rationalize`. Installing the adapter alone
leaves the worker on its existing route. Ordinary Codex chat and review use
their existing CLI settings.

## Before enabling

Use Linux with Bubblewrap, permission to create namespaces, and a standalone
native Codex executable on the worker's PATH. The adapter mounts the executable
at `/bin/codex` in an empty filesystem. A Node launcher or a dynamically linked
binary that needs other files will fail. Tested with the static Linux build of
Codex CLI 0.172.0 and Bubblewrap 0.11.1.

The service account needs a [file-based ChatGPT login](https://developers.openai.com/codex/auth/)
in `$CODEX_HOME/auth.json` (default `~/.codex/auth.json`). The worker mounts
only that regular file from the profile, read-only. It requires ChatGPT login
and omits API keys from the child environment. A keyring-only login, a linked
credential file or a login requiring renewal can stop the worker. Check the
account with `codex login status` and refresh it outside the worker if needed.

## Choose the route

Add the following entry under the existing `routers` mapping in the install's
`agent.yaml`. An optional `model` selects a model available to that account.

```yaml
rationalize:
  provider: codex
  include_open_threads: false
```

The worker sends eligible historical dialogue, session metadata and scene
summaries to OpenAI. Text can include private information, such as names and
links. Setting `include_open_threads` to true also shares the operations and
purposes of other open activities to help identify connections. Review the
backlog before enabling this route. Each scene and the final consolidation
can consume subscription quota. The sweep's token accounting is an estimate.

Each call gets a disposable working directory and profile, read-only runtime
files, network access for inference and a temporary answer directory.
The [CLI](https://developers.openai.com/codex/cli/reference/) runs with
`--ephemeral`, user config ignored and tools disabled. The worker passes the
prompt on stdin and discards CLI diagnostics, which may echo the conversation.
If execution fails, the input remains pending. The existing validator still
checks attribution and event structure before writing a checkpoint.

Remove the dedicated entry to use the chat route for future runs. That route
can have a different recipient and includes the open activity context.
