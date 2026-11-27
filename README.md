# gh-release-notify

把你 **star 的 GitHub 仓库** 新发的 Release，每 30 分钟检查一次，有新版就推送到 iPhone 锁屏（Bark）。

不需要一个一个 watch，也不需要维护订阅列表——每轮都会重新读 `https://github.com/ETF88888?tab=stars`，你以后新 star 的仓库会自动纳入。

## 原理

1. 抓取星标列表（公开 HTML 页，走 Next 分页），不调用 GitHub API，不消耗 API 配额。
2. 每个仓库读 `https://github.com/<owner>/<repo>/releases.atom`（公开 Atom），带 `If-None-Match` 条件请求，没变化就是 304。
3. 和 `state.json` 里的快照比对，有新 release 才汇总成**一条**推送。
4. 首次运行只建基线，不回刷历史版本。

## 启用步骤

1. 装 Bark App（App Store 搜 Bark），打开后复制设备 key（形如 `abcDEFghi...`，App 首页那串 URL 里的最后一段）。
2. 仓库 → Settings → Secrets and variables → Actions → New repository secret，名字 `BARK_KEY`，值填设备 key。
3. （可选）想用 ntfy 就再建一个 secret：名字 `NTFY_TOPIC`，值填你自定义的 topic。
4. Actions 页签 → 允许 workflow 运行（首次会提示启用）→ 手动 Run workflow 跑一次，验证推送。
5. 之后每 30 分钟自动跑，状态变化会自动 commit 到 `state.json`。

## 本地试跑

```bash
pip install requests
DRY_RUN=1 python notify.py     # 只打印，不推送
BARK_KEY=你的key python notify.py
```

## 已知限制

- GitHub 免费版 scheduled workflow 可能延迟 5–30 分钟触发，不是秒级。
- 私有仓库 60 天无提交会自动停用 scheduled workflow；本仓库每次运行都会 commit `state.json`（有变化时）保持活跃，若长期无新版本，去 Actions 页点一次 Run workflow 即可。
- 只覆盖 Release，不覆盖普通 commit / issue / PR（那需要 watch，会带来噪音）。
