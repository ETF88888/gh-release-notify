#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GitHub star 仓库新 Release 推送

流程：
1. 抓取 https://github.com/<user>?tab=stars 的公开星标列表（HTML，多页，走 Next 链接）。
2. 每个仓库读 https://github.com/<owner>/<repo>/releases.atom（公开 Atom，不走 API，不消耗 API 配额）。
   带 If-None-Match 条件请求，没变就是 304，省流量。
3. 和 state.json 里的快照比对，有新的 release 就汇总成一条推送（Bark / ntfy）。
4. 首次运行只建基线，不推送（避免把历史版本全刷一遍）。

环境变量：
  GH_USER     星标账号，默认 ETF88888
  BARK_KEY    Bark 设备 key（不填则不发 Bark）
  NTFY_TOPIC  ntfy topic（不填则不发 ntfy）
  DRY_RUN     1 = 只打印不推送
  LOOKBACK_HOURS 首次基线后，只推最近 N 小时内发布的版本，默认 48
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests

GH_USER = os.environ.get("GH_USER", "ETF88888").strip()
BARK_KEY = os.environ.get("BARK_KEY", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_SENDKEY", "").strip()
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
LOOKBACK_HOURS = int(os.environ.get("LOOKBACK_HOURS", "48"))

STATE_FILE = os.environ.get("STATE_FILE", "state.json")
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
TIMEOUT = 25
MAX_PAGES = 8


REPO_ITEM_RE = re.compile(
    r'<span class="text-normal">\s*([^/<>]+?)\s*/\s*</span>\s*([^<]+?)\s*</a>'
)
NEXT_LINK_RE = re.compile(
    r'<a[^>]+class="[^"]*BtnGroup-item[^"]*"[^>]+href="([^"]+)"[^>]*>\s*Next\s*</a>'
)
ENTRY_RE = re.compile(r"<entry>(.*?)</entry>", re.S)
TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)
UPDATED_RE = re.compile(r"<updated>(.*?)</updated>", re.S)
LINK_RE = re.compile(r'<link[^>]+rel="alternate"[^>]+href="([^"]+)"', re.S)
ENTRY_ID_RE = re.compile(r"<id>(.*?)</id>", re.S)


def log(*a):
    print(*a, flush=True)


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"version": 1, "repos": {}}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("repos", {})
        return data
    except Exception:
        return {"version": 1, "repos": {}}


def save_state(state):
    state["last_check"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def star_url(cursor=None):
    base = "https://github.com/%s?tab=stars" % quote(GH_USER, safe="")
    if cursor:
        base += "&after=" + quote(cursor, safe="")
    return base


def list_starred(session):
    """返回 [(owner, repo), ...]，按页面顺序去重"""
    repos, seen, url = [], set(), star_url()
    for _ in range(MAX_PAGES):
        r = session.get(url, timeout=TIMEOUT)
        if r.status_code != 200:
            log("! 抓星标页失败:", r.status_code, url)
            break
        html = r.text
        found = 0
        for owner, name in REPO_ITEM_RE.findall(html):
            owner, name = owner.strip(), name.strip()
            if not owner or not name:
                continue
            key = "%s/%s" % (owner, name)
            if key.lower() in seen:
                continue
            seen.add(key.lower())
            repos.append((owner, name, key))
            found += 1
        m = NEXT_LINK_RE.search(html)
        if not m or found == 0:
            break
        nxt = m.group(1).replace("&amp;", "&")
        url = nxt if nxt.startswith("http") else "https://github.com" + nxt
        time.sleep(1.0)
    return repos


def parse_entry(block):
    tag = ""
    t = TITLE_RE.search(block)
    if t:
        tag = re.sub(r"\s+", " ", t.group(1)).strip()
    upd = ""
    u = UPDATED_RE.search(block)
    if u:
        upd = u.group(1).strip()
    href = ""
    l = LINK_RE.search(block)
    if l:
        href = l.group(1).strip()
    eid = ""
    i = ENTRY_ID_RE.search(block)
    if i:
        eid = i.group(1).strip()
    return {"tag": tag, "updated": upd, "url": href, "id": eid}


def latest_release(session, owner, name, etag):
    url = "https://github.com/%s/%s/releases.atom" % (owner, name)
    headers = {}
    if etag:
        headers["If-None-Match"] = etag
    r = session.get(url, headers=headers, timeout=TIMEOUT)
    if r.status_code == 304:
        return {"status": "unchanged", "etag": etag}
    if r.status_code != 200:
        return {"status": "error", "code": r.status_code}
    blocks = ENTRY_RE.findall(r.text)
    if not blocks:
        return {"status": "no_release", "etag": r.headers.get("ETag", "")}
    entry = parse_entry(blocks[0])
    return {
        "status": "ok",
        "etag": r.headers.get("ETag", ""),
        "entry": entry,
        "count": len(blocks),
    }


def push_bark(title, body, url="", group="github-release", icon=""):
    if not BARK_KEY:
        return
    data = {
        "title": title,
        "body": body,
        "group": group or "github-release",
        "level": "active",
        "sound": "bell",
        "icon": icon or "https://github.githubassets.com/favicons/favicon.png",
    }
    if url:
        data["url"] = url
    try:
        r = requests.post(
            "https://api.day.app/%s" % quote(BARK_KEY, safe=""),
            json=data,
            timeout=TIMEOUT,
        )
        log("Bark:", r.status_code, r.text[:120])
    except Exception as e:
        log("Bark 失败:", e)


def push_ntfy(title, body, url=""):
    if not NTFY_TOPIC:
        return
    headers = {"Title": title, "Tags": "github"}
    if url:
        headers["Click"] = url
    try:
        r = requests.post(
            "https://ntfy.sh/%s" % quote(NTFY_TOPIC, safe=""),
            data=body.encode("utf-8"),
            headers=headers,
            timeout=TIMEOUT,
        )
        log("ntfy:", r.status_code, r.text[:120])
    except Exception as e:
        log("ntfy 失败:", e)


def push_serverchan(title, desp):
    """Server酱³（sctp 开头，push.ft07.com）或 Turbo（SCT 开头，sctapi.ftqq.com）。"""
    if not SERVERCHAN_KEY:
        return
    key = SERVERCHAN_KEY
    url = ""
    if key.startswith("sctp"):
        m = re.match(r"sctp(\d+)", key)
        if m:
            url = "https://%s.push.ft07.com/send/%s.send" % (m.group(1), key)
    else:
        url = "https://sctapi.ftqq.com/%s.send" % key
    if not url:
        log("Serverchan: SendKey 格式无法识别")
        return
    try:
        r = requests.post(url, data={"title": title, "desp": desp}, timeout=TIMEOUT)
        log("Serverchan:", r.status_code, r.text[:120])
    except Exception as e:
        log("Serverchan 失败:", e)





def notify_fresh(fresh):
    """单个版本推一条；多个仓库同时发版合并一条，项目之间空一行；全部列出，不截断；不带链接"""
    def fmt_time(s):
        try:
            ts = datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            return ts.astimezone().strftime("%m-%d %H:%M")
        except Exception:
            return s or ""

    def short_tag(tag, limit=30):
        """版本名截短：只留标题第一段，去掉长描述"""
        name = (tag or "").strip()
        for sep in (" · ", " - ", " ·", "（", " ("):
            if sep in name:
                name = name.split(sep)[0]
        name = re.sub(r"\s+", " ", name).strip()
        if not name:
            return "新版本"
        return name if len(name) <= limit else name[: limit - 1] + "…"


    VER_RE = re.compile(r"(?<![A-Za-z0-9])(?:[vV])?\d+(?:\.\d+)+(?:[._-][A-Za-z0-9]+)*")
    SUFFIX_RE = re.compile(r"\s*(正式版本|正式版|测试版本|测试版|预发布|预览版本|预览版|开发版本|开发版|稳定版本|稳定版|beta[.\d]*|alpha[.\d]*|rc[.\d]*)", re.I)

    PAREN_RE = re.compile(r"\s*[（(]([^()（）]{1,24})[）)]")

    def version_of(tag):
        """只留版本号本体：去掉项目名和描述性注释，但保留构建信息。
        DouDuo 2.0.5 · 直播发言更稳 -> 2.0.5
        Kernarium 1.2 IPA + Prebuilts -> 1.2
        Erosion-CN v1.0.8 (Build 33) -> v1.0.8 (Build 33)
        SimpleLive 1.13.4 正式版 -> 1.13.4 正式版
        mytv V3.1.0.254 预览版本 -> V3.1.0.254 预览版本
        """
        name = (tag or "").strip()
        m = VER_RE.search(name)
        if not m:
            return short_tag(name, 20)
        ver = m.group(0)
        tail = name[m.end():]
        pm = PAREN_RE.search(tail)
        if pm:
            return (ver + " (" + pm.group(1).strip() + ")").strip()
        sm = SUFFIX_RE.match(tail)
        if sm:
            return (ver + " " + sm.group(1)).strip()
        return ver

    def repo_icon(repo):
        return "https://github.com/%s.png?size=64" % repo.split("/")[0]

    def ts_key(i):
        try:
            return datetime.strptime(i["updated"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except Exception:
            return datetime.min.replace(tzinfo=timezone.utc)

    fresh = sorted(fresh, key=ts_key, reverse=True)   # 新的在前

    log("---- 推送内容 ----")

    blocks, md_blocks = [], []
    for i in fresh:
        ver = version_of(i["tag"])
        time_s = fmt_time(i["updated"]) or "刚刚"
        repo = i["repo"]
        url = i.get("url") or "https://github.com/%s/releases" % repo
        blocks.append("%s · %s\n%s" % (repo, ver, time_s))
        md_blocks.append("[%s · %s](%s)\n%s" % (repo, ver, url, time_s))
    title = "GitHub 新版本 · %d 个仓库" % len(fresh)
    body = "\n\n".join(blocks)
    md_body = "\n\n".join(md_blocks)
    log(title)
    log(body)
    if DRY_RUN:
        log("(DRY_RUN，不实际推送)")
        return 0
    push_bark(title, body, group="github-release")
    push_ntfy(title, body)
    push_serverchan(title, md_body)
    return 0


def main():
    if os.environ.get("TEST_PUSH") == "1":
        title = "GitHub Actions 测试推送"
        body = "来自 Actions 运行环境（%s），收到说明推送链路正常。" % datetime.now().strftime("%Y-%m-%d %H:%M")
        log("---- 测试推送 ----")
        log(title)
        log(body)
        push_bark(title, body)
        push_ntfy(title, body)
        push_serverchan(title, body)
        return 0

    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})

    state = load_state()
    baseline = not state["repos"]
    repos = list_starred(session)
    log("星标仓库数：", len(repos), "(基线)" if baseline else "")

    old = state["repos"]
    new_state = {}
    fresh = []          # 需要推送的新版本
    errors = 0

    for idx, (owner, name, key) in enumerate(repos, 1):
        prev = old.get(key, {})
        try:
            res = latest_release(session, owner, name, prev.get("etag"))
        except Exception as e:
            log("  ! %s 请求异常: %s" % (key, e))
            errors += 1
            new_state[key] = prev
            continue

        if res["status"] == "unchanged":
            new_state[key] = prev
        elif res["status"] in ("no_release", "error"):
            new_state[key] = {"etag": res.get("etag", prev.get("etag", "")),
                              "tag": prev.get("tag", ""),
                              "updated": prev.get("updated", ""),
                              "url": prev.get("url", "")}
        else:
            e = res["entry"]
            new_state[key] = {"etag": res.get("etag", ""), "tag": e["tag"],
                              "updated": e["updated"], "url": e["url"], "id": e["id"]}
            if not baseline:
                if e["id"] and prev.get("id"):
                    is_new = e["id"] != prev.get("id")
                else:
                    is_new = bool(e["tag"]) and e["tag"] != prev.get("tag")
                if is_new:
                    fresh.append({"repo": key, "tag": e["tag"], "url": e["url"],
                                  "updated": e["updated"]})
            elif e["updated"]:
                # 首次建基线时，仍把最近 LOOKBACK_HOURS 内的版本推出来
                try:
                    ts = datetime.strptime(e["updated"], "%Y-%m-%dT%H:%M:%SZ").replace(
                        tzinfo=timezone.utc)
                    if datetime.now(timezone.utc) - ts <= timedelta(hours=LOOKBACK_HOURS):
                        fresh.append({"repo": key, "tag": e["tag"], "url": e["url"],
                                      "updated": e["updated"], "recent": True})
                except Exception:
                    pass
        if idx % 10 == 0:
            time.sleep(1.0)

    log("检查完成：%d 个仓库，%d 个新版本，%d 个请求失败" % (len(repos), len(fresh), errors))

    state["repos"] = new_state
    save_state(state)

    if not fresh:
        return 0

    return notify_fresh(fresh)


if __name__ == "__main__":
    sys.exit(main())
