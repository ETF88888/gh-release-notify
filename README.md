# gh-release-notify

把你 **star 的 GitHub 仓库** 新发的 Release 推送到 Server酱（微信），通知正文带对应 Release 链接。

不需要一个一个 watch，也不需要维护订阅列表——每轮都会重新读 `https://github.com/ETF88888?tab=stars`，你以后新 star 的仓库会自动纳入。

## 原理

1. 抓取星标列表（公开 HTML 页，走 Next 分页），不调用 GitHub API，不消耗 API 配额。
2. 每个仓库读 `https://github.com/<owner>/<repo>/releases.atom`（公开 Atom），带 `If-None-Match` 条件请求，没变化就是 304。
3. 和 `state.json` 里的快照比对，有新 release 才汇总成**一条**推送。
4. 首次运行只建基线，不回刷历史版本。

## 启用步骤

1. 在 Server酱（sct.ftqq.com）获取 SendKey（`SCT` 开头走 Turbo，`sctp` 开头走 push.ft07.com，脚本自动识别）。
2. 仓库 → Settings → Secrets and variables → Actions → New repository secret，名字 `SERVERCHAN_SENDKEY`，值填 SendKey。
3. （可选）想用 ntfy 就再建一个 secret：名字 `NTFY_TOPIC`，值填你自定义的 topic。
4. Actions 页签 → 允许 workflow 运行（首次会提示启用）→ 手动 Run workflow 跑一次，验证推送。
5. 触发方式为 `workflow_dispatch`，由外部自动化（手机快捷指令等）定时唤起。

## 本地试跑

```bash
pip install requests
DRY_RUN=1 python notify.py     # 只打印，不推送
SERVERCHAN_SENDKEY=你的key python notify.py
```

## 已知限制

- 触发依赖外部自动化唤起；若定时链路中断，Actions 不会自己跑。
- 只覆盖 Release，不覆盖普通 commit / issue / PR（那需要 watch，会带来噪音）。
- Server酱免费版有每日条数额度，超出部分发不出来。
