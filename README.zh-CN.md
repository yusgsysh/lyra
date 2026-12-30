# lyra

[English](README.md) | [简体中文](README.zh-CN.md)

`lyra` 用 YAML 描述 HTTP 接口测试，需要动态逻辑时直接写 Python。它就是个命令行工具，配置和脚本
都在项目目录里。

## 快速开始

需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync

uv run lyra --help
uv run lyra validate ./example
uv run lyra list ./example
uv run lyra run ./example --workers 10 --report junit --output reports/junit.xml
```

仓库里的 `example/` 访问的是 `httpbin.org`，跑通需要联网。框架自身的测试用本地服务器，可以离线运行。

新建项目，或者单独跑一个请求文件：

```bash
uv run lyra init ./my-api-tests --name "My API Tests"
uv run lyra run example/requests/health.yaml
```

## 命令

| 命令 | 作用 |
|---|---|
| `lyra init [DIR] [--name NAME]` | 生成项目骨架 |
| `lyra validate PATH [-e ENV]` | 检查配置、文件、环境和依赖 |
| `lyra list PATH [--mode MODE] [--include-tags A,B] [--exclude-tags C,D]` | 列出请求、标签和依赖 |
| `lyra run PATH ...` | 运行项目或单个请求 YAML |
| `lyra import bruno SRC -o OUT` | 转换 Bruno collection（`bruno.json` 或 OpenCollection YAML） |
| `lyra import opencollection SRC -o OUT` | 转换 Bruno OpenCollection（YAML）collection |
| `lyra import postman COLLECTION -o OUT [-e ENV.json ...]` | 转换 Postman v2.1 collection |
| `lyra secrets init\|set\|list\|delete` | 管理 `secrets.enc` |

运行参数常用的几个：

```bash
uv run lyra run ./api-project \
  --env production \
  --mode smoke \
  --workers 10 \
  --var base_url=https://api.example.com \
  --report junit --output reports/junit.xml
```

模式其实就是标签筛选：`smoke` 选带 `smoke` 的请求，`regression` 选 `regression`，
`integration` 选 `integration`，`full` 全选。`--include-tags`（别名 `--tags`）要求同时带上所有列出的
标签；`--exclude-tags` 会排除带有任一列出标签的请求，如果被排除的请求是其他请求的依赖，依赖方也会被
移除。两者都可以用逗号分隔或重复传参。环境选择（`--env`）与标签过滤相互独立。退出码 `0` 表示全部
通过，`1` 表示测试或配置出错，`2` 表示命令行用法不对。完整参数见 [docs/cli.md](docs/cli.md)。

## 一个最小项目

```yaml
# project.yaml
version: "1"
name: Example API Tests
settings:
  timeout: 30
  retry: {attempts: 3, delay: 1}
  ignore_ssl_errors: false
environments:
  default: development
collections:
  - name: Authentication
    file: collections/authentication.yaml
```

```yaml
# environments/development.yaml
name: development
variables:
  base_url: https://dev.example.com
secrets:
  api_secret: {source: environment, key: API_SECRET}
```

```yaml
# requests/login.yaml
version: "1"
id: login
name: Login
tags: [smoke, authentication]
request:
  method: POST
  url: "{{base_url}}/api/login"
  headers: {Content-Type: application/json}
  body: {username: "{{username}}", password: "{{api_secret}}"}
scripts:
  pre_request: scripts/login.py
  test: scripts/login.py
assertions:
  - status: 200
  - json: {path: code, equals: 0}
extract:
  access_token: "$.data.access_token"
```

文件路径都相对于项目根目录解析，不允许指到目录外面。配置校验比较严格，未知字段、重复的 YAML 键和
非法值都会报错，并指出是哪个文件、哪个字段。`settings.ignore_ssl_errors` 默认 `false`，设为
`true` 可跳过 TLS 证书验证；也可以在单个请求里设置，或用 `verify_tls` 指定 CA 证书路径。完整格式见
[docs/configuration.md](docs/configuration.md)。

## 脚本钩子

```python
# scripts/login.py
from scripts.signing import build_signature   # 普通的 Python import 就行


def pre_request(ctx):
    ctx.request.set_header("X-Signature", build_signature(ctx))


def post_response(ctx):
    ctx.vars.set("request_id", ctx.response.headers.get("X-Request-Id", ""))


def test(ctx):
    assert ctx.response.status == 200
    assert ctx.response.json()["code"] == 0
```

单个请求的执行顺序：

```text
解析变量 -> pre_request -> 发送请求 -> post_response -> 提取 -> test -> 声明式断言
```

`pre_request` 抛异常时请求不会发出去。`post_response` 出错只会记录下来，后面的步骤照常执行。
`test` 里抛 `AssertionError` 算断言失败，其他异常算脚本错误。脚本错误不会触发 HTTP 重试。脚本文件或
钩子函数缺失默认会报错（`lyra validate` 和运行时都会检查）；只有显式写 `optional: true` 才允许跳过。
请求必须至少有一个断言（包括 `test` 钩子）才能通过，否则会以 `NoAssertionsError` 失败；确实不需要
断言时需显式设置 `allow_no_assertions: true`。

钩子里可以拿到 `ctx.request`、只读的 `ctx.response`，以及 `ctx.vars`、`ctx.env`、`ctx.crypto`、
`ctx.logger`、`ctx.config`、`ctx.data`。具体用法见 [docs/scripting.md](docs/scripting.md)。

## 依赖、Secret 和报告

```yaml
requests:
  - id: login
    file: requests/login.yaml
  - id: get_user
    file: requests/get_user.yaml
  - id: health
    file: requests/health.yaml
```

使用 `{{tasks.<id>.<output>}}` 引用其他任务提取的输出，例如
`Authorization: "Bearer {{tasks.login.access_token}}"`。引用也会沿 request、collection、
environment 和 global 作用域的变量值递归解析；默认开启 `infer_dependencies: true` 时，会自动补上
对应的 `depends_on` 边。引用了不存在的任务或未声明的输出会在配置校验阶段报错。在 `project.yaml`
中设为 `false` 可关闭自动推断，要求显式声明 `depends_on`。

写 `depends_on: [login]` 的任务会继承 login 的运行时变量和 Cookie；依赖输出始终可以通过
`tasks.<id>.<output>` 访问。可选的 `outputs` 映射（`outputs: {token: access_token}`）仍可把提取值
映射成子任务的普通变量。多个依赖设置了同一个变量时，按配置里声明的顺序覆盖，谁最后跑完不影响结果；
命令行传入的 `--var` 不会被覆盖。每个任务都有自己独立的变量、Cookie、HTTP 客户端和 `ctx.data`。
依赖失败后，下游任务标记为跳过，不相关的任务继续执行。`--timeout` 是软超时：会取消还没开始的任务，
并限制在途 HTTP 请求和重试，但无法中断同步 Python 钩子（需要硬上限时请配合 CI/容器的外部超时）；
`--fail-fast` 在第一个失败出现后取消剩余任务。

`--report` 除了终端摘要外，还能输出 `json`、`junit` 或 `html`。HTML 报告是一个自包含的 XHTML
文件，用表格布局和内联样式，浏览器和 Outlook 里都能直接查看。不指定 `--output` 时，默认写入
`lyra-report.json`、`lyra-junit.xml` 或 `lyra-report.html`。

Secret 存在项目根目录的 `secrets.enc` 里，用口令派生出的密钥加密（PBKDF2-HMAC-SHA256 + Fernet），
口令本身不会落盘。

```bash
export LYRA_SECRETS_PASSPHRASE='use-a-strong-passphrase'
uv run lyra secrets init
uv run lyra secrets set API_SECRET
uv run lyra secrets list
```

解析出来的 Secret、认证凭据、Cookie、名字看起来敏感的字段，以及通过 `sensitive_fields` 声明的字段，
在日志、终端输出以及各类报告文件里都会做脱敏；脚本自己读取的未知值可调用 `ctx.mark_sensitive(value)`。
变量和 Secret 的细节见 [docs/variables.md](docs/variables.md)，调度部分见
[docs/scheduler.md](docs/scheduler.md)。

## 文档

目前详细文档都是英文的：

- [架构](docs/architecture.md)
- [配置](docs/configuration.md)
- [命令行](docs/cli.md)
- [变量与 Secret](docs/variables.md)
- [脚本 API](docs/scripting.md)
- [加密工具](docs/crypto.md)
- [DAG 调度](docs/scheduler.md)
- [导入器](docs/importer.md)
- [CI/CD](docs/ci-cd.md)

## 开发

```bash
uv sync --frozen
uv run pytest
uv build
```

## 许可证

[MIT](LICENSE)
