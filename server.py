#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""群发面板 v2.1 —— 独立后台：SQLite 存储 + OneBot v11 HTTP 适配 + 发送任务队列

数据：<脚本目录>/panel.db，可用环境变量 PANEL_DB 指定
前端：<脚本目录>/index.html，可用环境变量 PANEL_HTML 指定
配置（均可选）：
  PANEL_PORT=8090  PANEL_HOST=0.0.0.0  PANEL_USER=admin  PANEL_PASS=admin
  PANEL_DB / PANEL_HTML
纯 Python 标准库，无架构相关代码，x86_64 / arm64 / armv7(armhf) 通用。
"""
import base64
import json
import os
import platform
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs


def _env(key, default):
    v = os.environ.get(key)
    return v.strip() if v and v.strip() else default


PORT = int(_env("PANEL_PORT", "8090"))
HOST = _env("PANEL_HOST", "0.0.0.0")
AUTH_USER = _env("PANEL_USER", "admin")
AUTH_PASS = _env("PANEL_PASS", "admin")
HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("PANEL_DB") or os.path.join(HERE, "panel.db")
HTML_PATH = os.environ.get("PANEL_HTML") or os.path.join(HERE, "index.html")

DB_LOCK = threading.RLock()
_wake = threading.Event()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS contacts (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    sub TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    delay REAL NOT NULL DEFAULT 1,
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL DEFAULT 0,
    fail INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at INTEGER NOT NULL DEFAULT 0,
    finished_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS task_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    retcode INTEGER,
    message TEXT NOT NULL DEFAULT '',
    finished_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_items_task ON task_items(task_id, id);
"""


# ---------------------------------------------------------------- DB helpers
def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    d = os.path.dirname(os.path.abspath(DB_PATH))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with DB_LOCK:
        c = db()
        try:
            c.executescript(SCHEMA)
            for k, v in (("onebot_url", "http://127.0.0.1:3000"), ("onebot_token", ""), ("last_sync", "0")):
                c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
            c.commit()
        finally:
            c.close()


def now_ts():
    return int(time.time())


def get_settings():
    with DB_LOCK:
        c = db()
        try:
            d = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings").fetchall()}
            return d
        finally:
            c.close()


def onebot_call(action, payload=None, timeout=30, base=None, token=None):
    if base is None or token is None:
        s = get_settings()
        if base is None:
            base = s.get("onebot_url") or "http://127.0.0.1:3000"
        if token is None:
            token = s.get("onebot_token") or ""
    url = base.strip().rstrip("/") + "/" + action
    data = json.dumps(payload or {}).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token.strip()
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return {"status": "failed", "retcode": e.code, "message": str(e)}
    except Exception as e:
        return {"status": "failed", "retcode": -1, "message": str(e)}


# ---------------------------------------------------------------- worker
def claim_next_task():
    with DB_LOCK:
        c = db()
        try:
            r = c.execute("SELECT id FROM tasks WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
            if not r:
                return None
            tid = r["id"]
            c.execute("UPDATE tasks SET status='running' WHERE id=? AND status='pending'", (tid,))
            c.commit()
            return tid
        finally:
            c.close()


def task_status(tid):
    with DB_LOCK:
        c = db()
        try:
            r = c.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
            return r["status"] if r else None
        finally:
            c.close()


def run_task(tid):
    while True:
        with DB_LOCK:
            c = db()
            try:
                t = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
                if not t or t["status"] != "running":
                    return
                it = c.execute("SELECT * FROM task_items WHERE task_id=? AND status='pending' ORDER BY id LIMIT 1", (tid,)).fetchone()
                if it is None:
                    c.execute("UPDATE tasks SET status='done', finished_at=? WHERE id=?", (now_ts(), tid))
                    c.commit()
                    return
                item, content, delay = dict(it), t["content"], t["delay"]
            finally:
                c.close()

        msg = [{"type": "text", "data": {"text": content}}]
        if item["kind"] == "group":
            resp = onebot_call("send_group_msg", {"group_id": item["target_id"], "message": msg})
        else:
            resp = onebot_call("send_private_msg", {"user_id": item["target_id"], "message": msg})
        ok = isinstance(resp, dict) and resp.get("retcode") == 0
        retcode = resp.get("retcode") if isinstance(resp, dict) else None
        message = ""
        if isinstance(resp, dict):
            message = str(resp.get("message") or resp.get("wording") or "")

        with DB_LOCK:
            c = db()
            try:
                c.execute("UPDATE task_items SET status=?, retcode=?, message=?, finished_at=? WHERE id=?",
                          ("ok" if ok else "fail", retcode, message[:500], now_ts(), item["id"]))
                c.execute("UPDATE tasks SET done=done+1, ok=ok+?, fail=fail+? WHERE id=?",
                          (1 if ok else 0, 0 if ok else 1, tid))
                c.commit()
            finally:
                c.close()

        if delay and delay > 0:
            end = time.time() + delay
            while time.time() < end:
                if task_status(tid) != "running":
                    return
                time.sleep(min(0.4, max(0.05, end - time.time())))


def worker_loop():
    while True:
        _wake.wait(1.0)
        _wake.clear()
        try:
            tid = claim_next_task()
            if tid is not None:
                run_task(tid)
                continue
        except Exception as e:  # noqa: BLE001
            print("worker error:", repr(e), flush=True)


# ---------------------------------------------------------------- API logic
def api_overview():
    with DB_LOCK:
        c = db()
        try:
            g = c.execute("SELECT COUNT(*) n FROM contacts WHERE kind='group'").fetchone()["n"]
            f = c.execute("SELECT COUNT(*) n FROM contacts WHERE kind='friend'").fetchone()["n"]
            st = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings").fetchall()}
            r = c.execute("SELECT id FROM tasks WHERE status IN ('pending','running') ORDER BY id LIMIT 1").fetchone()
            return {"ok": True, "groups": g, "friends": f,
                    "last_sync": int(st.get("last_sync") or 0),
                    "running_task": r["id"] if r else None,
                    "onebot_url": st.get("onebot_url", ""),
                    "has_token": bool(st.get("onebot_token")),
                    "version": "2.1",
                    "arch": platform.machine()}
        finally:
            c.close()


def api_settings():
    st = get_settings()
    return {"ok": True, "onebot_url": st.get("onebot_url", ""), "onebot_token": st.get("onebot_token", "")}


def api_settings_save(body):
    url = str(body.get("onebot_url") or "").strip() or "http://127.0.0.1:3000"
    token = str(body.get("onebot_token") or "").strip()
    with DB_LOCK:
        c = db()
        try:
            for k, v in (("onebot_url", url), ("onebot_token", token)):
                c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
            c.commit()
        finally:
            c.close()
    return {"ok": True}


def api_settings_test(body):
    base = str(body.get("onebot_url") or "").strip() or None
    token = body.get("onebot_token")
    token = None if token is None else str(token).strip()
    r = onebot_call("get_login_info", {}, base=base, token=token)
    if isinstance(r, dict) and r.get("retcode") == 0:
        d = r.get("data") or {}
        return {"ok": True, "user_id": d.get("user_id"), "nickname": d.get("nickname")}
    msg = r.get("message") if isinstance(r, dict) else str(r)
    return {"ok": False, "error": "连接失败：%s" % msg}


def do_sync():
    g = onebot_call("get_group_list", {})
    if not (isinstance(g, dict) and g.get("retcode") == 0):
        return {"ok": False, "error": "get_group_list 失败：%s" % (g.get("message") if isinstance(g, dict) else g)}
    f = onebot_call("get_friend_list", {})
    if not (isinstance(f, dict) and f.get("retcode") == 0):
        return {"ok": False, "error": "get_friend_list 失败：%s" % (f.get("message") if isinstance(f, dict) else f)}

    ts = now_ts()
    groups = g.get("data") or []
    friends = f.get("data") or []
    rows = []
    for it in groups:
        gid = it.get("group_id")
        if gid is None:
            continue
        rows.append(("g:%s" % gid, "group", int(gid), str(it.get("group_name") or gid), "%s 人" % it.get("member_count", ""), ts))
    for it in friends:
        uid = it.get("user_id")
        if uid is None:
            continue
        nick = str(it.get("nickname") or "")
        remark = str(it.get("remark") or "")
        name = ("%s（%s）" % (remark, nick)) if remark else (nick or str(uid))
        rows.append(("f:%s" % uid, "friend", int(uid), name, str(uid), ts))

    with DB_LOCK:
        c = db()
        try:
            c.execute("DELETE FROM contacts")
            c.executemany("INSERT OR REPLACE INTO contacts(id,kind,target_id,name,sub,updated_at) VALUES(?,?,?,?,?,?)", rows)
            c.execute("INSERT INTO settings(key,value) VALUES('last_sync',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(ts),))
            c.commit()
        finally:
            c.close()
    return {"ok": True, "groups": len(groups), "friends": len(friends)}


def api_targets():
    with DB_LOCK:
        c = db()
        try:
            rows = [dict(r) for r in c.execute("SELECT id, kind, target_id, name, sub FROM contacts").fetchall()]
            ls = c.execute("SELECT value FROM settings WHERE key='last_sync'").fetchone()
            groups = sorted([r for r in rows if r["kind"] == "group"], key=lambda x: x["name"])
            friends = sorted([r for r in rows if r["kind"] == "friend"], key=lambda x: x["name"])
            return {"ok": True, "groups": groups, "friends": friends,
                    "last_sync": int(ls["value"]) if ls else 0}
        finally:
            c.close()


def api_templates():
    with DB_LOCK:
        c = db()
        try:
            return [dict(r) for r in c.execute("SELECT id,title,content,updated_at FROM templates ORDER BY id DESC").fetchall()]
        finally:
            c.close()


def api_template_save(body):
    content = str(body.get("content") or "")
    if not content.strip():
        return {"ok": False, "error": "模板内容不能为空"}
    title = str(body.get("title") or "").strip()[:100]
    tid = body.get("id")
    with DB_LOCK:
        c = db()
        try:
            if tid:
                c.execute("UPDATE templates SET title=?, content=?, updated_at=? WHERE id=?",
                          (title, content, now_ts(), int(tid)))
                c.commit()
                return {"ok": True, "id": int(tid)}
            cur = c.execute("INSERT INTO templates(title,content,updated_at) VALUES(?,?,?)", (title, content, now_ts()))
            c.commit()
            return {"ok": True, "id": cur.lastrowid}
        finally:
            c.close()


def api_template_delete(body):
    with DB_LOCK:
        c = db()
        try:
            c.execute("DELETE FROM templates WHERE id=?", (int(body.get("id") or 0),))
            c.commit()
        finally:
            c.close()
    return {"ok": True}


def api_tasks(limit="50"):
    try:
        n = max(1, min(200, int(limit)))
    except Exception:
        n = 50
    with DB_LOCK:
        c = db()
        try:
            return [dict(r) for r in c.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (n,)).fetchall()]
        finally:
            c.close()


def api_task_detail(tid):
    with DB_LOCK:
        c = db()
        try:
            t = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
            if not t:
                return {"ok": False, "error": "任务不存在"}
            items = [dict(r) for r in c.execute("SELECT * FROM task_items WHERE task_id=? ORDER BY id", (tid,)).fetchall()]
            return {"ok": True, "task": dict(t), "items": items}
        finally:
            c.close()


def api_active_task():
    with DB_LOCK:
        c = db()
        try:
            r = c.execute("SELECT id FROM tasks WHERE status IN ('pending','running') ORDER BY id LIMIT 1").fetchone()
            return r["id"] if r else None
        finally:
            c.close()


def api_send(body):
    content = str(body.get("content") or "")
    if not content.strip():
        return {"ok": False, "error": "内容不能为空"}
    try:
        delay = max(0.0, float(body.get("delay") or 0))
    except Exception:
        delay = 0.0
    targets = body.get("targets") or []
    if not isinstance(targets, list) or not targets:
        return {"ok": False, "error": "没有选择目标"}
    keys = [str(t) for t in targets]

    with DB_LOCK:
        c = db()
        try:
            marks = ",".join("?" * len(keys))
            rows = c.execute("SELECT id,kind,target_id,name FROM contacts WHERE id IN (%s)" % marks, keys).fetchall()
            by = {r["id"]: dict(r) for r in rows}
            ordered = [by[k] for k in keys if k in by]
            if not ordered:
                return {"ok": False, "error": "所选目标不在名单里，请先同步"}
            cur = c.execute("INSERT INTO tasks(content,delay,total,status,created_at) VALUES(?,?,?,?,?)",
                            (content, delay, len(ordered), "pending", now_ts()))
            tid = cur.lastrowid
            c.executemany("INSERT INTO task_items(task_id,kind,target_id,name) VALUES(?,?,?,?)",
                          [(tid, r["kind"], r["target_id"], r["name"]) for r in ordered])
            c.commit()
        finally:
            c.close()
    _wake.set()
    return {"ok": True, "task_id": tid, "total": len(ordered)}


def api_task_stop(tid):
    with DB_LOCK:
        c = db()
        try:
            t = c.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
            if not t:
                return {"ok": False, "error": "任务不存在"}
            if t["status"] in ("pending", "running"):
                c.execute("UPDATE tasks SET status='stopped', finished_at=? WHERE id=?", (now_ts(), tid))
                c.execute("UPDATE task_items SET status='skipped' WHERE task_id=? AND status='pending'", (tid,))
                c.commit()
        finally:
            c.close()
    return {"ok": True}


def api_task_delete(tid):
    with DB_LOCK:
        c = db()
        try:
            c.execute("DELETE FROM task_items WHERE task_id=?", (tid,))
            c.execute("DELETE FROM tasks WHERE id=?", (tid,))
            c.commit()
        finally:
            c.close()
    return {"ok": True}


def api_history_clear():
    with DB_LOCK:
        c = db()
        try:
            c.execute("DELETE FROM task_items WHERE task_id IN (SELECT id FROM tasks WHERE status IN ('done','stopped'))")
            c.execute("DELETE FROM tasks WHERE status IN ('done','stopped')")
            c.commit()
        finally:
            c.close()
    return {"ok": True}


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "GroupPanel/2.0"

    def log_message(self, fmt, *args):
        print("%s %s" % (self.address_string(), fmt % args), flush=True)

    def _authed(self):
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                u, _, p = base64.b64decode(h[6:]).decode("utf-8").partition(":")
                return u == AUTH_USER and p == AUTH_PASS
            except Exception:
                pass
        return False

    def _deny(self):
        body = b"auth required"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="GroupPanel"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode())

    def do_GET(self):
        if not self._authed():
            return self._deny()
        u = urlparse(self.path)
        p = u.path
        try:
            if p in ("/", "/index.html"):
                with open(HTML_PATH, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if p == "/api/overview":
                return self._json(api_overview())
            if p == "/api/settings":
                return self._json(api_settings())
            if p == "/api/targets":
                return self._json(api_targets())
            if p == "/api/templates":
                return self._json({"ok": True, "templates": api_templates()})
            if p == "/api/tasks":
                return self._json({"ok": True, "tasks": api_tasks(parse_qs(u.query).get("limit", ["50"])[0])})
            if p == "/api/active":
                return self._json({"ok": True, "task_id": api_active_task()})
            m = re.match(r"^/api/tasks/(\d+)$", p)
            if m:
                return self._json(api_task_detail(int(m.group(1))))
            self._json({"ok": False, "error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": str(e)}, 500)

    def do_POST(self):
        if not self._authed():
            return self._deny()
        u = urlparse(self.path)
        p = u.path
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}
        try:
            if p == "/api/settings":
                return self._json(api_settings_save(body))
            if p == "/api/settings/test":
                return self._json(api_settings_test(body))
            if p == "/api/sync":
                return self._json(do_sync())
            if p == "/api/send":
                return self._json(api_send(body))
            if p == "/api/templates/save":
                return self._json(api_template_save(body))
            if p == "/api/templates/delete":
                return self._json(api_template_delete(body))
            if p == "/api/history/clear":
                return self._json(api_history_clear())
            m = re.match(r"^/api/tasks/(\d+)/(stop|delete)$", p)
            if m:
                tid, act = int(m.group(1)), m.group(2)
                return self._json(api_task_stop(tid) if act == "stop" else api_task_delete(tid))
            self._json({"ok": False, "error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": str(e)}, 500)


if __name__ == "__main__":
    init_db()
    threading.Thread(target=worker_loop, daemon=True).start()
    if not os.environ.get("PANEL_PASS"):
        print("[warn] 未设置 PANEL_PASS，正在使用默认密码 admin —— 公网部署请务必设置 PANEL_PASS", flush=True)
    print(f"[info] 群发面板 v2.1 已启动  http://{HOST}:{PORT}  arch={platform.machine()}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
