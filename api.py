"""Claude · Codex(ChatGPT) · SSH 서버의 Claude 사용량 조회와 OAuth 토큰 처리."""

import base64
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import core
from storage import log

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"  # Claude Code 공개 OAuth client id
BETA = "oauth-2025-04-20"

# Codex(ChatGPT 구독) — Codex CLI 와 같은 비공식 경로
CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CODEX_TOKEN_URL = "https://auth.openai.com/oauth/token"
CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"  # Codex CLI 공개 OAuth client id


def _http(url, token=None, body=None):
    headers = {"User-Agent": "claude-code/2.0", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["anthropic-beta"] = BETA
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def _read_creds(cred_path):
    creds = json.loads(cred_path.read_text(encoding="utf-8"))
    if not isinstance(creds, dict) or not isinstance(creds.get("claudeAiOauth"), dict):
        raise RuntimeError("구독 계정 로그인이 아님")
    return creds


def _expired(oauth):
    return core._num(oauth.get("expiresAt")) / 1000 < time.time()


def _refresh_token(cred_path, used_token):
    """토큰을 갱신한다. 다른 프로세스가 먼저 갱신했으면 그 토큰을 그대로 쓴다.

    used_token: 방금 써 보고 실패한(또는 만료된) 액세스 토큰.
    """
    oauth = _read_creds(cred_path)["claudeAiOauth"]
    if oauth.get("accessToken") != used_token and not _expired(oauth):
        return oauth["accessToken"]  # Claude Code 가 이미 갱신함
    res = _http(TOKEN_URL, body={
        "grant_type": "refresh_token",
        "refresh_token": oauth["refreshToken"],
        "client_id": CLIENT_ID,
    })
    # 최신 파일을 다시 읽어 토큰 필드만 바꾼다 (그 사이 바뀐 다른 내용 보존)
    creds = _read_creds(cred_path)
    latest = creds["claudeAiOauth"]
    latest["accessToken"] = res["access_token"]
    latest["refreshToken"] = res.get("refresh_token", oauth["refreshToken"])
    latest["expiresAt"] = int((time.time() + res.get("expires_in", 3600)) * 1000)
    tmp = cred_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(creds), encoding="utf-8")
    os.replace(tmp, cred_path)
    log.info("토큰 갱신: %s", cred_path.parent)
    return latest["accessToken"]


PLAN_RETRY = 3600       # 받기에 실패하면 1시간 뒤에 다시 시도
_PLANS = {}             # 자격 증명 경로 → 서버에서 받은 요금제 (위젯을 켤 때마다 새로 받는다)
_PLAN_FAILED = {}       # 자격 증명 경로 → 마지막 실패 시각


def _plan(cred_path, token, oauth):
    """현재 요금제. 자격 증명 파일의 subscriptionType 은 로그인 당시 값이라
    요금제를 바꾸면 틀려지므로, 위젯을 켠 뒤 처음 한 번 서버 프로필에서 받아 기억한다.
    받을 수 없으면 파일 값을 쓰고 1시간 뒤에 다시 시도한다."""
    key = str(cred_path)
    if key in _PLANS:
        return _PLANS[key]
    fallback = (oauth.get("subscriptionType") or "").upper()
    if time.time() - _PLAN_FAILED.get(key, 0) < PLAN_RETRY:
        return fallback
    try:
        org = _http(PROFILE_URL, token).get("organization") or {}
        plan = (org.get("organization_type") or "").removeprefix("claude_").upper()
        if not plan:
            raise ValueError("organization_type 없음")
    except Exception as e:  # noqa: BLE001
        log.info("요금제 조회 실패 (%s), 저장된 값 사용", e)
        _PLAN_FAILED[key] = time.time()
        return fallback
    _PLANS[key] = plan
    return plan


def _fetch_claude(acc, allow_refresh, out):
    cred_path = Path(acc["dir"]).expanduser() / ".credentials.json"
    if not cred_path.exists():
        raise RuntimeError("로그인 필요 (자격 증명 없음)")
    oauth = _read_creds(cred_path)["claudeAiOauth"]
    token = oauth["accessToken"]
    if _expired(oauth):
        if not allow_refresh:
            raise RuntimeError("토큰 만료 — Claude Code 를 한 번 실행하세요")
        token = _refresh_token(cred_path, token)
    try:
        usage = _http(USAGE_URL, token)
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        # 다른 프로세스가 이미 갱신했을 수 있으니 파일을 다시 읽는다
        fresh = _read_creds(cred_path)["claudeAiOauth"]["accessToken"]
        if fresh == token:
            if not allow_refresh:
                raise
            fresh = _refresh_token(cred_path, token)
        usage = _http(USAGE_URL, fresh)
        token = fresh
    out["plan"] = _plan(cred_path, token, oauth)
    out["limits"] = core.parse_limits(usage)
    out["breakdown"] = core.parse_breakdown(usage)
    out["spend"] = core.parse_spend(usage)


# ── Codex (ChatGPT 구독) ──

def _http_codex(url, token=None, account_id=None, body=None):
    headers = {"User-Agent": "codex_cli_rs", "Accept": "application/json",
               "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if account_id:
        headers["ChatGPT-Account-Id"] = account_id
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def _read_codex(auth_path):
    auth = json.loads(auth_path.read_text(encoding="utf-8"))
    tokens = auth.get("tokens") if isinstance(auth, dict) else None
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        raise RuntimeError("ChatGPT 로그인이 아님")
    return auth


def _jwt_exp(token):
    """JWT 의 만료 시각(초). 읽을 수 없으면 0 (만료로 본다)."""
    try:
        part = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return core._num(claims.get("exp"))
    except Exception:  # noqa: BLE001
        return 0


def _refresh_codex(auth_path, used_token):
    """Codex 토큰 갱신. Codex CLI 가 먼저 갱신했으면 그 토큰을 쓴다."""
    tokens = _read_codex(auth_path)["tokens"]
    if tokens["access_token"] != used_token and _jwt_exp(tokens["access_token"]) > time.time():
        return tokens["access_token"]
    res = _http_codex(CODEX_TOKEN_URL, body={
        "client_id": CODEX_CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "scope": "openid profile email",
    })
    # 최신 파일을 다시 읽어 토큰 필드만 바꾼다
    auth = _read_codex(auth_path)
    latest = auth["tokens"]
    latest["access_token"] = res["access_token"]
    for k in ("id_token", "refresh_token"):
        if res.get(k):
            latest[k] = res[k]
    auth["last_refresh"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tmp = auth_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(auth, indent=2), encoding="utf-8")
    os.replace(tmp, auth_path)
    log.info("Codex 토큰 갱신: %s", auth_path.parent)
    return latest["access_token"]


def _fetch_codex(acc, allow_refresh, out):
    auth_path = Path(acc["dir"]).expanduser() / "auth.json"
    if not auth_path.exists():
        raise RuntimeError("로그인 필요 — codex login 을 실행하세요")
    tokens = _read_codex(auth_path)["tokens"]
    token, account_id = tokens["access_token"], tokens.get("account_id")
    if _jwt_exp(token) < time.time():
        if not allow_refresh:
            raise RuntimeError("토큰 만료 — Codex 를 한 번 실행하세요")
        token = _refresh_codex(auth_path, token)
    try:
        usage = _http_codex(CODEX_USAGE_URL, token, account_id)
    except urllib.error.HTTPError as e:
        if e.code != 401 or not allow_refresh:
            raise
        usage = _http_codex(CODEX_USAGE_URL, _refresh_codex(auth_path, token), account_id)
    out["plan"] = core.codex_plan(usage)
    out["limits"] = core.parse_codex_limits(usage)
    out["breakdown"] = []
    out["spend"] = None


# ── SSH 서버의 Claude ──

def _remote_path(path):
    """원격 셸에 넘길 경로. 앞의 ~/ 는 원격 홈으로 펼쳐지게 두고 나머지는 따옴표로 감싼다."""
    if path == "~":
        return "~"
    if path.startswith("~/"):
        return "~/" + shlex.quote(path[2:])
    return shlex.quote(path)


def _ssh_read(host, path):
    """ssh 로 원격 파일을 읽는다. 비밀번호를 묻지 않는다(키 인증 필요)."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, "cat " + _remote_path(path)],
            capture_output=True, timeout=20, creationflags=flags)
    except subprocess.TimeoutExpired as e:
        raise TimeoutError(f"ssh {host} 시간 초과") from e
    except FileNotFoundError as e:
        raise RuntimeError("ssh 명령을 찾을 수 없음") from e
    if r.returncode == 255:
        raise ConnectionError(r.stderr.decode(errors="replace").strip() or f"ssh {host} 접속 실패")
    if r.returncode != 0:
        raise RuntimeError("서버에 로그인 정보 없음")
    return r.stdout.decode("utf-8")


def _fetch_ssh(acc, out):
    """SSH 서버에서 로그인한 Claude Code 의 사용량. 토큰은 읽기만 하고 갱신·저장하지 않는다
    (서버에서 도는 Claude Code 와 갱신이 꼬이지 않게)."""
    host = acc["host"]
    remote = acc["dir"].rstrip("/") + "/.credentials.json"
    creds = json.loads(_ssh_read(host, remote))
    oauth = creds.get("claudeAiOauth") if isinstance(creds, dict) else None
    if not isinstance(oauth, dict) or not oauth.get("accessToken"):
        raise RuntimeError("구독 계정 로그인이 아님")
    if _expired(oauth):
        raise RuntimeError("토큰 만료 — 서버에서 Claude Code 를 한 번 실행하세요")
    token = oauth["accessToken"]
    try:
        usage = _http(USAGE_URL, token)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise RuntimeError("토큰 만료 — 서버에서 Claude Code 를 한 번 실행하세요") from e
        raise
    out["plan"] = _plan(f"ssh:{host}:{remote}", token, oauth)
    out["limits"] = core.parse_limits(usage)
    out["breakdown"] = core.parse_breakdown(usage)
    out["spend"] = core.parse_spend(usage)


def fetch_account(acc, allow_refresh=True):
    """계정 하나 조회. {name, plan, limits, breakdown, spend} 또는 {name, error[, retry]}.
    acc["kind"] 가 "codex" 면 ChatGPT(Codex) 구독, 아니면 Claude 구독."""
    out = {"name": acc["name"]}
    try:
        if acc.get("kind") == "codex":
            _fetch_codex(acc, allow_refresh, out)
        elif acc.get("kind") == "ssh":
            _fetch_ssh(acc, out)
        else:
            _fetch_claude(acc, allow_refresh, out)
        if not out["limits"]:
            raise RuntimeError("응답 형식을 알 수 없음")
    except urllib.error.HTTPError as e:
        if e.code in (400, 401, 403):
            out["error"] = "재로그인 필요"
        else:
            out["error"] = f"HTTP {e.code}"
            out["retry"] = e.code == 429 or e.code >= 500
        log.warning("%s: HTTP %s", acc["name"], e.code)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        out["error"] = "네트워크 오류"
        out["retry"] = True
        log.warning("%s: 네트워크 오류 (%s)", acc["name"], e)
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e) or type(e).__name__
        log.warning("%s: %s", acc["name"], out["error"])
    if "error" in out:
        for k in ("plan", "limits", "breakdown", "spend"):
            out.pop(k, None)
    return out
