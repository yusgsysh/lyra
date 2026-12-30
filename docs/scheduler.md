# DAG scheduler, dependency resolution and isolation

Collections list requests with optional `depends_on` edges. Before any request runs, `apitest` builds
a dependency graph, validates it, then executes ready tasks concurrently with a bounded thread pool.

```yaml
collections:
  - name: Integration Tests
    file: collections/integration.yaml
```

```yaml
# collections/integration.yaml
version: "1"
name: Integration Tests
requests:
  - id: login
    file: requests/login.yaml

  - id: get_user
    file: requests/get_user.yaml
    depends_on:
      - login                 # automatic inheritance

  - id: update_user
    file: requests/update_user.yaml
    depends_on:
      - id: get_user          # explicit output mapping
        outputs:
          token: access_token

  - id: health_check
    file: requests/health.yaml
```

## Validation (before execution)

`DependencyGraph` rejects, with exit code `1` and no requests executed:

- **Unknown dependency** — `Request 'get_user' depends on unknown request 'login'`.
- **Duplicate dependency edge** — the same dependency listed twice for one task.
- **Self-dependency** — reported as a cycle (`self -> self`).
- **Cycles** — the cycle path is included, e.g. `Circular dependency detected: a -> b -> a`.
- Duplicate task IDs are rejected while loading collections, even across collections.
- Disabled collection entries are removed before graph validation, so depending on a disabled ID is
  an unknown-dependency error.

`apitest validate` and `list` perform the same graph validation as `run`.

## Task states

| State | Meaning |
|---|---|
| `PENDING` | Waiting for dependencies or a worker slot |
| `RUNNING` | Submitted to a worker and executing |
| `PASSED` | HTTP exchange succeeded and no errors/failed assertions exist |
| `FAILED` | Execution ran (or attempted dependency setup) and produced an error or failed assertion |
| `SKIPPED` | Not executed because a dependency did not end `PASSED` |
| `CANCELLED` | Still pending when `--timeout` or `--fail-fast` stopped dispatch |

Every task's final state is reported, including `SKIPPED`/`CANCELLED` with a reason. A task is
`PASSED` only when its error list is empty and every recorded assertion passed (including the
Python `test(ctx)` result).

## Execution rules

1. Tasks with zero unmet dependencies are ready. Ready tasks are submitted in deterministic
   configuration/topological order.
2. Up to `--workers` (or `settings.workers`, default 4) tasks run concurrently. Each worker thread
   executes its whole task lifecycle independently.
3. A task with dependencies starts only after **all** dependencies reach a final state.
4. If any dependency is not `PASSED`, the dependent becomes `SKIPPED` with a reason such as
   `Skipped because dependency 'login' FAILED`. This propagates transitively (`dependent` skipped →
   its dependents skipped, naming the immediate dependency).
5. A failure never stops independent tasks. Other ready/running tasks continue.
6. Dependencies of filtered-out tasks are pulled into the run automatically when tags/modes select a
   task (`core.project.select_tasks`), so selected tasks stay executable.
7. A dependency can fail during input construction (missing mapped output). That produces `FAILED`
   with category `dependency` and no HTTP request; its dependents are skipped.
8. Result lists always follow configuration order, not completion order.

### Fail-fast

With `--fail-fast`, the first `FAILED` task sets the stop flag. Pending tasks (including dependents
and unrelated queued work) are marked `CANCELLED`; tasks already running are allowed to finish and
keep their real result. `RunResult.fail_fast_triggered` records this.

### Run-wide timeout (`--timeout SECONDS`)

- The deadline is an absolute monotonic time checked by the scheduler and by each HTTP attempt.
- Once exceeded, all `PENDING` tasks become `CANCELLED` with reason `Run timeout exceeded`.
- In-flight requests have per-phase timeouts capped to the remaining run budget, so a slow request
  cannot outlive the deadline by its full configured timeout. When it times out/fails it is `FAILED`
  with category `timeout` (`HTTPTransportError`, kind `timeout` or `run_timeout`).
- Python hook code cannot be forcibly interrupted; hooks already executing may finish (contexts
  remain consistent because workers use private copies). Workers finish quickly after the deadline
  because HTTP calls are capped and remaining retries are skipped.
- `RunResult.timed_out` is `True`; the run exit code is `1` even if every task that happened to
  finish had passed (pending work was cancelled).

## Context isolation

Each task execution builds a completely independent context:

| Resource | Handling |
|---|---|
| Variable scopes | New `VariableManager` per task. Global/collection/environment layers are copied from configuration; runtime is built from dependency snapshots. |
| Request | New mutable `Request` rendered from frozen config + this task's variables. |
| Response | New immutable `Response` bound only to this task's `ctx`. |
| Cookies | New HTTPX client and cookie jar per task, seeded from a deterministic merge of dependency cookie snapshots (or empty for roots). |
| Script `ctx.data` | New dict per task, shared only by that task's hooks. |
| HTTP client | New `httpx.Client` per task; no client or cookie jar is shared between concurrent tasks. |
| `ctx.vars.set` | Affects only the executing task's manager. Only its Runtime layer is exported to dependents. |
| Redactor / logger | Shared thread-safe registry and logger; only redacted text is emitted. |
| SecretManager | Shared read-only secret values; secrets are never placed in shared mutable containers. |

Consequences verified by tests:

- Sibling branches that depend on a shared parent cannot see each other's runtime variables or
  cookies.
- An independent task's cookie jar is empty even when other chains set cookies.
- A branch's cookie jar contains the parent's cookies plus its own, never a sibling's.
- A task's writes to request/collection/environment/global scopes are local to that task.

`RunResult`/`TaskResult` retain internal runtime and cookie snapshots for the scheduler, but reporters
never serialize them (only extracted values influence DAG behavior; reports include assertion/error
details, not variable dumps).

## Variable and cookie propagation

### 1. Automatic inheritance

```yaml
depends_on: [login]
```

- All Runtime entries from `login` are deep-copied into the child's Runtime layer, with origin
  rewritten to `dep:<dependency-id>`.
- Extracted values live in the Runtime layer, so `{{access_token}}` resolves in the child without
  any extra configuration.
- Cookies from `login`'s jar are seeds for the child's jar.

### 2. Explicit output mapping

```yaml
depends_on:
  - id: login
    outputs:
      token: access_token
```

- For this dependency, only the listed outputs are copied: child variable `token` receives the value
  extracted by `login` under the name `access_token`.
- Nothing else from `login`'s runtime layer is inherited (its cookies still are).
- Mappings read **extracted outputs** only (`extract:` results), not arbitrary runtime variables set
  by the parent's scripts. Map from an extracted name.
- Missing source output → `DependencyOutputError`: the child is `FAILED` (category `dependency`,
  phase `dependencies`, zero HTTP attempts) and its dependents are skipped.
- Sensitivity carries over: a sensitive extracted output or a sensitive child variable name marks
  the mapped value sensitive, so it stays redacted and propagates sensitivity further.

### Merge order and conflicts

A task's `depends_on` list is evaluated in **declared order** by the worker after all dependencies
have finished, never in completion order. Let `deps = [dep_1, dep_2, ...]`:

1. Runtime starts with the task's base CLI `--var` entries (origin `cli`). CLI-supplied names are
   protected from all inheritance/mapping overwrites.
2. For each dependency in declared order:
   - automatic dependency: merge its runtime entries (skipping CLI-protected names);
   - explicit mapping: apply each mapped child variable (skipping CLI-protected names).
   Conflicts overwrite earlier values. Declared later → wins.
3. Cookies are merged in declared order into a fresh jar; for identical cookie identity (domain,
   path, name), later dependencies win.
4. During execution:
   - request `variables` and the request scope always outrank Runtime for rendering;
   - extraction writes Runtime values (may overwrite inherited values; if an extracted name matches a
     CLI `--var`, extraction runs after input construction and overwrites it in that task);
   - scripts' `ctx.vars.set(...)` writes Runtime and may overwrite inherited/CLI values for the rest
     of that task and for descendants that inherit automatically.

Examples:

| `depends_on` | Auto values | Result for shared name |
|---|---|---|
| `[a, b]` | `a.x=1`, `b.x=2` | `x=2` (B wins regardless of which finished first) |
| `[b, a]` | `b.x=2`, `a.x=1` | `x=1` |
| `[a(auto), b(outputs: {y: out})]` | `a.x`, `b.out` | `x` from A, `y` from B |
| `--var x=cli`, `[a, b]` | inherited x | `x=cli` |
| `[a(explicit {x: y})]` | a runtime has `z`, `y` extracted | child has `x`, not `z` |

## Error categories and failure attribution

`ErrorInfo.category` values:

| Category | Meaning |
|---|---|
| `script` | Python hook load failure/exceptions; `phase` identifies `pre_request`/`post_response`/`test` |
| `http` | Request build errors, connection/protocol/redirect/TLS/proxy/transport errors |
| `timeout` | HTTP timeout or run-deadline timeout |
| `extract` | Missing/non-JSON extraction target |
| `dependency` | Missing mapped dependency output |
| `variable` | Undefined variable / cycle / depth error during rendering |
| `config` | Settings/path errors detected during execution (e.g. missing CA bundle) |
| `internal` | Defensive catch-all for unexpected framework errors (should not occur) |

Assertion failures are not errors: they are `AssertionResult` entries with `passed=false`, including
Python `test(ctx)` assertions (`kind="test"`). A task with both errors and failed assertions is
`FAILED`; failure attribution for dependents only requires “not PASSED”.

## Concurrency model

- Scheduler state (`statuses`, `results`, indegrees, ready queue) lives on the main thread.
- `ThreadPoolExecutor(max_workers=N, thread_name_prefix="apitest")` runs `TaskWorker.run`.
- Workers receive references to completed dependency `TaskResult`s and copy any inherited data.
- On completion, the main thread updates dependents under no additional lock (single-threaded
  state machine), applies skip propagation, and submits newly ready tasks.
- HTTP calls are synchronous HTTPX calls inside worker threads; a client is created and closed per
  task. Hook loading/caching is synchronized inside `ScriptLoader`.
