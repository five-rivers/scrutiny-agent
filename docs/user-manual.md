# scrutiny-agent user manual

This manual is for whoever looks after an agent on a host and wants to
shape what it does there: the directories it can reach, whether it
writes, the git commands it runs, and the language servers it starts.
It describes the agent built from this tree (version 0.2.0,
protocol 1).

If you would like a working setup quickly, the
[Quick start](#2-quick-start) and the section for each language you use
are probably enough. The rest is here for when you want to look
something up.

| Part | Sections |
| --- | --- |
| Getting going | [1. Overview](#1-overview), [2. Quick start](#2-quick-start) |
| Reference | [3. Configuration](#3-configuration), [4. Safety](#4-safety), [5. Git](#5-git), [6. Language servers](#6-language-servers), [7. Configuring each language server](#7-configuring-each-language-server) |
| Operating | [8. Checking a running agent](#8-checking-a-running-agent), [9. Recipes](#9-recipes), [10. Troubleshooting](#10-troubleshooting), [11. Limits](#11-limits) |

A few neighbouring documents may also be useful:

- [emacs/README.md](../emacs/README.md) covers the Emacs client, its
  options and what each operation costs.
- `man/scrutiny-agent.1` and `man/scrutiny-agent.conf.5` are the
  reference pages for the flags and the file format.
- [protocol.md](protocol.md) is the wire API, and the authority on it.
- [developer-guide.md](developer-guide.md) describes how the agent
  works inside, and how to add or improve a language server.

## 1. Overview

### What the agent is

`scrutiny-agent` is a process that a client starts on a remote host,
next to your code. The clients are Scrutiny (the macOS review app) and
the Emacs client in `emacs/`. The client reaches the host over a
transport you choose, such as `ssh host`, `tsh ssh host sh` or
`kubectl exec -i pod -- sh`, and everything it does travels over that
one connection.

Three things about the agent explain most of what follows:

- It runs as you. The agent, the git it runs and the language servers
  it starts all have your permissions on the host.
- It has no network listener. It speaks JSON-RPC on its stdin and
  stdout, and lives for as long as the connection does.
- Its policy is settled when it starts. A client can ask what the agent
  allows, but cannot change it.

### What it does for a client

| Area | What the client gets | Shaped by |
| --- | --- | --- |
| Files | read, list and stat; optionally write, rename and delete | `allow-root`, `allow-write` |
| Git, typed | HEAD, branches, commits, diffs, a file at a revision, clone, fetch | `allow-root` |
| Git, general | any allowed subcommand (`git.exec`), which is what magit uses | the `git-exec` keys, `allow-root` |
| Language servers | definitions, references, hover and symbols, or a raw LSP tunnel for eglot | `allow-root`, and what is installed on the host |
| Indexing, caches, watches | a symbol index, a diff cache, HEAD and directory watches | `allow-root` |

### Defaults

With no configuration at all, the agent starts in a cautious posture:

| Setting | Default | What that means |
| --- | --- | --- |
| Roots | `$HOME` | requests can reach anything under your home directory, and nothing outside it |
| Writes | off | no file is created, changed or deleted through `fs.*` |
| `git.exec` | off | only the typed git methods are served |
| Logging | off | nothing is written |

Both clients install a config file that adjusts these. The file the
Emacs client generates, for instance, narrows the roots to `~/src`,
turns writes on and enables the `magit` git preset. It is worth knowing
what your client wrote, and [section 8](#8-checking-a-running-agent)
shows how to read it back.

## 2. Quick start

You will rarely start the agent yourself: the client copies the binary
and a config file to the host and starts it for you. What is left to
you is choosing the policy and installing language servers.

1. Choose a policy. For day-to-day development, something like this
   works well, and it is what the Emacs client generates by default:

   ```
   allow-root = src
   allow-write
   git-exec-preset = magit
   log = scrutiny-agent.log
   ```

   For hosts used only for review, the [Recipes](#9-recipes) have a
   narrower starting point.

2. Put it in place. In Emacs you can set the options described in
   [section 3](#emacs-options), or give the host a `:config` string. In
   Scrutiny, the host's settings hold it. You can also edit
   `~/.scrutiny-agent/scrutiny-agent.conf` on the host directly; Emacs
   keeps hand edits, while Scrutiny writes over them.

3. Install the language servers you want on the host, somewhere the
   agent's `PATH` reaches. [Section 7](#7-configuring-each-language-server)
   has the usual command for each. To see what the agent will see, it
   helps to ask over the same transport the client uses:

   ```sh
   ssh devbox sh -c 'echo $PATH; command -v clangd pylsp gopls node cargo'
   ```

4. Reconnect. The policy is read at startup, so a change takes effect
   on the next connection. Afterwards you may like to read back what
   the agent is doing ([section 8](#8-checking-a-running-agent)).

5. For C or C++ projects, preparing the workspace once ahead of time
   spares the first query a wait:

   ```sh
   ~/.scrutiny-agent/scrutiny-agent-0.2.0-x86_64 --prepare-workspace ~/src/proj
   ```

   The client installs the binary in the install directory under the
   name `scrutiny-agent-<version>-<arch>`.

## 3. Configuration

### Command line

```
scrutiny-agent --rpc-stdio [options]         serve one client on stdin/stdout
scrutiny-agent --prepare-workspace [dir] [--language <name>] [--json]
scrutiny-agent --version                     print "<version> proto <n>"
scrutiny-agent --help
```

These are the options for the serving mode. Each one is also a
config-file key, spelled without the leading dashes.

| Option | Value | Meaning |
| --- | --- | --- |
| `--config` | path | Read options from a file. Repeatable; a relative path is taken under `$HOME`. |
| `--allow-root` | path | Add a root. Repeatable. See [section 4](#the-roots). |
| `--allow-write` | none | Serve the `fs.*` write methods. |
| `--git-exec` | subcommand | Allow one git subcommand through `git.exec`. Repeatable. |
| `--git-exec-preset` | `read-only` or `magit` | Allow a named set. See [section 5](#choosing-the-allowlist). |
| `--git-exec-config` | `section.key` or `section` | An extra key a request may pass with `-c`. Repeatable. |
| `--git-exec-editor` | none | Let a request choose the editor git runs. The `magit` preset turns this on. |
| `--log` | path | Append a log here. A relative path is taken under `$HOME`. |
| `--log-level` | `off` `error` `warn` `info` `debug` `trace` | Defaults to `info` once `--log` is given. |

`--prepare-workspace` has its own description in
[section 6](#preparing-a-workspace-by-hand).

### The config file

During bootstrap, clients write `<install-dir>/scrutiny-agent.conf` on
the host and start the agent with `--config` pointing at it. The
install directory is `~/.scrutiny-agent` unless you chose another.

```
# one "key = value" per line; "#" starts a comment
allow-root = src            # relative paths anchor under $HOME
allow-root = /srv/repos
allow-write                 # a bare key means "true"
git-exec-preset = magit
log = scrutiny-agent.log
log-level = info
```

How the file is read:

- Keys are the flags without their leading dashes. Flags and file lines
  feed the same table, so whatever can be set one way can be set the
  other.
- The repeatable keys add up: `allow-root`, `git-exec`,
  `git-exec-preset`, `git-exec-config` and `config`.
- The single-valued keys keep the last value given: `log`, `log-level`,
  `allow-write` and `git-exec-editor`.
- A boolean key is true when written bare, and false with `false`,
  `no` or `0`.
- `config = path` reads another file at that point. There is no cycle
  detection, so a file that includes itself will not end well.
- A value cannot contain `#`, since that begins a comment.
- A mistake is reported rather than fatal. An unknown key, a value the
  agent cannot use, or a file it cannot read becomes a line on the
  agent's stderr, and the agent carries on with what it understood.
  That keeps one stale line from locking you out. The other side of
  that kindness is that a typo quietly leaves a setting at its default,
  which is why a quick look after editing is worthwhile.

### Who writes the file

| Client | When it writes | Hand edits on the host |
| --- | --- | --- |
| Emacs | once, and again only when its own generated default changes | are kept |
| Scrutiny | on every connection, from the host's saved settings | are replaced, so the host's settings in Scrutiny are the place to make changes |

If a host is used from both, configuring it in Scrutiny tends to be the
smoother choice, because Scrutiny's rewrite replaces what the Emacs
client added.

### Emacs options

`scrutiny-agent-remote-setup` builds the file from these:

| Option | Default | Becomes |
| --- | --- | --- |
| the host's `:roots`, or else `scrutiny-agent-remote-default-roots` | `("src")` | one `allow-root` line per entry |
| `scrutiny-agent-remote-allow-write` | `t` | `allow-write` |
| `scrutiny-agent-remote-git-preset` | `"magit"` | `git-exec-preset` |
| `scrutiny-agent-remote-log` | `t` | `log` and `log-level` |

If you would rather write the file yourself, give the host a `:config`
string; `:config nil` sends no file at all. `:agent-args` adds flags on
top of whichever file is in use. Flags and the file add to one another
rather than replacing each other, so for a host that should be
*narrower* than your default, a `:config` of its own is the way to get
there.

### Environment

The agent takes these from the environment the transport gives it:

| Variable | What it is used for |
| --- | --- |
| `HOME` | Anchors every relative path (roots, config, log, caches) and is the default root. Without it, relative paths anchor under `/tmp` and there is no default root. |
| `PATH` | Finding `git`, `cmake` and language servers. This is the `PATH` of a non-interactive shell, which is often shorter than the one in your terminal. |
| `TMPDIR` | Where the short-lived credential sockets are created. |
| `GITREVIEWCORE_LOG` | A file for the language-server client's debug log ([section 4](#logs)). |

### Files the agent creates

| Path | What it is | When it appears |
| --- | --- | --- |
| the `log` path, and `<log>.1` | the log, and one rotated backup (rotation happens at 8 MiB) | when `log` is set |
| `<workspace>/.git/lsp-cache/compile-db/` | a generated compile database | a C or C++ query on a CMake project that has none |
| `<workspace>/.scrutiny-lsp/compile-db/` | the same, for a workspace that is not a git repository | as above |
| `<workspace>/.git/lsp-cache/sourcekit-index-db/` | sourcekit-lsp's index database | a Swift query on an Xcode project |
| `$TMPDIR/.scrutiny-cred-*.sock` | a credential socket, removed when the git command ends | during a fetch, clone or push that may prompt |
| a location the client chooses, under `$HOME` | diff cache and symbol index databases | when a client uses `diffcache.*` or `index.*` |

## 4. Safety

### The model

The agent's protection is a filter on what a *client* may ask for,
rather than an operating-system sandbox. One way to picture it is as
two questions the agent asks of every request:

1. Which paths may this request name? That is what the roots answer.
2. What may be done there? Reading is always available; writing comes
   with `allow-write`; git subcommands follow the `git.exec` allowlist.

The programs the agent starts are a separate matter. Git, language
servers and cmake run as you, and can read and write whatever you can.

### The roots

Every path a request names is anchored under `$HOME` if it is relative,
resolved through symlinks, and then compared with the roots. A path
that ends up outside them is declined with `PERMISSION_DENIED` before
anything is touched. Because symlinks are resolved first, a link inside
a root that points outside it is declined as well.

The roots apply to:

- every `fs.*` method, for reads and writes alike;
- the repository of every `git.*` method, the directory `git.clone` and
  `git.ensureRepository` place a checkout in, and a `watch.head`;
- for `git.exec` and `git.spawn`, the directory the command runs in, a
  `GIT_INDEX_FILE` passed to it, and a remote that is named by path
  (`git fetch /srv/other.git`, `file://...`);
- the workspace of every `lsp.*` query, of `lsp.tunnelOpen` and of
  `index.create`, along with the file a query is about.

A few things sit outside their reach, and are worth having in mind:

- The agent's own storage. The diff cache directory and the index
  database path are chosen by the client and kept under `$HOME`, apart
  from any source root.
- What a child process reads. A language server opens whatever its
  project files point at (system headers, a virtualenv, `GOPATH`), and
  git reads your global configuration.
- Parent repositories. git looks for `.git` in parent directories, so a
  root nested inside a larger repository lets `git.exec` commands run
  from that root see the whole repository.

How the roots themselves are established:

- A relative `allow-root` is taken under `$HOME`.
- Each root is stored after its symlinks are resolved.
- A root that does not exist on the host is left out, with a note on
  stderr.
- If none of your roots resolves, the root becomes `$HOME`. If `$HOME`
  does not resolve either, requests that name a path are declined.

### Writes

`allow-write` turns on `fs.writeFile`, `fs.mkdir`, `fs.delete`,
`fs.rename`, `fs.copy` and `fs.chmod`. It widens what may be done to a
path, and leaves the set of reachable paths as it was. Without it those
methods are not advertised at all, and the Emacs client saves through
TRAMP instead, which is slower; the client lets you know when that is
happening.

`allow-write` concerns `fs.*` only. A `git.exec` allowlist that
includes `checkout`, `commit` or `clean` changes files whether or not
`allow-write` is set, and the typed `git.checkoutBranch`, `git.clone`
and `git.fetch` are always available inside the roots.

### Credentials

Git under the agent is never handed a token in a URL, a config key or
the environment. When git or ssh asks for a password, the agent passes
the prompt to the client and gives the answer straight to git. The
secret is on the host only for the moment git reads it, and it is
redacted from the agent's log at every level.

### Logs

With `log` set, the agent records method names, paths, timings and
errors.

- Below `trace`, file contents and other content-bearing parameters are
  redacted.
- At `trace`, request parameters are logged in full, apart from
  credentials.
- The client can read the tail back (`logs.tail`; in Emacs,
  `M-x scrutiny-agent-remote-logs`).

The language-server client inside the agent keeps a debug log of its
own, which stays off until you ask for it by starting the agent with
`GITREVIEWCORE_LOG=<path>` in its environment. That log includes the
first few hundred bytes of language-server messages, which can contain
source text, so a private location suits it best. Without the variable,
that component reports only warnings and errors, on stderr.

### Programs the agent runs

| Program | When | Worth knowing |
| --- | --- | --- |
| `git` | for the git methods | your hooks and git configuration apply as usual |
| a language server | on the first LSP query or tunnel for a workspace | the server may run its own build tooling (`cargo`, `go`, `swift build`) |
| `cmake` | on a C or C++ query, or `--prepare-workspace`, when a CMake project has no compile database | configuring a project runs that project's CMake scripts |

Taken together, the last two mean that a language query on a checkout
can run code from that checkout. If you review code you would rather
not run, keeping a compile database in the tree, or leaving `cmake` off
the agent's `PATH`, avoids the cmake step, and you may want to think
about which language servers you install on such a host.

## 5. Git

The agent offers git in two forms.

The **typed methods** are always available. They take fixed arguments,
and they are what Scrutiny uses: HEAD, repository metadata, remotes,
branches, commits, ahead and behind counts, diffs, a file at a
revision, ancestry, branch checkout, and clone and fetch with brokered
credentials. Beyond the roots, there is nothing to configure for them.

**`git.exec`** runs a git subcommand of the client's choosing, which is
how magit, `vc` and `project.el` work over the agent. It stays off, and
unadvertised, until you allow at least one subcommand. Two companions
arrive with it and follow the same policy: `git.spawn`, which is the
same idea for long-running or interactive commands such as `commit`,
`rebase -i` and `push`, and `git.signal`.

The rest of this section is about `git.exec`.

### Choosing the allowlist

There are three ways to say what is allowed, and they add together:

```
git-exec-preset = read-only     # inspect only
git-exec-preset = magit         # everything magit needs
git-exec = log                  # or name subcommands one at a time
git-exec = status
```

| Choice | What it grants | A good fit when |
| --- | --- | --- |
| the `read-only` preset | inspection subcommands, plus the reading forms of four that can also write | the host is for review |
| the `magit` preset | close to the whole of git, including the ability to run commands | you are the client, and you develop on the host |
| individual `git-exec` lines | the named subcommands, in every form | you would like a minimal list, and are content for anything else to be slower |

#### The `read-only` preset

It allows these subcommands:

> blame, cat-file, check-attr, check-ignore, check-ref-format,
> count-objects, describe, diff, diff-files, diff-index, diff-tree,
> for-each-ref, grep, log, ls-files, ls-remote, ls-tree, merge-base,
> name-rev, patch-id, rev-list, rev-parse, shortlog, show, show-ref,
> status, var, verify-commit, verify-tag, version, whatchanged

and the *reading forms* of four subcommands that are also able to
write:

| Subcommand | What is allowed |
| --- | --- |
| `config` | an explicit getter (`--get`, `--get-all`, `--get-regexp`, `--list` and the like) with scoping and formatting options; `--file` and `--blob` are not included |
| `branch` | listing options; a positional argument is accepted together with `--list` |
| `tag` | the same, with `-l` or `--list` |
| `symbolic-ref` | one name, with `--short` or `-q` |

`ls-remote` is part of this set, and it does contact the remote.

#### The `magit` preset

It allows everything in `read-only`, and also:

> add, am, apply, bisect, branch, bundle, checkout, checkout-index,
> cherry, cherry-pick, clean, commit, commit-tree, config, fetch,
> format-patch, hash-object, init, interpret-trailers, merge,
> merge-tree, mktree, mv, notes, pull, push, range-diff, read-tree,
> rebase, reflog, remote, request-pull, rerere, reset, restore, revert,
> rm, sparse-checkout, stash, stripspace, submodule, subtree, switch,
> symbolic-ref, tag, update-index, update-ref, worktree, write-tree

It also turns on `git-exec-editor`.

It helps to see this preset for what it is. `rebase --exec` runs a
shell command, and with editors enabled a request can name the program
git starts as its editor. That second ability is what lets you write a
commit message in your own Emacs. It also means that whoever controls
the client can run commands on the host, so the preset suits hosts
where the client is you.

#### Individual subcommands

A `git-exec = name` line grants that subcommand in all its forms. The
reading-forms distinction belongs to the presets, so `git-exec =
branch` on its own allows creating and deleting branches too.

An allowlist narrower than a preset costs the Emacs client some speed
rather than any function, because a command the agent declines goes
through TRAMP instead. Two commands can help when building a small
list:

- `M-x scrutiny-agent-magit-check` shows what a host will and will not
  run.
- `scrutiny-agent-magit-log-commands` records each command magit sends.

### What is declined in every case

An allowlist of subcommands would not be enough by itself, since many
git options run a program or read a file of the caller's choosing. So
each `git.exec` and `git.spawn` request is also looked at argument by
argument, and a request that is declined starts no process.

| Where | What is declined |
| --- | --- |
| Before the subcommand | anything other than `--no-pager`, `--paginate`, `--no-replace-objects`, `--literal-pathspecs`, `--no-optional-locks`, `--bare`, and `-c key=value` for an allowed key |
| Anywhere after it | `--exec-path`, `--upload-pack`, `--receive-pack`, `--config-env`, `--git-dir`, `--work-tree`, `--namespace`, `--ext-diff`, `--textconv`, `--output`, `--gpg-sign`, `--pathspec-from-file`, `-O<file>` |
| `diff` | `--no-index`; an absolute or `..` path argument |
| `grep` | `--no-index`, `-O`, `-f`, `--file`, `--open-files-in-pager` |
| `blame` | `--contents`, `--ignore-revs-file`, `-S` |
| `ls-files` | `-X`, `--exclude-from` |
| Network subcommands | a remote named by a local path outside the roots |

A few notes on how the check behaves:

- Long options are recognised in every spelling git accepts,
  abbreviations included (`--upload-pa=...`).
- When in doubt it declines. A `grep` pattern written `-eOops` is
  turned away because it contains `O`. The price of that caution is
  that the occasional harmless command takes the slower path.
- The repository's own configuration and hooks are outside its scope.
  They are yours, and they run for every git command however it is
  started.

### `-c` keys

A request may pass `-c key=value` for the following keys, all of which
affect formatting or local behaviour:

> `advice.*`, `color.*`, `core.abbrev`, `core.commitgraph`,
> `core.preloadindex`, `core.quotepath`, `core.untrackedcache`,
> `diff.algorithm`, `diff.context`, `diff.mnemonicprefix`,
> `diff.noprefix`, `diff.renames`, `diff.submodule`, `gc.auto`,
> `i18n.logoutputencoding`, `log.date`, `log.showsignature`,
> `status.relativepaths`, `status.showuntrackedfiles`

You can add to the list with `git-exec-config = section.key`, or with a
bare section name for every key under it.

When adding keys, the ones to leave out are those that make git run a
program or reach the network, because they would undo the checks above:
`core.pager`, `core.editor`, `core.sshCommand`, `credential.helper`,
`alias.*`, `diff.external`, `*.textconv` and `http.*`.

### Environment variables

A request may set these for the git it runs:

| Group | Variables |
| --- | --- |
| Index | `GIT_INDEX_FILE` (its path is checked against the roots) |
| Identity and dates | `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_AUTHOR_DATE`, `GIT_COMMITTER_NAME`, `GIT_COMMITTER_EMAIL`, `GIT_COMMITTER_DATE` |
| Behaviour | `GIT_OPTIONAL_LOCKS`, `GIT_REFLOG_ACTION`, `GIT_MERGE_AUTOEDIT`, `GIT_LITERAL_PATHSPECS`, `GIT_GLOB_PATHSPECS`, `GIT_NOGLOB_PATHSPECS`, `GIT_ICASE_PATHSPECS` |
| Locale and display | `LC_ALL`, `LC_MESSAGES`, `LC_CTYPE`, `LANG`, `LANGUAGE`, `TZ`, `INSIDE_EMACS`, `NO_COLOR`, `TERM` |
| Editors, with `git-exec-editor` | `GIT_EDITOR`, `GIT_SEQUENCE_EDITOR`, `EDITOR`, `VISUAL` |

A request may also unset any `GIT_*` variable. The agent sets
`GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0` after everything else, so
those two stay as they are.

### How a command runs

- The output of each stream is capped at 16 MiB, and the result carries
  `truncated` when the cap was reached.
- Up to 8 `git.exec` commands run at once by default; further ones wait
  for a turn.
- There is no timeout, though a client can cancel a running command,
  which ends git.
- The request finishes when git exits. A hook that leaves something
  running in the background does not keep it open.
- Credentials for `fetch`, `pull`, `push`, `ls-remote`, `clone` and
  `submodule` are asked of the client, as described under
  [Credentials](#credentials).

## 6. Language servers

The agent starts language servers on the host, beside the code. It
relies on the servers already being installed there, and does not
install anything itself.

### Supported languages

| No. | Language | Server | Base arguments | Does the agent prepare the project? |
| --- | --- | --- | --- | --- |
| 1 | Rust | `rust-analyzer` | none | no |
| 2 | Python | `pylsp` | none | no |
| 3 | JavaScript | `typescript-language-server` | `--stdio` | no |
| 4 | TypeScript | `typescript-language-server` | `--stdio` | no |
| 5 | Go | `gopls` | none | no |
| 6 | C++ | `clangd` | none | yes, a compile database |
| 7 | C | `clangd` | none | yes, a compile database |
| 8 | Swift | `sourcekit-lsp` | none | yes, the Xcode index |

The number is how the protocol refers to the language. The set is
compiled in, so there is no config key for adding a language, choosing
a different server for one, or passing a server extra flags. The
developer's guide describes how to make those changes in the source.

### How the agent finds a server

The agent looks for the server's file name in these places, in order,
and uses the first executable it finds:

1. each directory on the agent's `PATH`, in order
2. `/usr/local/bin`
3. `/usr/bin`
4. `/opt/homebrew/bin`
5. `~/.cargo/bin`
6. `~/.local/bin`
7. `~/go/bin`

On macOS, `sourcekit-lsp` has two further fallbacks, inside Xcode's
toolchain and the Command Line Tools.

So `PATH` decides which copy runs, much as it would in a shell, and the
fixed directories are there for a server that `PATH` did not mention.
Two situations come up often enough to be worth describing:

- The agent's `PATH` is usually not the one in your terminal. A
  transport such as `ssh host` or `tsh ssh host sh` runs a
  non-interactive shell, which does not read `~/.bashrc` and often not
  `~/.profile` either. Tool managers that set `PATH` there (nvm, pyenv,
  swiftly) are then out of the agent's sight. A symlink in
  `~/.local/bin` is a dependable way around that.
- A server often needs its runtime as well. `typescript-language-server`
  needs `node`, `gopls` needs `go`, and `rust-analyzer` needs `cargo`.
  The fixed directories help the agent find the *server*; the server
  then looks for its runtime through `PATH` alone, so a symlink for the
  runtime may be needed too.

A quick way to see where things stand is to ask over the same transport
the client uses:

```sh
tsh ssh devbox sh -c 'echo $PATH; command -v node go cargo clangd'
```

### Two ways a server is used

Which of the two applies tells you where the server's configuration
comes from.

| | Tunnel | Queries |
| --- | --- | --- |
| Used by | eglot in Emacs, and any client that speaks LSP itself | Scrutiny, and Emacs `scrutiny-agent-code-mode` (xref, eldoc, imenu) |
| Who speaks LSP to the server | the client | the agent |
| Server arguments | the base arguments above | the base arguments, plus what the agent works out for the project |
| Who configures the server | the client, together with the project's own files | the project's own files |
| Project preparation by the agent | none | for C, C++ and Swift |
| If no server is installed | an error | definition and references fall back to a text search; other queries report a failure |
| Server lifetime | until the client closes the tunnel | from first use until the agent exits; a server that stops is started again by the next query |

#### The tunnel

The agent starts the server with its working directory at the workspace
and passes bytes through without looking at them. Everything you would
do to configure that server locally still applies, in two places:

- In the project, on the host: `compile_commands.json`, `.clangd`,
  `pyproject.toml`, `tsconfig.json`, `go.mod`, `Cargo.toml`.
- In Emacs: `eglot-workspace-configuration` and initialization options,
  which eglot sends through the tunnel as it normally would.

The server program and its command line are the one part that is not
adjustable from the client; `eglot-server-programs` entries for a mode
apply to non-remote buffers only.

The server's stderr arrives in the transport's stderr, which in Emacs
is the buffer `*scrutiny-agent-stderr[HOST]*`.

#### Queries

Here the agent runs its own LSP client, and keeps one server for each
pair of workspace and language.

- Before starting a server, the agent prepares the workspace (described
  below) and adds arguments to suit.
- It sends no client configuration. When the server asks for settings,
  the agent answers "none", so the files in the project and on the host
  are what configure the server.
- Each query carries the buffer's current text, so unsaved edits are
  taken into account.
- A server that has only just started may still be indexing. The agent
  retries an empty answer while the server is reporting progress: for
  up to 20 seconds if the server is quiet, and up to 3 minutes while it
  keeps reporting build or index activity. A single request to the
  server is given 30 seconds.
- If definition or references still come back empty, the agent returns
  a text search instead and labels it (`source: "text"`, with a `note`
  giving the reason), so a client can tell a text match from a semantic
  answer. Hover, symbols and folding have no such fallback.
- Up to 6 queries run at once across all workspaces; others wait.

`lsp.workspaceInfo` reports what the agent found for a workspace and
what it could not find. Clients show its `notes` when results look
thin.

### The workspace directory

The workspace is the directory the server is started in. Preparation
looks in that directory and one level below it, and there is one server
per workspace, so the project root is the natural choice.

| Client | What it passes |
| --- | --- |
| Scrutiny | the clone's root |
| Emacs, eglot | eglot's project root |
| Emacs, `scrutiny-agent-code-mode` | the nearest directory above the file that holds `.git` (see `scrutiny-agent-ui-workspace-markers`), found with one request per buffer; a file outside any repository uses its own directory |

### Workspace preparation

On the query path, before starting a server, the agent looks over the
project and works out what the server will need. For C and C++ that is
a compile database, and for Swift an index. The per-language sections
have the details. What it learns is what `lsp.workspaceInfo` returns:

| Field | Meaning |
| --- | --- |
| `source` | `found` (a database or index exists), `generated` (the agent made one), `package` (SwiftPM), `server` (the server configures itself), `none` |
| `crossFileCapable` | whether answers across files can be expected |
| `compileCommandsDir`, `indexStorePath` | what was found |
| `serverArguments` | what was added to the server's command line |
| `notes` | what is missing, and a suggestion for supplying it |

### Preparing a workspace by hand

The same step is available as a command, for a shell on the host:

```sh
scrutiny-agent --prepare-workspace ~/src/proj                  # C/C++ and Swift
scrutiny-agent --prepare-workspace ~/src/proj --language cpp
scrutiny-agent --prepare-workspace --json                      # current directory
```

It does what the first query for that workspace would do, without
starting a server, prints what it found along with the notes a client
would show, and exits.

- It is handy for getting a cmake configure out of the way before the
  first query, and for seeing why results look thin.
- The languages are `rust`, `python`, `javascript`, `typescript`, `go`,
  `cpp`, `c` and `swift`. Without `--language` it prepares C/C++ and
  Swift, which are the two that benefit.
- The output is readable text, or with `--json` an array of the objects
  described above.
- The exit status is 0 when preparation ran, 1 when the directory does
  not exist, and 2 for an argument it did not recognise.
- Like a query, it may run `cmake`.
- The roots are not consulted, since you are running it yourself.

It prepares for the query path. A database it generates is placed under
`.git/lsp-cache/`, which a server started through the tunnel does not
search.

## 7. Configuring each language server

Each section has the same parts, so they are easy to compare:
installing the server, what it needs when it runs, how the project is
best laid out, where settings go on each path, and what to expect.

### Rust (1): rust-analyzer

- **Install.** `rustup component add rust-analyzer`. The rustup proxy
  lands in `~/.cargo/bin`, which is one of the places the agent looks.
- **At run time** it uses `cargo`, which therefore needs to be on the
  agent's `PATH`, and the standard library sources for the same
  toolchain (`rustup component add rust-src`).
- **Project.** It works best when the workspace is the directory that
  holds `Cargo.toml` (or `rust-project.json`). A file outside any crate
  gets little beyond syntax.
- **Settings.** With eglot, under `:rust-analyzer` in
  `eglot-workspace-configuration`. On the query path, a
  `rust-analyzer.toml` in the project.
- **What to expect.** The first query after a start waits while
  rust-analyzer loads the crate graph and indexes. The retry described
  under [Queries](#queries) is there for this.

### Python (2): pylsp

- **Install.** `pip install --user python-lsp-server` or
  `pipx install python-lsp-server`; both place `pylsp` in
  `~/.local/bin`. On Debian and Ubuntu, `apt install python3-pylsp`.
- **At run time** it uses the Python it was installed with.
- **Project.** pylsp resolves imports with the interpreter environment
  it runs in. Two ways to let it see a project's dependencies:
  - install `pylsp` inside the project's virtualenv, and arrange for
    that `pylsp` to come first on the agent's `PATH` (a symlink in
    `~/.local/bin` works when nothing earlier provides one); or
  - with eglot, point it at the environment through
    `eglot-workspace-configuration`:
    `:pylsp (:plugins (:jedi (:environment "/path/to/venv")))`.
    This one is available through the tunnel only.
- **Settings.** Linters and formatters are pylsp plugins, configured in
  the project's `setup.cfg`, `tox.ini` or `pyproject.toml`, which works
  on both paths.
- **What to expect.** pylsp does not offer workspace symbol search, so
  that one query reports `LSP_FAILED`; the others work.

### JavaScript (3) and TypeScript (4): typescript-language-server

- **Install.** `npm install -g typescript typescript-language-server`.
- **At run time** it uses `node`, since the server is a Node script.
  With nvm this usually comes down to symlinks for both `node` and
  `typescript-language-server` in `~/.local/bin`.
- **Project.** A `tsconfig.json` or `jsconfig.json` at the project root
  tells the server what belongs to the project. Without one, each file
  is treated as a project of its own and cross-file answers suffer. The
  server uses the project's own `node_modules/typescript` when there is
  one, so an `npm install` on the host helps.
- **Settings.** `tsconfig.json`; with eglot,
  `eglot-workspace-configuration` as well.
- **What to expect.** Both languages share one server program, though
  on the query path a JavaScript workspace and a TypeScript workspace
  get a server each. `.tsx` and `.jsx` files are opened as their React
  dialects. In Emacs, `tsx-ts-mode` is mapped to TypeScript.

### Go (5): gopls

- **Install.** `go install golang.org/x/tools/gopls@latest`. This
  writes to `~/go/bin`, which is one of the places the agent looks.
- **At run time** it runs `go`, which needs to be on the agent's
  `PATH`. Finding gopls in `~/go/bin` does not put `go` itself on
  `PATH`.
- **Project.** gopls expects the workspace to be inside a module
  (`go.mod`) or a workspace (`go.work`). Private modules rely on
  `GOPRIVATE` and credentials being available to the non-interactive
  shell.
- **Settings.** With eglot, under `:gopls` in
  `eglot-workspace-configuration`. On the query path gopls runs with
  its defaults.
- **What to expect.** The first query on a module with many
  dependencies waits while gopls loads packages.

### C (7) and C++ (6): clangd

- **Install.** `apt install clangd`, or a release from the LLVM project
  placed in a directory on the agent's `PATH` (or in `/usr/local/bin`).
- **At run time** it consults the project's compiler for its system
  headers.
- **Project.** clangd learns each file's include paths and flags from a
  compile database (`compile_commands.json`). Without one it
  understands the current file only, and definitions and references in
  other files come back empty. The usual ways to produce one:
  - with CMake, configure with `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON`;
  - with Make and others, `bear -- make`.
- **Settings.** A `.clangd` file in the project, or
  `~/.config/clangd/config.yaml` on the host. Both paths respect them.

On the query path, the agent prepares the workspace before starting
clangd:

1. It passes `--background-index --header-insertion=never --log=error`
   in every case.
2. It looks for `compile_commands.json` in the workspace root, and then
   in each non-hidden directory one level down. If there are several,
   it prefers `build`, `out`, `cmake-build-debug` and
   `cmake-build-release`, in that order, and otherwise takes the first
   by name. The result is `source: "found"`.
3. If none turns up, but a directory one level down holds a
   `CMakeCache.txt`, it re-runs
   `cmake -DCMAKE_EXPORT_COMPILE_COMMANDS=ON` on that build directory.
   The result is `source: "generated"`.
4. If there is still none, and the root has a `CMakeLists.txt`, it
   configures the project into `.git/lsp-cache/compile-db` (or
   `.scrutiny-lsp/compile-db` when there is no `.git`). Each cmake run
   is given up to 60 seconds.
5. With a database in hand, it passes `--compile-commands-dir=<dir>`
   and `--query-driver=<compilers>`, naming the compilers the database
   lists by absolute path. This is what allows clangd to find GCC's own
   system headers.

A few habits make this go smoothly:

- A single build directory named `build`, with a compile database in
  it, is the layout the agent finds most readily.
- It helps when the database names the compiler by absolute path, which
  CMake does.
- If step 4 cannot configure your project without help, perhaps because
  it needs a toolchain file or a package manager, configuring it once
  yourself is enough; the agent will pick up the result.
- Running `--prepare-workspace` once after cloning moves the cmake wait
  out of the first query.

Through the tunnel, none of that preparation takes place. clangd
searches the ancestors of each source file, and a `build/` directory in
each, for a compile database by itself, so the usual layout works there
too. There is not yet a way to pass `--query-driver` or other flags
through the tunnel; `.clangd` or the host's `config.yaml` cover what
those files can express.

One more thing to expect: C and C++ share a server program but are
separate languages to the agent, so a mixed project on the query path
runs two clangd processes.

### Swift (8): sourcekit-lsp

- **Install.** A Swift toolchain. On Linux, from swift.org or with
  swiftly, with a symlink for `sourcekit-lsp` in `~/.local/bin`. On
  macOS it comes with Xcode and the Command Line Tools, where the agent
  finds it unaided.
- **At run time** it uses the rest of the toolchain (`swift`,
  `swift-build`) alongside it.
- **Project.** One of two shapes:
  - A SwiftPM package (`Package.swift` at the workspace root) needs no
    configuration. sourcekit-lsp resolves and builds the package itself
    the first time, which can take a few minutes on a cold checkout. A
    `swift build` on the host beforehand shortens that first wait.
  - An Xcode project (`.xcodeproj` or `.xcworkspace` at the workspace
    root, on macOS). Here sourcekit-lsp answers cross-file questions
    from Xcode's index, so building the project once in Xcode gives it
    what it needs.
- **Settings.** The agent sends none beyond the index paths described
  next.

On the query path, the agent prepares the workspace:

- For an Xcode project, it finds the matching index store under
  `~/Library/Developer/Xcode/DerivedData` and hands it to the server,
  keeping the server's own index database in
  `.git/lsp-cache/sourcekit-index-db`.
- When a repository has both an Xcode project with a built index and a
  `Package.swift`, the Xcode index is preferred.
- When the workspace root has neither a `Package.swift` nor an Xcode
  project, the server has nothing to index, and `lsp.workspaceInfo`
  says so.

What to expect: on a cold SwiftPM checkout the agent waits while the
server reports build activity, for up to 3 minutes per query, and
offers a text search after that. Asking again once the build has
finished usually brings the semantic answer.

### Emacs: mapping modes to languages

`scrutiny-agent-eglot-languages` maps major modes to the numbers above.
Adding a mode to an existing entry is how to reuse a server for it:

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

It takes effect when set before `scrutiny-agent-remote-setup`, or when
`scrutiny-agent-eglot-setup` is called again afterwards. If the TRAMP
host name differs from the configured host name, the host's
`:tramp-host` tells the client how they relate.

## 8. Checking a running agent

A look at the running agent after changing its config file is time well
spent, because a mistyped line does not stop the agent from starting;
it leaves that setting at its default.

| Where to look | What it tells you | In Emacs |
| --- | --- | --- |
| The startup lines on the agent's stderr | the config file that was read, the roots, whether writes are on, the full `git.exec` list, and a note about any line it could not use | `*scrutiny-agent-stderr[HOST]*` |
| `meta.hello` and `meta.capabilities` | the canonical roots, `writable`, which config files loaded and which could not be read, and the path of each language server. A method that is switched off is absent from `capabilities`. | `M-x scrutiny-agent-info` |
| `fs.selftest` | whether a read of `/etc/passwd` is declined, using the same checks a client request goes through | |
| `lsp.workspaceInfo`, or `--prepare-workspace` | what the agent found for a project, and what it could not find | |
| `logs.tail` | recent requests, timings and errors | `M-x scrutiny-agent-remote-logs` |

Emacs offers a few more:

- `M-x scrutiny-agent-remote-status` shows what is active and what is
  still going through TRAMP.
- `M-x scrutiny-agent-magit-check` shows which git commands a host will
  run.
- `M-x scrutiny-agent-verify` exercises every advertised operation and
  reports pass, fail or skip for each.

The Emacs client also mentions at connect time when the agent did not
load the config the client sent. That message is a useful one to
follow up, because in that state the agent is read-only, without
`git.exec`, and rooted at `$HOME`.

## 9. Recipes

A host for code review: read-only, two trees, git inspection.

```
allow-root = src
allow-root = /srv/repos
git-exec-preset = read-only
log = scrutiny-agent.log
log-level = warn
```

Development from Emacs: saves and magit over the agent.

```
allow-root = work
allow-write
git-exec-preset = magit
git-exec-config = merge.conflictstyle
```

Editing allowed, with git kept to inspection and fetch. Commits then go
through TRAMP.

```
allow-root = work
allow-write
git-exec-preset = read-only
git-exec = fetch
```

A small hand-built git allowlist.

```
allow-root = /srv/repos
git-exec = log
git-exec = status
git-exec = diff
```

Site policy, with personal additions.

```
config = /etc/scrutiny-agent/site.conf
allow-root = scratch
```

## 10. Troubleshooting

### Configuration and access

| What you see | A likely reason | Something to try |
| --- | --- | --- |
| Everything works, but slowly, in Emacs | The agent came up without its config (read-only, no `git.exec`), so operations are going through TRAMP | The connect message and the startup lines say what was loaded; the config path or its contents are the usual place to look |
| `PERMISSION_DENIED ... outside the agent's allowed roots` | The path, repository or workspace is not under a root once symlinks are resolved | Adding the directory with `allow-root` |
| A new `allow-root` seems to have no effect | It did not resolve on the host, and was left out with a note | The startup lines mention it; creating the directory or correcting the spelling |
| A setting seems to have no effect | The key was misspelt, so it was set aside with a note | The startup lines mention it |
| The log stays empty | `log-level off`, or a misspelt level (reported on stderr) | A relative `log` path is under `$HOME`; the transport's stderr has any note about the level |

### Git

| What you see | A likely reason | Something to try |
| --- | --- | --- |
| `git subcommand 'x' is not in this agent's git.exec allowlist` | A narrow allowlist | Adding `git-exec = x`, or leaving it to the TRAMP fallback |
| `config setting '...' is not permitted` | A `-c` key outside the allowed set | Adding it with `git-exec-config`, if it is a formatting key |
| A fetch or `ls-remote` of a local repository is declined | The remote's path is outside the roots | Adding its directory as a root |
| A commit from magit cannot open an editor | Editors are not enabled | The `magit` preset, or `git-exec-editor` |

### Language servers

| What you see | A likely reason | Something to try |
| --- | --- | --- |
| `language server not installed: clangd` (tunnel) | It was not found in the search list | Installing it, or a symlink in `~/.local/bin`; the agent's `PATH` is worth a look |
| `could not create language server ... -- to fix: ...` (queries) | The same | The message names the package to install |
| A different version of a server runs than you expected | An earlier directory on the agent's `PATH` has another copy | `meta.capabilities` shows the path that was chosen; reordering `PATH` or removing the other copy |
| A server starts, then exits straight away | Its runtime (`node`, `go`, `cargo`) is not on the agent's `PATH` | The `command -v` check from section 6, over the same transport |
| C++ definitions work within a file only | There is no compile database, or it is somewhere the agent does not look | `--prepare-workspace` and its notes; a database in `build/` |
| The first C++ query takes about a minute | The agent is running cmake | `--prepare-workspace` once beforehand |
| Results are labelled as a text search | No server, an empty answer from the server, or indexing still under way | The `note` says which; for indexing, asking again a little later |
| Swift returns nothing in an Xcode project | There is no index in DerivedData yet | Building once in Xcode, then reconnecting |
| Python imports are unresolved | pylsp is running outside the project's virtualenv | The Python section has two ways to connect them |

## 11. Limits

These are collected here for reference. They are fixed in the source
rather than configurable.

| Limit | Value |
| --- | --- |
| Requests running at once | 16 |
| `git.exec` and other normal-lane requests at once | 8 |
| Clone, fetch and index runs at once | 2 |
| Language queries at once | 6 |
| `git.exec` output per stream | 16 MiB |
| Wait for a credential answer from the client | 120 seconds |
| One request to a language server | 30 seconds |
| Retry of an empty language answer | 20 seconds when quiet, 3 minutes while the server reports activity |
| One cmake run during preparation | 60 seconds |
| Text-search fallback | 20,000 files, 1 MiB per file, 500 results |
| Directory watches (Linux only) | 2,048 directories |
| Log rotation | at 8 MiB, with one backup |
