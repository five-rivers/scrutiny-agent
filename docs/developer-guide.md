# scrutiny-agent developer's guide

For people changing the agent: adding a language server, improving
support for one that is already there, or adding a method. It describes
the code in this tree (agent 0.2.0, protocol 1) and names the functions
involved, so read it with the source open.

| If you want to | Read |
| --- | --- |
| Understand how the agent works | Part I, sections 1 to 6 |
| Work on git | [7. Git and libgit2](#7-git-and-libgit2) |
| Understand how language servers are run | [8. Language servers](#8-language-servers), [9. Server by server](#9-server-by-server) |
| Add a language server | [10. Adding a language server](#10-adding-a-language-server) |
| Fix or improve an existing one | [11. Improving an existing server](#11-improving-an-existing-server) |
| Add a method | [12. Adding a method or a feature](#12-adding-a-method-or-a-feature) |
| Build, test, debug | [13. Build and test](#13-build-and-test), [14. Debugging](#14-debugging) |

Related documents:

- [protocol.md](protocol.md): the wire API. It is normative; where this
  guide and that file disagree about the wire, that file wins and this
  guide has a bug.
- [user-manual.md](user-manual.md): configuration, from the operator's
  side.
- `handoff/HANDOFF.md`: measurements and the open work list for the
  Emacs performance rework.

Ground rules for contributions: the agent is C++; tooling is Python,
shell and Emacs Lisp; do not introduce Rust. If something looks wrong,
prove it with a test before fixing it.

---

# Part I: How the agent works

## 1. Architecture

### Components

| Directory | What it is |
| --- | --- |
| `agent/main.cpp` | The executable, one translation unit of about 6,250 lines: framing, dispatch, lanes, the writer, path authorisation, the `git.exec` policy, tunnels, the credential broker, startup. |
| `core/` | GitReviewCore, a C++ library with a C API (`core/include/GitReviewCore.h`, prefix `grc_`): the LSP client, workspace preparation, the text-search fallback, the indexer, the SQLite caches, fs helpers, the HEAD watcher. Scrutiny's Mac app links the same library in-process. |
| `core/src/GitManipBridge.cpp` | A C API (prefix `gm_`) over gitmanip, used by the typed git methods. |
| `gitmanip/` | A C++23 wrapper over libgit2. |
| `emacs/` | The Emacs client. `scrutiny-agent.el` is the wire client; the other files build on it. |
| `tests/` | `conformance/conformance.py` (the wire contract), `test_*.py` (the pytest behaviour suite), `scrutiny/` (a stdlib-only Python client both use). |
| `docker/`, `scripts/` | Release and host builds. |

The agent calls only the two C APIs. Nothing in `agent/main.cpp`
includes a C++ header from `core/` or `gitmanip/`. Keep it that way: it
is what lets the Mac app and the agent share one core.

### Where things are in `agent/main.cpp`

The file is in sections, each introduced by a `// ---- name ----`
banner. In order:

| Section banner | Holds |
| --- | --- |
| Diagnostics logger | `logWrite`, `logOn`, redaction |
| Priority lanes | `Lane`, `defaultLaneFor` |
| Frame size / cap, Base64 | `g_frameCap`, encoding helpers |
| Cancellation registry | `CancelRegistry`, `g_cancel` |
| Reading framed input | `readFrame` |
| Writer thread | `Writer` |
| Compression, Response path | `respondEnvelope`, `Responder` |
| git serialization | `GitGuard` |
| Methods | `handleHello`, the typed git handlers |
| Raw git utilities | `runProc`, `runGit`, `runGitEnv` |
| git.exec policy | `gitExecPermitted` and its tables, `handleGitExec` |
| Filesystem sandbox | `resolveRoot`, `resolveAndAuthorize`, `fs.*` reads |
| Directory watches | `DirWatcher`, `fsBarrier` |
| fs metadata and writes | the rest of `fs.*` |
| LSP session manager | `lspSessionFor`, the `lsp.*` query handlers |
| LSP tunnel | `Tunnel`, `handleTunnelOpen`, `tunnelSend` |
| Workspace indexer, HEAD watch | `index.*`, `watch.*` |
| Credential broker | `CredBroker`, `runGitBrokered`, askpass mode |
| git.spawn | `handleGitSpawn`, `git.signal` |
| Agent-side DiffCache | `diffcache.*` |
| Paths a request names | `kPathParams`, `dispatch` |
| Work queue + worker pool | `WorkQueue`, `workerLoop` |
| Reader | `handleIncoming` |
| Startup options | `applyOption`, `prepareWorkspaceMain`, `main` |

### One process, one connection

```
            client (Scrutiny, Emacs)
                    |
     transport: ssh / tsh ssh host sh / kubectl exec / sh
                    |  stdin                      stdout ^
 +------------------v------------------------------------|---------+
 |  reader thread (main)                          writer thread    |
 |    readFrame -> handleIncoming                  3 lane queues,  |
 |      |  notifications: handled here             highest first   |
 |      |  requests: Job -> WorkQueue                    ^         |
 |      v                                                |         |
 |  WorkQueue: interactive | normal (8) | bulk (2)       |         |
 |      |                                                |         |
 |      v                                                |         |
 |  16 worker threads -- dispatch(method) -- Responder --+         |
 |      |          |            |                                  |
 |   gm_* (libgit2)  git subprocess   grc_lsp_* (LSPClient)        |
 |                                         |                       |
 |  per tunnel: stdin thread, stdout thread --(lsp.tunnelRecv)-----+
 |  DirWatcher thread (inotify) --------------(fs.changed)---------+
 |  HEAD watcher threads ---------------------(watch.headChanged)--+
 |  credential broker thread per brokered op -(cred.request)-------+
 +-----------------------------------------------------------------+
        |                 |                      |
      git             language servers        cmake (compile db)
```

The agent's lifetime is the connection's. EOF on stdin is the only
thing that ends it. No state survives between connections apart from
files on disk: the log, the caches, generated compile databases.

### Invariants

The code depends on these. Break one and something subtle fails.

- **stdout is the protocol.** Only the writer thread writes it. Nothing
  else may print to stdout, including libraries and child processes,
  and a child's stdin is never the agent's stdin. The core replaces
  spdlog's default logger, which writes to stdout, at load time for
  this reason (`LogInitializer` in `GitReviewCore.cpp`).
- **Policy is set before threads exist.** `g_allowedRoots`,
  `g_allowWrite`, `g_gitExecAllowed` and the rest are written in
  `main()` before the pool starts and read without locks afterwards. Do
  not add a method that changes them at run time.
- **Every path a client names is checked against the roots**, in the
  handler itself (`fs.*`, `git.exec`) or by the `kPathParams` table
  that `dispatch()` applies (everything else). Section 6.
- **`capabilities` is exhaustive.** A method the process will not serve
  is not listed in `meta.hello`. Clients route on that list.
- **Never hide a reason.** Errors carry the cause and, where there is
  one, the fix (`lspInstallHint`). A degraded answer says that it is
  degraded (`source: "text"` plus a `note`).

### The life of one request

Following `git.headSha` from the wire and back:

1. The reader's `readFrame()` returns one JSON body.
2. `handleIncoming()` sees an `id` and a `method`, picks a lane
   (`defaultLaneFor`, or the request's own `lane`), and pushes a `Job`
   on `g_queue`.
3. A worker in `workerLoop()` takes it, checks it was not cancelled
   while queued, and calls `dispatch()`.
4. `dispatch()` finds `git.headSha` in `kPathParams`, resolves and
   authorises `path`, and calls `dispatchAuthorized()` with the
   canonical path.
5. `handleHeadSha()` opens the repository through `gm_*`, reads HEAD,
   and calls `rsp.result(...)`.
6. `respondEnvelope()` serialises, compresses and chunks if needed, and
   queues frames on the writer under the request's lane.
7. The writer thread writes them to stdout.

## 2. Wire protocol

[protocol.md](protocol.md) has the full contract. This section maps it
to the code.

### Bootstrap

Before any frame, the client gets a binary and a config onto the host
through the transport's shell, in six marker-terminated steps
(`__SCRA_PROBE__`, `__SCRA_ST__`, `__SCRA_INST__`, `__SCRA_VERIFY__`,
`__SCRA_CFG__`, `__SCRA_EXEC__`). The logic is the client's
(`scrutiny-agent.el`; search for `__SCRA_`). The agent's only part is
`--version`, which prints `<version> proto <n>` and is what the verify
step checks.

### Framing

`Content-Length: N\r\n\r\n`, then N bytes of UTF-8 JSON, as in LSP.

| Direction | Code | Behaviour |
| --- | --- | --- |
| Reading | `readFrame()`, reader thread only | The header name is matched case-insensitively. A header block without `Content-Length` is `FrameStatus::Malformed`: the reader sends a null-id `INVALID_REQUEST` and carries on. Only EOF ends the session, because a stray login banner on a shell pipe must not look like a closed transport. |
| Writing | `Writer::loop()` | Adds the header and flushes after every frame. |

The frame cap is negotiated in `meta.hello`, clamped to 64 to 256 KiB,
default 128 KiB (`g_frameCap`).

### Handshake

`handleHello()` checks the protocol version, records the frame cap and
whether the client accepts `deflate`, and builds the reply:

| Field | Source | Content |
| --- | --- | --- |
| `capabilities` | the list in `handleHello` | The methods served. `git.exec`, `git.spawn` and `git.signal` only when the allowlist is non-empty; the six `fs.*` write methods only with `--allow-write`. |
| `features` | `kFeatures` | Behaviours inside methods, which a method list cannot express. `fs.watch` and `fs.changed.ordered` are compiled in on Linux only. |
| `fileSystemAccess`, `config` | `addHelloFacts` | What a client would otherwise spend a second round trip asking for. |

The hello reply itself is always sent plain (`t_plainReply`).
Compression is switched on before the reply is queued, so a client that
pipelines its first request behind the hello gets a deterministic
encoding.

### Large and compressed responses

`respondEnvelope()` is the single exit for every response:

- within the cap and not compressed: one frame;
- otherwise: base64 `rpc.chunk` notifications (each at most
  `cap - 4096` bytes of base64), followed by a final
  `{ streamed: true, bytes }`, with `encoding: "deflate"` when the
  payload is a zlib stream.

With `deflate` negotiated, any response of 1024 bytes or more is
compressed (zlib level 4) and therefore chunked, even when it would
have fitted in one frame. Compression is skipped when it saves less
than about an eighth. Tunnel output is compressed per notification from
512 bytes (`z: true`). Each compressed unit is a complete zlib stream;
nothing is stateful.

`dumpSafe()` serialises with invalid UTF-8 replaced by U+FFFD, so
emitting a response cannot throw on binary content. Methods that must
carry exact bytes use base64 fields.

### Errors

`enum RpcError`, 1000 to 1007.

| Code | Use it for |
| --- | --- |
| `PERMISSION_DENIED` (1005) | Policy only: outside the roots, a refused `git.exec` argument, writes disabled. Clients offer "allow this" on it. |
| `NOT_FOUND` (1001) | A path or id that does not exist; an unknown method. |
| `INVALID_REQUEST` (1002) | A missing or mistyped parameter; a malformed frame. |
| `GIT_FAILED` (1003), `LSP_FAILED` (1004) | The subsystem ran and failed. |
| `CANCELLED` (1007) | The request was cancelled. |
| `INTERNAL` (1000) | Anything else, including an uncaught C++ exception in a handler, which `workerLoop` turns into `agent exception: <what>`. |

A non-zero git exit in `git.exec` is a *result*, not an error.

## 3. Messaging model

Three kinds of message, in both directions.

### Requests

A request has an `id`, a `method`, optional `params`, and an optional
top-level `lane`. The `id` may be a number or a string; internally it
is keyed by its JSON dump (`idKey`). The reader turns each request into
a `Job` and pushes it on the work queue. It never runs a request
itself.

A client may send any number of requests without waiting. Replies come
back in completion order and are matched by `id`. There is no batch
method: a burst of frames is the batch.

### Notifications the agent receives

These have no `id` and get no reply. They run **on the reader thread**,
in arrival order, which is the point: their order is the wire order.

| Notification | Handler | Why on the reader |
| --- | --- | --- |
| `$/cancelRequest` | `g_cancel.cancel` | must overtake queued work |
| `lsp.tunnelSend` | `tunnelSend()` | arrival order is the byte order |
| `index.cancel` | sets the indexer's flag | must not queue behind the run it cancels |
| `watch.stop` | `stopWatch()` | cheap |

Any other notification is ignored. A handler added here must not block,
because it stalls the whole connection. `tunnelSend` is the deliberate
exception: it blocks when a tunnel's 8 MiB input queue is full, to push
back on a client that outruns the server.

### Notifications the agent sends

All are queued on the interactive lane, so they are not stuck behind a
bulk response. The exception is `rpc.chunk`, which travels on its
request's lane.

| Notification | Sent from | Meaning |
| --- | --- | --- |
| `rpc.chunk` | the responding worker | a piece of a large or compressed response |
| `lsp.tunnelRecv` | the tunnel's stdout thread | bytes from a language server or a `git.spawn` command |
| `lsp.tunnelClosed` | the tunnel's stdout thread, or `tunnelSend` for an unknown id | the process ended |
| `fs.changed` | the DirWatcher thread | a watched directory changed |
| `cred.request` | a credential broker thread | git is asking for a secret |
| `watch.headChanged` | a HEAD watcher thread | `.git/HEAD` was rewritten |
| `index.progress` | the worker running `index.run` | indexing progress |

### Ordering guarantees

- **Tunnel bytes keep their order in both directions.** One reader
  thread enqueues sends, one stdin thread per tunnel drains them, one
  stdout thread per tunnel produces receives, one writer serialises
  frames.
- **`fs.changed` arrives before the reply that caused it.** A handler
  that changes the filesystem calls `fsBarrier()` before
  `rsp.result(...)`. The barrier makes the watcher drain inotify and
  queue its notifications, on the interactive lane, ahead of the reply.
  This holds for `fs.*` writes, `git.exec` and the close of a
  `git.spawn`. Linux only. The barrier gives up silently after 500 ms.
- **Nothing else is ordered.** Two requests have no defined order of
  execution or reply. A client that needs B after A waits for A.

### The credential round trip

The one place where the agent asks the client a question.

```
client                       agent                    git / ssh
  | git.fetch {authOpId}      |                          |
  |-------------------------->| start CredBroker (unix   |
  |                           | socket in $TMPDIR)       |
  |                           | run git with GIT_ASKPASS |
  |                           | = this binary ---------->|
  |                           |                          | needs a password:
  |                           |<-- exec agent "<prompt>" |
  |                           |    connects to socket    |
  | cred.request {credId,     |                          |
  |   prompt, authOpId}       |                          |
  |<--------------------------|                          |
  | cred.provide {credId,     |                          |
  |   value}                  |                          |
  |-------------------------->| value -> askpass child   |
  |                           |   -> stdout ------------>|
  | result                    |<------------ git exits --|
  |<--------------------------|                          |
```

- `cred.provide` defaults to the interactive lane, because a worker is
  blocked waiting for it.
- The broker waits 120 seconds for an answer.
- The same binary is the askpass helper: `main()` checks for
  `SCRUTINY_CRED_SOCK` with exactly one argument before parsing
  anything else.

## 4. Execution model

### Threads

| Thread | Count | Does |
| --- | --- | --- |
| reader | 1 (the main thread) | `readFrame`, `handleIncoming` |
| workers | 16 (`kPoolSize`) | `workerLoop` -> `dispatch` |
| writer | 1 | the only writer of stdout |
| tunnel stdin, tunnel stdout | 2 per open tunnel | pipe a child process |
| DirWatcher | 0 or 1 | inotify, started on the first watch |
| HEAD watcher | 1 per `watch.head` | in `core/src/fs/HeadWatcher.cpp` |
| credential broker | 1 per brokered git operation | accepts the askpass child |
| LSPClient reader | 1 per query-path server | in `core/src/lsp/Process.cpp` |

### Lanes

`WorkQueue` holds three FIFO queues. A worker takes the first runnable
job from the highest-priority lane that has a free slot
(`takeRunnableLocked`).

| Lane | Slot cap | Default for |
| --- | --- | --- |
| interactive | 16 (the pool) | everything not listed below |
| normal | 8 | `git.exec`, `lsp.tunnelOpen`, `meta.debug`, `cred.selftest` |
| bulk | 2 | `index.run`, `git.clone`, `git.fetch`, `git.ensureRepository` |

`defaultLaneFor()` assigns the default; a request's top-level `lane`
overrides it.

There is one further cap that cuts across lanes: **at most `kLspSlots`
(6) language queries run at once.** They stay on the interactive lane,
but a query that cannot get a slot is stepped over rather than blocking
the requests queued behind it. Without this, slow queries could hold
every worker.

The writer has the same three lanes and sends the highest-priority
ready frame at every frame boundary. Chunks are separate frames, so an
interactive reply can pass between the chunks of a bulk one.

### Handlers are synchronous

A worker is held for the whole call. `git.exec` holds a thread until
git exits. A language query holds one until the server answers,
including warm-up retries of up to three minutes. Anything you add that
waits needs a lane or a cap chosen with that in mind.

Every handler receives a `Responder` (the id, its key, the lane) and
must call exactly one of `rsp.result(json)` or `rsp.error(code, msg)`
on every path. Nothing enforces this. A path that returns without
either leaves the client waiting forever.

### Cancellation

`$/cancelRequest` puts the id in `g_cancel`. What that achieves depends
on where the request is:

| State | Effect |
| --- | --- |
| Still queued | Dropped by `workerLoop` and answered `CANCELLED`. |
| Running `git.exec` | `runProc` is given the request's key, kills git, and the handler answers `CANCELLED`. |
| Running `meta.debug` | Polls and stops. |
| Running anything else | Nothing. A language query or a typed git read runs to completion. |

`index.run` has its own notification, `index.cancel`.

To make a handler cancellable, poll
`g_cancel.isCancelled(rsp.idKey)` at safe points and answer
`kCancelled`.

### Child processes

Four spawn paths. Know which one you are touching.

| Path | Function | Used for | stdin | stdout and stderr |
| --- | --- | --- | --- | --- |
| Run to completion | `runProc` | `git.exec`, typed git subprocesses, brokered git | `/dev/null`, or the given bytes | captured separately |
| Tunnel | `handleTunnelOpen`, `handleGitSpawn` | language servers for LSP clients, `git.spawn` | pipe fed by `lsp.tunnelSend` | pipe to `lsp.tunnelRecv`; a server's stderr is inherited, git's is merged into stdout |
| LSP session | `Process` (Boost.Process) | query-path language servers | pipe | stdout parsed; stderr to the core log |
| Bounded helper | `runBounded` | `cmake` | `/dev/null` | `/dev/null`; killed at the timeout |

Rules, each learned from a hang:

- **Create pipes with `cloexecPipe()`.** Requests fork concurrently,
  and a pipe inherited by another thread's long-lived child (a language
  server) never reaches EOF.
- **Never let a child inherit the agent's stdin or stdout.**
- **Feed and drain together.** `runProc` writes stdin and reads both
  outputs in one `poll` loop, so a child that writes before it finishes
  reading cannot deadlock.
- **A command is over when it exits**, not when the last holder of its
  pipes does. `runProc` polls `waitpid` as well as the pipes, so a
  hook's background process cannot hold a request open. A `git.spawn`
  child leads its own process group and is detected the same way.
- **`runProc` has no timeout.** It is cancellable when given the
  request's key.

### Shutdown

On EOF, in this order:

1. stop the queue and join the workers (in-flight jobs finish);
2. stop HEAD watches;
3. `shutdownTunnels()`: SIGKILL each child, or its group for git, and
   join the tunnel threads *with `g_tunMu` released*;
4. stop the DirWatcher;
5. stop the writer.

The order matters because watcher and tunnel threads enqueue final
frames. `SIGPIPE` is ignored, so a dead transport shows up as a short
write in the writer.

## 5. Startup and modes

`main()` decides what the process is before it does anything else:

| Invocation | Mode |
| --- | --- |
| `SCRUTINY_CRED_SOCK` set and exactly one argument | askpass helper for git (`askpassMain`) |
| `--prepare-workspace` anywhere in the arguments | run workspace preparation and exit (`prepareWorkspaceMain`) |
| `--version`, `--help` | print and exit |
| otherwise | serve one client on stdin and stdout |

For the serving mode, flags and config-file lines both go through
`applyOption(key, value, opts, err)`. That one table is why a setting
is always available both ways; add an option there and nowhere else. A
bad option is a warning on stderr and never fatal, so one stale line
cannot stop an agent from starting.

Then, before the worker pool exists: roots are canonicalised into
`g_allowedRoots`, the `git.exec` tables are filled, the log is opened,
and `gm_global_init()` initialises libgit2 on the main thread
(section 7.1).

## 6. Path authorisation

The allowed roots are the agent's promise about what a client can
reach. Every path parameter goes through one of two functions:

- `resolveAndAuthorize(path, code, err)`: anchor under `$HOME` if
  relative (`resolveRoot`), `realpath`, then `isUnderRoot`. Returns the
  canonical path.
- `resolveAndAuthorizeForCreate(...)`: the same for a path that may not
  exist yet.

Where the check happens:

| Methods | Checked in | Handler receives |
| --- | --- | --- |
| `fs.*` | the handler | it uses the canonical path itself |
| `git.exec`, `git.spawn` | the handler: `repoPath`, `GIT_INDEX_FILE`, and remotes named by path (`gitRemotePathsPermitted`) | canonical `repoPath` |
| typed `git.*`, `watch.head` | `dispatch()`, rule `Canonical` | the canonical path |
| `git.clone`, `git.ensureRepository` | `dispatch()`, rule `Create` | the client's spelling |
| `lsp.*`, `lsp.tunnelOpen`, `index.create` | `dispatch()`, rule `Check`; `lspCommon` also checks `filePath` | the client's spelling |

The three rules in `kPathParams`:

- **`Canonical`**: authorise, and hand the handler the canonical path,
  so the kernel only sees what was checked.
- **`Check`**: authorise, and leave the spelling alone. LSP file URIs
  are written the client's way, and a server must see one spelling of
  its workspace.
- **`Create`**: as `Check`, for a directory that may not exist. A
  clone's reply names the checkout the way the client named its parent.

Deliberately not checked: `cacheDBPath` (`index.create`) and `cacheDir`
(`diffcache.*`). They name the agent's own storage, which clients keep
under `$HOME` outside any source root.

**A new method that takes a path needs a line in `kPathParams`, or its
own call.** A path parameter in neither place is a hole.
`tests/test_hardening.py` has the matrix; add the method to it.

---

# Part II: Subsystems

## 7. Git and libgit2

Three separate mechanisms serve `git.*`. They differ in threading and
in how they fail.

| Mechanism | Methods | Runs |
| --- | --- | --- |
| Typed reads through libgit2 | `git.headSha`, `git.repoMetadata`, `git.remotes`, `git.branches`, `git.commits`, `git.aheadBehind`, `git.diffForCommit`, `git.workingTreeDiff`, `git.stagedDiff`, `git.checkoutBranch` | in-process |
| Fixed git subprocesses | `git.showFile`, `git.diff`, `git.isAncestor`, `git.clone`, `git.fetch`, `git.ensureRepository` | `git` with an argv the agent builds |
| Policy-checked subprocesses | `git.exec`, `git.spawn`, `git.signal` | `git` with the client's argv |

### 7.1 Typed reads through libgit2

Call chain: handler in `agent/main.cpp` -> `gm_*` in
`core/src/GitManipBridge.cpp` -> `gitmanip::Repository` and friends ->
libgit2.

Every handler has this shape:

```cpp
GitGuard gl;                                    // no-op when libgit2 is threadsafe
GMRepository* repo = gm_repository_open(path.c_str());
if (repo == nullptr) { rsp.error(kNotFound, ... gm_get_last_error() ...); return; }
...                                             // gm_* accessors, copy into json
gm_repository_free(repo);
rsp.result(...);
```

What to know:

- **One repository handle per request.** Opened, used and freed on one
  worker thread; never shared, never cached. That is what makes
  parallel git safe without locks.
- **Initialisation order.** gitmanip initialises libgit2 through a
  function-local static in `Repository::open`. `main()` calls
  `gm_global_init()` on the main thread before the pool starts, so the
  static is constructed single-threaded.
- **Thread safety is checked, not assumed.** `main()` asks
  `gm_libgit2_threadsafe()` (`GIT_FEATURE_THREADS`). If libgit2 was
  built without threads, `g_serializeGit` is set and `GitGuard` takes a
  global mutex around every `gm_*` sequence. The startup line
  `libgit2 threads=yes; git lane=parallel` says which mode you got, and
  so does `meta.stat.gitParallel`.
- **Errors are thread-local.** `gm_get_last_error()` returns the last
  error on the calling thread. Read it before any other `gm_*` call.
- **Returned strings belong to the handle.** They are cached inside
  `GMRepository` and the info arrays. Copy into `std::string` or JSON
  before freeing.
- **Array results** are an opaque array with a count, per-index
  accessors and one `*_free(infos, count)`.
- **`git.checkoutBranch` is a libgit2 SAFE checkout.** A refusal is
  reported as `INTERNAL` with libgit2's reason.
- **The path is already authorised** and canonical when the handler
  runs (section 6).

To add a typed read:

1. Add the operation to gitmanip, with a GTest in `gitmanip/tests/`.
2. Expose it in `core/include/GitManipBridge.h` and
   `core/src/GitManipBridge.cpp`.
3. Write the handler, and add the method to `kPathParams`.
4. Follow [section 12](#12-adding-a-method-or-a-feature).

Do not call libgit2 from `agent/main.cpp`.

### 7.2 Fixed git subprocesses

| Method | Command |
| --- | --- |
| `git.showFile` | `git show <sha>:<file>` |
| `git.diff` | `git diff -U3 <from>..<to> -- <file>` |
| `git.isAncestor` | `git merge-base --is-ancestor <a> <b>` |
| `git.clone`, `git.fetch`, `git.ensureRepository` | clone and fetch, through `runGitBrokered` |

These run the `git` on `PATH` through `runProc`. There is no shell, so
there is nothing to inject into: the client supplies values, never
options. They need no `GitGuard`, because separate processes are
independent. The network three wrap the run in a credential broker
(section 3).

### 7.3 `git.exec` and `git.spawn`

Arbitrary subcommands under a policy. This is the security-critical
part of the agent.

**Flow** of `handleGitExec`. `handleGitSpawn` shares it up to step 5.

1. `gitExecPermitted(args, subcommand, err)`. A refusal answers
   `PERMISSION_DENIED` and starts no process.
2. `resolveAndAuthorize(repoPath)`: the working directory must be
   inside the roots.
3. `gitRemotePathsPermitted`: for a network subcommand, an argument
   that names an existing local path (a remote given as a directory or
   a `file://` URL) must be inside the roots.
4. `gitEnvFromParams`: each `env` name must be allowed, and a
   `GIT_INDEX_FILE` value is itself authorised.
5. Append `GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0` last; prepend
   `--no-pager`.
6. Run: `runGitEnv`, or `runGitBrokered` when the subcommand can reach
   the network and the request has an `authOpId`.
7. `fsBarrier()`, then the reply (or `CANCELLED`).

**The policy**, `gitExecPermitted`, in order:

| Stage | Rule | Why |
| --- | --- | --- |
| Before the subcommand | Only `isAllowedGlobalGitArg` options, and `-c key=value` with `isAllowedGitConfig(key)`. Everything else is refused. | An allowlist on purpose: it stops a spelling nobody predicted. |
| The subcommand | Must be in `g_gitExecAllowed`; or, when a preset set `g_gitExecReadForms`, be a reading form per `isReadOnlyInvocation`. | |
| After the subcommand | `isForbiddenFor(subcommand, arg)` for per-subcommand escapes, then `isForbiddenGitArg` for options that run a program, write a file or move the repository. `-c` and `-C` pass here. | After the subcommand they are that subcommand's own options. |

Long options are matched with `spellsLongOption`, which treats an
argument as the denied option when its name is a *prefix* of it. git
accepts any unambiguous abbreviation, so string equality is not a
check.

**Where to make each kind of change:**

| Change | Edit | Then |
| --- | --- | --- |
| A subcommand in a preset | `kGitExecReadOnly` or `kGitExecMagit` | check it has no escape option; if it has, add to `isForbiddenFor` |
| A `-c` key | `kGitExecConfigDefaults` | formatting or local behaviour only |
| An environment variable | `isAllowedGitEnv` | it must not change what git *runs* or where it looks for the repository |
| A refused option | `isForbiddenGitArg` (any subcommand) or `isForbiddenFor` | add a regression test that fails without it |
| A subcommand that reads and writes | `isReadOnlyInvocation` | allowlist its reading options one by one |

Two obligations on every policy change:

- **A tightening must not break ordinary use.** A refused command is
  not an error the user sees: the Emacs client falls back to TRAMP and
  gets slow. Run `tests/test_git_exec.py`, in particular
  `test_ordinary_options_are_not_caught_with_them`, and the magit ERT
  suite.
- **A loosening needs a reason to be safe**, written next to the entry,
  as the existing ones are. Update the preset lists in the user manual
  and `scrutiny-agent.conf(5)`.

**`git.spawn`** differs after step 5. It forks git with stdin and a
merged stdout and stderr on pipes, makes it a process-group leader,
attaches a credential broker (and `SSH_ASKPASS`) for network
subcommands, and registers a `Tunnel` with `isGit = true`. From there
it is a tunnel (section 8.3). `git.signal` delivers a signal to a pid
only if that pid's process group is led by a live `git.spawn` child.

## 8. Language servers

### 8.1 Two paths

There are two independent implementations. They share the list of
languages and the server table (binary and base arguments), and nothing
else.

| | Query path | Tunnel |
| --- | --- | --- |
| Methods | `lsp.gotoDefinition`, `lsp.findReferences`, `lsp.hover`, `lsp.documentSymbols`, `lsp.workspaceSymbols`, `lsp.foldingRange`, `lsp.workspaceInfo` | `lsp.tunnelOpen`, `lsp.tunnelSend`, `lsp.tunnelClose` |
| Who speaks LSP to the server | the agent (`core/src/lsp/LSPClient.cpp`) | the client (eglot) |
| Server binary and base arguments | `LSPClient::getServerConfig` | the same, through `grc_language_server_path` and `grc_language_server_args_json` |
| Project-specific arguments | `prepareWorkspace` | none |
| Process management | `Process` (Boost.Process) | `fork` and `execv` in `agent/main.cpp` |
| Keyed by | `(workspacePath, language)` | one process per `tunnelOpen` |
| Monitoring | process exit, warm-up tracking | process exit only |
| Restart | by the next query | never; the client reopens |

### 8.2 The language table and server lookup

A language is an integer shared by the protocol, the C API
(`GRCLanguage`), the core (`gitreview::lsp::Language`), the tests and
the Emacs client: 1 rust, 2 python, 3 javascript, 4 typescript, 5 go,
6 cpp, 7 c, 8 swift. `toLanguage()` in `GitReviewCore.cpp` converts
between the two enums.

**The server for each language is defined in one place**,
`LSPClient::getServerConfig`: the executable and its base arguments.
The tunnel and `meta.capabilities` read the same table through the C
API.

`findExecutable` (in `LSPClient.cpp`) searches, in order:

1. each directory on `PATH`;
2. `/usr/local/bin`, `/usr/bin`, `/opt/homebrew/bin`;
3. `~/.cargo/bin`, `~/.local/bin`, `~/go/bin`.

`PATH` comes first because it is how a host says which copy of a tool
to use. The fixed directories exist for the bare `PATH` of a
non-interactive shell. If nothing is found the result is the bare name:
the tunnel treats a result without a `/` as "not installed", and the
query path lets `Process::start` fail on it.

### 8.3 The tunnel

**Invocation.** `handleTunnelOpen`:

1. Resolve the server path; refuse with `LSP_FAILED` if it is not an
   executable absolute path.
2. Make two close-on-exec pipes, `fork`, and in the child `dup2` them
   onto stdin and stdout, `chdir` to the workspace, `execv` with the
   base arguments. stderr is inherited, so server diagnostics reach the
   transport's stderr.
3. Create a `Tunnel`, start its two threads, register it in
   `g_tunnels`, and return `{ tunnelId, serverPath }`.

After that the agent does not look at the bytes.

**Data flow.**

| Direction | Path | Back-pressure |
| --- | --- | --- |
| Client to server | `tunnelSend` (reader thread) base64-decodes and appends to `outq`; `tunnelStdinLoop` writes it to the pipe. `eof: true` closes the child's stdin once the queue has drained. | `outq` is capped at 8 MiB (`kTunnelOutqMax`); past that the reader blocks. |
| Server to client | `tunnelStdoutLoop` reads up to 32 KiB (`kTunnelChunk`), optionally deflates, and queues an `lsp.tunnelRecv`. | It stops reading while the writer holds more than 4 MiB (`kTunnelWriterHighWater`), which backs up into the server's pipe. |

Memory is bounded in both directions.

**Monitoring.** There is no health check. The server's exit is noticed
as EOF on its stdout; the thread then reaps it and sends
`lsp.tunnelClosed { exitCode, reason }` (`exit`, or `signal N` with
exit code 128+N). `meta.stat.lspTunnels` counts open tunnels. The agent
never restarts a tunnelled server; the client decides.

**Close.** `lsp.tunnelClose` moves the tunnel to a graveyard, sets
`closing`, and sends SIGTERM. The threads are joined later by
`reapTunnelGraveyardLocked()`, once both have flagged done.

**Configuration** is the client's business. The agent passes no
project-specific arguments. Whatever the LSP client sends in
`initialize` and `workspace/didChangeConfiguration` reaches the server
unchanged.

`git.spawn` reuses all of this with `isGit = true`, which adds
`waitpid` polling, the process group, the fs barrier before
`tunnelClosed`, and self-removal on exit.

### 8.4 The query path

#### Sessions

`lspSessionFor(workspace, lang, lk, err)`:

1. Under the table mutex `g_lspMu`, find or create the `LspSession` for
   `workspace + "\x1f" + lang`. Release the table mutex.
2. Take the session's own mutex into `lk`.
3. If the session has a client whose server has exited
   (`grc_lsp_client_is_ready` is false), destroy the client, forget
   which documents were open, and carry on as if new.
4. If there is no client, create and start one
   (`grc_lsp_client_create`, `grc_lsp_client_start`). A failure
   produces an `LSP_FAILED` message containing the server path and
   `lspInstallHint(lang)`.

Consequences:

- **One request in flight per server.** The session mutex is held for
  the whole query. Different sessions run in parallel.
- **A slow start delays one workspace.** The server is started under
  the session mutex only, so a cmake run of a minute does not block
  other workspaces.
- **Session objects live for the life of the process**; their server
  need not. `meta.stat.lspSessions` counts sessions that currently have
  a server.

#### Invocation

`LSPClient::start()`:

1. `getServerConfig(language)`: executable and base arguments.
2. `prepareWorkspace(workspacePath, language)` returns a
   `WorkspaceInfo`. Its `serverArguments` are appended to the command
   line.
3. Start the `Process`, with the workspace as its working directory.
4. Send `initialize` with `rootUri`, `rootPath`, a fixed capability set
   (definition with `linkSupport`, references, hover as markdown or
   plaintext, hierarchical document symbols, line folding, workspace
   symbols, `window.workDoneProgress`), and
   `WorkspaceInfo::initializationOptions` when it is an object.
5. Send `initialized`.

#### Documents and requests

- **Documents.** Every file-scoped query carries `fileContent`.
  `lspSyncDoc` sends `didOpen` the first time a URI is seen in a
  session and `didChange` with an incremented version after that.
- **URIs.** `lspCommon` joins a relative `filePath` onto the workspace,
  because a `file://relative` URI lies outside every workspace and
  servers answer it from single-file defaults. The file must be inside
  the roots; it need not exist.
- **Language id.** From `grc_language_id_for_file`: per language,
  except that `.tsx` and `.jsx` get the React ids.
- **Requests to the server.** `LSPClient::sendRequest` writes the
  framed request and waits on a promise for up to 30 seconds, checking
  every 100 ms that the server is still alive.
- **Requests from the server.** `handleServerRequest` answers:

  | Server request | Answer |
  | --- | --- |
  | `window/workDoneProgress/create`, `client/registerCapability`, `client/unregisterCapability`, `window/showMessageRequest` | null |
  | `workspace/configuration` | one null per requested item ("no client configuration") |
  | `workspace/workspaceFolders` | the workspace |
  | anything else | error `-32601` |

  Unanswered, some servers never start reporting progress, which breaks
  warm-up detection.
- **Results.** `parseLocation` accepts both `Location` and
  `LocationLink`.

#### Monitoring

Two things are watched.

**Liveness.** `Process` runs a read loop on the server's stdout. When
the server exits without being asked to, the loop sets an `exited`
flag. That flag makes `isReady()` false (so the next query restarts the
server) and makes a pending `sendRequest` fail within 100 ms instead of
waiting out its timeout.

**Warm-up.** A server that has just started answers empty while it
indexes. The client tracks three things:

| State | Updated by |
| --- | --- |
| `activeProgressTokens_` | `$/progress` begin and end |
| `lastIndexingActivityMs_` | a progress create, or a `window/logMessage` or `window/showMessage` that looks like build or index output |
| `startedAtMs_` | `start()` |

A log message counts as activity when its `logName` contains
`Indexing`, when its text contains one of the `kActivity` strings
(`ndexing`, `Preparing `, `Compiling `, `Building `, `Linking `,
`Fetching `, `Resolving `, `Updating `, `Computing `, `Planning `,
`Emitting `, `Write `), or when it has a `[3/19]`-style step counter.

`isWarmingUp()` is true with an active token, with activity in the last
10 seconds, or within 5 seconds of start when nothing has been heard at
all.

`withWarmupRetry` wraps every query. On an empty answer while warming,
it sleeps 750 ms and retries, until 20 seconds have passed for a quiet
server (`kWarmupRetryBudgetMs`) or 180 seconds for one still reporting
activity (`kBusyWarmupRetryBudgetMs`). If it gives up while the server
is still busy it sets `gaveUpWarming_`, which the agent turns into the
"still preparing its index" note. For references with
`includeDeclaration`, a result of one location (the declaration alone)
counts as empty.

**Stderr.** `Process` logs each stderr line from the server at warn
level, so it appears on the agent's stderr.

#### Text fallback

`handleLspLocations` falls back to `grc_lsp_text_definitions` or
`grc_lsp_text_references` (`core/src/lsp/DeclarationSearch.cpp`) when
there is no server, the answer is empty, or the client gave up warming.

1. Find the identifier under the cursor (`identifierAt`).
2. Walk the workspace's files of that language
   (`extensionsForSearch`), skipping hidden directories and
   `node_modules`, `DerivedData`, `Pods`, `build`, `Build`, `_build`,
   `target`.
3. For definitions, rank declaration-shaped lines (`declarationRank`:
   3 type, 2 function, 1 variable), then by closeness to the requesting
   file.

Limits: 20,000 files, 1 MiB per file, 500 results. The reply carries
`source: "text"` and a `note`. Hover, symbols and folding have no
fallback.

### 8.5 Workspace preparation

`prepareWorkspace` (`core/src/lsp/LSPWorkspace.cpp`) is where
per-server configuration lives on the query path. It is filesystem
logic plus bounded `cmake` runs. It never throws; everything it could
not do becomes a note. It returns a `WorkspaceInfo`:

| Field | Meaning |
| --- | --- |
| `serverArguments` | appended to the server's command line |
| `initializationOptions` | sent in `initialize` |
| `compileCommandsDir`, `indexStorePath` | what was found, for display |
| `source` | `found`, `generated`, `package`, `server`, `none` |
| `crossFileCapable` | whether cross-file answers can be expected |
| `notes` | what is missing and how to fix it, for the user |

It is reachable three ways:

- `LSPClient::start()`, on the first query for a workspace;
- `lsp.workspaceInfo`, which returns the structure for a session,
  starting the server if needed;
- `scrutiny-agent --prepare-workspace [dir] [--language <name>]
  [--json]` (`prepareWorkspaceMain`, through
  `grc_prepare_workspace_json`), with no server and no connection. It
  is the quickest way to exercise a change to a branch.

Section 9 says what each language's branch does.

### 8.6 The indexer

`index.create` and `index.run` (`core/src/indexer/Indexer.cpp`) start
their own `LSPClient` for the workspace, wait for indexing
(`waitForIndexing(30)`), and ask for document symbols file by file,
storing them in SQLite. The indexer uses the same server table and the
same preparation as the query path, and is affected by the same
changes. It has its own extension tables, which section 10 lists.

## 9. Server by server

For each server: how it is invoked, how it is monitored, and how it is
configured.

- "Query path" arguments are in addition to the base arguments. The
  tunnel gets the base arguments only.
- Liveness and the generic warm-up tracking of section 8.4 apply to all
  of them. The "Warm-up signal" rows say which part of that tracking
  each server is expected to exercise; none of it is per-server code.
- "Text fallback" is the set of extensions searched when the server
  cannot answer.

### rust-analyzer (1)

| | |
| --- | --- |
| Invocation | `rust-analyzer`, no arguments, on both paths |
| Preparation | none: `source: "server"`, `crossFileCapable: true` |
| Initialization options | none |
| Warm-up signal | `$/progress` tokens, which need `window/workDoneProgress/create` to be answered |
| Language id | `rust` |
| Configured by | `Cargo.toml` or `rust-project.json`, and `rust-analyzer.toml`; through the tunnel, also the client's settings |
| Text fallback | `.rs` |

### pylsp (2)

| | |
| --- | --- |
| Invocation | `pylsp`, no arguments, on both paths |
| Preparation | none: `source: "server"`, `crossFileCapable: true` |
| Initialization options | none |
| Warm-up signal | little or none; the quiet 20-second budget applies |
| Language id | `python` |
| Configured by | the interpreter environment it runs in; `setup.cfg`, `tox.ini`, `pyproject.toml` |
| Text fallback | `.py`, `.pyi` |
| Note | no `workspace/symbol`, so `lsp.workspaceSymbols` answers `LSP_FAILED` |

It is the server the test suites use, because it installs with `pip`.

### typescript-language-server (3 JavaScript, 4 TypeScript)

| | |
| --- | --- |
| Invocation | `typescript-language-server --stdio`, on both paths |
| Preparation | none: `source: "server"`, `crossFileCapable: true` |
| Initialization options | none |
| Warm-up signal | generic |
| Language id | `javascript` or `typescript`; `javascriptreact` for `.jsx`, `typescriptreact` for `.tsx` (`grc_language_id_for_file`) |
| Configured by | `tsconfig.json` or `jsconfig.json`; the project's `node_modules/typescript` |
| Text fallback | `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.mts`, `.cts`, for either language |
| Note | one program, two languages: a JavaScript session and a TypeScript session for the same workspace are separate processes |

### gopls (5)

| | |
| --- | --- |
| Invocation | `gopls`, no arguments, on both paths |
| Preparation | none: `source: "server"`, `crossFileCapable: true` |
| Initialization options | none |
| Warm-up signal | `$/progress` tokens |
| Language id | `go` |
| Configured by | `go.mod` or `go.work`; the `go` on `PATH` |
| Text fallback | `.go` |

### clangd (6 C++, 7 C)

| | |
| --- | --- |
| Invocation, base | `clangd`, no arguments |
| Invocation, query path | adds `--background-index --header-insertion=never --log=error`, and with a compile database `--compile-commands-dir=<dir> --query-driver=<compilers>` |
| Initialization options | none |
| Warm-up signal | background-index `$/progress` tokens |
| Language id | `cpp` or `c` |
| Configured by | the compile database; `.clangd`; `~/.config/clangd/config.yaml` |
| Text fallback | `.c`, `.h`, `.cc`, `.cpp`, `.cxx`, `.hpp`, `.hh`, `.hxx`, `.m`, `.mm`, `.inl`, `.ipp`, for either language |
| Note | C and C++ are separate sessions, so a mixed project runs two clangd processes |

Preparation, in `prepareWorkspace`:

1. `findCompileCommandsDir`: the root, then one level down among
   non-hidden directories, preferring `build`, `out`,
   `cmake-build-debug`, `cmake-build-release`, then the first by name.
   Found: `source: "found"`.
2. Otherwise `findConfiguredCMakeBuildDirs` (a `CMakeCache.txt` without
   a database): run `cmake -DCMAKE_EXPORT_COMPILE_COMMANDS=ON <dir>`.
3. Otherwise, with a `CMakeLists.txt` at the root: run
   `cmake -S <ws> -B <generatedCompileDbDir>
   -DCMAKE_EXPORT_COMPILE_COMMANDS=ON`, into
   `.git/lsp-cache/compile-db` or `.scrutiny-lsp/compile-db`. Steps 2
   and 3 give `source: "generated"`.
4. `queryDriversFromCompileDb` collects the compilers the database
   names by absolute path, for `--query-driver`.

Each cmake run goes through `runBounded` with a 60-second limit and its
output discarded. Without a database: `source: "none"`,
`crossFileCapable: false`, and a note saying how to produce one.

### sourcekit-lsp (8)

| | |
| --- | --- |
| Invocation | `sourcekit-lsp`, no arguments, on both paths. `getServerConfig` falls back to Xcode's toolchain and the Command Line Tools when it is not found otherwise. |
| Initialization options, query path | for an Xcode project with a built index: `{ index: { indexStorePath, indexDatabasePath } }` |
| Warm-up signal | package builds reported through `window/logMessage` rather than `$/progress`; that is what the `kActivity` strings and the `[n/m]` counter exist for |
| Language id | `swift` |
| Configured by | `Package.swift`, or Xcode's index |
| Text fallback | `.swift` |

Preparation, in `prepareWorkspace`:

1. Look for an Xcode container at the root (`.xcworkspace` preferred
   over `.xcodeproj`).
2. With one, `findXcodeIndexStore` scans
   `~/Library/Developer/Xcode/DerivedData` for the entry whose
   `info.plist` `WorkspacePath` matches, and takes its
   `Index.noindex/DataStore` (or `Index/DataStore`), newest first.
   Found: `source: "found"`, with the index database kept in
   `.git/lsp-cache/sourcekit-index-db`.
3. Otherwise, with a `Package.swift`: `source: "package"`.
4. Otherwise `source: "none"` and a note.

The Xcode index wins when both exist.

---

# Part III: Changing the agent

## 10. Adding a language server

Suppose you are adding language 9. Work through the list in order; the
build and the tests will not tell you about most omissions.

**Core**

1. `core/include/GitReviewCore.h`: add `GRC_LANG_<X> = 9` to
   `GRCLanguage`.
2. `core/include/lsp/LSPClient.hpp`: add the enumerator to `Language`,
   in the same position.
3. `core/src/GitReviewCore.cpp`: extend `toLanguage` and
   `grc_language_id` (the LSP `languageId`), and
   `grc_language_id_for_file` if the server distinguishes dialects by
   id.
4. `core/src/lsp/LSPClient.cpp`: extend `getServerConfig` (executable
   and base arguments; the tunnel reads the same entry) and
   `getLanguageId`.
5. `core/src/lsp/LSPWorkspace.cpp`: add a `case` to `prepareWorkspace`.
   A server that configures itself from project files joins the
   `source = "server"` group. Leaving it out reports every workspace as
   not cross-file capable.
6. `core/src/lsp/DeclarationSearch.cpp`: add the file extensions to
   `extensionsForSearch` and declaration patterns to `declarationRank`,
   or the text fallback will search nothing useful.
7. `core/src/indexer/Indexer.cpp`: add the extensions to the include
   patterns and to the extension-to-language map near the bottom.

**Agent**

8. `agent/main.cpp`, `lspInstallHint`: say how to install the server.
   This text is shown to users verbatim.
9. `agent/main.cpp`, `handleMetaCapabilities`: the loop bound is
   hard-coded to `GRC_LANG_SWIFT`. Move it to the new last enumerator.
10. `agent/main.cpp`, `prepareWorkspaceMain`: add the name to `kLangs`.

**Clients and documentation**

11. `emacs/scrutiny-agent-eglot.el`: `scrutiny-agent-eglot-languages`
    (major modes).
12. `emacs/scrutiny-agent-ops.el`: `scrutiny-agent-ops-languages`.
13. `emacs/scrutiny-agent-ui.el`: the fallback alist in
    `scrutiny-agent-ui--buffer-language`.
14. `docs/protocol.md` (the language enum), `docs/user-manual.md` (the
    table, and a section on configuring the server),
    `man/scrutiny-agent.1`, and section 9 of this guide.

**Tests**

15. `tests/conftest.py`: `LANGUAGE_SERVERS`, and the preference order
    in `language_server`.
16. `core/tests/`: a fixture project under `fixtures/`, cases in
    `lsp_workspace_tests.cpp` for the new `prepareWorkspace` branch,
    and in `declaration_search_tests.cpp` for the patterns.
17. `.github/workflows/ci.yml`: install the server in "Provision test
    environment", or its tests skip in CI and prove nothing.

No protocol version bump is needed. An old client never sends the new
number, and an old agent answers a new number with `LSP_FAILED`.

**Before you call it done**, on a host with the server installed:

- [ ] `scrutiny-agent --prepare-workspace <project> --language <name>`
      reports what you expect for a prepared and an unprepared project,
      and its notes tell a user what to do.
- [ ] `lsp.tunnelOpen` returns a `serverPath`, and an `initialize` sent
      through the tunnel gets a response.
- [ ] `lsp.gotoDefinition` across two files answers
      `source: "server"`.
- [ ] With the server hidden from `PATH`, the same query answers
      `source: "text"` with a sensible hit.
- [ ] Cold start: query a large project immediately after the server
      starts, and watch the core log for the warm-up retry. If the
      server signals readiness in a way the client does not recognise,
      see section 11.3.
- [ ] Kill the server process and query again: the answer should come
      from a new server.

## 11. Improving an existing server

### 11.1 Pass the server better arguments or options

Edit its branch of `prepareWorkspace`.

- Put flags in `info.serverArguments` and LSP initialization options in
  `info.initializationOptions`.
- Record what you found in `source`, set `crossFileCapable` truthfully,
  and add a note for every case where the user has to act.
- Keep the discovery in small free functions with tests in
  `core/tests/lsp_workspace_tests.cpp`, as the existing ones are.
- Check it by hand with `--prepare-workspace`.

This affects the query path only. Giving the tunnel the same flags is a
separate change in `handleTunnelOpen`, and a deliberate one: so far the
tunnel leaves configuration to the client.

Anything you run from here executes on behalf of a query, on code the
user may not trust. Bound it (`runBounded`), send its output to
`/dev/null`, and say in the user manual that it happens.

### 11.2 Give the server client configuration

Today `workspace/configuration` is answered with nulls. To supply
settings:

1. Build them in `prepareWorkspace`, in a new `WorkspaceInfo` field.
2. Answer from them in `LSPClient::handleServerRequest`.
3. Send `workspace/didChangeConfiguration` after `initialized`, for
   servers that expect a push.

### 11.3 Fix "running but returns nothing"

Work out which of these it is before changing code.

| Cause | How to tell | Fix |
| --- | --- | --- |
| The server lacks project configuration | `--prepare-workspace` or `lsp.workspaceInfo` says so. If it does not, that is the bug. | Improve `prepareWorkspace` and its notes. |
| The server is still indexing and the client gave up | The core log has `still empty after N warm-up tries (... server still busy)`. | If the server reports progress in a form the client misses, extend `handleNotification` (the `kActivity` strings) or `handleServerRequest`. Raising `kBusyWarmupRetryBudgetMs` makes every empty answer slower; prefer recognising the signal. |
| The server sent a request the client did not answer | The core log has `method not supported by client`. | Add the method to `handleServerRequest`. |
| The URI is wrong | The server must see an absolute `file://` URI inside its workspace. | Check `lspCommon` and what the client passes as the workspace. |
| The response has a shape the parser does not handle | The server answered, the agent returned nothing. | `parseLocation`, `parseHover`, `parseDocumentSymbols`. |
| The wrong workspace directory | One server per subdirectory; project files at the root not found. | A client problem: it should pass the project root. |

### 11.4 Improve the text fallback

`declarationRank` holds the per-language patterns. Add a case to
`core/tests/declaration_search_tests.cpp` first; ranking changes are
easy to get subtly wrong for another language.

### 11.5 Add a query

A new `lsp.*` query needs:

1. a method on `LSPClient`, with its `...Once` body wrapped in
   `withWarmupRetry` if an empty answer during warm-up is plausible;
2. a `grc_lsp_client_*` function and result struct, with a matching
   `grc_free_*`;
3. a handler in `agent/main.cpp` built on `lspCommon`, `lspPos` and
   `lspSyncDoc`;
4. a line in `kPathParams` for `workspacePath`;
5. everything in section 12.

## 12. Adding a method or a feature

For a new method:

1. Write `handle<Name>(const Responder&, const json&)`. Validate
   params with `reqStr`; answer `INVALID_REQUEST` for a missing or
   mistyped one. Answer on every path.
2. If it takes a filesystem path, add a line to `kPathParams`, or call
   `resolveAndAuthorize` yourself and use the *returned* path
   (section 6).
3. If it changes the filesystem, call `fsBarrier()` before replying.
4. Add it to `dispatchAuthorized()`.
5. Add it to `capabilities` in `handleHello`, conditionally if it is
   opt-in.
6. Give it a lane in `defaultLaneFor` if it is not interactive.
7. Add its content-bearing params to `redactParams` if it carries file
   bodies or secrets.
8. Add a `@conformance("<method>")` check to
   `tests/conformance/conformance.py`. The suite fails when an
   advertised capability has no check, and when a check targets a
   capability that is not advertised.
9. Document it in `docs/protocol.md` and `man/scrutiny-agent.1`.
10. Emacs: a typed wrapper in `scrutiny-agent-ops.el` and a case in
    `scrutiny-agent-verify.el`. An ERT test fails if verify does not
    drive every advertised capability.

For new behaviour inside an existing method (a new optional parameter,
a new notification):

1. Add a name to `kFeatures`.
2. Document it in the features table of `protocol.md`.
3. Make the client test for it (`scrutiny-agent-feature-p`) and still
   work against an agent without it.

Do not bump the protocol version for additive changes. That number is
for breaking ones, and a mismatch makes clients re-bootstrap.

For a new startup option, add it to `applyOption` and to `--help`, the
man pages and the user manual's key table.

## 13. Build and test

Build:

```sh
scripts/bootstrap-linux.sh     # Linux: checks the toolchain, fetches Conan, builds
scripts/build-host.sh Release  # when Conan 2 is already set up (macOS too)
cmake --build build -j8        # after the first build
```

Test, from fastest to slowest:

```sh
python3 tests/conformance/conformance.py build/agent/scrutiny-agent
ctest --test-dir build --output-on-failure      # gitmanip + core unit tests
tests/run-tests.sh                              # pytest; own venv, with pylsp
tests/run-tests.sh -k lsp                       # one area
```

| Suite | Covers | Where |
| --- | --- | --- |
| Conformance | every advertised capability, against the wire contract | `tests/conformance/conformance.py` |
| ctest | gitmanip; core: workspace preparation, text fallback, indexer | `gitmanip/tests/`, `core/tests/` |
| pytest | behaviour: framing, lanes, sandbox, git, `git.exec` policy, LSP, tunnels, watches, credentials, the command line | `tests/test_*.py` |
| Regressions for bugs found by reading | sandbox scope, logging, hangs, dead servers | `tests/test_hardening.py` |
| ERT | the Emacs client, against a real agent | `emacs/*-tests.el` |

Things that catch people out:

- **A missing language server means a skipped test, not a failed one.**
  The core LSP tests and the indexer tests drive real servers. CI
  installs clangd, pylsp and rust-analyzer. Read the skip list before
  trusting a green run.
- **`tests/run-tests.sh` puts its venv's `bin` on the `PATH`** of the
  agents it starts, which is how they find a venv-installed pylsp.
- **`fs.watch` tests are Linux-only.**
- **Test agents need roots that cover their fixtures.** The shared
  `agent` fixture allows `$HOME` and the pytest temp tree; a
  purpose-built agent must be given its own.
- **The Emacs suites need `SCRUTINY_AGENT_BIN`** and skip most tests
  without it. Their flags are in `emacs/README.md` and
  `handoff/HANDOFF.md`. Always give batch Emacs `</dev/null`. The fs
  suite takes about twelve minutes.
- **`scripts/lint-elisp.sh` gates commits** that touch `emacs/*.el`
  (`git config core.hooksPath .githooks`).

## 14. Debugging

| To see | Do |
| --- | --- |
| Every request: id, lane, method, duration, response size | start the agent with `--log <path> --log-level debug` |
| Full request parameters | `--log-level trace` |
| The LSP client: server start, requests, warm-up retries, message previews | set `GITREVIEWCORE_LOG=<path>` in the agent's environment |
| What preparation finds for a project | `scrutiny-agent --prepare-workspace <dir>` |
| A language server's own stderr | the agent's stderr (the transport's stderr) |
| Load and counts | `meta.stat`: lanes, `lspSessions`, `lspTunnels`, `gitParallel` |
| The effective policy | the startup lines on stderr; `meta.capabilities` |

To talk to an agent by hand:

```sh
printf 'Content-Length: %d\r\n\r\n%s' 95 \
  '{"jsonrpc":"2.0","id":1,"method":"meta.hello","params":{"supportedProtocolVersions":[1]}}' \
  | ./build/agent/scrutiny-agent --rpc-stdio
```

`tests/scrutiny/client.py` is a small client to script against.

## 15. Known gaps

What is still open. Each should be confirmed with a test before it is
fixed.

- **The tunnel does no workspace preparation.** clangd through eglot
  gets no `--query-driver`, and there is no way for a client to add
  server arguments. Deliberate so far: the tunnel leaves configuration
  to the LSP client.
- **A database generated by preparation is invisible to the tunnel.**
  It goes under `.git/lsp-cache/`, where clangd does not look by
  itself.
- **The roots bound what a client names, not what a child reads.** A
  language server follows its project's configuration wherever it
  points, and preparation runs `cmake` on the project.
- **`git.exec clone` to a destination outside the roots is not
  checked.** `clone` is in neither preset.
- **Cancellation does not reach a running language query or typed git
  read.**
- **`runProc` has no timeout**, the fs barrier times out silently, and
  `DirWatcher` emits with its mutex held (`handoff/HANDOFF.md`, 6.8).
- **`kLspSlots` is a constant**, not configured or negotiated.
- **`workspace/configuration` is always answered with nulls** on the
  query path, so servers run with their defaults there.
