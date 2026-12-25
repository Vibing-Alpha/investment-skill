# Stock Analysis System v7

US-stock investment-analysis skills — business-quality scoring, investment
theses (valuation / technical / events), portfolio decisions, screening, and
visual dashboards. Runs on **Claude Code, Cowork, Codex, Cursor, and OpenCode**.

美股投资分析 skill 系统 —— 业务质量评分、投资论点(估值 / 技术 / 事件)、组合决策、
选股、可视化看板。可在 **Claude Code、Cowork、Codex、Cursor、OpenCode** 上运行。

**[English](#english) · [中文](#中文)**

---

## English

### Quickstart

```bash
git clone https://github.com/Vibing-Alpha/investment-skill.git && cd investment-skill
python3 -m pip install -r requirements.txt      # yfinance + PyYAML
make setup                                       # guided first-run setup
# no make (e.g. native Windows)? → python3 -m scripts.distribute bootstrap
```

`make setup` walks you through your API key (`.env`), strategy (`strategy.yaml`),
and holdings (`portfolio-state.yaml`) — all personal + gitignored. Then open the
repo in your agent and try `/score-business AAPL`.

> **Run your agent from the repo root** — skills use repo-relative paths and do
> not work installed globally. Each agent reads its own skill layout
> automatically (`.claude/skills/` for Claude Code / Cowork; `.agents/skills/` +
> `AGENTS.md` for Codex / Cursor / OpenCode) — no extra setup.

Running unattended from a fresh throwaway clone (a cloud agent, CI) that is the
only copy of your portfolio? Set `STOCK_V7_HOME=<absolute path of that clone>`;
without it every run warns and `/portfolio` refuses.

### Cowork (plugin install)

Cowork installs through a GUI, but **expect MORE setup steps than the CLI
path above, not fewer** — a plugin install, a one-time GitHub App for
updates, and a slow first run. If you are comfortable with a terminal, the
Quickstart above is the simpler route. On Cowork:

1. **Select a project folder** for the session — this is the ONLY storage
   that persists across Cowork sessions; the code will live there.
2. Plugin UI → add marketplace **`Vibing-Alpha/investment-skill`** → install
   **`stock-v7-skills`**.
3. Run **`/stock-v7-setup`** — it clones this repo into your project folder,
   creates a private `.venv` there, and seeds your three config files.
   **The first run takes several minutes** (clone + dependency install) —
   that is normal.
4. Fill in `.env` (the two API keys), `strategy.yaml`, and
   `portfolio-state.yaml` (edit them in your local folder, or ask the
   agent), then run `/stock-v7-setup` again to confirm.
5. Use the skills as on any other agent.

**Updating on Cowork has TWO halves** (the skills warn you when they drift
apart): the **clone** (`python3 -m scripts.update apply`, or ask the agent)
AND the **plugin** — marketplace entry → enable **auto-update** (the first
time it prompts you to install the **Claude GitHub App**; install it) →
refresh the marketplace → press the plugin's **Update** button. The button
stays greyed out until the marketplace has refreshed.

### Skills

| Command | What it does |
|---------|--------------|
| `/score-business TICKER` | Business-quality analysis |
| `/investment-thesis TICKER` | Valuation + technical timing + catalysts + thesis |
| `/etf-thesis TICKER` | The same question for a non-leveraged equity **ETF** — needs no prior run |
| `/portfolio` | Whole-portfolio review + buy/sell/hold + order recommendations |
| `/screen-stocks` | Find tickers by price action / sector / watchlist |
| `/research-industry` | Candidate tickers in a sector |
| `/monitor` | Daily triage of holdings + watchlist (routes; never trades) |
| `/write-report TICKER` | Readable Markdown report from an analysis |
| `/generative-ui` | Standalone HTML dashboard from an analysis |
| `/track-record` | Archive broker facts before they expire, tag orders with the thesis behind them, quarterly summary |
| `/stock-v7-setup` | First-run setup, or re-check your config later (same work as `make setup`) |

**Orders are recommendations — nothing here places a trade.** `/portfolio`
proposes them and you execute at your own broker; the order vocabulary
(`market` / `limit` / `stop` / `stop_limit` / `moc` / `loc` / `gtc`) is
ordinary broker vocabulary, not tied to any one of them.

**`/track-record` is the exception: Interactive Brokers only, through the
IBKR MCP server.** It reads five tools read-only — trades, orders,
performance, positions, balances — and never places or amends anything. It
compiles against IBKR's response contract, not a generic one, so another
broker's MCP would need its own probe before any of it runs; without the
server connected the skill does not run at all. The rest of the system needs
no broker connection.

**ETFs take a separate, narrow path.** A fund has no business to score, so
`/score-business` forwards it. Only non-leveraged **equity** ETFs are in scope —
leveraged and inverse funds are blocked, and bond / commodity / currency funds
(SGOV, GLD, TLT …) are refused as out-of-scope composition, each with the reason
stated. **Buying one takes your explicit approval:** add an `etf_policy` block to
`strategy.yaml` (see `strategy.example.yaml`) listing the fund and the date you
reviewed it. Approvals expire after 90 days; without one the analysis still runs,
the fund simply cannot be entered.

See [`CLAUDE.md`](CLAUDE.md) for the data flow and output conventions (every
number is sourced; units/FX explicit; portfolio limits enforced). Human-facing
reports honor `output_language` in `strategy.yaml` (any language); JSON analysis
is always English.

### Updating

```bash
python3 -m scripts.update check     # newer release? (also auto-checked on session start)
python3 -m scripts.update apply     # fast-forward to it + show the changelog
```

Updates are opt-in and never overwrite your local edits. Release notes:
[`CHANGELOG.md`](CHANGELOG.md).

### Requirements

Python 3.10+, `yfinance` + `PyYAML`. Two data-API keys are required —
`FINANCIAL_DATASETS_API_KEY` (financialdatasets.ai) and `FMP_API_KEY`
(financialmodelingprep.com); `FINNHUB_API_KEY` (finnhub.io) is optional,
but without it most reruns re-analyse a ticker instead of reusing the last run.

---

## 中文

### 快速开始

```bash
git clone https://github.com/Vibing-Alpha/investment-skill.git && cd investment-skill
python3 -m pip install -r requirements.txt      # yfinance + PyYAML
make setup                                       # 引导式首次设置
# 没有 make(如原生 Windows)? → python3 -m scripts.distribute bootstrap
```

`make setup` 会引导你填:API key(`.env`)、投资策略(`strategy.yaml`)、持仓
(`portfolio-state.yaml`)—— 全部是个人配置且 gitignored。然后在你的 agent 里打开本
仓库,试试 `/score-business AAPL`。

> **务必在仓库根目录启动 agent** —— skill 用的是仓库相对路径,全局安装无法工作。每种
> agent 会自动读取各自的 skill 布局(Claude Code / Cowork 读 `.claude/skills/`;
> Codex / Cursor / OpenCode 读 `.agents/skills/` + `AGENTS.md`)—— 无需额外设置。

无人值守、每次都用一份新克隆运行(云端代理、CI),且这份克隆是你唯一的持仓副本?
设置 `STOCK_V7_HOME=<这份克隆的绝对路径>`;不设置时每次运行都会警告,`/portfolio` 会拒绝运行。

### Cowork(插件安装)

Cowork 走图形界面安装,但**设置步骤比上面的 CLI 路径更多,不是更少**——要装插件、
首次更新还要装一个 GitHub App、首次 setup 也比较慢。会用终端的话,上面的快速开始
反而更省事。Cowork 上的步骤:

1. **为会话选择一个项目文件夹**——这是 Cowork 唯一跨会话持久的存储,代码会装在
   这里。
2. 插件界面 → 添加 marketplace **`Vibing-Alpha/investment-skill`** → 安装
   **`stock-v7-skills`**。
3. 运行 **`/stock-v7-setup`** —— 它会把本仓库 clone 进你的项目文件夹、在里面建
   专属 `.venv`、并生成三个配置文件的模板。**首次运行需要几分钟**(clone + 装依
   赖),属正常现象。
4. 填好 `.env`(两个 API key)、`strategy.yaml`、`portfolio-state.yaml`(直接在
   本地文件夹里编辑,或让 agent 代填),然后再跑一次 `/stock-v7-setup` 确认。
5. 之后与其他 agent 一样使用各 skill。

**Cowork 上的更新分两半**(两边版本不一致时 skill 会主动警告):**clone 侧**
(`python3 -m scripts.update apply`,或让 agent 更新)和**插件侧**——marketplace
条目 → 开启**自动更新**(首次会提示安装 **Claude GitHub App**,装上)→ 刷新
marketplace → 点插件的 **Update** 按钮。marketplace 没刷新前,按钮是灰色的。

### Skills(技能)

| 命令 | 作用 |
|------|------|
| `/score-business TICKER` | 业务质量分析 |
| `/investment-thesis TICKER` | 估值 + 技术择时 + 催化事件 + 投资论点 |
| `/etf-thesis TICKER` | 对**非杠杆股票型 ETF** 问同样的问题 —— 无需先跑其他分析 |
| `/portfolio` | 全组合复盘 + 买/卖/持 + 订单建议 |
| `/screen-stocks` | 按涨跌幅 / 板块 / 自选筛选股票 |
| `/research-industry` | 某行业的候选标的 |
| `/monitor` | 持仓+自选每日分诊(路由到对应 skill;从不下单)|
| `/write-report TICKER` | 把分析写成可读的 Markdown 报告 |
| `/generative-ui` | 把分析做成独立 HTML 看板 |
| `/track-record` | 在券商记录过期前归档、给订单打上当时的投资理由、季度复盘 |
| `/stock-v7-setup` | 首次安装,或之后重新检查配置(等同 `make setup`)|

**订单只是建议 —— 本系统不下单。** `/portfolio` 给出建议,由你在自己的券商执行;
订单词汇(`market` / `limit` / `stop` / `stop_limit` / `moc` / `loc` / `gtc`)
是通用券商词汇,不绑定任何一家。

**`/track-record` 是唯一例外:仅支持盈透(Interactive Brokers),通过 IBKR MCP
服务器。** 它只读五个工具 —— 成交、订单、业绩、持仓、余额 —— 从不下单或改单。
它是按 IBKR 的响应契约编译的,不是通用契约,所以换一家券商的 MCP 需要先做自己的
探测;MCP 服务器未连接时该 skill 直接不运行。系统其余部分不需要任何券商连接。

**ETF 走独立且刻意收窄的路径。** 基金没有"业务"可评分,`/score-business` 会转发它。
只支持**非杠杆股票型** ETF:杠杆与反向基金被拦截;债券/商品/货币基金(SGOV、GLD、TLT …)
按"成分超出范围"拒绝 —— 每一条都会说明理由,而不是静默丢弃。
**买入需要你本人明确批准:** 在 `strategy.yaml` 加 `etf_policy` 段(见 `strategy.example.yaml`),
列出该基金和你复核它的日期。批准 90 天过期;没有批准时分析照跑,只是不能建仓。

数据流与输出约定(每个数字都带来源标签;单位/汇率显式;组合限额强制)详见
[`CLAUDE.md`](CLAUDE.md)。人面向报告用 `strategy.yaml` 的 `output_language`(任意语言);
JSON 分析恒为英文。

### 更新

```bash
python3 -m scripts.update check     # 有新版吗?(会话启动时也会自动检查)
python3 -m scripts.update apply     # 快进到最新版 + 显示更新日志
```

更新是可选的,绝不覆盖你的本地改动。更新日志见 [`CHANGELOG.md`](CHANGELOG.md)。

### 环境要求

Python 3.10+,`yfinance` + `PyYAML`。需要两个数据 API key:`FINANCIAL_DATASETS_API_KEY`
(financialdatasets.ai)和 `FMP_API_KEY`(financialmodelingprep.com);
`FINNHUB_API_KEY`(finnhub.io)可选;没有它,大多数重跑会重新分析,不能复用上次的结果。
