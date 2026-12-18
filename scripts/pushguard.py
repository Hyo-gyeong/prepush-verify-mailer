#!/usr/bin/env python3
"""push 전 무결성 검증 + Gmail 알림.

사용법:
  pushguard.py gate               # Claude Code PreToolUse 훅 진입점 (stdin JSON)
  pushguard.py verify [--dry]     # 수동/git pre-push 용. --dry 는 메일·캐시·로그 없이 검사만
  pushguard.py summary [--auto]   # 일일 요약 메일. --auto 는 SessionStart 훅용
  pushguard.py install-git-hook   # 현재 레포에 .git/hooks/pre-push 설치
"""
import hashlib
import json
import os
import re
import smtplib
import subprocess
import sys
import time
from datetime import date, datetime
from email.message import EmailMessage
from html import escape
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8")

# ---- 설정 (환경변수) ----
HOME = Path(os.environ.get("PUSHGUARD_HOME", Path.home() / ".push-guard"))
AUDIT, CACHE, STATE = HOME / "audit.jsonl", HOME / "cache.json", HOME / "state.json"
MODE = os.environ.get("PUSHGUARD_MODE", "mixed")  # mixed | strict | warn
MAIL = os.environ.get("PUSHGUARD_MAIL", "each")  # each | daily | off
MAX_MB = float(os.environ.get("PUSHGUARD_MAX_MB", "5"))
TEST_CMD = os.environ.get("PUSHGUARD_TEST_CMD", "")
DEPLOY_PATTERN = os.environ.get("PUSHGUARD_DEPLOY_PATTERN", "")

PUSH_RE = re.compile(r"(?:^|[;&|(]\s*)git(?:\s+-[cC]\s+\S+|\s+--\S+)*\s+push\b")
ENV_RE = re.compile(r"\.env(?:\.(?!example$|sample$).+)?")
SENSITIVE_NAMES = {"credentials.json", ".credentials.json", "id_rsa", "id_ed25519"}
SECRET_PATTERNS = [
    ("AWS 액세스 키", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GitHub 토큰", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
    ("Google API 키", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("Slack 토큰", re.compile(r"xox[baprs]-[0-9A-Za-z-]{10,}")),
    ("개인 키", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("sk- API 키", re.compile(r"sk-[A-Za-z0-9_\-]{20,}")),
    ("하드코딩된 비밀값", re.compile(r"(?i)(password|secret|token|api[_-]?key)\s*[:=]\s*['\"][^'\"\s]{8,}['\"]")),
]


# ---- git 헬퍼 ----
def git(args, cwd, raw=False):
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, capture_output=True)
    except OSError:  # cwd 가 잘못됐거나 git 이 없으면 "레포 아님"으로 취급
        return 1, b"" if raw else ""
    out = r.stdout if raw else r.stdout.decode("utf-8", "replace").strip()
    return r.returncode, out


def repo_info(cwd):
    rc, root = git(["rev-parse", "--show-toplevel"], cwd)
    if rc:
        return None
    _, sha = git(["rev-parse", "HEAD"], root)
    _, branch = git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    return root, sha, branch


def pushed_files(root):
    """upstream 이 있으면 push 될 변경 파일, 없으면 추적 중인 전체 파일."""
    rc, up = git(["rev-parse", "--abbrev-ref", "@{u}"], root)
    if rc == 0:
        _, out = git(["diff", "--name-only", "--diff-filter=ACMR", f"{up}..HEAD"], root)
    else:
        _, out = git(["ls-files"], root)
    return [f for f in out.splitlines() if f]


# ---- 검사 ----
# finding = (심각도 "block"|"warn", 메시지, 권장 조치)
def run_checks(root, files):
    found = []
    for f in files:
        name = os.path.basename(f)
        if ENV_RE.fullmatch(name) or name in SENSITIVE_NAMES or name.endswith((".pem", ".key")):
            found.append(("block", f"민감 파일이 push 대상에 있음: {f}",
                          "git rm --cached 로 추적 해제하고 .gitignore 에 추가하세요."))
            continue
        rc, data = git(["show", f"HEAD:{f}"], root, raw=True)
        if rc:
            continue
        if len(data) > MAX_MB * 1024 * 1024:
            found.append(("warn", f"대용량 파일 {len(data) / 1024 / 1024:.1f}MB: {f}",
                          "Git LFS 사용이나 제외를 고려하세요."))
        if b"\0" in data[:8000]:
            continue
        text = data.decode("utf-8", "replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pat in SECRET_PATTERNS:
                if pat.search(line):
                    # 비밀 값 자체는 절대 출력하지 않고 위치와 종류만 알린다
                    found.append(("block", f"{label} 의심: {f}:{lineno}",
                                  "값을 환경변수로 옮기고, 이미 커밋됐다면 키를 폐기(재발급)하세요."))
                    break
        try:
            if f.endswith(".py"):
                compile(text, f, "exec")
            elif f.endswith(".json"):
                json.loads(text)
        except (SyntaxError, ValueError) as e:
            found.append(("block", f"문법 오류: {f} ({type(e).__name__})", "문법을 고친 뒤 다시 커밋하세요."))
    if git(["status", "--porcelain", "--untracked-files=no"], root)[1]:
        found.append(("warn", "커밋되지 않은 변경사항이 있음", "push 되는 건 커밋된 내용뿐이에요. 필요하면 커밋하세요."))
    if TEST_CMD:
        try:
            r = subprocess.run(TEST_CMD, shell=True, cwd=root, capture_output=True, timeout=300)
            if r.returncode:
                found.append(("block", f"테스트 실패 (exit {r.returncode}): {TEST_CMD}", "테스트를 통과시킨 뒤 push 하세요."))
        except subprocess.TimeoutExpired:
            found.append(("block", "테스트 시간 초과(300초)", "테스트를 가볍게 하거나 직접 실행하세요."))
    return found


def judge(found):
    if MODE == "warn":
        return "warn" if found else "pass"
    if any(s == "block" for s, _, _ in found) or (MODE == "strict" and found):
        return "block"
    return "warn" if found else "pass"


# ---- 저장소(캐시/로그/상태) ----
def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save(path, obj):
    HOME.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def audit(**rec):
    HOME.mkdir(parents=True, exist_ok=True)
    rec.update(ts=time.time(), when=datetime.now().isoformat(timespec="seconds"))
    with AUDIT.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_audit():
    if not AUDIT.exists():
        return []
    rows = []
    for line in AUDIT.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def cache_key(root, sha):
    return hashlib.sha1(f"{root}|{sha}|{MODE}|{TEST_CMD}|{MAX_MB}".encode()).hexdigest()


# ---- 메일 (Gmail SMTP + 앱 비밀번호) ----
def send_mail(subject, body, html_body=None):
    user, pw = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD")
    if not (user and pw):
        return False, "GMAIL_USER / GMAIL_APP_PASSWORD 미설정"
    msg = EmailMessage()
    msg["From"], msg["To"] = user, os.environ.get("NOTIFY_TO", user)
    msg["Subject"] = subject
    msg.set_content(body)  # HTML 을 못 여는 클라이언트용 텍스트 대체본
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as s:
            s.login(user, pw.replace(" ", ""))
            s.send_message(msg)
        return True, ""
    except Exception as e:  # 메일 실패가 push 판정에 영향을 주지 않도록 삼킨다
        return False, type(e).__name__


LABEL = {"pass": "통과", "warn": "경고", "block": "차단"}
ICON = {"pass": "✅", "warn": "⚠️", "block": "⛔"}
# 상태별 (진한 색, 연한 배경). 색 외에 아이콘·글자로도 구분되게 한다.
COLOR = {"pass": ("#15803d", "#dcfce7"), "warn": ("#b45309", "#fef3c7"), "block": ("#b91c1c", "#fee2e2")}
FONT = "-apple-system,'Segoe UI','Malgun Gothic',Arial,sans-serif"


def _page(inner):
    """Gmail 호환을 위해 인라인 CSS + table 레이아웃만 쓴다 (외부 CSS·JS·웹폰트 없음)."""
    return (f'<!doctype html><html lang="ko"><head><meta charset="utf-8"></head>'
            f'<body style="margin:0;padding:24px 12px;background:#f3f4f6;font-family:{FONT};">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">'
            f'<table role="presentation" width="600" cellpadding="0" cellspacing="0" '
            f'style="max-width:600px;width:100%;background:#ffffff;border-radius:12px;overflow:hidden;'
            f'border:1px solid #e5e7eb;">{inner}</table></td></tr></table></body></html>')


def html_report(status, found, repo, branch, sha, when):
    fg, bg = COLOR[status]
    head = {"pass": "모든 검사를 통과했어요", "warn": "확인이 필요한 항목이 있어요",
            "block": "push 가 차단됐어요"}[status]
    rows = ""
    for sev, msg, fix in found:
        bfg, bbg = COLOR["block" if sev == "block" else "warn"]
        rows += (f'<tr><td style="padding:14px 24px;border-top:1px solid #e5e7eb;">'
                 f'<span style="display:inline-block;padding:2px 10px;border-radius:999px;background:{bbg};'
                 f'color:{bfg};font-size:12px;font-weight:700;">{"차단" if sev == "block" else "경고"}</span>'
                 f'<div style="margin-top:6px;font-size:14px;color:#111827;font-weight:600;">{escape(msg)}</div>'
                 f'<div style="margin-top:4px;font-size:13px;color:#4b5563;">→ {escape(fix)}</div></td></tr>')
    if not rows:
        rows = ('<tr><td style="padding:20px 24px;border-top:1px solid #e5e7eb;font-size:14px;color:#374151;">'
                '비밀 유출, 문법, 테스트 검사에서 문제가 없었어요.</td></tr>')
    return _page(
        f'<tr><td style="background:{fg};padding:28px 24px;color:#ffffff;">'
        f'<div style="font-size:34px;font-weight:800;">{ICON[status]} {LABEL[status]}</div>'
        f'<div style="margin-top:6px;font-size:15px;opacity:.95;">{head}</div></td></tr>'
        f'<tr><td style="background:{bg};padding:12px 24px;font-size:13px;color:#374151;">'
        f'<b>{escape(repo)}</b>@{escape(branch)} &nbsp;·&nbsp; <code>{escape(sha[:7])}</code> '
        f'&nbsp;·&nbsp; {escape(when)}</td></tr>{rows}'
        f'<tr><td style="padding:14px 24px;font-size:11px;color:#9ca3af;border-top:1px solid #e5e7eb;">'
        f'prepush-verify-mailer</td></tr>')


def html_summary(rows):
    counts = {k: sum(r["status"] == k for r in rows) for k in LABEL}
    tiles = "".join(
        f'<td width="33%" align="center" style="padding:16px 4px;background:{COLOR[k][1]};">'
        f'<div style="font-size:28px;font-weight:800;color:{COLOR[k][0]};">{counts[k]}</div>'
        f'<div style="font-size:12px;color:{COLOR[k][0]};">{ICON[k]} {LABEL[k]}</div></td>' for k in LABEL)
    lines = ""
    for r in rows:
        fg, bg = COLOR[r["status"]]
        tag = ('<span style="color:#b91c1c;font-weight:700;"> · 우회 시도</span>' if r.get("bypass") else "")
        lines += (f'<tr><td style="padding:10px 24px;border-top:1px solid #e5e7eb;font-size:13px;color:#374151;">'
                  f'<span style="display:inline-block;padding:1px 8px;border-radius:999px;background:{bg};'
                  f'color:{fg};font-size:12px;font-weight:700;">{LABEL[r["status"]]}</span> '
                  f'<b>{escape(r["repo"])}</b>@{escape(r["branch"])} <code>{escape(r["sha"])}</code>{tag}'
                  f'<div style="font-size:11px;color:#9ca3af;">{escape(r["when"])}</div></td></tr>')
    return _page(
        f'<tr><td style="background:#1f2937;padding:24px;color:#ffffff;">'
        f'<div style="font-size:24px;font-weight:800;">📬 푸시 검증 요약</div>'
        f'<div style="margin-top:4px;font-size:14px;opacity:.9;">총 {len(rows)}건</div></td></tr>'
        f'<tr><td><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{tiles}</tr></table></td></tr>'
        f'{lines}<tr><td style="padding:14px 24px;font-size:11px;color:#9ca3af;border-top:1px solid #e5e7eb;">'
        f'prepush-verify-mailer</td></tr>')


def report(status, found, repo, branch, sha, cached=False):
    lines = [f"[{LABEL[status]}] {repo}@{branch} ({sha[:7]})" + (" · 캐시 재사용" if cached else "")]
    for sev, msg, fix in found:
        lines += [f"- ({sev}) {msg}", f"    권장 조치: {fix}"]
    return "\n".join(lines)


# ---- 핵심 ----
def verify(cwd, dry=False, bypass=False):
    info = repo_info(cwd)
    if not info:
        return None
    root, sha, branch = info
    repo = os.path.basename(root)
    key, cache = cache_key(root, sha), load(CACHE, {})
    if not dry and key in cache:
        status, found, cached = cache[key], [], True
    else:
        found = run_checks(root, pushed_files(root))
        status, cached = judge(found), False
    text = report(status, found, repo, branch, sha, cached)
    if dry:
        return status, text + "\n(dry-run: 메일·캐시·로그 없음)"
    if not cached and status != "block":
        cache[key] = status
        save(CACHE, dict(list(cache.items())[-200:]))
    mailed = False
    if MAIL == "each" and not cached:
        mailed, _ = send_mail(f"{ICON[status]} [{LABEL[status]}] {repo}@{branch} 푸시 검증", text,
                              html_report(status, found, repo, branch, sha,
                                          datetime.now().strftime("%Y-%m-%d %H:%M")))
    audit(event="verify", repo=repo, branch=branch, sha=sha[:7], status=status, cached=cached,
          bypass=bypass, mailed=mailed, findings=[m for _, m, _ in found])
    return status, text


def gate():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    cmd = (data.get("tool_input") or {}).get("command", "")
    if not (PUSH_RE.search(cmd) or (DEPLOY_PATTERN and re.search(DEPLOY_PATTERN, cmd))):
        return 0
    # --no-verify 는 git 자체 훅만 우회한다. 이 훅은 그대로 돌되 우회 시도는 로그에 남긴다.
    res = verify(data.get("cwd") or os.getcwd(), bypass="--no-verify" in cmd)
    if not res:
        return 0
    status, text = res
    if status == "block":
        print(text, file=sys.stderr)
        return 2
    print(json.dumps({"systemMessage": text}, ensure_ascii=False))
    return 0


def summary(auto):
    state, today = load(STATE, {}), date.today().isoformat()
    if auto and (MAIL != "daily" or state.get("date") == today):
        return 0
    rows = [r for r in read_audit() if r.get("event") == "verify" and r["ts"] > state.get("ts", 0)]
    if rows:
        counts = {k: sum(r["status"] == k for r in rows) for k in LABEL}
        body = [f"검증 {len(rows)}건: " + ", ".join(f"{LABEL[k]} {v}" for k, v in counts.items()), ""]
        body += [f"{r['when']} [{LABEL[r['status']]}] {r['repo']}@{r['branch']} {r['sha']}"
                 + (" (우회 시도)" if r.get("bypass") else "") for r in rows]
        ok, why = send_mail(f"📬 푸시 검증 요약 ({len(rows)}건)", "\n".join(body), html_summary(rows))
        if not ok:
            print(f"요약 메일 실패: {why}", file=sys.stderr)
            return 0
    save(STATE, {"date": today, "ts": time.time()})
    return 0


def install_git_hook(cwd):
    info = repo_info(cwd)
    if not info:
        print("git 레포가 아니에요.", file=sys.stderr)
        return 1
    hook = Path(info[0]) / ".git" / "hooks" / "pre-push"
    if hook.exists():
        print("이미 pre-push 훅이 있어요. 덮어쓰지 않았어요.", file=sys.stderr)
        return 1
    hook.write_text(f'#!/bin/sh\nexec python "{Path(__file__).resolve().as_posix()}" verify\n', encoding="utf-8")
    print(f"설치 완료: {hook}")
    return 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "gate":
        return gate()
    if cmd == "verify":
        res = verify(os.getcwd(), dry="--dry" in argv)
        if not res:
            print("git 레포가 아니에요.", file=sys.stderr)
            return 1
        print(res[1])
        return 2 if res[0] == "block" else 0
    if cmd == "summary":
        return summary("--auto" in argv)
    if cmd == "install-git-hook":
        return install_git_hook(os.getcwd())
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
