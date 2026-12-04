# 2026-12-02

Bug fixes and packaging:

- `start_services()`, `stop_services()`, `restart_services()`,
  `replan_services()` and `autostart_services()` again accept `timeout` and
  `delay` positionally, as `ops.pebble.Client` does. They had become
  keyword-only, so a call such as `client.start_services(["svc"], 60.0)` --
  valid against `ops.pebble.Client` -- raised `TypeError`.
- `delay` on those methods is now the interval between polls while waiting for
  the change, as it is for `ops.pebble.Client`, and defaults to 0.1 seconds.
  Previously it was slept *before* the action was submitted and defaulted to no
  sleep at all, so passing `delay` both delayed the action and left the wait
  polling at its own default.
- Passing a bare string where a list of names is expected now raises
  `TypeError`, as `ops.pebble.Client` does. `start_services("svc")` previously
  iterated the string and ran `pebble start s v c`; a name that was not a
  string was passed straight to the CLI. This applies to `start_services()`,
  `stop_services()`, `restart_services()`, `send_signal()`, `start_checks()`
  and `stop_checks()`.
- An empty list of services or checks now raises `APIError` with status 400 and
  Pebble's own message (for example `must specify services for start action`),
  as `ops.pebble.Client` does, rather than `ValueError`. This affects
  `start_services()`, `stop_services()`, `restart_services()`, `send_signal()`,
  `start_checks()` and `stop_checks()`.

# 2026-11-24

Bug fixes and packaging:

- An unreachable Pebble is now reported as `ops.pebble.ConnectionError`, as
  `ops.pebble.Client` does. Previously a missing socket was reported as
  `APIError` with status 404 by commands that write, and as `TimeoutError` by
  commands that read, so `ops.Container.can_connect()` raised instead of
  returning `False`.
- A command that does not finish within the client's timeout now raises an
  exception that is both a `ConnectionError` and a `TimeoutError`, matching
  `ops.pebble.Client`. Code that catches `TimeoutError` is unaffected.
- `list_files()` now raises `APIError` rather than `PathError` when the path
  can't be listed, with the same status as `ops.pebble.Client` (for example,
  404 for a missing path and 403 for one that can't be read). This makes
  `ops.Container.exists()` and `ops.Container.isdir()` return `False` for a
  missing path, where they previously raised `PathError`.
- `list_files()` patterns now follow Pebble's syntax rather than Python's
  `fnmatch`: negation is `[^x]`, a backslash escapes the next character, and a
  malformed pattern raises `APIError` with status 400 instead of matching
  nothing.
- `list_files()` now reports an owner that has no name as an empty string, as
  `ops.pebble.Client` does, rather than `None`.
- `add_layer()` now raises `APIError` with status 400 for any layer that Pebble
  rejects, as `ops.pebble.Client` does. Most invalid layers were reported with
  status 500, and one with an unknown key with status 404.
- `add_layer()`, `replace_identities()`, and `remove_identities()` now work with
  remote `Runner` implementations that implement `FileTransferRunner`.
  Previously they wrote a local temporary file that Pebble could not read.
- An "access denied" error from Pebble now has status 401 rather than 500.

# 2026-11-02

Bug fixes and packaging:

- Error messages from the CLI are no longer word-wrapped. The Pebble CLI
  re-flows its `error:` output to the terminal width and indents
  continuation lines, so any message longer than about 72 characters
  reached callers with line breaks and runs of spaces embedded in it,
  which `ops.pebble.Client` never produces. Shimmer now undoes the wrap,
  so `APIError.message` and `PathError.message` match the socket client
  verbatim again.
- Fixed a length-dependent bug where a long error message could raise the
  wrong exception. Because shimmer recovers the HTTP status and the
  `PathError` kind from the message text, a wrap landing in the middle of
  the phrase it matched on changed the result: `pull()`,
  `list_files()`, `remove_path()` and `make_dir()` on a sufficiently long
  path raised `APIError` with status 500 instead of
  `PathError('not-found')`. Which paths were affected depended only on how
  long the message was.

# 2026-08-17

Bug fixes and packaging:

- `shimmer.ExecProcess` is now generic over `AnyStr`, matching
  `ops.pebble.ExecProcess`. Annotations such as `ExecProcess[str]` and
  `ExecProcess[bytes]` now type-check, and `wait_output()` is typed as
  returning `tuple[AnyStr, AnyStr | None]` rather than
  `tuple[str | bytes, str | bytes | None]`. Runtime behaviour is unchanged.

# 2026-07-14

Features:

- `get_system_info()` now uses `pebble version --format json` and returns
  the daemon's (server) version, matching `ops.pebble.Client` (which reads
  the same value from `/v1/system-info`). Previously shimmer returned the
  CLI binary's own version via `pebble version --client`. This requires
  Pebble v1.32.0 or later.
- `get_warnings()` is now implemented on top of `pebble warnings --format
  json` (added in Pebble v1.31.0): warnings are surfaced by Pebble as
  notices of type `warning`, and shimmer maps them back to
  `ops.pebble.Warning` for drop-in parity. `ack_warnings()` continues to
  raise `NotImplementedError` because `pebble okay` acks by local CLI
  state rather than by timestamp.

Bug fixes and packaging:

- The minimum supported Pebble version is now v1.32.0, in line with the
  structured-output requirement `get_system_info()` now shares with the
  other read methods.

# 2026-06-05

Shimmer 1.0.0. The `PebbleCliClient` API is now stable: it matches
`ops.pebble.Client` method-for-method, return-type-for-return-type, and
exception-for-exception, as exercised by `tests/integration/test_parity.py`.

Features:

- The `Development Status` classifier is now `5 - Production/Stable`.

Bug fixes and packaging:

- The source distribution now includes `CHANGELOG.md`.

# 2026-05-31

Features:

- `push` and `pull` now work correctly with remote `Runner` implementations
  (e.g. `JujuSshRunner`).  Runners that implement the new `FileTransferRunner`
  protocol — three methods: `upload_temp`, `download_temp`, and `cleanup_temp`
  — delegate temporary-file staging to the runner rather than assuming a shared
  filesystem.  `LocalSubprocessRunner` implements `FileTransferRunner`, so
  existing local-subprocess usage is unchanged.  `FileTransferRunner` is
  exported from the top-level `shimmer` package.

Bug fixes and packaging:

- Python 3.14 is now officially supported and tested.

# 2026-05-28

Features:

- `PebbleCliClient` now accepts an optional `runner=` keyword argument on
  construction. The `Runner` protocol (two methods: `run` and `popen`,
  mirroring `subprocess.run` / `subprocess.Popen`) lets callers swap out how
  the `pebble` binary is invoked — for example, by prefixing the argv with
  `juju ssh --container=<c> <unit> --` to drive a remote Pebble. The default
  behaviour is unchanged: when `runner` is omitted, `LocalSubprocessRunner`
  is used, which reproduces the previous local-subprocess behaviour
  byte-for-byte. Both `Runner` and `LocalSubprocessRunner` are exported from
  the top-level `shimmer` package.

`get_notices()` and `get_notice()` now use Pebble's structured `--format json`
output instead of scraping the human-readable table and parsing per-notice
YAML. `get_notices()` reads every matching notice in a single call (it no
longer makes a follow-up call per notice).

Bug fixes and packaging:

- `get_notices(types=...)` now filters correctly. It previously passed the
  type as a positional argument, which newer Pebble rejects with "too many
  arguments"; types are now passed via the `--type` flag.

# 2026-05-22

Features:

Use Pebble's structured `--format json` output for read commands
(`get_services`, `get_checks`, `list_files`, `get_changes`, `get_change`,
`get_identities`). This is more robust than scraping human-readable tables and
restores information the text parser had to drop or guess: change `kind`,
`tasks` and `err`; check `successes`/`failures`/`threshold`/`change_id`; real
file `user_id`/`group_id`/`size`/`type`; and identity local `user_id`.

Requires a Pebble build that supports `--format` on read commands.

Bug fixes and packaging:

- `get_warnings()` now correctly returns an empty list when there are no
  warnings (it previously always raised `NotImplementedError`).
- `notify()` raises `ValueError` (instead of `assert`-ing) for non-custom
  notice types, and renders `repeat_after` as a valid Pebble duration string.
- `socket_path` now also sets the `PEBBLE_SOCKET` environment variable, as
  documented.
- The pebble exception types (`Error`, `APIError`, `ChangeError`,
  `ConnectionError`, `ExecError`, `PathError`, `ProtocolError`, `TimeoutError`)
  can now be imported directly from `shimmer` (e.g. `from shimmer import
  APIError`); previously they had to be imported from `ops.pebble`.
- `get_notice()` and `get_notices()` now return correctly-typed `Notice`
  objects (real `last_occurred`/`last_data`/`expire_after`) parsed from
  Pebble's per-ID YAML. `get_notice(id)` previously returned the wrong notice
  or raised `IndexError`.
- `send_signal()` accepts bare signal names (e.g. `"HUP"`) in addition to the
  `"SIGHUP"` form, matching `ops.pebble.Client`; invalid names raise
  `ValueError`.
- `ExecProcess.wait()` no longer deadlocks when a process emits more than the
  OS pipe buffer (~64KB) before exiting, and now feeds `stdin`. It is
  reimplemented in terms of `communicate()`.
- Ship a `py.typed` marker so downstream type checkers use Shimmer's types.
- `__version__` is derived from the installed package metadata.
- `APIError` raised on a CLI failure now mirrors `ops.pebble.Client`: `code`
  is the inferred HTTP status (e.g. `404` for not-found, `400` for bad
  requests) instead of the process exit code, `status` is the matching reason
  phrase, `message` drops the CLI's `error:` prefix so it matches the daemon's
  message verbatim, and `body` uses Pebble's wire format
  (`{"type": "error", "status-code": ..., "result": {"message": ...}}`).
  Errors that can't be classified fall back to `500`. Code that branches on
  `APIError.code` (e.g. `== 404`) now works portably across both clients.
- `abort_change()` now exists on `PebbleCliClient`, so the client implements
  the full `ops.pebble.Client` surface (and its own `PebbleClientProtocol`).
  The Pebble CLI exposes no command to abort a change, so it raises a clear
  `NotImplementedError` explaining the limitation instead of failing with
  `AttributeError`.
- `pull()` now returns a file handle that streams from disk instead of
  buffering the whole file into an in-memory `io.StringIO`/`io.BytesIO`. This
  matches `ops.pebble.Client.pull` (which also returns an open file object over
  an unlinked temp file), so large files no longer require a full extra copy in
  memory. The return value is still a readable text/binary file object.

# 2025-07-25

Add missing overloads on pull() and exec().

# 2025-07-21

Add get_change().

# 2025-07-20

Allow Python 3.11.

# 2025-07-12

Initial alpha version.
