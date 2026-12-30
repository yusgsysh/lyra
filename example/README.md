# Example API project

A runnable native `apitest` project. It targets public `httpbin.org`, so running it needs network
access.

```bash
uv run apitest validate ./example
uv run apitest list ./example
uv run apitest run ./example --workers 10 --report junit --output reports/junit.xml
```

| Request | Tags | Demonstrates |
|---|---|---|
| `health` | smoke, regression | GET, query params, status/json/header/response-time assertions |
| `login` | smoke, authentication | JSON body, secret variable `{{demo_password}}` from `demo_password` secret alias, extraction `access_token` |
| `profile` | smoke, authentication | Qualified output reference `{{tasks.login.access_token}}` (implicit dependency), Bearer auth |
| `session_start` | integration | Cookie set through a redirect; chain cookie jar snapshot |
| `session_check` | integration | Automatic dependency inheritance of cookies |
| `signed_request` | integration | Python hooks with a normal `from scripts...` import, `ctx.crypto.hmac_sha256`, request mutation, `ctx.data`, `ctx.response`, Python `assert` |
| `basic_auth` | regression | Basic auth using a secret variable resolved from `APITEST_DEMO_PASSWORD` |

`demo_password` is declared in `environments/development.yaml` with `source: environment`,
`key: APITEST_DEMO_PASSWORD`. The committed `.env` contains only a demo value for this example
(`APITEST_DEMO_PASSWORD=demo-pass`) so the project runs out of the box. Real projects should keep
`.env` out of version control and inject secrets through CI environment variables or `secrets.enc`.

Try tag and mode filters:

```bash
uv run apitest run ./example --mode smoke
uv run apitest run ./example --mode regression
uv run apitest run ./example --mode integration
uv run apitest run ./example --tags smoke,authentication
uv run apitest run ./example --mode smoke --exclude-tags authentication
uv run apitest run ./example --report json --output reports/result.json
uv run apitest run ./example --report html --output reports/report.html
```

Override a variable from the CLI:

```bash
uv run apitest run ./example --mode smoke --var username=another_user
```
