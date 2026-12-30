# CI/CD

`lyra` runs non-interactively when configuration is complete: exit codes instead of prompts,
JUnit XML output, run timeouts, environment-based secrets and redacted logs.

Ready-to-copy pipelines are in [`examples/ci/`](../examples/ci/):

- [`github-actions-api-tests.yml`](../examples/ci/github-actions-api-tests.yml)
- [`azure-pipelines.yml`](../examples/ci/azure-pipelines.yml)
- [`gitlab-ci.yml`](../examples/ci/gitlab-ci.yml)
- [`Jenkinsfile`](../examples/ci/Jenkinsfile)

This repository's own offline CI is [`.github/workflows/ci.yml`](../.github/workflows/ci.yml):
`uv sync --frozen`, `uv run pytest`, `uv build`, validation/import checks of the built wheel in a
fresh virtual environment, and `validate`/`list` on `./example`.

## Pipeline steps

1. Install with `uv sync --frozen` so `uv.lock` is used.
2. Validate early: `uv run lyra validate ./api-project --env staging`.
3. Run with a report:
   `uv run lyra run ./api-project --env staging --workers 10 --report junit --output reports/junit.xml`.
4. Upload reports even on failure (`if: always()`, Azure Pipelines
   `condition: succeededOrFailed()`, GitLab `when: always`, or Jenkins `post { always }`).
5. Pass secrets through CI environment variables; never commit passphrases or plaintext credentials.

Exit codes:

| Code | Meaning |
|---:|---|
| `0` | All selected requests passed |
| `1` | Assertion, script, HTTP, extraction or dependency failure; timeout; skipped/cancelled work; config error; bad passphrase; report write error |
| `2` | Invalid CLI usage |

A failed or cancelled run exits non-zero even when the report file was written.

## Environment variables and secrets

```yaml
# environments/staging.yaml
name: staging
variables:
  base_url: "{{STAGING_BASE_URL}}"
  build_number: "{{BUILD_NUMBER}}"
inject_env:
  - BUILD_NUMBER
  - GIT_COMMIT
secrets:
  api_secret:
    source: environment   # read from process env API_SECRET
    key: API_SECRET
  signing_key:
    source: encrypted     # read from secrets.enc
    key: SIGNING_KEY
```

- `source: environment` secrets read the process environment first, then the dotenv map. Map them
  from your CI secret store, e.g. GitHub `${{ secrets.API_SECRET }}`.
- `source: encrypted` needs `secrets.enc` in the workspace and
  `LYRA_SECRETS_PASSPHRASE` (or `LYRA_SECRETS_PASSPHRASE_FILE` pointing to a mounted secret
  file). Keep the passphrase out of the repo and YAML.
- `--secret NAME=VALUE` and `--var NAME=VALUE` work for one-off overrides, but appear in process
  listings and build logs. Prefer environment-backed declarations in CI.

Resolved secrets, auth credentials, cookie values, `Authorization` headers and sensitive keys are
masked in logs and reports. URLs and tracebacks are sanitized too. The framework doesn't print
request or response bodies. Declare additional field names with `sensitive_fields` (project,
environment, collection or request), or call `ctx.mark_sensitive(value)` for values a hook loads
itself; other response data logged by custom hooks is not recognized automatically.

By default `trust_env` is `false`, so CI ambient `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`/CA variables
do not change traffic paths; opt in explicitly with `settings.trust_env: true` or request-level
`trust_env` if your pipeline relies on an environment proxy.

## Timeouts

```bash
uv run lyra run ./api-project --env staging --workers 10 --timeout 600 \
  --report junit --output reports/junit.xml
```

`--timeout` is a soft deadline: at expiry pending tasks become `CANCELLED`, in-flight HTTP
timeouts are capped to the remaining budget and further retries are skipped, and the exit code is
`1`. Synchronous Python hooks cannot be interrupted mid-function, so pair `--timeout` with a CI job
or container timeout (process isolation) when a hard wall-clock upper bound is required.
`--fail-fast` cancels pending tasks after the first failure instead.

## GitHub Actions

The sample workflow uses `actions/checkout@v4`, `astral-sh/setup-uv@v5` and
`actions/upload-artifact@v4`. Core steps:

```yaml
- run: uv sync --frozen
- name: Validate
  run: uv run lyra validate ./api-project --env staging
- name: Run API tests
  env:
    API_SECRET: ${{ secrets.API_SECRET }}
  run: |
    uv run lyra run ./api-project --env staging --workers 10 --timeout 600 \
      --report junit --output reports/junit.xml
- name: Upload report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: api-test-reports
    path: reports/
```

Add `LYRA_SECRETS_PASSPHRASE: ${{ secrets.LYRA_SECRETS_PASSPHRASE }}` to the run step
when using encrypted secrets. The job fails on a non-zero exit even though the upload runs with
`if: always()`.

## Azure DevOps

The sample `azure-pipelines.yml` targets a Microsoft-hosted `ubuntu-latest` agent and is tuned for
Azure Pipelines:

- `UsePythonVersion@0` pins Python 3.12 for uv, and the ensure-uv step installs `uv` only when the
  agent does not already ship it (then advertises the path with `##vso[task.prependpath]`).
- `Cache@2` caches `UV_CACHE_DIR` (under `$(Pipeline.Workspace)`) keyed on `$(Agent.OS)` and
  `uv.lock`, so unchanged lockfiles skip dependency downloads.
- `PublishTestResults@2` publishes the JUnit file with `testResultsFormat: JUnit`, which populates
  the Azure Test Plans "Tests" tab with per-request results, durations and failure details. It runs
  with `condition: succeededOrFailed()` so results appear even after a failed run.
- `PublishPipelineArtifact@1` uploads the whole `reports/` directory (JUnit, JSON/HTML reports) with
  the same condition. It uses the current pipeline-artifact task rather than the legacy build
  artifacts task.
- Secret variables in Azure DevOps are not exported to the process environment automatically. Map
  them explicitly with `env:` on the run step (`API_SECRET: $(API_SECRET)` and
  `LYRA_SECRETS_PASSPHRASE: $(LYRA_SECRETS_PASSPHRASE)`), and define them in the pipeline UI or
  a variable group; use `variables: [{group: ...}]` to reference the group.
- Azure's built-in variables are exposed with dots replaced by underscores. To interpolate them in
  an environment file, list them in `inject_env`:

```yaml
inject_env:
  - BUILD_BUILDNUMBER      # Build.BuildNumber
  - BUILD_SOURCEVERSION    # Build.SourceVersion (git commit)
  - BUILD_SOURCEBRANCHNAME # Build.SourceBranchName
  - AGENT_JOBNAME          # Agent.JobName
```

`timeoutInMinutes: 15` on the job is the outer guard; `--timeout 600` inside `lyra` stops the
run cleanly, marks pending tasks `CANCELLED`, writes the JUnit report and exits `1` before Azure
kills the job. The build fails on that exit code while the publish steps still run. Use a
`PublishTestResults@2` `testResultsFiles` glob if you split runs into multiple JUnit files, and set
`mergeTestResults: true` to combine them.

## GitLab CI and Jenkins

The GitLab sample uses `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`, caches `.uv-cache` keyed on
`uv.lock`, runs validate and run, and publishes `reports/junit.xml` through
`artifacts:reports:junit` with `when: always`. Define `API_SECRET` and any passphrase as masked CI/CD
variables.

The Jenkins sample requires `uv` on the agent, binds credentials with `withCredentials`, runs the
same commands, and archives JUnit in `post { always { junit ... } }`. For encrypted secrets, bind a
second credential to `LYRA_SECRETS_PASSPHRASE` and provide `secrets.enc` to the workspace.

## JUnit details

- `tests` is the number of selected tasks: passed + failed + skipped + cancelled.
- `<failure>` is a failed assertion (or failure with no exception); `<error>` is a script, HTTP,
  extraction or dependency error. A task with both counts under errors, and failed assertion details
  stay in the error text.
- `SKIPPED` and `CANCELLED` become `<skipped>`.
- Failure details include end-to-end duration, retry-inclusive request duration and final-attempt
  response time.
- Properties include `lyra.version`, `environment`, `mode`, `tags`, `exclude_tags`, `workers`,
  `timed_out` and `fail_fast`.
- All text is redacted before XML escaping.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `No secrets passphrase provided` | Set `LYRA_SECRETS_PASSPHRASE` or `LYRA_SECRETS_PASSPHRASE_FILE` |
| `Failed to decrypt secrets file ...` | Wrong passphrase or corrupted file; restore `secrets.enc` |
| `Secret 'x' requires environment variable 'Y'` | Add `Y` to the job environment |
| `No requests matched the filter` | Check tags with `lyra list ... --mode/--include-tags/--exclude-tags` |
| `Run timeout exceeded` | Raise `--timeout` or per-request timeouts, or inspect slow requests |
| JUnit file missing from artifacts | Make sure the report step writes it and upload runs unconditionally |
