# scrutiny-agent user manual

This manual is for the person who decides what an agent may do on a
host: which directories it can reach, whether it may write, which git
commands it will run, and which language servers it starts. It
describes the agent built from this tree (version 0.2.0, protocol 1).

If you only want a working setup, read [Quick start](#2-quick-start)
and the section for each language you use. The rest is reference.

| Part | Sections |
| --- | --- |
| Getting going | [1. Overview](#1-overview) · [2. Quick start](#2-quick-start) |
| Reference | [3. Configuration](#3-configuration) · [4. Safety](#4-safety) · [5. Git](#5-git) · [6. Language servers](#6-language-servers) · [7. Configuring each language server](#7-configuring-each-language-server) |
| Operating | [8. Checking a running agent](#8-checking-a-running-agent) · [9. Recipes](#9-recipes) · [10. Troubleshooting](#10-troubleshooting) · [11. Limits](#11-limits) |

Related documents:

- [emacs/README.md](../emacs/README.md): the Emacs client, its options
  and what each operation costs.
- `man/scrutiny-agent.1`, `man/scrutiny-agent.conf.5`: reference pages
  for the flags and the file format.
- [protocol.md](protocol.md): the wire API, normative.
- [developer-guide.md](developer-guide.md): how the agent works inside,
  and how to add or improve a language server.

## 1. Overview

### What the agent is

`scrutiny-agent` is a process that a client starts on a remote host,
next to your code. The clients are Scrutiny (the macOS review app) and
the Emacs client in `emacs/`. The client reaches the host over a
transport you supply, such as `ssh host`, `tsh ssh host sh` or
`kubectl exec -i pod -- sh`, and talks to the agent over that one
connection.

Three facts shape everything below:

- **It runs as you.** The agent, the git it runs and the language
  servers it starts all have your permissions on the host.
- **It has no network listener.** It speaks JSON-RPC on its stdin and
  stdout and lives exactly as long as the connection.
- **Its policy is fixed at startup.** A client cannot change what the
  agent allows. It can only ask what is allowed.

### What it does for a client

| Area | What the client gets | Controlled by |
| --- | --- | --- |
| Files | read, list, stat; optionally write, rename, delete | `allow-root`, `allow-write` |
| Git, typed | HEAD, branches, commits, diffs, file at a revision, clone, fetch | `allow-root` |
| Git, general | any allowed subcommand (`git.exec`), which is what magit uses | `git-exec*` keys, `allow-root` |
| Language servers | definitions, references, hover, symbols; or a raw LSP tunnel for eglot | `allow-root`, what is installed on the host |
| Indexing, caches, watches | symbol index, diff cache, HEAD and directory watches | `allow-root` |

### Defaults

Started with no configuration, the agent is conservative:

| Setting | Default | Effect |
| --- | --- | --- |
| Roots | `$HOME` | requests reach anything under your home directory, and nothing outside it |
| Writes | off | no file can be created, changed or deleted through `fs.*` |
| `git.exec` | off | only the typed git methods are served |
| Logging | off | nothing is written |

Both clients install a config file that changes these. The Emacs
client's generated file narrows the roots to `~/src`, turns writes on
and enables the `magit` git preset. Know what your client wrote;
[section 8](#8-checking-a-running-agent) shows how to read it back.

## 2. Quick start

You normally do not start the agent yourself. The client copies the
binary and a config file to the host and starts it. What you do is
decide the policy and install language servers.

1. **Decide the policy.** A reasonable development setup:

   ```
   allow-root = src
   allow-write
   git-exec-preset = magit
   log = scrutiny-agent.log
   ```

   This is what the Emacs client generates by default. For review-only
   hosts see [Recipes](#9-recipes).

2. **Put it in place.** In Emacs, set the options in
   [section 3](#emacs-options) or give the host a `:config` string. In
   Scrutiny, edit the host's settings. Or edit
   `~/.scrutiny-agent/scrutiny-agent.conf` on the host directly (Emacs
   keeps hand edits; Scrutiny overwrites them).

3. **Install language servers on the host**, where the agent's `PATH`
   can find them. [Section 7](#7-configuring-each-language-server) has
   the command for each. Check what the agent will see over the same
   transport the client uses:

   ```sh
   ssh devbox sh -c 'echo $PATH; command -v clangd pylsp gopls node cargo'
   ```

4. **Reconnect and check.** Policy is read at startup, so a change
   takes effect on the next connection. Then read back what the agent
   is doing ([section 8](#8-checking-a-running-agent)).

5. **For C or C++ projects**, prepare the workspace once so the first
   query is not slow:

   ```sh
   ~/.scrutiny-agent/scrutiny-agent-0.2.0-x86_64 --prepare-workspace ~/src/proj
   ```

   The client installs the binary in the install directory as
   `scrutiny-agent-<version>-<arch>`.

## 3. Configuration

### Command line

```
scrutiny-agent --rpc-stdio [options]         serve one client on stdin/stdout
scrutiny-agent --prepare-workspace [dir] [--language <name>] [--json]
scrutiny-agent --version                     print "<version> proto <n>"
scrutiny-agent --help
```

Options for the serving mode. Each is also a config-file key without
the leading dashes.

| Option | Value | Meaning |
| --- | --- | --- |
| `--config` | path | Read options from a file. Repeatable; a relative path is under `$HOME`. |
| `--allow-root` | path | Add a root. Repeatable. [Section 4](#the-roots). |
| `--allow-write` | none | Serve the `fs.*` write methods. |
| `--git-exec` | subcommand | Allow one git subcommand through `git.exec`. Repeatable. |
| `--git-exec-preset` | `read-only` or `magit` | Allow a named set. [Section 5](#choosing-the-allowlist). |
| `--git-exec-config` | `section.key` or `section` | Extra key a request may pass with `-c`. Repeatable. |
| `--git-exec-editor` | none | Let a request choose the editor git runs. Implied by the `magit` preset. |
| `--log` | path | Append a log here. A relative path is under `$HOME`. |
| `--log-level` | `off` `error` `warn` `info` `debug` `trace` | Default `info` once `--log` is given. |

`--prepare-workspace` is described in
[section 6](#preparing-a-workspace-by-hand).

### The config file

Clients write `<install-dir>/scrutiny-agent.conf` on the host during
bootstrap and start the agent with `--config` pointing at it. The
install directory defaults to `~/.scrutiny-agent`.

```
# one "key = value" per line; "#" starts a comment
allow-root = src            # relative paths anchor under $HOME
allow-root = /srv/repos
allow-write                 # a bare key means "true"
git-exec-preset = magit
log = .scrutiny-agent/agent.log
log-level = info
```

Rules:

- **Keys are the flags** without the leading dashes. Flags and file
  lines feed one table, so anything settable one way is settable the
  other.
- **Repeatable keys accumulate**: `allow-root`, `git-exec`,
  `git-exec-preset`, `git-exec-config`, `config`.
- **Single-valued keys take the last value seen**: `log`, `log-level`,
  `allow-write`, `git-exec-editor`.
- **Boolean keys** are true when bare, and false with `false`, `no` or
  `0`.
- **`config = path`** reads another file at that point. There is no
  cycle detection; do not include a file from itself.
- **A value cannot contain `#`.**
- **Mistakes are warnings, not failures.** An unknown key, a bad value
  or an unreadable file is reported on the agent's stderr and the agent
  starts anyway, on whatever it could read. This is deliberate, so one
  stale line cannot lock you out. It also means a typo leaves you on
  defaults. Check after every edit.

### Who writes the file

| Client | When it writes | Hand edits on the host |
| --- | --- | --- |
| Emacs | once, and again only when its own generated default changes | survive |
| Scrutiny | on every connection, from the host's saved settings | are overwritten; change the host in Scrutiny |

A host used from both should be configured in Scrutiny, because its
rewrite drops what the Emacs client added.

### Emacs options

`scrutiny-agent-remote-setup` generates the file from these:

| Option | Default | Becomes |
| --- | --- | --- |
| host `:roots`, else `scrutiny-agent-remote-default-roots` | `("src")` | one `allow-root` per entry |
| `scrutiny-agent-remote-allow-write` | `t` | `allow-write` |
| `scrutiny-agent-remote-git-preset` | `"magit"` | `git-exec-preset` |
| `scrutiny-agent-remote-log` | `t` | `log` and `log-level` |

To write the file yourself, give the host a `:config` string;
`:config nil` sends no file. `:agent-args` adds flags on top of
whichever file is used. Flags and the file compose, they do not
replace, so a host that should be *narrower* than your default needs
its own `:config`, not extra `:agent-args`.

### Environment

The agent reads these from the environment the transport gives it:

| Variable | Used for |
| --- | --- |
| `HOME` | anchors every relative path (roots, config, log, caches) and is the default root. Unset, relative paths anchor under `/tmp` and there is no default root. |
| `PATH` | finding `git`, `cmake` and language servers. This is the non-interactive shell's `PATH`, which is usually shorter than your terminal's. |
| `TMPDIR` | where the short-lived credential sockets are created. |
| `GITREVIEWCORE_LOG` | a file for the language-server client's debug log ([section 4](#logs)). |

### Files the agent creates

| Path | What | When |
| --- | --- | --- |
| the `log` path, and `<log>.1` | the log and one rotated backup (rotation at 8 MiB) | when `log` is set |
| `<workspace>/.git/lsp-cache/compile-db/` | a generated compile database | C or C++ query on a CMake project without one |
| `<workspace>/.scrutiny-lsp/compile-db/` | the same, when the workspace is not a git repository | as above |
| `<workspace>/.git/lsp-cache/sourcekit-index-db/` | sourcekit-lsp's index database | Swift query on an Xcode project |
| `$TMPDIR/.scrutiny-cred-*.sock` | credential socket, removed after the git command | during a fetch, clone or push that may prompt |
| wherever the client says, under `$HOME` | diff cache and symbol index databases | when a client uses `diffcache.*` or `index.*` |

## 4. Safety

### The model

The agent's protection is a filter on what a *client* may ask for. It
is not an operating-system sandbox. Think of it as answering two
questions:

1. **Which paths may a request name?** The roots.
2. **What may be done there?** Reading always; writing with
   `allow-write`; git subcommands per the `git.exec` allowlist.

It does not confine the programs the agent starts. Git, language
servers and cmake run as you and can read and write whatever you can.

### The roots

Every path a request names is anchored under `$HOME` if relative,
resolved through symlinks, and must then lie inside a root. Otherwise
the request is refused with `PERMISSION_DENIED` before anything is
touched. A symlink inside a root that points outside it is therefore
refused.

This covers:

- every `fs.*` method, reads and writes;
- the repository of every `git.*` method, the directory `git.clone` and
  `git.ensureRepository` put a checkout in, and a `watch.head`;
- for `git.exec` and `git.spawn`: the directory the command runs in, a
  `GIT_INDEX_FILE` passed to it, and a remote named by path
  (`git fetch /srv/other.git`, `file://...`);
- the workspace of every `lsp.*` query, of `lsp.tunnelOpen` and of
  `index.create`, and the file a query is about.

It does not cover:

- **The agent's own storage.** The diff cache directory and the index
  database path are chosen by the client and kept under `$HOME`,
  outside any source root.
- **What a child process reads.** A language server opens whatever its
  project files point at (system headers, a virtualenv, `GOPATH`). Git
  reads your global configuration.
- **Parent repositories.** git finds `.git` in parent directories. A
  root nested inside a larger repository exposes that whole repository
  to `git.exec` commands run from inside the root.

How roots are set up:

- A relative `allow-root` is under `$HOME`.
- A root is stored after symlink resolution.
- A root that does not exist on the host is dropped with a warning.
- If none of your roots resolves, the root is `$HOME`. If `$HOME` does
  not resolve either, every request that names a path is denied.

### Writes

`allow-write` turns on `fs.writeFile`, `fs.mkdir`, `fs.delete`,
`fs.rename`, `fs.copy` and `fs.chmod`. It widens what may be done to a
path, never which paths are reachable. Without it those methods are not
even advertised, and the Emacs client saves through TRAMP instead,
which is slow, and the client says so.

`allow-write` governs `fs.*` only. A `git.exec` allowlist that includes
`checkout`, `commit` or `clean` changes files whether or not
`allow-write` is set. The typed `git.checkoutBranch`, `git.clone` and
`git.fetch` are always available inside the roots.

### Credentials

Git under the agent never gets a token in a URL, a config key or the
environment. When git or ssh asks for a password, the agent forwards
the prompt to the client and passes the answer straight to git. The
secret is on the host only while git reads it. It is redacted from the
agent log at every level.

### Logs

With `log` set, the agent records method names, paths, timings and
errors.

- Below `trace`, file contents and other content-bearing parameters
  are redacted.
- At `trace`, request parameters are logged in full, except
  credentials.
- The client can read the tail back (`logs.tail`; in Emacs,
  `M-x scrutiny-agent-remote-logs`).

The language-server client inside the agent has a debug log of its own.
It is off unless you start the agent with `GITREVIEWCORE_LOG=<path>` in
its environment. It includes the first few hundred bytes of
language-server messages, which can contain source text, so point it
somewhere private. Without it that component reports only warnings and
errors, on stderr.

### Programs the agent runs

| Program | When | Note |
| --- | --- | --- |
| `git` | git methods | your hooks and git configuration apply |
| a language server | first LSP query or tunnel for a workspace | runs the server's own build tooling (`cargo`, `go`, `swift build`) |
| `cmake` | a C or C++ query, or `--prepare-workspace`, when a CMake project has no compile database | executes the project's CMake scripts |

The last two mean that a language query on a checkout runs code from
that checkout. If you review untrusted code, keep a compile database in
the tree or keep `cmake` off the agent's `PATH`, and consider which
language servers you install.

## 5. Git

There are two git surfaces.

**Typed methods** are always on. They take fixed arguments and are what
Scrutiny uses: HEAD, repository metadata, remotes, branches, commits,
ahead/behind, diffs, a file at a revision, ancestry, branch checkout,
and clone and fetch with brokered credentials. Nothing to configure
beyond the roots.

**`git.exec`** runs a git subcommand of the client's choosing. It is
how magit, `vc` and `project.el` work over the agent. It is off until
you allow at least one subcommand, and is not advertised to clients
until then. Two companions come on with it and obey the same policy:
`git.spawn` (the same thing for long-running or interactive commands
such as `commit`, `rebase -i` and `push`) and `git.signal`.

The rest of this section is about `git.exec`.

### Choosing the allowlist

Three ways, which combine as a union:

```
git-exec-preset = read-only     # inspect only
git-exec-preset = magit         # everything magit needs
git-exec = log                  # or name subcommands one at a time
git-exec = status
```

| Choice | Grants | Use it when |
| --- | --- | --- |
| `read-only` preset | inspection subcommands, and the reading forms of four that can also write | the host is for review |
| `magit` preset | close to unrestricted git, including command execution | the client is you, and you develop on the host |
| individual `git-exec` lines | exactly the named subcommands, in every form | you want a minimal list and accept that anything else is slow |

#### The `read-only` preset

Allows these subcommands:

> blame, cat-file, check-attr, check-ignore, check-ref-format,
> count-objects, describe, diff, diff-files, diff-index, diff-tree,
> for-each-ref, grep, log, ls-files, ls-remote, ls-tree, merge-base,
> name-rev, patch-id, rev-list, rev-parse, shortlog, show, show-ref,
> status, var, verify-commit, verify-tag, version, whatchanged

and the *reading forms only* of four subcommands that can also write:

| Subcommand | Allowed |
| --- | --- |
| `config` | an explicit getter (`--get`, `--get-all`, `--get-regexp`, `--list`, ...) with scoping and formatting options only; never `--file` or `--blob` |
| `branch` | listing options only; a positional argument is accepted only together with `--list` |
| `tag` | the same rule, with `-l` or `--list` |
| `symbolic-ref` | exactly one name, with `--short` or `-q` |

`ls-remote` is in this set and contacts the remote.

#### The `magit` preset

Allows everything in `read-only`, and:

> add, am, apply, bisect, branch, bundle, checkout, checkout-index,
> cherry, cherry-pick, clean, commit, commit-tree, config, fetch,
> format-patch, hash-object, init, interpret-trailers, merge,
> merge-tree, mktree, mv, notes, pull, push, range-diff, read-tree,
> rebase, reflog, remote, request-pull, rerere, reset, restore, revert,
> rm, sparse-checkout, stash, stripspace, submodule, subtree, switch,
> symbolic-ref, tag, update-index, update-ref, worktree, write-tree

It also turns on `git-exec-editor`.

Be clear about what this preset is. `rebase --exec` runs a shell
command, and with editors enabled a request may name the program git
starts as its editor. That is what lets a commit message be written in
your own Emacs. It is also command execution on the host for whoever
controls the client. Grant it on hosts where the client is you.

#### Individual subcommands

A `git-exec = name` line grants that subcommand in every form. The
reading-forms restriction comes from the presets, not from individual
lines, so `git-exec = branch` allows branch creation and deletion.

A hand-built allowlist narrower than a preset costs the Emacs client
speed, not function: a refused command goes through TRAMP instead. Two
commands help build a minimal list:

- `M-x scrutiny-agent-magit-check` shows what a host will and will not
  run.
- `scrutiny-agent-magit-log-commands` records every command magit
  sends.

### What is always refused

A subcommand allowlist alone is not protection, because many git
options run a program or read an arbitrary file. Every `git.exec` and
`git.spawn` request is also checked argument by argument. A refusal
starts no process.

| Where | Refused |
| --- | --- |
| Before the subcommand | everything except `--no-pager`, `--paginate`, `--no-replace-objects`, `--literal-pathspecs`, `--no-optional-locks`, `--bare`, and `-c key=value` for an allowed key |
| Anywhere after it | `--exec-path`, `--upload-pack`, `--receive-pack`, `--config-env`, `--git-dir`, `--work-tree`, `--namespace`, `--ext-diff`, `--textconv`, `--output`, `--gpg-sign`, `--pathspec-from-file`, `-O<file>` |
| `diff` | `--no-index`; any absolute or `..` path argument |
| `grep` | `--no-index`, `-O`, `-f`, `--file`, `--open-files-in-pager` |
| `blame` | `--contents`, `--ignore-revs-file`, `-S` |
| `ls-files` | `-X`, `--exclude-from` |
| Network subcommands | a remote named by a local path outside the roots |

Things to know about the check:

- Long options are refused in every spelling git accepts, including
  abbreviations (`--upload-pa=...`).
- It errs toward refusing. A `grep` pattern written `-eOops` is turned
  away because it contains `O`. The cost of a false refusal is that one
  command takes the slow path.
- It does not cover the repository's own configuration and hooks. They
  are yours, and they run for every git command however it is started.

### `-c` keys

A request may pass `-c key=value` only for these keys, which affect
formatting or local behaviour:

> `advice.*`, `color.*`, `core.abbrev`, `core.commitgraph`,
> `core.preloadindex`, `core.quotepath`, `core.untrackedcache`,
> `diff.algorithm`, `diff.context`, `diff.mnemonicprefix`,
> `diff.noprefix`, `diff.renames`, `diff.submodule`, `gc.auto`,
> `i18n.logoutputencoding`, `log.date`, `log.showsignature`,
> `status.relativepaths`, `status.showuntrackedfiles`

Add more with `git-exec-config = section.key`, or a bare section name
for every key under it.

Never add a key that makes git run a program or reach the network:
`core.pager`, `core.editor`, `core.sshCommand`, `credential.helper`,
`alias.*`, `diff.external`, `*.textconv`, `http.*`.

### Environment variables

A request may set only these for the git it runs:

| Group | Variables |
| --- | --- |
| Index | `GIT_INDEX_FILE` (the path must be inside the roots) |
| Identity and dates | `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_AUTHOR_DATE`, `GIT_COMMITTER_NAME`, `GIT_COMMITTER_EMAIL`, `GIT_COMMITTER_DATE` |
| Behaviour | `GIT_OPTIONAL_LOCKS`, `GIT_REFLOG_ACTION`, `GIT_MERGE_AUTOEDIT`, `GIT_LITERAL_PATHSPECS`, `GIT_GLOB_PATHSPECS`, `GIT_NOGLOB_PATHSPECS`, `GIT_ICASE_PATHSPECS` |
| Locale and display | `LC_ALL`, `LC_MESSAGES`, `LC_CTYPE`, `LANG`, `LANGUAGE`, `TZ`, `INSIDE_EMACS`, `NO_COLOR`, `TERM` |
| Editors, only with `git-exec-editor` | `GIT_EDITOR`, `GIT_SEQUENCE_EDITOR`, `EDITOR`, `VISUAL` |

A request may unset any `GIT_*` variable. The agent always sets
`GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0` last, so a request cannot
undo them.

### How a command runs

- **Output** of each stream is capped at 16 MiB; the result says
  `truncated` when the cap applies.
- **Concurrency**: at most 8 `git.exec` commands run at once by
  default; more wait their turn.
- **No timeout**, but a client can cancel a running command, which
  kills git.
- **The request ends when git exits.** A hook that leaves a process in
  the background does not hold it open.
- **Credentials** for `fetch`, `pull`, `push`, `ls-remote`, `clone` and
  `submodule` are asked of the client, as in
  [section 4](#credentials).

## 6. Language servers

The agent starts language servers on the host, next to the code. The
servers must already be installed there. The agent installs nothing.

### Supported languages

| No. | Language | Server | Base arguments | Agent prepares the project |
| --- | --- | --- | --- | --- |
| 1 | Rust | `rust-analyzer` | none | no |
| 2 | Python | `pylsp` | none | no |
| 3 | JavaScript | `typescript-language-server` | `--stdio` | no |
| 4 | TypeScript | `typescript-language-server` | `--stdio` | no |
| 5 | Go | `gopls` | none | no |
| 6 | C++ | `clangd` | none | yes: compile database |
| 7 | C | `clangd` | none | yes: compile database |
| 8 | Swift | `sourcekit-lsp` | none | yes: Xcode index |

The number is how the protocol names the language. The set is compiled
in. There is no config key to add a language, choose a different server
for one, or pass a server extra flags; for any of that see the
developer's guide.

### How the agent finds a server

It looks for the server's file name in these directories, in order, and
takes the first one that is executable:

1. each directory on the agent's `PATH`, in order
2. `/usr/local/bin`
3. `/usr/bin`
4. `/opt/homebrew/bin`
5. `~/.cargo/bin`
6. `~/.local/bin`
7. `~/go/bin`

`sourcekit-lsp` has two more fallbacks on macOS, inside Xcode's
toolchain and the Command Line Tools.

`PATH` decides which copy runs, as it does in a shell. The fixed
directories only catch a server that `PATH` did not name. Two things go
wrong in practice:

- **The agent's `PATH` is not your terminal's.** A transport such as
  `ssh host` or `tsh ssh host sh` runs a non-interactive shell, which
  does not read `~/.bashrc`, and often not `~/.profile` either. Tool
  managers that set `PATH` there (nvm, pyenv, swiftly) are invisible to
  the agent. The dependable fix is a symlink in `~/.local/bin`.
- **The server needs its runtime too.** `typescript-language-server`
  needs `node`, `gopls` needs `go`, `rust-analyzer` needs `cargo`. The
  fixed directories help the agent find the *server*; the server finds
  its runtime through `PATH` alone. Symlink the runtime as well.

Test with the same transport the client uses:

```sh
tsh ssh devbox sh -c 'echo $PATH; command -v node go cargo clangd'
```

### Two ways a server is used

Which one applies decides where the server's configuration comes from.

| | Tunnel | Queries |
| --- | --- | --- |
| Used by | eglot in Emacs; any client that speaks LSP itself | Scrutiny; Emacs `scrutiny-agent-code-mode` (xref, eldoc, imenu) |
| Who speaks LSP to the server | the client | the agent |
| Server arguments | the base arguments above | the base arguments, plus what the agent works out for the project |
| Who configures the server | the client, and the project's own files | the project's own files only |
| Project preparation by the agent | none | for C, C++ and Swift |
| If no server is installed | an error | definition and references fall back to a text search; other queries fail |
| Server lifetime | until the client closes the tunnel | from first use until the agent exits; a server that dies is restarted by the next query |

#### The tunnel

The agent starts the server with its working directory at the workspace
and passes bytes through untouched. Everything you would do to
configure that server locally still applies, in two places:

- **In the project, on the host**: `compile_commands.json`, `.clangd`,
  `pyproject.toml`, `tsconfig.json`, `go.mod`, `Cargo.toml`.
- **In Emacs**: `eglot-workspace-configuration` and initialization
  options, which eglot sends through the tunnel as usual.

What you cannot do from the client is change the server program or its
command line. `eglot-server-programs` entries for a mode are used only
for non-remote buffers.

The server's stderr appears in the transport's stderr
(`*scrutiny-agent-stderr[HOST]*` in Emacs).

#### Queries

The agent runs its own LSP client and keeps one server per (workspace,
language).

- **Before starting a server** it prepares the workspace (below) and
  adds arguments accordingly.
- **It sends no client configuration.** It answers the server's
  requests for settings with "none", so only files in the project and
  on the host configure the server.
- **Each query carries the buffer's current text**, so unsaved edits
  are seen.
- **A server that has just started may still be indexing.** The agent
  retries an empty answer while the server reports progress: up to 20
  seconds if the server is quiet, up to 3 minutes while it keeps
  reporting build or index activity. A single request to the server
  times out after 30 seconds.
- **If definition or references still come back empty**, the agent
  returns a text search instead and labels it (`source: "text"`, with a
  `note` giving the reason), so a client never shows a text match as a
  semantic answer. Hover, symbols and folding have no fallback.
- **At most 6 queries run at once** across all workspaces; more wait.

`lsp.workspaceInfo` reports what the agent found for a workspace and
what is missing. Clients show its `notes` when results are thin.

### The workspace directory

The workspace is the directory the server is started in. Preparation
looks in that directory and one level below it, and there is one server
per workspace, so it should be the project root.

| Client | Passes |
| --- | --- |
| Scrutiny | the clone's root |
| Emacs, eglot | eglot's project root |
| Emacs, `scrutiny-agent-code-mode` | the nearest directory above the file that holds `.git` (see `scrutiny-agent-ui-workspace-markers`), found with one request per buffer; a file outside any repository uses its own directory |

### Workspace preparation

On the query path, before starting a server, the agent looks at the
project and works out what the server needs. For C and C++ that is a
compile database; for Swift, an index. The per-language sections give
the details. The result is what `lsp.workspaceInfo` returns:

| Field | Meaning |
| --- | --- |
| `source` | `found` (a database or index exists), `generated` (the agent made one), `package` (SwiftPM), `server` (the server configures itself), `none` |
| `crossFileCapable` | whether answers across files can be expected |
| `compileCommandsDir`, `indexStorePath` | what was found |
| `serverArguments` | what was added to the server's command line |
| `notes` | what is missing and how to fix it |

### Preparing a workspace by hand

The same step is a command, run in a shell on the host:

```sh
scrutiny-agent --prepare-workspace ~/src/proj                  # C/C++ and Swift
scrutiny-agent --prepare-workspace ~/src/proj --language cpp
scrutiny-agent --prepare-workspace --json                      # current directory
```

It does what the first query for that workspace would do, without
starting a server, prints what it found with the same notes a client
would show, and exits.

- **Use it** to pay for a cmake configure before the first query rather
  than during it, or to see why results are thin.
- **Languages**: `rust`, `python`, `javascript`, `typescript`, `go`,
  `cpp`, `c`, `swift`. Without `--language` it prepares C/C++ and
  Swift, the two that need it.
- **Output**: readable text, or with `--json` an array of the objects
  described above.
- **Exit status**: 0 when it ran, 1 when the directory does not exist,
  2 for a bad argument.
- **It can run `cmake`**, as a query can.
- **The roots do not apply.** You are running it yourself.

It prepares for the query path. A database it generates goes under
`.git/lsp-cache/`, where a server started through the tunnel does not
look.

## 7. Configuring each language server

Each section has the same parts: installing the server, what it needs
at run time, how to set the project up, where server settings go on
each path, and what to expect.

### Rust (1): rust-analyzer

- **Install**: `rustup component add rust-analyzer`. The rustup proxy
  lands in `~/.cargo/bin`, which the agent searches.
- **Needs at run time**: `cargo` on the agent's `PATH`, and the
  standard library sources for the same toolchain
  (`rustup component add rust-src`).
- **Project**: the workspace should be the directory that holds
  `Cargo.toml` (or `rust-project.json`). A file outside any crate gets
  little more than syntax.
- **Settings**: with eglot, under `:rust-analyzer` in
  `eglot-workspace-configuration`. On the query path, a
  `rust-analyzer.toml` in the project.
- **Expect**: the first query after a start waits while rust-analyzer
  loads the crate graph and indexes. The retry in
  [section 6](#queries) covers this.

### Python (2): pylsp

- **Install**: `pip install --user python-lsp-server` or
  `pipx install python-lsp-server`; both put `pylsp` in `~/.local/bin`.
  Debian and Ubuntu: `apt install python3-pylsp`.
- **Needs at run time**: the Python it was installed with.
- **Project**: pylsp resolves imports with the interpreter environment
  it runs in. To make a project's dependencies visible, either
  - install `pylsp` inside the project's virtualenv and put that
    `pylsp` first on the agent's `PATH` (or symlink it into
    `~/.local/bin`), or
  - with eglot only, point it at the environment:
    `:pylsp (:plugins (:jedi (:environment "/path/to/venv")))` in
    `eglot-workspace-configuration`.
- **Settings**: linters and formatters are pylsp plugins, configured in
  the project's `setup.cfg`, `tox.ini` or `pyproject.toml`. That works
  on both paths.
- **Expect**: pylsp does not implement workspace symbol search. That
  one query fails with `LSP_FAILED`; the others work.

### JavaScript (3) and TypeScript (4): typescript-language-server

- **Install**: `npm install -g typescript typescript-language-server`.
- **Needs at run time**: `node` on the agent's `PATH`. The server is a
  Node script. With nvm this usually means symlinks for both `node` and
  `typescript-language-server` in `~/.local/bin`.
- **Project**: a `tsconfig.json` or `jsconfig.json` at the project root
  defines what belongs to the project. Without one, each file is its
  own project and cross-file answers are poor. The server uses the
  project's own `node_modules/typescript` when present, so run
  `npm install` on the host.
- **Settings**: `tsconfig.json`; with eglot, also
  `eglot-workspace-configuration`.
- **Expect**: both languages use the same server program, but on the
  query path a JavaScript workspace and a TypeScript workspace are
  separate servers. `.tsx` and `.jsx` files are opened as React
  dialects. In Emacs, `tsx-ts-mode` is mapped to TypeScript.

### Go (5): gopls

- **Install**: `go install golang.org/x/tools/gopls@latest`. This
  writes to `~/go/bin`, which the agent searches.
- **Needs at run time**: `go` on the agent's `PATH`; gopls runs it.
  `~/go/bin` being searched for gopls does not put `go` itself on
  `PATH`.
- **Project**: the workspace must be inside a module (`go.mod`) or a
  workspace (`go.work`). Private modules need `GOPRIVATE` and
  credentials set up for the non-interactive shell.
- **Settings**: with eglot, under `:gopls` in
  `eglot-workspace-configuration`. On the query path gopls runs with
  its defaults.
- **Expect**: the first query on a module with many dependencies waits
  while gopls loads packages.

### C (7) and C++ (6): clangd

- **Install**: `apt install clangd`, or a release from the LLVM project
  in a directory on the agent's `PATH` (or `/usr/local/bin`).
- **Needs at run time**: the project's compiler, for its system
  headers.
- **Project**: clangd needs a compile database
  (`compile_commands.json`) to know each file's include paths and
  flags. Without one it understands only the current file, and
  definitions and references in other files come back empty.
  - CMake: configure with `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON`.
  - Make and others: `bear -- make`.
- **Settings**: a `.clangd` file in the project, or
  `~/.config/clangd/config.yaml` on the host. Both paths honour them.

**On the query path** the agent prepares the workspace before starting
clangd:

1. It always passes `--background-index --header-insertion=never
   --log=error`.
2. It looks for `compile_commands.json` in the workspace root, then in
   each non-hidden directory one level down. Among several it prefers
   `build`, `out`, `cmake-build-debug`, `cmake-build-release`, in that
   order, then the first by name. Result: `source: "found"`.
3. If there is none, but a directory one level down holds a
   `CMakeCache.txt`, it re-runs
   `cmake -DCMAKE_EXPORT_COMPILE_COMMANDS=ON` on that build directory.
   Result: `source: "generated"`.
4. If there is still none and the root has a `CMakeLists.txt`, it
   configures the project into `.git/lsp-cache/compile-db` (or
   `.scrutiny-lsp/compile-db` when there is no `.git`). Each cmake run
   is limited to 60 seconds.
5. With a database in hand, it passes `--compile-commands-dir=<dir>`
   and `--query-driver=<compilers>`, listing the compilers the database
   names by absolute path. That is what lets clangd find GCC's own
   system headers.

To configure this well:

- Keep one build directory named `build` with a compile database in it.
- Make sure the database names the compiler by absolute path (CMake
  does).
- If step 4 cannot configure your project unaided, because it needs a
  toolchain file or a package manager, configure it once yourself and
  the agent will find the result.
- Run `--prepare-workspace` once after cloning, so the first query does
  not wait for cmake.

**Through the tunnel** none of that happens. clangd searches the
ancestors of each source file, and a `build/` directory in each, for a
compile database on its own, so the usual layout works. There is
currently no way to pass `--query-driver` or another flag through the
tunnel; use `.clangd` or the host's `config.yaml` for what those can
express.

**Expect**: C and C++ use the same server program but are separate
languages to the agent, so a mixed project on the query path runs two
clangd processes.

### Swift (8): sourcekit-lsp

- **Install**: a Swift toolchain. On Linux, from swift.org or with
  swiftly; then symlink `sourcekit-lsp` into `~/.local/bin`. On macOS
  it ships with Xcode and the Command Line Tools, where the agent finds
  it without help.
- **Needs at run time**: the rest of the toolchain (`swift`,
  `swift-build`) beside it.
- **Project**, one of:
  - **SwiftPM package** (`Package.swift` at the workspace root):
    nothing to configure. sourcekit-lsp resolves and builds the package
    itself the first time, which can take minutes on a cold checkout.
    Running `swift build` on the host beforehand shortens the first
    wait.
  - **Xcode project** (`.xcodeproj` or `.xcworkspace` at the workspace
    root, macOS): sourcekit-lsp can only answer cross-file questions
    from Xcode's index. Build the project once in Xcode.
- **Settings**: none are sent by the agent beyond the index paths
  below.

**On the query path** the agent prepares the workspace:

- For an Xcode project it finds the matching index store under
  `~/Library/Developer/Xcode/DerivedData` and hands it to the server,
  keeping the server's own index database in
  `.git/lsp-cache/sourcekit-index-db`.
- When a repository has both an Xcode project with a built index and a
  `Package.swift`, the Xcode index is preferred.
- Without a `Package.swift` or an Xcode project at the workspace root,
  the server has nothing to index, and `lsp.workspaceInfo` says so.

**Expect**: on a cold SwiftPM checkout the agent waits while the server
reports build activity (up to 3 minutes per query) and falls back to
text search after that. Ask again once the build has finished.

### Emacs: mapping modes to languages

`scrutiny-agent-eglot-languages` maps major modes to the numbers above.
Add a mode to an existing entry to reuse a server for it:

```elisp
(setq scrutiny-agent-eglot-languages
      '(((rust-mode rust-ts-mode) . 1)
        ((python-mode python-ts-mode) . 2)
        ((js-mode js-ts-mode javascript-mode) . 3)
        ((typescript-mode typescript-ts-mode tsx-ts-mode) . 4)
        ((go-mode go-ts-mode) . 5)
        ((c++-mode c++-ts-mode) . 6)
        ((c-mode c-ts-mode objc-mode) . 7)   ; objc-mode added
        ((swift-mode swift-ts-mode) . 8)))
```

Set it before `scrutiny-agent-remote-setup`, or call
`scrutiny-agent-eglot-setup` again afterwards. When the TRAMP host name
differs from the configured host name, give the host `:tramp-host`.

## 8. Checking a running agent

Do this after every change to the config file. A typo does not stop the
agent from starting; it leaves you on defaults.

| Look at | Tells you | In Emacs |
| --- | --- | --- |
| Startup lines on the agent's stderr | the config file read, the roots, whether writes are on, the full `git.exec` list, and any warning about a bad line | `*scrutiny-agent-stderr[HOST]*` |
| `meta.hello` and `meta.capabilities` | canonical roots, `writable`, which config files loaded and which could not be read, the path of each language server. A method that is switched off is absent from `capabilities`. | `M-x scrutiny-agent-info` |
| `fs.selftest` | whether reading `/etc/passwd` is refused, through the same checks a client request gets | |
| `lsp.workspaceInfo`, or `--prepare-workspace` | what the agent found for a project and what is missing | |
| `logs.tail` | recent requests, timings and errors | `M-x scrutiny-agent-remote-logs` |

Emacs also has:

- `M-x scrutiny-agent-remote-status`: what is active and what is still
  on TRAMP.
- `M-x scrutiny-agent-magit-check`: what git a host will run.
- `M-x scrutiny-agent-verify`: drives every advertised operation and
  reports pass, fail or skip.

The Emacs client warns at connect when the agent did not load the
config the client sent. Take that warning seriously: the agent is then
read-only, without `git.exec`, and rooted at `$HOME`.

## 9. Recipes

Code review only: read-only, two trees, git inspection.

```
allow-root = src
allow-root = /srv/repos
git-exec-preset = read-only
log = .scrutiny-agent/agent.log
log-level = warn
```

Development from Emacs: saves and magit over the agent.

```
allow-root = work
allow-write
git-exec-preset = magit
git-exec-config = merge.conflictstyle
```

Editing allowed, git limited to inspection and fetch. Commits then go
through TRAMP.

```
allow-root = work
allow-write
git-exec-preset = read-only
git-exec = fetch
```

A minimal hand-built git allowlist.

```
allow-root = /srv/repos
git-exec = log
git-exec = status
git-exec = diff
```

Site policy plus personal additions.

```
config = /etc/scrutiny-agent/site.conf
allow-root = scratch
```

## 10. Troubleshooting

### Configuration and access

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| Everything works but is slow in Emacs | The agent came up without its config (read-only, no `git.exec`), so operations go through TRAMP | Read the connect warning and the startup lines; fix the config path or its contents |
| `PERMISSION_DENIED ... outside the agent's allowed roots` | The path, repository or workspace is not under a root after symlink resolution | Add the directory with `allow-root` |
| A new `allow-root` has no effect | It did not resolve on the host and was dropped with a warning | Check the startup lines; create the directory or fix the spelling |
| A setting has no effect | The key is misspelt, so it was ignored with a warning | Check the startup lines |
| The log stays empty | `log-level off`, or a misspelt level (reported on stderr) | A relative `log` path is under `$HOME`; check the transport's stderr |

### Git

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| `git subcommand 'x' is not in this agent's git.exec allowlist` | Narrow allowlist | Add `git-exec = x`, or accept the TRAMP fallback |
| `config setting '...' is not permitted` | A `-c` key outside the allowed set | Add it with `git-exec-config` if it is a formatting key |
| A fetch or `ls-remote` of a local repository is refused | The remote's path is outside the roots | Add its directory as a root |
| A commit from magit cannot open an editor | Editors are not enabled | Use the `magit` preset, or add `git-exec-editor` |

### Language servers

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| `language server not installed: clangd` (tunnel) | Not found in the search list | Install it, or symlink it into `~/.local/bin`; check the agent's `PATH` |
| `could not create language server ... -- to fix: ...` (queries) | The same | The message names the package to install |
| The wrong version of a server runs | An earlier directory on the agent's `PATH` has another copy | `meta.capabilities` shows the path chosen; reorder `PATH` or remove the copy |
| Server starts, then exits at once | Its runtime (`node`, `go`, `cargo`) is not on the agent's `PATH` | Run the `command -v` check from section 6 over the same transport |
| C++ definitions work in-file only | No compile database, or it is not where the agent looks | Run `--prepare-workspace` and read the notes; put the database in `build/` |
| The first C++ query takes a minute | The agent is running cmake | Run `--prepare-workspace` once beforehand |
| Results labelled as text search | No server, the server answered nothing, or it was still indexing | The `note` says which; for indexing, ask again shortly |
| Swift answers nothing in an Xcode project | No index in DerivedData | Build once in Xcode, then reconnect |
| Python imports are unresolved | pylsp runs outside the project's virtualenv | See the Python section |

## 11. Limits

For reference. None of these is configurable.

| Limit | Value |
| --- | --- |
| Requests running at once | 16 |
| `git.exec` and other normal-lane requests at once | 8 |
| Clone, fetch and index runs at once | 2 |
| Language queries at once | 6 |
| `git.exec` output per stream | 16 MiB |
| Wait for a credential answer from the client | 120 seconds |
| One request to a language server | 30 seconds |
| Retry of an empty language answer | 20 seconds quiet, 3 minutes while the server reports activity |
| One cmake run during preparation | 60 seconds |
| Text-search fallback | 20,000 files, 1 MiB per file, 500 results |
| Directory watches (Linux only) | 2,048 directories |
| Log rotation | at 8 MiB, one backup |
