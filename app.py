"""
인스타그램 자동 DM 봇 + 관리자 페이지 + 퍼널 대시보드 (무료 · Meta 공식 API)
- 방식: Instagram API with Instagram Login (페이스북 페이지 불필요)
- 기능:
  1) 게시물 댓글 키워드 감지 → DM 발송 (Private Reply) + 공개 답글
     · 규칙마다 "모든 게시물 / 특정 게시물" 적용 범위를 관리자 페이지에서 클릭으로 선택
  2) 받은 DM 키워드 자동응답
  3) DM에 버튼 1~3개 첨부 (문구·링크 설정 가능)
  4) 링크 클릭 추적 + 퍼널 대시보드 (/dashboard)
  5) 관리자 페이지 (/admin): 게시물 선택·멘트·버튼을 웹에서 직접 편집
- 실행: 환경변수 설정 후 `python app.py` 또는 gunicorn
"""

import json
import logging
import os
import sqlite3
import time
from urllib.parse import quote, unquote

import requests
from flask import Flask, jsonify, redirect, request

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("insta-auto-dm")

app = Flask(__name__)

# ── 환경변수 ──────────────────────────────────────────────
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "my-secret-token")
ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN", "")
IG_USER_ID = os.environ.get("IG_USER_ID", "")
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")
DASH_TOKEN = os.environ.get("DASH_TOKEN", "dash")

GRAPH = "https://graph.instagram.com/v23.0"
BASE_DIR = os.path.dirname(__file__)
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "funnel.db"))


# ── DB ────────────────────────────────────────────────────
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS events (ts INTEGER, type TEXT, user_id TEXT, detail TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS follower_snapshots (ts INTEGER, count INTEGER)")
    conn.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
    return conn


def get_config() -> dict:
    """설정은 DB 우선, 없으면 config.json에서 최초 1회 시딩"""
    conn = db()
    row = conn.execute("SELECT value FROM kv WHERE key='config'").fetchone()
    if row:
        conn.close()
        return json.loads(row[0])
    with open(os.path.join(BASE_DIR, "config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    conn.execute("INSERT OR REPLACE INTO kv VALUES ('config', ?)", (json.dumps(cfg, ensure_ascii=False),))
    conn.commit()
    conn.close()
    return cfg


def save_config(cfg: dict):
    conn = db()
    conn.execute("INSERT OR REPLACE INTO kv VALUES ('config', ?)", (json.dumps(cfg, ensure_ascii=False),))
    conn.commit()
    conn.close()


def track(event_type: str, user_id: str = "", detail: str = ""):
    try:
        conn = db()
        conn.execute("INSERT INTO events VALUES (?,?,?,?)", (int(time.time()), event_type, user_id, detail))
        conn.commit()
        conn.close()
    except Exception as e:  # 추적 실패가 발송을 막으면 안 됨
        log.warning("추적 저장 실패: %s", e)


def snapshot_followers():
    try:
        r = requests.get(f"{GRAPH}/me", params={"fields": "followers_count", "access_token": ACCESS_TOKEN}, timeout=15)
        count = r.json().get("followers_count")
        if count is not None:
            conn = db()
            conn.execute("INSERT INTO follower_snapshots VALUES (?,?)", (int(time.time()), count))
            conn.commit()
            conn.close()
        return count
    except Exception as e:
        log.warning("팔로워 수 조회 실패: %s", e)
        return None


# ── 버튼/링크 처리 ────────────────────────────────────────
def tracking_url(target_url: str, user_id: str) -> str:
    if not BASE_URL:
        return target_url
    return f"{BASE_URL}/l?to={quote(target_url, safe='')}&u={user_id}"


def build_message(cfg: dict, text: str, buttons: list | None, user_id: str) -> dict:
    prompt = (cfg.get("follow_prompt") or "").strip()
    full_text = f"{text}\n\n{prompt}" if prompt else text
    buttons = [b for b in (buttons or []) if b.get("title") and b.get("url")]
    if not buttons:
        return {"text": full_text}
    return {
        "attachment": {
            "type": "template",
            "payload": {
                "template_type": "button",
                "text": full_text[:640],
                "buttons": [
                    {"type": "web_url", "title": b["title"][:20], "url": tracking_url(b["url"], user_id)}
                    for b in buttons[:3]
                ],
            },
        }
    }


# ── 발신 함수 ─────────────────────────────────────────────
def send_api(payload: dict, what: str) -> bool:
    r = requests.post(f"{GRAPH}/{IG_USER_ID}/messages", params={"access_token": ACCESS_TOKEN}, json=payload, timeout=15)
    if r.ok:
        log.info("✅ %s 발송 성공", what)
    else:
        log.error("❌ %s 발송 실패: %s", what, r.text)
    return r.ok


def send_dm(cfg: dict, user_id: str, text: str, buttons: list | None = None):
    ok = send_api({"recipient": {"id": user_id}, "message": build_message(cfg, text, buttons, user_id)}, f"DM → {user_id}")
    if ok:
        track("dm_sent", user_id, text[:80])
    return ok


def send_private_reply(cfg: dict, comment_id: str, text: str, buttons: list | None = None, user_id: str = ""):
    ok = send_api(
        {"recipient": {"comment_id": comment_id}, "message": build_message(cfg, text, buttons, user_id or comment_id)},
        f"Private Reply → 댓글 {comment_id}",
    )
    if ok:
        track("dm_sent", user_id, f"comment:{comment_id}")
    return ok


def reply_to_comment(comment_id: str, text: str):
    r = requests.post(f"{GRAPH}/{comment_id}/replies", params={"access_token": ACCESS_TOKEN}, json={"message": text}, timeout=15)
    if r.ok:
        log.info("✅ 공개 답글 성공 (댓글 %s)", comment_id)
    else:
        log.error("❌ 공개 답글 실패: %s", r.text)
    return r.ok


# ── 키워드 매칭 ───────────────────────────────────────────
def keyword_hit(text: str, rule: dict) -> bool:
    text_lower = (text or "").lower()
    return any(kw.lower() in text_lower for kw in rule.get("keywords", []) if kw.strip())


def rule_covers_media(rule: dict, media_id: str) -> bool:
    """규칙이 이 게시물에 적용되는지 — media_ids가 없거나 'all'이면 모든 게시물"""
    scope = rule.get("media_ids", "all")
    if scope in ("all", [], None, ""):
        return True
    return str(media_id) in [str(m) for m in scope]


# ── 이벤트 처리 ───────────────────────────────────────────
def handle_comment(value: dict):
    cfg = get_config()
    comment_id = value.get("id")
    text = value.get("text", "")
    from_id = str(value.get("from", {}).get("id", ""))
    media_id = str(value.get("media", {}).get("id", ""))

    if from_id == str(IG_USER_ID):  # 내 댓글이면 무시 (무한루프 방지)
        return

    for rule in cfg.get("comment_rules", []):
        if rule.get("enabled", True) and rule_covers_media(rule, media_id) and keyword_hit(text, rule):
            log.info("💬 댓글 키워드 일치 (media %s): %r", media_id, text[:50])
            if rule.get("dm_message"):
                send_private_reply(cfg, comment_id, rule["dm_message"], rule.get("buttons"), from_id)
            if rule.get("public_reply"):
                reply_to_comment(comment_id, rule["public_reply"])
            return
    log.info("댓글 규칙 미일치 (media %s): %r", media_id, text[:50])


def handle_message(event: dict):
    cfg = get_config()
    sender_id = str(event.get("sender", {}).get("id", ""))
    msg = event.get("message", {})

    if msg.get("is_echo") or sender_id == str(IG_USER_ID):
        return

    text = msg.get("text", "")
    track("dm_received", sender_id, text[:80])

    for rule in cfg.get("dm_rules", []):
        if rule.get("enabled", True) and keyword_hit(text, rule):
            log.info("📩 DM 키워드 일치: %r", text[:50])
            send_dm(cfg, sender_id, rule["reply"], rule.get("buttons"))
            return
    if cfg.get("default_dm_reply"):
        send_dm(cfg, sender_id, cfg["default_dm_reply"], cfg.get("default_dm_buttons"))


# ── 클릭 추적 리다이렉트 ──────────────────────────────────
@app.get("/l")
def link_redirect():
    target = unquote(request.args.get("to", ""))
    user_id = request.args.get("u", "")
    if not target.startswith(("http://", "https://")):
        return "invalid link", 400
    track("link_click", user_id, target[:200])
    return redirect(target, code=302)


# ── 웹훅 ──────────────────────────────────────────────────
@app.get("/webhook")
def verify():
    if request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == VERIFY_TOKEN:
        return request.args.get("hub.challenge", ""), 200
    return "verification failed", 403


@app.post("/webhook")
def webhook():
    data = request.get_json(silent=True) or {}
    log.info("수신: %s", json.dumps(data, ensure_ascii=False)[:500])
    for entry in data.get("entry", []):
        for event in entry.get("messaging", []):
            handle_message(event)
        for change in entry.get("changes", []):
            if change.get("field") == "comments":
                handle_comment(change.get("value", {}))
    return "ok", 200


# ── 관리자 API ────────────────────────────────────────────
def _auth_ok():
    return request.args.get("token") == DASH_TOKEN


@app.get("/api/posts")
def api_posts():
    if not _auth_ok():
        return jsonify({"error": "unauthorized"}), 403
    try:
        r = requests.get(
            f"{GRAPH}/me/media",
            params={"fields": "id,caption,media_type,media_url,thumbnail_url,permalink,timestamp", "limit": 50,
                    "access_token": ACCESS_TOKEN},
            timeout=20,
        )
        return jsonify(r.json())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/config")
def api_get_config():
    if not _auth_ok():
        return jsonify({"error": "unauthorized"}), 403
    return jsonify(get_config())


@app.post("/api/config")
def api_save_config():
    if not _auth_ok():
        return jsonify({"error": "unauthorized"}), 403
    cfg = request.get_json(silent=True)
    if not isinstance(cfg, dict):
        return jsonify({"error": "invalid config"}), 400
    save_config(cfg)
    log.info("⚙️ 설정 저장됨 (댓글규칙 %d개, DM규칙 %d개)", len(cfg.get("comment_rules", [])), len(cfg.get("dm_rules", [])))
    return jsonify({"ok": True})


# ── 관리자 페이지 ─────────────────────────────────────────
ADMIN_HTML = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>자동 DM 설정</title>
<style>
:root{--accent:#e8735a;--bg:#faf7f2;--card:#fff;--line:#eee5da}
body{font-family:-apple-system,'Apple SD Gothic Neo',sans-serif;background:var(--bg);margin:0;padding:20px;color:#333;max-width:900px;margin:auto}
h1{font-size:20px}h2{font-size:16px;margin:28px 0 10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:14px}
label{font-size:12px;color:#888;display:block;margin:10px 0 4px}
input,textarea{width:100%;box-sizing:border-box;border:1px solid #ddd;border-radius:8px;padding:8px;font-size:14px;font-family:inherit}
textarea{min-height:60px}
.btn{background:var(--accent);color:#fff;border:none;border-radius:8px;padding:8px 14px;font-size:13px;cursor:pointer;font-weight:600}
.btn.gray{background:#bbb}.btn.small{padding:4px 10px;font-size:12px}
.posts{display:grid;grid-template-columns:repeat(auto-fill,minmax(90px,1fr));gap:8px;margin-top:8px}
.post{position:relative;border-radius:10px;overflow:hidden;cursor:pointer;border:3px solid transparent;aspect-ratio:1}
.post img{width:100%;height:100%;object-fit:cover;display:block}
.post.sel{border-color:var(--accent)}
.post .cap{position:absolute;bottom:0;left:0;right:0;background:rgba(0,0,0,.55);color:#fff;font-size:10px;padding:2px 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.scope{display:flex;gap:14px;margin-top:6px;font-size:14px}
.btnrow{display:flex;gap:6px;margin-top:6px}
.btnrow input:first-child{flex:0 0 38%}
.rulehead{display:flex;justify-content:space-between;align-items:center}
.savebar{position:sticky;bottom:12px;text-align:center;margin-top:20px}
.savebar .btn{padding:12px 40px;font-size:15px;box-shadow:0 4px 14px rgba(232,115,90,.4)}
.toast{position:fixed;top:16px;left:50%;transform:translateX(-50%);background:#333;color:#fff;padding:10px 20px;border-radius:20px;font-size:13px;display:none}
.hint{font-size:12px;color:#999}
a.navlink{font-size:13px;color:var(--accent)}
</style></head><body>
<h1>⚙️ 인스타 자동 DM 설정 <a class="navlink" href="/dashboard?token=__TOKEN__">📊 대시보드 →</a></h1>

<div class="card">
  <label>🔔 팔로우 유도 문구 (모든 DM 끝에 자동 추가, 비우면 생략)</label>
  <textarea id="follow_prompt"></textarea>
  <label>💬 기본 DM 응답 (키워드 미일치 시, 비우면 응답 안 함)</label>
  <textarea id="default_dm_reply"></textarea>
</div>

<h2>💬 댓글 → DM 규칙 <button class="btn small" onclick="addRule('comment')">+ 규칙 추가</button></h2>
<div class="hint">게시물에 키워드 댓글이 달리면 그 사람에게 DM + 공개 답글을 보냅니다. 규칙마다 적용할 게시물을 클릭해서 선택하세요.</div>
<div id="comment_rules"></div>

<h2>📩 DM 자동응답 규칙 <button class="btn small" onclick="addRule('dm')">+ 규칙 추가</button></h2>
<div class="hint">받은 DM에 키워드가 있으면 자동으로 답장합니다.</div>
<div id="dm_rules"></div>

<div class="card">
  <b style="font-size:14px">📦 백업</b>
  <div class="hint">무료 서버는 재배포 시 설정이 초기화될 수 있어요. 저장 후 내보내기로 백업해두세요.</div>
  <div class="btnrow" style="margin-top:8px">
    <button class="btn gray small" onclick="exportCfg()">설정 내보내기</button>
    <button class="btn gray small" onclick="document.getElementById('impfile').click()">설정 가져오기</button>
    <input type="file" id="impfile" style="display:none" accept=".json" onchange="importCfg(this)">
  </div>
</div>

<div class="savebar"><button class="btn" onclick="save()">💾 저장</button></div>
<div class="toast" id="toast"></div>

<script>
const TOKEN = "__TOKEN__";
let cfg = {comment_rules:[], dm_rules:[]};
let posts = [];

function toast(m){const t=document.getElementById('toast');t.textContent=m;t.style.display='block';setTimeout(()=>t.style.display='none',2200);}

async function load(){
  cfg = await (await fetch('/api/config?token='+TOKEN)).json();
  try{
    const p = await (await fetch('/api/posts?token='+TOKEN)).json();
    posts = p.data || [];
    if(p.error) toast('게시물 로드 실패 — 토큰 확인 필요');
  }catch(e){ posts = []; }
  document.getElementById('follow_prompt').value = cfg.follow_prompt||'';
  document.getElementById('default_dm_reply').value = cfg.default_dm_reply||'';
  render();
}

function addRule(kind){
  const r = kind==='comment'
    ? {keywords:[], dm_message:'', public_reply:'', buttons:[], media_ids:'all', enabled:true}
    : {keywords:[], reply:'', buttons:[], enabled:true};
  cfg[kind+'_rules'].push(r); render();
}

function render(){
  renderRules('comment'); renderRules('dm');
}

function esc(s){return (s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;');}

function renderRules(kind){
  const wrap = document.getElementById(kind+'_rules');
  wrap.innerHTML = '';
  cfg[kind+'_rules'].forEach((r, i) => {
    const div = document.createElement('div'); div.className='card';
    let html = `<div class="rulehead"><b>규칙 ${i+1}</b>
      <span><label style="display:inline;margin-right:10px"><input type="checkbox" ${r.enabled!==false?'checked':''}
        onchange="cfg.${kind}_rules[${i}].enabled=this.checked" style="width:auto"> 사용</label>
      <button class="btn gray small" onclick="cfg.${kind}_rules.splice(${i},1);render()">삭제</button></span></div>`;

    if(kind==='comment'){
      const isAll = !r.media_ids || r.media_ids==='all' || r.media_ids.length===0;
      html += `<label>적용 게시물</label>
        <div class="scope">
          <label style="display:inline"><input type="radio" name="scope${i}" ${isAll?'checked':''} style="width:auto"
            onchange="cfg.comment_rules[${i}].media_ids='all';render()"> 모든 게시물</label>
          <label style="display:inline"><input type="radio" name="scope${i}" ${!isAll?'checked':''} style="width:auto"
            onchange="cfg.comment_rules[${i}].media_ids=[];render()"> 선택한 게시물만</label>
        </div>`;
      if(!isAll){
        html += `<div class="posts">` + posts.map(p=>{
          const sel = (r.media_ids||[]).map(String).includes(String(p.id));
          const img = p.thumbnail_url || p.media_url || '';
          const cap = esc((p.caption||'').slice(0,20));
          return `<div class="post ${sel?'sel':''}" onclick="togglePost(${i},'${p.id}')">
            ${img?`<img src="${img}">`:'<div style="background:#eee;width:100%;height:100%"></div>'}
            <div class="cap">${cap}</div></div>`;
        }).join('') + `</div>`;
        if(posts.length===0) html += `<div class="hint">게시물을 불러오지 못했어요. 배포 후 토큰이 설정되면 여기에 썸네일이 표시됩니다.</div>`;
      }
    }

    html += `<label>키워드 (쉼표로 구분 — 하나라도 포함되면 발동)</label>
      <input value="${esc((r.keywords||[]).join(', '))}"
        onchange="cfg.${kind}_rules[${i}].keywords=this.value.split(',').map(s=>s.trim()).filter(Boolean)">`;

    if(kind==='comment'){
      html += `<label>DM 멘트</label><textarea onchange="cfg.comment_rules[${i}].dm_message=this.value">${esc(r.dm_message)}</textarea>
        <label>공개 답글 (댓글에 표시, 비우면 생략)</label>
        <input value="${esc(r.public_reply)}" onchange="cfg.comment_rules[${i}].public_reply=this.value">`;
    } else {
      html += `<label>답장 멘트</label><textarea onchange="cfg.dm_rules[${i}].reply=this.value">${esc(r.reply)}</textarea>`;
    }

    html += `<label>버튼 (최대 3개 · 문구 20자 이내)</label><div id="${kind}btns${i}">` +
      (r.buttons||[]).map((b,j)=>btnRow(kind,i,j,b)).join('') + `</div>`;
    if((r.buttons||[]).length<3)
      html += `<button class="btn gray small" onclick="cfg.${kind}_rules[${i}].buttons=cfg.${kind}_rules[${i}].buttons||[];cfg.${kind}_rules[${i}].buttons.push({title:'',url:''});render()">+ 버튼 추가</button>`;

    div.innerHTML = html; wrap.appendChild(div);
  });
}

function btnRow(kind,i,j,b){
  return `<div class="btnrow">
    <input placeholder="버튼 문구" maxlength="20" value="${esc(b.title)}" onchange="cfg.${kind}_rules[${i}].buttons[${j}].title=this.value">
    <input placeholder="https://링크" value="${esc(b.url)}" onchange="cfg.${kind}_rules[${i}].buttons[${j}].url=this.value">
    <button class="btn gray small" onclick="cfg.${kind}_rules[${i}].buttons.splice(${j},1);render()">✕</button></div>`;
}

function togglePost(i, pid){
  let ids = (cfg.comment_rules[i].media_ids||[]).map(String);
  ids = ids.includes(String(pid)) ? ids.filter(x=>x!==String(pid)) : [...ids, String(pid)];
  cfg.comment_rules[i].media_ids = ids; render();
}

async function save(){
  cfg.follow_prompt = document.getElementById('follow_prompt').value;
  cfg.default_dm_reply = document.getElementById('default_dm_reply').value;
  const r = await fetch('/api/config?token='+TOKEN, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(cfg)});
  toast(r.ok ? '✅ 저장 완료! 바로 적용됩니다' : '❌ 저장 실패');
}

function exportCfg(){
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(cfg,null,2)],{type:'application/json'}));
  a.download = 'insta-dm-config-backup.json'; a.click();
}
function importCfg(inp){
  const f = inp.files[0]; if(!f) return;
  const rd = new FileReader();
  rd.onload = e => { cfg = JSON.parse(e.target.result);
    document.getElementById('follow_prompt').value = cfg.follow_prompt||'';
    document.getElementById('default_dm_reply').value = cfg.default_dm_reply||'';
    render(); toast('가져오기 완료 — 저장을 눌러 적용하세요'); };
  rd.readAsText(f);
}

load();
</script></body></html>"""


@app.get("/admin")
def admin():
    if not _auth_ok():
        return "접근 불가: 주소 뒤에 ?token=비밀번호 를 붙여주세요", 403
    return ADMIN_HTML.replace("__TOKEN__", DASH_TOKEN)


# ── 퍼널 대시보드 ─────────────────────────────────────────
@app.get("/dashboard")
def dashboard():
    if not _auth_ok():
        return "접근 불가: 주소 뒤에 ?token=비밀번호 를 붙여주세요", 403

    current_followers = snapshot_followers()

    conn = db()
    days = int(request.args.get("days", 30))
    since = int(time.time()) - days * 86400

    def count(t):
        return conn.execute("SELECT COUNT(*) FROM events WHERE type=? AND ts>=?", (t, since)).fetchone()[0]

    def uniq(t):
        return conn.execute("SELECT COUNT(DISTINCT user_id) FROM events WHERE type=? AND ts>=? AND user_id!=''", (t, since)).fetchone()[0]

    dm_sent, dm_uniq = count("dm_sent"), uniq("dm_sent")
    clicks, click_uniq = count("link_click"), uniq("link_click")

    snaps = conn.execute("SELECT ts, count FROM follower_snapshots WHERE ts>=? ORDER BY ts", (since,)).fetchall()
    follower_gain = (snaps[-1][1] - snaps[0][1]) if len(snaps) >= 2 else 0

    recent = conn.execute("SELECT ts, type, user_id, detail FROM events ORDER BY ts DESC LIMIT 30").fetchall()
    conn.close()

    ctr = f"{click_uniq / dm_uniq * 100:.1f}%" if dm_uniq else "-"
    conv = f"{follower_gain / dm_uniq * 100:.1f}%" if dm_uniq and follower_gain > 0 else "-"
    labels = [time.strftime("%m/%d %H:%M", time.localtime(s[0])) for s in snaps]
    counts = [s[1] for s in snaps]
    rows = "".join(
        f"<tr><td>{time.strftime('%m/%d %H:%M', time.localtime(r[0]))}</td>"
        f"<td>{ {'dm_sent':'📤 DM 발송','dm_received':'📥 DM 수신','link_click':'🔗 링크 클릭'}.get(r[1], r[1]) }</td>"
        f"<td>{r[2]}</td><td>{(r[3] or '')[:60]}</td></tr>"
        for r in recent
    )

    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>인스타 자동 DM 퍼널</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>
body{{font-family:-apple-system,'Apple SD Gothic Neo',sans-serif;background:#faf7f2;margin:0;padding:24px;color:#333}}
h1{{font-size:22px}} .cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:20px 0}}
.card{{background:#fff;border-radius:14px;padding:18px;box-shadow:0 1px 4px rgba(0,0,0,.06)}}
.card .num{{font-size:28px;font-weight:700}} .card .label{{font-size:13px;color:#888;margin-top:4px}}
.funnel{{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0 24px}}
.step{{background:#e8735a;color:#fff;border-radius:10px;padding:12px 18px;font-weight:600}}
.step:nth-child(3){{background:#d4a041}} .step:nth-child(5){{background:#5a8a6e}}
.arrow{{font-size:20px;color:#aaa}}
table{{width:100%;border-collapse:collapse;background:#fff;border-radius:14px;overflow:hidden;font-size:13px}}
th,td{{padding:8px 12px;text-align:left;border-bottom:1px solid #f0ece5}} th{{background:#f5f1ea}}
.note{{font-size:12px;color:#999;margin-top:16px}} a.navlink{{font-size:13px;color:#e8735a}}
</style></head><body>
<h1>📊 퍼널 대시보드 <small style="font-size:13px;color:#999">최근 {days}일</small>
<a class="navlink" href="/admin?token={DASH_TOKEN}">⚙️ 설정 →</a></h1>
<div class="funnel">
  <div class="step">📤 DM 발송 {dm_uniq}명</div><div class="arrow">→</div>
  <div class="step">🔗 링크 클릭 {click_uniq}명 ({ctr})</div><div class="arrow">→</div>
  <div class="step">💛 팔로워 +{follower_gain}명 ({conv})</div>
</div>
<div class="cards">
  <div class="card"><div class="num">{dm_sent}</div><div class="label">DM 발송 (총 건수)</div></div>
  <div class="card"><div class="num">{clicks}</div><div class="label">링크 클릭 (총 건수)</div></div>
  <div class="card"><div class="num">{ctr}</div><div class="label">클릭률 (사람 기준)</div></div>
  <div class="card"><div class="num">{current_followers if current_followers is not None else '-'}</div><div class="label">현재 팔로워</div></div>
</div>
<div class="card" style="margin-bottom:20px"><canvas id="chart" height="90"></canvas></div>
<h3>최근 활동</h3>
<table><tr><th>시각</th><th>이벤트</th><th>사용자 ID</th><th>내용</th></tr>{rows}</table>
<p class="note">* 팔로워 전환은 인스타 API 특성상 개인 단위 추적이 불가해 기간 내 총 팔로워 증가로 계산합니다.
대시보드를 열 때마다 팔로워 수가 기록되니 하루 1회 이상 열어주면 그래프가 쌓입니다.</p>
<script>
new Chart(document.getElementById('chart'),{{type:'line',
data:{{labels:{json.dumps(labels, ensure_ascii=False)},datasets:[{{label:'팔로워 수',data:{json.dumps(counts)},borderColor:'#e8735a',tension:.3,fill:false}}]}},
options:{{plugins:{{legend:{{display:false}}}}}}}});
</script>
</body></html>"""


@app.get("/")
def health():
    return "Instagram Auto-DM bot is running 🚀", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
