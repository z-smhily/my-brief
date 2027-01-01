#!/usr/bin/env python3
"""通过 GitHub REST API 一键把 my-brief 部署到 GitHub Pages。

凭证来源（优先级）：
  1. 环境变量 GITHUB_TOKEN
  2. /Users/zhang/.workbuddy/.gh-token（单行 Classic PAT，需 repo + workflow 权限）

可选：/Users/zhang/.workbuddy/.ai-api-key 存在时，自动写入仓库 Secret AI_API_KEY。
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, "/tmp/ghlibs")

BASE = Path(__file__).resolve().parent
REPO = "my-brief"
TOKEN_FILE = Path("/Users/zhang/.workbuddy/.gh-token")
AI_KEY_FILE = Path("/Users/zhang/.workbuddy/.ai-api-key")
EXCLUDE = {"deploy_github.py", ".git", "__pycache__", ".workbuddy", ".DS_Store"}


def api(method, path, payload=None, token=""):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        "https://api.github.com" + path,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "my-brief-deploy",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"message": raw.decode("utf-8", "replace")}


def must(status, result, label):
    if status >= 400:
        raise RuntimeError(f"{label} 失败 ({status}): {result.get('message', result)}")


def main():
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token and TOKEN_FILE.exists():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise SystemExit(f"未找到 GitHub Token，请先写入 {TOKEN_FILE}")

    st, user = api("GET", "/user", token=token)
    must(st, user, "读取账号")
    owner = user["login"]
    print(f"账号：{owner}")

    st, repo = api("GET", f"/repos/{owner}/{REPO}", token=token)
    if st == 404:
        st, repo = api("POST", "/user/repos", {
            "name": REPO,
            "description": "Z-News：只收你关心的事，中文热点 + 海外政经，标题摘要中译，点击跳转原文",
            "public": True,
            "auto_init": False,
        }, token=token)
        must(st, repo, "创建仓库")
        print(f"已创建仓库：{repo['html_url']}")
    else:
        must(st, repo, "检查仓库")
        print(f"使用已有仓库：{repo['html_url']}")
    branch = repo.get("default_branch") or "main"

    files = sorted(
        p for p in BASE.rglob("*")
        if p.is_file() and not (set(p.relative_to(BASE).parts) & EXCLUDE) and p.name not in EXCLUDE
    )
    print(f"上传 {len(files)} 个文件…")
    for p in files:
        rel = p.relative_to(BASE).as_posix()
        st, old = api("GET", f"/repos/{owner}/{REPO}/contents/{rel}?ref={branch}", token=token)
        sha = old.get("sha") if st == 200 else None
        body = {
            "message": "Update " + rel,
            "content": base64.b64encode(p.read_bytes()).decode("ascii"),
            "branch": branch,
        }
        if sha:
            body["sha"] = sha
        st, res = api("PUT", f"/repos/{owner}/{REPO}/contents/{rel}", body, token=token)
        if st == 403 and rel.startswith(".github/workflows/"):
            print("  ! 跳过", rel, "（当前令牌缺少 Workflows 权限；仓库中已有该文件）")
            continue
        must(st, res, "上传 " + rel)
        print("  ✓", rel)

    st, pages = api("GET", f"/repos/{owner}/{REPO}/pages", token=token)
    if st == 404:
        st, pages = api("POST", f"/repos/{owner}/{REPO}/pages", {"build_type": "workflow"}, token=token)
        must(st, pages, "创建 Pages")
        print("已启用 Pages（GitHub Actions）：", pages.get("html_url"))
    else:
        must(st, pages, "检查 Pages")
        if pages.get("build_type") != "workflow":
            st, pages = api("PUT", f"/repos/{owner}/{REPO}/pages", {"build_type": "workflow"}, token=token)
            must(st, pages, "切换 Pages 构建方式")
        print("Pages 已启用：", pages.get("html_url"))

    from nacl import bindings
    st, pk = api("GET", f"/repos/{owner}/{REPO}/actions/secrets/public-key", token=token)
    must(st, pk, "读取 Secrets 公钥")

    def put_secret(name, value):
        sealed = bindings.crypto_box_seal(value.encode("utf-8"), base64.b64decode(pk["key"]))
        st, res = api("PUT", f"/repos/{owner}/{REPO}/actions/secrets/{name}", {
            "encrypted_value": base64.b64encode(sealed).decode("ascii"),
            "key_id": pk["key_id"],
        }, token=token)
        must(st, res, "写入 " + name)
        print("已写入 Secret", name)

    def read_setting(name, filename):
        val = os.environ.get(name, "").strip()
        if not val:
            p = Path("/Users/zhang/.workbuddy") / filename
            if p.exists():
                val = p.read_text(encoding="utf-8").strip()
        return val

    ai_key = read_setting("AI_API_KEY", ".ai-api-key")
    ai_base = read_setting("AI_API_BASE", ".ai-api-base")
    ai_model = read_setting("AI_MODEL", ".ai-api-model")
    if ai_key:
        put_secret("AI_API_KEY", ai_key)
        put_secret("AI_API_BASE", ai_base or "https://api.deepseek.com/v1")
        put_secret("AI_MODEL", ai_model or "deepseek-chat")
        print("翻译与兴趣打分已启用")
    else:
        print("未设置 AI_API_KEY：可稍后在 Settings → Secrets → Actions 添加，以启用中文翻译")

    st, res = api("POST", f"/repos/{owner}/{REPO}/actions/workflows/daily-brief.yml/dispatches",
                  {"ref": branch}, token=token)
    must(st, res, "触发 Daily Brief")
    print("已触发首次采集与发布，等待 GitHub Actions 运行…")

    for _ in range(20):
        time.sleep(6)
        st, runs = api("GET", f"/repos/{owner}/{REPO}/actions/runs?per_page=5", token=token)
        if st == 200 and runs.get("workflow_runs"):
            run = runs["workflow_runs"][0]
            if run.get("status") == "completed":
                print("首次运行结论：", run.get("conclusion"), "详情：", run.get("html_url"))
                break
            print("  运行中：", run.get("status"))
    print(f"完成！手机访问：https://{owner}.github.io/{REPO}/")


if __name__ == "__main__":
    main()
