import os
import sqlite3
import threading
from flask import Flask, jsonify, render_template_string, request, session

try:
    import psycopg2
    import psycopg2.extras
except ImportError:
    psycopg2 = None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "alterar-chave-secreta-em-producao")

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SQLITE_PATH = os.environ.get("DATABASE_PATH", "mini_x_shared.db")
USAR_POSTGRES = bool(DATABASE_URL and psycopg2 is not None)


def _adaptar_sql(sql: str) -> str:
    if USAR_POSTGRES:
        return sql.replace("?", "%s").replace(
            "INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY"
        )
    return sql


def get_db():
    if not hasattr(app, "_db_local"):
        app._db_local = threading.local()
    if not getattr(app._db_local, "conn", None):
        if USAR_POSTGRES:
            conn = psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
            app._db_local.conn = conn
            app._db_local.tipo = "postgres"
        else:
            conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            app._db_local.conn = conn
            app._db_local.tipo = "sqlite"
    return app._db_local.conn, app._db_local.tipo


def consultar(sql: str, params=()):
    conn, tipo = get_db()
    sql_ok = _adaptar_sql(sql)
    if tipo == "postgres":
        with conn.cursor() as cur:
            cur.execute(sql_ok, params)
            if cur.description:
                return [dict(r) for r in cur.fetchall()]
            conn.commit()
            return []
    else:
        cur = conn.execute(sql_ok, params)
        if sql_ok.strip().upper().startswith("SELECT"):
            return [dict(r) for r in cur.fetchall()]
        conn.commit()
        return []


def executar_id(sql: str, params=()):
    conn, tipo = get_db()
    sql_ok = _adaptar_sql(sql)
    if tipo == "postgres":
        with conn.cursor() as cur:
            cur.execute(sql_ok + " RETURNING id", params)
            row = cur.fetchone()
            conn.commit()
            return row["id"] if row else None
    else:
        cur = conn.execute(sql_ok, params)
        conn.commit()
        return cur.lastrowid


_iniciado = False


def init_db():
    global _iniciado
    if _iniciado:
        return
    consultar(
        """
        CREATE TABLE IF NOT EXISTS usuarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            arroba TEXT NOT NULL UNIQUE,
            bio TEXT DEFAULT '',
            foto TEXT DEFAULT '',
            banner TEXT DEFAULT ''
        )
        """
    )
    consultar(
        """
        CREATE TABLE IF NOT EXISTS seguidores (
            seguidor_id INTEGER NOT NULL,
            seguido_id INTEGER NOT NULL,
            PRIMARY KEY (seguidor_id, seguido_id),
            FOREIGN KEY (seguidor_id) REFERENCES usuarios (id) ON DELETE CASCADE,
            FOREIGN KEY (seguido_id) REFERENCES usuarios (id) ON DELETE CASCADE
        )
        """
    )
    consultar(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            autor_id INTEGER NOT NULL,
            texto TEXT NOT NULL,
            rts INTEGER DEFAULT 0,
            likes INTEGER DEFAULT 0,
            rt TEXT DEFAULT '',
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (autor_id) REFERENCES usuarios (id) ON DELETE CASCADE
        )
        """
    )
    consultar(
        """
        CREATE TABLE IF NOT EXISTS curtidas (
            usuario_id INTEGER NOT NULL,
            post_id INTEGER NOT NULL,
            PRIMARY KEY (usuario_id, post_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios (id) ON DELETE CASCADE,
            FOREIGN KEY (post_id) REFERENCES posts (id) ON DELETE CASCADE
        )
        """
    )
    consultar(
        """
        CREATE TABLE IF NOT EXISTS notificacoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            destinatario_id INTEGER NOT NULL,
            ator_id INTEGER NOT NULL,
            tipo TEXT NOT NULL,
            post_id INTEGER,
            texto_preview TEXT DEFAULT '',
            lida INTEGER DEFAULT 0,
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (destinatario_id) REFERENCES usuarios (id) ON DELETE CASCADE,
            FOREIGN KEY (ator_id) REFERENCES usuarios (id) ON DELETE CASCADE
        )
        """
    )
    try:
        consultar("ALTER TABLE posts ADD COLUMN likes INTEGER DEFAULT 0")
    except Exception:
        pass
    _iniciado = True


def normalizar_arroba(arroba: str) -> str:
    limpo = "".join((arroba or "").strip().lower().split()).lstrip("@")[:19]
    return "@" + limpo if limpo else ""


def registrar_notificacao(destinatario_id, ator_id, tipo, post_id=None, texto_preview=""):
    if not destinatario_id or not ator_id or destinatario_id == ator_id:
        return
    executar_id(
        """
        INSERT INTO notificacoes (destinatario_id, ator_id, tipo, post_id, texto_preview, lida)
        VALUES (?, ?, ?, ?, ?, 0)
        """,
        (destinatario_id, ator_id, tipo, post_id, (texto_preview or "")[:120]),
    )


def obter_estado_json():
    init_db()
    uid = session.get("usuario_id")
    users = consultar("SELECT id, nome, arroba, bio, foto, banner FROM usuarios ORDER BY id DESC")
    user_ids = {u["id"] for u in users}
    if uid not in user_ids:
        session.pop("usuario_id", None)
        uid = None

    follows_rows = consultar("SELECT seguidor_id, seguido_id FROM seguidores")
    follows = [[r["seguidor_id"], r["seguido_id"]] for r in follows_rows]

    posts = consultar(
        "SELECT id, autor_id AS autor, texto, rts, COALESCE(likes, 0) AS likes, rt FROM posts ORDER BY id DESC"
    )

    curtidas_rows = consultar("SELECT usuario_id, post_id FROM curtidas")
    likes_map = [[r["usuario_id"], r["post_id"]] for r in curtidas_rows]

    notificacoes = []
    if uid is not None:
        notificacoes = consultar(
            """
            SELECT n.id, n.destinatario_id, n.ator_id, n.tipo, n.post_id, n.texto_preview, n.lida,
                   u.nome AS ator_nome, u.arroba AS ator_arroba, u.foto AS ator_foto, u.bio AS ator_bio
            FROM notificacoes n
            JOIN usuarios u ON u.id = n.ator_id
            WHERE n.destinatario_id = ?
            ORDER BY n.id DESC
            LIMIT 40
            """,
            (uid,),
        )

    return {
        "usando_postgres": USAR_POSTGRES,
        "uid": uid,
        "users": users,
        "follows": follows,
        "posts": posts,
        "likes": likes_map,
        "notificacoes": notificacoes,
    }


HTML_PAGE = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Mini X</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:wght@500;700;800&family=Inter:wght@400;500;600&display=swap">
<style>
:root{
  --bg:#EEF1F7;--surface:#FFFFFF;--ink:#17203A;--muted:#667089;--line:#DCE1EC;
  --accent:#2748F0;--accent-ink:#FFFFFF;--rt:#12875B;--rt-bg:#E2F5EC;--like:#E11D48;--like-bg:#FFE4E6;--danger:#C2342B;
  --head:"Bricolage Grotesque","Trebuchet MS",system-ui,sans-serif;
  --body:"Inter",system-ui,-apple-system,"Segoe UI",sans-serif;
  box-sizing:border-box;padding-top:env(safe-area-inset-top,0px);padding-bottom:env(safe-area-inset-bottom,0px);
  color-scheme:light;
}
@media (prefers-color-scheme:dark){
  :root:not([data-theme="light"]){--bg:#0C1122;--surface:#151C33;--ink:#E7EBF8;--muted:#8E98B8;--line:#27304D;--accent:#7F98FF;--accent-ink:#0C1122;--rt:#4FD3A0;--rt-bg:#12302A;--like:#FB7185;--like-bg:#3B1222;--danger:#FF8A80;color-scheme:dark}
}
:root[data-theme="dark"]{--bg:#0C1122;--surface:#151C33;--ink:#E7EBF8;--muted:#8E98B8;--line:#27304D;--accent:#7F98FF;--accent-ink:#0C1122;--rt:#4FD3A0;--rt-bg:#12302A;--like:#FB7185;--like-bg:#3B1222;--danger:#FF8A80;color-scheme:dark}
html{scroll-padding-top:env(safe-area-inset-top,0px)}
*,*::before,*::after{box-sizing:inherit}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--body);font-size:16px;line-height:1.45;-webkit-tap-highlight-color:transparent}
body::before{content:"";position:fixed;inset:0 0 auto;height:env(safe-area-inset-top,0px);background:var(--surface);z-index:10}
button,input,textarea{font:inherit;color:inherit}
button{cursor:pointer}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
svg{display:block}
#app{max-width:520px;margin:0 auto;min-height:100vh;padding-bottom:84px}
header.top{position:sticky;top:env(safe-area-inset-top,0px);z-index:5;background:var(--surface);border-bottom:1px solid var(--line);padding:14px 18px}
header.top h1{margin:0;font-family:var(--head);font-size:22px;font-weight:800;letter-spacing:-.02em}
header.top p{margin:2px 0 0;font-size:13px;color:var(--muted)}
.notif-strip{background:var(--surface);border-bottom:1px solid var(--line);padding:10px 18px;display:flex;align-items:center;justify-content:space-between;gap:10px}
.notif-btn{display:flex;align-items:center;gap:8px;background:var(--bg);border:1px solid var(--line);border-radius:14px;padding:8px 12px;font-size:13px;font-weight:600;text-align:left;flex:1;min-width:0}
.notif-btn span.txt-n{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dot{width:9px;height:9px;border-radius:50%;background:var(--accent);flex:none}
.post{background:var(--surface);border-bottom:1px solid var(--line);padding:14px 18px}
.rtline{display:flex;align-items:center;gap:6px;color:var(--rt);font-size:13px;font-weight:600;margin:0 0 6px 50px}
.row{display:flex;gap:12px}
.av{flex:none;width:40px;height:40px;border-radius:50%;display:grid;place-items:center;color:#fff;font-family:var(--head);font-weight:700;font-size:16px;overflow:hidden}
.av img{width:100%;height:100%;object-fit:cover;display:block}
.av.big{width:72px;height:72px;font-size:28px}
.av.ov{margin-top:-40px;border:4px solid var(--surface)}
.who{display:flex;flex-wrap:wrap;gap:0 6px;align-items:baseline}
.who b.link-u{font-weight:600;cursor:pointer;text-decoration:underline;text-decoration-color:transparent}
.who b.link-u:hover{text-decoration-color:currentColor}
.who span{color:var(--muted);font-size:14px}
.txt{margin:2px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}
.acts{margin-top:10px;display:flex;gap:8px;flex-wrap:wrap}
.actbtn{display:inline-flex;align-items:center;gap:6px;min-height:38px;padding:0 13px;border-radius:20px;border:1px solid var(--line);background:transparent;color:var(--muted);font-weight:600;font-size:14px}
.actbtn.rt.on{color:var(--rt);background:var(--rt-bg);border-color:transparent}
.actbtn.like.on{color:var(--like);background:var(--like-bg);border-color:transparent}
.actbtn:active{transform:scale(.96)}
.empty{padding:48px 24px;text-align:center;color:var(--muted)}
.empty b{display:block;color:var(--ink);font-family:var(--head);font-size:19px;margin-bottom:6px}
nav.tabs{position:fixed;left:0;right:0;bottom:0;z-index:6;background:var(--surface);border-top:1px solid var(--line);padding:6px 8px calc(6px + env(safe-area-inset-bottom,0px));display:flex;justify-content:center}
nav.tabs .in{display:flex;width:100%;max-width:520px}
nav.tabs button{flex:1;display:flex;flex-direction:column;align-items:center;gap:2px;min-height:52px;border:0;background:none;color:var(--muted);font-size:12px;font-weight:500;border-radius:12px;position:relative}
nav.tabs button[aria-current="page"]{color:var(--accent);font-weight:600}
.pill-cnt{background:var(--accent);color:var(--accent-ink);font-size:11px;font-weight:700;padding:1px 6px;border-radius:999px;margin-left:4px}
.fab{position:fixed;right:max(18px,calc(50% - 242px));bottom:calc(86px + env(safe-area-inset-bottom,0px));z-index:7;width:58px;height:58px;border-radius:50%;border:0;background:var(--accent);color:var(--accent-ink);display:grid;place-items:center;box-shadow:0 6px 18px rgba(39,72,240,.35)}
.fab:active{transform:scale(.94)}
.sheet-bg{position:fixed;inset:0;z-index:20;background:rgba(10,14,30,.5);display:flex;align-items:flex-end;justify-content:center}
.sheet{width:100%;max-width:520px;background:var(--surface);border-radius:22px 22px 0 0;padding:16px 18px calc(18px + env(safe-area-inset-bottom,0px));max-height:85vh;overflow:auto}
.sheet h2,.card h2{margin:0 0 12px;font-family:var(--head);font-size:20px}
.card{background:var(--surface);padding:22px 18px;border-bottom:1px solid var(--line)}
.hint{margin:-6px 0 14px;color:var(--muted);font-size:14px}
textarea,input[type=text]{width:100%;border:1px solid var(--line);background:var(--bg);border-radius:14px;padding:12px 14px;resize:none}
textarea{min-height:130px}
label{display:block;font-size:13px;font-weight:600;color:var(--muted);margin:14px 0 6px}
.bar{display:flex;align-items:center;justify-content:space-between;margin-top:12px;gap:12px}
.count{font-size:14px;color:var(--muted)}
.count.warn{color:var(--danger);font-weight:600}
.btn{min-height:46px;padding:0 22px;border-radius:23px;border:0;background:var(--accent);color:var(--accent-ink);font-weight:600}
.btn:disabled{opacity:.4}
.btn.ghost{background:transparent;color:var(--ink);border:1px solid var(--line)}
.btn.block{width:100%}
.btn.danger{background:transparent;color:var(--danger);border:1px solid var(--line)}
.btn.sm{min-height:36px;padding:0 14px;font-size:14px}
.btn.on{background:transparent;color:var(--ink);border:1px solid var(--line)}
.err{color:var(--danger);font-size:14px;margin:10px 0 0;min-height:20px}
.profile{background:var(--surface);padding:0 0 22px;border-bottom:1px solid var(--line)}
.banner{height:130px;background:linear-gradient(120deg,var(--accent),var(--rt));overflow:hidden}
.banner img{width:100%;height:100%;object-fit:cover;display:block}
.pin{padding:0 18px}
.profile h2{margin:12px 0 0;font-family:var(--head);font-size:24px}
.profile .at{color:var(--muted)}
.profile .bio{margin:10px 0 0}
.stats{display:flex;gap:16px;margin-top:14px;font-size:14px;color:var(--muted);flex-wrap:wrap}
.stat-btn{background:none;border:0;padding:0;color:var(--muted);font-size:14px;text-decoration:underline;text-decoration-color:transparent}
.stat-btn:hover{text-decoration-color:currentColor}
.stat-btn b{color:var(--ink)}
.pbtns{display:grid;gap:10px;padding:18px}
.edban{height:110px;border-radius:14px;background:linear-gradient(120deg,var(--accent),var(--rt));overflow:hidden}
.edban img{width:100%;height:100%;object-fit:cover;display:block}
.edrow{display:flex;gap:14px;align-items:flex-end;margin-top:-36px;padding-left:12px}
.edrow .av.big{border:4px solid var(--surface)}
.edbtns{display:flex;flex-wrap:wrap;gap:8px;padding-bottom:2px}
.pick{position:relative;overflow:hidden;display:inline-flex;align-items:center;cursor:pointer}
.pick input{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer;font-size:0}
.sec{margin:0;padding:18px 18px 8px;font-family:var(--head);font-size:17px}
.urow{display:flex;align-items:center;gap:12px;padding:12px 18px;background:var(--surface);border-bottom:1px solid var(--line)}
.urow .info{flex:1;min-width:0;cursor:pointer}
.urow .info b{font-weight:600}
.urow .info span{color:var(--muted);font-size:14px;margin-left:6px}
.urow .info p{margin:0;color:var(--muted);font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sbar{display:flex;gap:8px;padding:12px 18px;background:var(--surface);border-bottom:1px solid var(--line)}
.sbar input{flex:1;min-width:0}
.toast{position:fixed;left:50%;bottom:calc(150px + env(safe-area-inset-bottom,0px));transform:translateX(-50%);z-index:30;background:var(--ink);color:var(--bg);padding:10px 18px;border-radius:20px;font-size:14px;font-weight:600;max-width:90%;text-align:center}
.badge{display:inline-block;font-size:12px;font-weight:600;padding:2px 8px;border-radius:999px;background:var(--rt-bg);color:var(--rt);margin-left:6px;vertical-align:middle}
.badge.warn{background:var(--like-bg);color:var(--like)}
.urow .info .badge{font-size:12px;margin-left:8px}
.nitem{display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid var(--line);cursor:pointer}
.nitem.unr{font-weight:600}
.nitem .nmeta{flex:1;min-width:0;font-size:14px}
.nitem .nsub{color:var(--muted);font-size:12px;font-weight:400;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
</style>
</head>
<body>
<div id="app"></div>
<script>
var D={usando_postgres:false,users:[],follows:[],posts:[],likes:[],notificacoes:[],uid:null};
var aba="feed",editando=false,compondo=false,modalLista=null,modalNotif=false,verPerfilId=null;
var erro="",toastMsg="",toastT=null,tmpFoto,tmpBanner,q="",ocupado=false;

function esc(s){return String(s||"").replace(/[&<>"']/g,function(c){return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})}
function norm(a){a=a.trim().toLowerCase().replace(/\s+/g,"").replace(/^@+/,"");return a?"@"+a:""}
function cor(s){var h=0;for(var i=0;i<s.length;i++)h=(h*31+s.charCodeAt(i))%360;return"hsl("+h+" 52% 42%)"}
function ini(n){return esc((n.trim().charAt(0)||"?").toUpperCase())}
function byId(id){for(var i=0;i<D.users.length;i++)if(D.users[i].id===id)return D.users[i];return null}
function me(){return D.uid===null?null:byId(D.uid)}
function segue(a,b){return D.follows.some(function(f){return f[0]===a&&f[1]===b})}
function mutuo(a,b){return a===b||(segue(a,b)&&segue(b,a))}
function curtiu(uid,pid){return (D.likes||[]).some(function(x){return x[0]===uid&&x[1]===pid})}
function naoLidas(){return (D.notificacoes||[]).filter(function(n){return !n.lida}).length}
function val(id){var e=document.getElementById(id);return e?e.value:""}
function toast(m){toastMsg=m;clearTimeout(toastT);toastT=setTimeout(function(){toastMsg="";render()},2400);render()}
function resetTmp(){tmpFoto=undefined;tmpBanner=undefined}
function badgeBanco(){return'<span class="badge">Banco: '+(D.usando_postgres?'PostgreSQL online':'SQLite servidor')+'</span>'}

async function carregarEstado(){
  var res=await fetch("/api/estado",{cache:"no-store"});
  if(res.ok){D=await res.json()}
  render();
}

async function apiPost(url,payload){
  ocupado=true;
  try{
    var res=await fetch(url,{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify(payload||{})
    });
    var data=await res.json();
    if(data.estado)D=data.estado;
    return {ok:res.ok,data:data};
  }finally{
    ocupado=false;
  }
}

var I={
 home:'<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 11l9-8 9 8"/><path d="M5 10v10h5v-6h4v6h5V10"/></svg>',
 search:'<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>',
 me:'<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.5-7 8-7s8 3 8 7"/></svg>',
 plus:'<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>',
 sm:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 2l4 4-4 4"/><path d="M3 11V9a3 3 0 013-3h15"/><path d="M7 22l-4-4 4-4"/><path d="M21 13v2a3 3 0 01-3 3H3"/></svg>',
 heart:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.6l-1-1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 21l7.8-7.6 1-1a5.5 5.5 0 0 0 0-7.8z"/></svg>'
};

function avHTML(u,cls){return'<div class="av'+(cls?' '+cls:'')+'" style="background:'+cor(u.arroba||u.nome||"?")+'">'+(u.foto?'<img src="'+esc(u.foto)+'" alt="">':ini(u.nome||"?"))+'</div>'}

function lerImg(file,w,h,cb){
 var r=new FileReader();
 r.onload=function(){var im=new Image();im.onload=function(){
  var c=document.createElement("canvas");c.width=w;c.height=h;var x=c.getContext("2d");
  var s=Math.max(w/im.width,h/im.height),dw=im.width*s,dh=im.height*s;
  x.drawImage(im,(w-dw)/2,(h-dh)/2,dw,dh);
  cb(c.toDataURL("image/jpeg",0.82))
 };im.onerror=function(){cb(null)};im.src=r.result};
 r.onerror=function(){cb(null)};r.readAsDataURL(file)
}

function midiaHTML(p){
 var f=tmpFoto!==undefined?tmpFoto:p.foto,b=tmpBanner!==undefined?tmpBanner:p.banner,nm=p.nome||"?";
 return '<div class="edban">'+(b?'<img src="'+esc(b)+'" alt="">':'')+'</div>'
 +'<div class="edrow"><div class="av big" style="background:'+cor(p.arroba||nm)+'">'+(f?'<img src="'+esc(f)+'" alt="">':ini(nm))+'</div><div class="edbtns">'
 +'<span class="btn ghost sm pick">'+(f?'Trocar foto':'Foto de perfil')+'<input type="file" accept="image/*" id="f-foto" aria-label="Escolher foto de perfil"></span>'
 +(f?'<button type="button" class="btn danger sm" data-act="rmfoto">Remover foto</button>':'')
 +'<span class="btn ghost sm pick">'+(b?'Trocar banner':'Banner')+'<input type="file" accept="image/*" id="f-banner" aria-label="Escolher banner"></span>'
 +(b?'<button type="button" class="btn danger sm" data-act="rmbanner">Remover banner</button>':'')
 +'</div></div>'
}

function formHTML(u){
 var p=u||{nome:"",arroba:"",bio:""};
 return '<div class="card">'+(u?'<h2>Editar perfil</h2>':'<h2>Criar ou acessar perfil</h2><p class="hint">O perfil fica salvo no banco compartilhado deste link.</p>')
 +midiaHTML(p)
 +'<label for="f-nome">Nome de exibição</label><input type="text" id="f-nome" maxlength="40" autocomplete="off" value="'+esc(p.nome)+'">'
 +'<label for="f-arroba">Seu @ (ex.: kaue)</label><input type="text" id="f-arroba" maxlength="20" autocapitalize="none" autocomplete="off" value="'+esc(p.arroba)+'">'
 +'<label for="f-bio">Bio</label><input type="text" id="f-bio" maxlength="100" value="'+esc(p.bio||"")+'">'
 +'<p class="err" role="alert">'+esc(erro)+'</p>'
 +'<div class="bar" style="margin-top:6px">'+(u?'<button class="btn ghost" data-act="cancelar">Cancelar</button>':'<span></span>')+'<button class="btn" data-act="salvar" '+(ocupado?'disabled':'')+'>Salvar perfil</button></div></div>'
}

function listaEntrar(){
 var h0='<h2 class="sec">Perfis salvos no banco ('+D.users.length+')</h2>';
 if(!D.users.length)return h0+'<p class="hint" style="padding:0 18px;margin:0">Nenhum perfil salvo ainda.</p>';
 return h0+D.users.map(function(u){
  return '<div class="urow">'+avHTML(u)+'<div class="info"><b>'+esc(u.nome)+'</b><span>'+esc(u.arroba)+'</span></div><button class="btn sm" data-act="entrar" data-id="'+u.id+'">Entrar neste perfil</button></div>'
 }).join("")
}

function postHTML(p){
 var u=me();
 var au=byId(p.autor)||{nome:"?",arroba:"@?"};
 var topo=p.rt?'<p class="rtline">'+I.sm+esc(au.nome)+' retweetou '+esc(p.rt)+'</p>':'';
 var curtido=u?curtiu(u.id,p.id):false;
 return '<article class="post">'+topo+'<div class="row">'+avHTML(au)+'<div style="min-width:0;flex:1"><div class="who"><b class="link-u" data-act="verperfil" data-id="'+au.id+'">'+esc(au.nome)+'</b><span>'+esc(au.arroba)+'</span></div><p class="txt">'+esc(p.texto)+'</p><div class="acts">'
 +'<button class="actbtn like'+(curtido?' on':'')+'" data-act="curtir" data-id="'+p.id+'" aria-label="Curtir. '+(p.likes||0)+' curtidas">'+I.heart+(p.likes||0)+'</button>'
 +'<button class="actbtn rt'+(p.rts>0?' on':'')+'" data-act="rt" data-id="'+p.id+'" aria-label="Retweetar. '+p.rts+' retweets">'+I.sm+p.rts+'</button>'
 +'</div></div></div></article>'
}

function feedPosts(id){
 return D.posts.filter(function(p){return p.autor===id||(segue(id,p.autor)&&segue(p.autor,id))})
}

function buscarHTML(u){
 var t=q.replace(/^@+/,"").toLowerCase();
 var lista=D.users.filter(function(x){return x.id!==u.id&&(!t||x.nome.toLowerCase().indexOf(t)>-1||x.arroba.toLowerCase().indexOf(t)>-1)});
 var h='<div class="sbar"><input type="text" id="f-q" placeholder="Buscar por @ ou nome..." value="'+esc(q)+'" autocapitalize="none"><button class="btn sm" data-act="buscar">Buscar</button></div>';
 h+='<h2 class="sec">Buscar perfis e seguir ('+lista.length+' encontrados)</h2>';
 if(!lista.length)return h+'<div class="empty"><b>Nenhum outro perfil encontrado</b>Peça para seus amigos criarem o perfil neste mesmo link ou teste outro perfil.</div>';
 return h+lista.map(function(x){
  var s=segue(u.id,x.id),sv=segue(x.id,u.id),bd=s&&sv?'<span class="badge">Seguimento mútuo</span>':(sv?'<span class="badge">Segue você</span>':'');
  return '<div class="urow">'+avHTML(x)+'<div class="info" data-act="verperfil" data-id="'+x.id+'"><div><b>'+esc(x.nome)+'</b><span>'+esc(x.arroba)+'</span>'+bd+'</div>'+(x.bio?'<p>'+esc(x.bio)+'</p>':'')+'</div><button class="btn sm'+(s?' on':'')+'" data-act="seguir" data-id="'+x.id+'">'+(s?'Deixar de seguir':'Seguir')+'</button></div>'
 }).join("")
}

function perfilHTML(targetId,u){
 var alvo=byId(targetId)||u;
 var ehMeu=alvo.id===u.id;
 if(ehMeu&&editando)return formHTML(alvo);
 var seguindoIds=D.follows.filter(function(f){return f[0]===alvo.id}).map(function(f){return f[1]});
 var seguidoresIds=D.follows.filter(function(f){return f[1]===alvo.id}).map(function(f){return f[0]});
 var postsAlvo=D.posts.filter(function(p){return p.autor===alvo.id});
 var s=segue(u.id,alvo.id),sv=segue(alvo.id,u.id),isMutuo=mutuo(u.id,alvo.id);

 var relBadge='';
 if(!ehMeu){
  if(isMutuo)relBadge='<span class="badge">Amigo mútuo</span>';
  else if(s)relBadge='<span class="badge">Seguindo</span>';
  else if(sv)relBadge='<span class="badge warn">Segue você</span>';
 }

 var h='<section class="profile"><div class="banner">'+(alvo.banner?'<img src="'+esc(alvo.banner)+'" alt="">':'')+'</div><div class="pin">'+avHTML(alvo,"big ov")
 +'<h2>'+esc(alvo.nome)+relBadge+'</h2><div class="at">'+esc(alvo.arroba)+'</div>'
 +'<p class="bio">'+(alvo.bio?esc(alvo.bio):'<span class="at">Sem bio.</span>')+'</p>'
 +'<div class="stats">'
 +'<span><b>'+postsAlvo.length+'</b> posts</span>'
 +'<button type="button" class="stat-btn" data-act="abrirlista" data-tipo="seguindo" data-id="'+alvo.id+'"><b>'+seguindoIds.length+'</b> seguindo</button>'
 +'<button type="button" class="stat-btn" data-act="abrirlista" data-tipo="seguidores" data-id="'+alvo.id+'"><b>'+seguidoresIds.length+'</b> seguidores</button>'
 +'</div></div></section>';

 if(ehMeu){
  h+='<div class="pbtns"><button class="btn block" data-act="editar">Editar perfil</button><button class="btn ghost block" data-act="trocar">Trocar / Novo perfil</button></div>';
 }else{
  h+='<div class="pbtns">'
  +'<button class="btn block'+(s?' on':'')+'" data-act="seguir" data-id="'+alvo.id+'">'+(s?'Deixar de seguir':'Seguir')+'</button>'
  +'<button class="btn ghost block" data-act="voltarmeu">Voltar para meu perfil</button>'
  +'</div>';
  if(!isMutuo){
   h+='<div class="empty"><b>Perfil de '+esc(alvo.nome)+'</b>Os posts deste perfil aparecem no seu feed quando vocês se seguem mutuamente.</div>';
  }
 }

 if(ehMeu||isMutuo){
  h+='<h2 class="sec">Posts de '+esc(alvo.nome)+' ('+postsAlvo.length+')</h2>';
  h+=postsAlvo.length?postsAlvo.map(postHTML).join(""):'<div class="empty"><b>Nenhum post ainda</b></div>';
 }
 return h;
}

function barraNotificacao(){
 var u=me();
 if(!u)return"";
 var lista=D.notificacoes||[];
 var naoL=naoLidas();
 var topo=lista[0];
 var resumo=topo
  ? (topo.tipo==="seguir" ? topo.ator_nome+" ("+topo.ator_arroba+") seguiu você"
     : topo.tipo==="curtir" ? topo.ator_nome+" ("+topo.ator_arroba+") curtiu seu post"
     : topo.ator_nome+" ("+topo.ator_arroba+") retweetou seu post")
  : "Nenhuma notificação ainda (curtidas, retweets e novos seguidores aparecem aqui)";
 return '<div class="notif-strip">'
 +'<button type="button" class="notif-btn" data-act="abrirnotif">'
 +(naoL?'<span class="dot" aria-hidden="true"></span>':'')
 +'<span class="txt-n">'+esc(resumo)+'</span>'
 +(naoL?'<span class="pill-cnt">'+naoL+'</span>':'')
 +'</button>'
 +'<button type="button" class="btn ghost sm" data-act="abrirnotif">Ver</button>'
 +'</div>';
}

function modalListaHTML(u){
 if(!modalLista)return"";
 var alvo=byId(modalLista.uid)||u;
 var ids=modalLista.tipo==="seguidores"
  ? D.follows.filter(function(f){return f[1]===alvo.id}).map(function(f){return f[0]})
  : D.follows.filter(function(f){return f[0]===alvo.id}).map(function(f){return f[1]});
 var titulo=modalLista.tipo==="seguidores"?"Seguidores de "+alvo.nome:"Quem "+alvo.nome+" segue";
 var items=ids.map(function(id){
  var x=byId(id);if(!x)return"";
  var podeSeguir=u.id!==x.id;
  var s=segue(u.id,x.id);
  return '<div class="urow" style="padding:10px 4px">'+avHTML(x)+'<div class="info" data-act="verperfil" data-id="'+x.id+'"><b>'+esc(x.nome)+'</b><span>'+esc(x.arroba)+'</span></div>'
  +(podeSeguir?'<button class="btn sm'+(s?' on':'')+'" data-act="seguir" data-id="'+x.id+'">'+(s?'Deixar de seguir':'Seguir')+'</button>':'')
  +'</div>'
 }).join("");
 return '<div class="sheet-bg" data-act="fecharlista"><div class="sheet" role="dialog" aria-label="'+esc(titulo)+'">'
 +'<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px"><h2 style="margin:0">'+esc(titulo)+' ('+ids.length+')</h2><button type="button" class="btn ghost sm" data-act="fecharlista">Fechar</button></div>'
 +(items||'<p class="hint">Ninguém por aqui ainda.</p>')
 +'</div></div>'
}

function modalNotifHTML(){
 if(!modalNotif)return"";
 var lista=D.notificacoes||[];
 var items=lista.map(function(n){
  var acao=n.tipo==="seguir"?"seguiu seu perfil":(n.tipo==="curtir"?"curtiu seu post":"retweetou seu post");
  return '<div class="nitem'+(n.lida?'':' unr')+'" data-act="verperfil" data-id="'+n.ator_id+'">'
  +'<div class="av" style="background:'+cor(n.ator_arroba||n.ator_nome||"?")+'">'+(n.ator_foto?'<img src="'+esc(n.ator_foto)+'" alt="">':ini(n.ator_nome||"?"))+'</div>'
  +'<div class="nmeta"><div>'+esc(n.ator_nome)+' <span style="color:var(--muted)">'+esc(n.ator_arroba)+'</span> '+acao+'</div>'
  +(n.texto_preview?'<div class="nsub">"'+esc(n.texto_preview)+'"</div>':'')
  +'</div></div>'
 }).join("");
 return '<div class="sheet-bg" data-act="fecharnotif"><div class="sheet" role="dialog" aria-label="Notificações">'
 +'<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px"><h2 style="margin:0">Notificações</h2><button type="button" class="btn ghost sm" data-act="fecharnotif">Fechar</button></div>'
 +(items||'<p class="hint">Nenhuma notificação ainda.</p>')
 +'</div></div>'
}

function draw(){
 var app=document.getElementById("app"),h="",u=me();
 var tt=toastMsg?'<div class="toast" role="status">'+esc(toastMsg)+'</div>':'';
 if(!u){
  app.innerHTML='<header class="top"><h1>Mini X</h1><p>Entre com um perfil ou crie um novo '+badgeBanco()+'</p></header>'+formHTML(null)+listaEntrar()+tt;return
 }
 var T={feed:"Feed",buscar:"Buscar",perfil:"Perfil"};
 var naoL=naoLidas();
 h+='<header class="top"><h1>'+T[aba]+'</h1><p>Logado como '+esc(u.nome)+' ('+esc(u.arroba)+') '+badgeBanco()+'</p></header>';
 h+=barraNotificacao();
 if(aba==="feed"){
  var ps=feedPosts(u.id);
  h+=ps.length?ps.map(postHTML).join(""):'<div class="empty"><b>Nenhum post no feed ainda</b>Para aparecerem aqui, você e outra pessoa precisam se seguir mutuamente e publicar posts.</div>';
  h+='<button class="fab" data-act="novo" aria-label="Novo post">'+I.plus+'</button>'
 }else if(aba==="buscar")h+=buscarHTML(u);
 else h+=perfilHTML(verPerfilId||u.id,u);
 var tabs=[["feed","Feed",I.home],["buscar","Buscar",I.search],["perfil","Perfil"+(naoL?" ("+naoL+")":""),I.me]];
 h+='<nav class="tabs"><div class="in">'+tabs.map(function(x){return'<button data-act="aba" data-aba="'+x[0]+'"'+(aba===x[0]?' aria-current="page"':'')+'>'+x[2]+x[1]+'</button>'}).join("")+'</div></nav>';
 if(compondo)h+='<div class="sheet-bg" data-act="fechar"><div class="sheet" role="dialog" aria-label="Novo post"><h2>Novo post</h2><textarea id="f-texto" maxlength="280" placeholder="O que está acontecendo? (máx. 280 caracteres)"></textarea><div class="bar"><span class="count" id="cnt">0/280</span><button class="btn" id="pub" data-act="publicar" disabled>Publicar</button></div></div></div>';
 h+=modalListaHTML(u)+modalNotifHTML()+tt;
 app.innerHTML=h;
 if(compondo)document.getElementById("f-texto").focus()
}

function updCount(t){
 var n=t.value.length,c=document.getElementById("cnt"),b=document.getElementById("pub");
 if(c){c.textContent=n+"/280";c.className="count"+(n>=260?" warn":"")}
 if(b)b.disabled=!t.value.trim()
}

function render(){
 var ids=["f-texto","f-nome","f-arroba","f-bio","f-q"],keep={};
 ids.forEach(function(i){var e=document.getElementById(i);if(e)keep[i]=e.value});
 draw();
 ids.forEach(function(i){var e=document.getElementById(i);if(e&&keep[i]!==undefined)e.value=keep[i]});
 var tx=document.getElementById("f-texto");if(tx)updCount(tx)
}

async function salvar(){
 if(ocupado)return;
 var n=val("f-nome").trim(),ar=norm(val("f-arroba")),bio=val("f-bio").trim(),u=me();
 if(!n||ar.length<2){erro="Nome e @ são obrigatórios.";render();return}
 var base=u||null;
 D.users.forEach(function(x){if(x.arroba===ar)base=x});
 var foto=tmpFoto!==undefined?tmpFoto:(base?base.foto:"");
 var ban=tmpBanner!==undefined?tmpBanner:(base?base.banner:"");
 var r=await apiPost("/api/perfil",{nome:n,arroba:ar,bio:bio,foto:foto||"",banner:ban||""});
 if(!r.ok){erro=r.data.erro||"Não foi possível salvar.";render();return}
 erro="";editando=false;verPerfilId=null;resetTmp();aba="feed";window.scrollTo(0,0);toast(r.data.mensagem||"Perfil salvo!")
}

document.addEventListener("input",function(e){if(e.target.id==="f-texto")updCount(e.target)});
document.addEventListener("keydown",function(e){if(e.key==="Enter"&&e.target.id==="f-q"){q=e.target.value.trim();render()}});
document.addEventListener("change",function(e){
 var id=e.target.id;if(id!=="f-foto"&&id!=="f-banner")return;
 var f=e.target.files&&e.target.files[0];if(!f)return;
 var ehFoto=id==="f-foto";
 lerImg(f,ehFoto?256:900,ehFoto?256:300,function(d){
  if(!d){erro="Não foi possível ler essa imagem.";render();return}
  if(ehFoto)tmpFoto=d;else tmpBanner=d;
  erro="";render()
 })
});

document.addEventListener("click",async function(e){
 var el=e.target.closest("[data-act]");if(!el||ocupado)return;
 var a=el.getAttribute("data-act"),u=me(),id=+el.getAttribute("data-id");
 if(a==="fechar"){if(e.target!==el)return;compondo=false;render();return}
 if(a==="fecharlista"){if(e.target!==el&&el.tagName!=="BUTTON")return;modalLista=null;render();return}
 if(a==="fecharnotif"){if(e.target!==el&&el.tagName!=="BUTTON")return;modalNotif=false;render();return}
 if(a==="aba"){
  var novaAba=el.getAttribute("data-aba");
  if(novaAba==="perfil")verPerfilId=null;
  aba=novaAba;editando=false;erro="";resetTmp();window.scrollTo(0,0);await carregarEstado()
 }
 else if(a==="novo"){compondo=true;render()}
 else if(a==="publicar"&&u){
  var t=val("f-texto").trim().slice(0,280);if(!t)return;
  var r=await apiPost("/api/post",{texto:t});
  if(r.ok){compondo=false;aba="feed";window.scrollTo(0,0);toast("Post publicado!")}
 }
 else if(a==="curtir"&&u){
  var r=await apiPost("/api/curtir",{post_id:id});
  if(r.ok)toast(r.data.mensagem||"Curtida atualizada!")
 }
 else if(a==="rt"&&u){
  var r=await apiPost("/api/retweet",{post_id:id});
  if(r.ok){window.scrollTo(0,0);toast("Retweet realizado!")}
 }
 else if(a==="seguir"&&u&&id!==u.id){
  var r=await apiPost("/api/seguir",{alvo_id:id});
  if(r.ok)toast(r.data.mensagem||"Atualizado!")
 }
 else if(a==="verperfil"&&u){
  verPerfilId=(id===u.id)?null:id;
  modalLista=null;modalNotif=false;aba="perfil";editando=false;window.scrollTo(0,0);render()
 }
 else if(a==="voltarmeu"&&u){
  verPerfilId=null;editando=false;window.scrollTo(0,0);render()
 }
 else if(a==="abrirlista"&&u){
  modalLista={tipo:el.getAttribute("data-tipo"),uid:id||u.id};render()
 }
 else if(a==="abrirnotif"&&u){
  modalNotif=true;
  await apiPost("/api/notificacoes/ler",{});
  render()
 }
 else if(a==="buscar"){q=val("f-q").trim();await carregarEstado()}
 else if(a==="entrar"){
  var r=await apiPost("/api/entrar",{user_id:id});
  if(r.ok){verPerfilId=null;aba="feed";erro="";resetTmp();window.scrollTo(0,0);toast("Sessão alterada para o perfil selecionado.")}
 }
 else if(a==="trocar"){
  var r=await apiPost("/api/sair",{});
  if(r.ok){verPerfilId=null;editando=false;erro="";resetTmp();window.scrollTo(0,0);render()}
 }
 else if(a==="editar"){verPerfilId=null;editando=true;erro="";resetTmp();render()}
 else if(a==="cancelar"){editando=false;erro="";resetTmp();render()}
 else if(a==="salvar"){await salvar()}
 else if(a==="rmfoto"){tmpFoto="";render()}
 else if(a==="rmbanner"){tmpBanner="";render()}
});

carregarEstado();
setInterval(function(){if(!ocupado&&!compondo&&!editando&&!modalLista&&!modalNotif)carregarEstado()},10000);
</script>
</body>
</html>"""


@app.route("/", methods=["GET"])
def index():
    init_db()
    return render_template_string(HTML_PAGE)


@app.route("/api/estado", methods=["GET"])
def api_estado():
    return jsonify(obter_estado_json())


@app.route("/api/perfil", methods=["POST"])
def api_perfil():
    init_db()
    dados = request.get_json(silent=True) or {}
    nome = (dados.get("nome") or "").strip()[:40]
    arroba = normalizar_arroba(dados.get("arroba") or "")
    bio = (dados.get("bio") or "").strip()[:100]
    foto = (dados.get("foto") or "").strip()
    banner = (dados.get("banner") or "").strip()

    if not nome or len(arroba) < 2:
        return jsonify({"erro": "Nome e @ são obrigatórios."}), 400

    uid = session.get("usuario_id")
    existente = consultar("SELECT id FROM usuarios WHERE LOWER(arroba) = LOWER(?)", (arroba,))
    ex_id = existente[0]["id"] if existente else None

    if uid is not None:
        atual = consultar("SELECT id FROM usuarios WHERE id = ?", (uid,))
        if atual:
            if ex_id is not None and ex_id != uid:
                return jsonify({"erro": "Esse @ já está em uso."}), 400
            consultar(
                "UPDATE usuarios SET nome = ?, arroba = ?, bio = ?, foto = ?, banner = ? WHERE id = ?",
                (nome, arroba, bio, foto, banner, uid),
            )
            return jsonify({"mensagem": "Perfil atualizado!", "estado": obter_estado_json()})

    if ex_id is not None:
        consultar(
            "UPDATE usuarios SET nome = ?, bio = ?, foto = ?, banner = ? WHERE id = ?",
            (nome, bio, foto, banner, ex_id),
        )
        session["usuario_id"] = ex_id
        return jsonify({"mensagem": "Perfil existente carregado e atualizado!", "estado": obter_estado_json()})

    novo_id = executar_id(
        "INSERT INTO usuarios (nome, arroba, bio, foto, banner) VALUES (?, ?, ?, ?, ?)",
        (nome, arroba, bio, foto, banner),
    )
    session["usuario_id"] = novo_id
    return jsonify({"mensagem": "Perfil criado e salvo!", "estado": obter_estado_json()})


@app.route("/api/entrar", methods=["POST"])
def api_entrar():
    init_db()
    dados = request.get_json(silent=True) or {}
    user_id = dados.get("user_id")
    alvo = consultar("SELECT id FROM usuarios WHERE id = ?", (user_id,))
    if not alvo:
        return jsonify({"erro": "Perfil não encontrado."}), 404
    session["usuario_id"] = alvo[0]["id"]
    return jsonify({"mensagem": "Sessão alterada.", "estado": obter_estado_json()})


@app.route("/api/sair", methods=["POST"])
def api_sair():
    session.pop("usuario_id", None)
    return jsonify({"estado": obter_estado_json()})


@app.route("/api/seguir", methods=["POST"])
def api_seguir():
    init_db()
    uid = session.get("usuario_id")
    if not uid:
        return jsonify({"erro": "Faça login primeiro."}), 401
    dados = request.get_json(silent=True) or {}
    alvo_id = dados.get("alvo_id")
    if not alvo_id or alvo_id == uid:
        return jsonify({"erro": "Alvo inválido."}), 400

    ja = consultar(
        "SELECT 1 FROM seguidores WHERE seguidor_id = ? AND seguido_id = ?",
        (uid, alvo_id),
    )
    if ja:
        consultar(
            "DELETE FROM seguidores WHERE seguidor_id = ? AND seguido_id = ?",
            (uid, alvo_id),
        )
        msg = "Você deixou de seguir o usuário."
    else:
        consultar(
            "INSERT INTO seguidores (seguidor_id, seguido_id) VALUES (?, ?)",
            (uid, alvo_id),
        )
        registrar_notificacao(alvo_id, uid, "seguir")
        msg = "Agora você está seguindo o usuário!"

    return jsonify({"mensagem": msg, "estado": obter_estado_json()})


@app.route("/api/post", methods=["POST"])
def api_post():
    init_db()
    uid = session.get("usuario_id")
    if not uid:
        return jsonify({"erro": "Faça login primeiro."}), 401
    dados = request.get_json(silent=True) or {}
    texto = (dados.get("texto") or "").strip()[:280]
    if not texto:
        return jsonify({"erro": "Texto vazio."}), 400

    executar_id(
        "INSERT INTO posts (autor_id, texto, rts, likes, rt) VALUES (?, ?, 0, 0, '')",
        (uid, texto),
    )
    return jsonify({"mensagem": "Post publicado!", "estado": obter_estado_json()})


@app.route("/api/curtir", methods=["POST"])
def api_curtir():
    init_db()
    uid = session.get("usuario_id")
    if not uid:
        return jsonify({"erro": "Faça login primeiro."}), 401
    dados = request.get_json(silent=True) or {}
    post_id = dados.get("post_id")

    post_rows = consultar("SELECT id, autor_id, texto, COALESCE(likes, 0) AS likes FROM posts WHERE id = ?", (post_id,))
    if not post_rows:
        return jsonify({"erro": "Post não encontrado."}), 404
    post = post_rows[0]

    ja = consultar("SELECT 1 FROM curtidas WHERE usuario_id = ? AND post_id = ?", (uid, post_id))
    if ja:
        consultar("DELETE FROM curtidas WHERE usuario_id = ? AND post_id = ?", (uid, post_id))
        novo_total = max(0, int(post["likes"]) - 1)
        consultar("UPDATE posts SET likes = ? WHERE id = ?", (novo_total, post_id))
        msg = "Curtida removida."
    else:
        consultar("INSERT INTO curtidas (usuario_id, post_id) VALUES (?, ?)", (uid, post_id))
        novo_total = int(post["likes"]) + 1
        consultar("UPDATE posts SET likes = ? WHERE id = ?", (novo_total, post_id))
        registrar_notificacao(post["autor_id"], uid, "curtir", post_id=post_id, texto_preview=post["texto"])
        msg = "Post curtido!"

    return jsonify({"mensagem": msg, "estado": obter_estado_json()})


@app.route("/api/retweet", methods=["POST"])
def api_retweet():
    init_db()
    uid = session.get("usuario_id")
    if not uid:
        return jsonify({"erro": "Faça login primeiro."}), 401
    dados = request.get_json(silent=True) or {}
    post_id = dados.get("post_id")

    orig_rows = consultar(
        """
        SELECT p.*, u.arroba AS autor_arroba
        FROM posts p
        JOIN usuarios u ON u.id = p.autor_id
        WHERE p.id = ?
        """,
        (post_id,),
    )
    if not orig_rows:
        return jsonify({"erro": "Post não encontrado."}), 404

    orig = orig_rows[0]
    consultar("UPDATE posts SET rts = rts + 1 WHERE id = ?", (post_id,))
    executar_id(
        "INSERT INTO posts (autor_id, texto, rts, likes, rt) VALUES (?, ?, 0, 0, ?)",
        (uid, orig["texto"], orig["autor_arroba"]),
    )
    registrar_notificacao(orig["autor_id"], uid, "retweet", post_id=post_id, texto_preview=orig["texto"])
    return jsonify({"mensagem": "Retweet realizado!", "estado": obter_estado_json()})


@app.route("/api/notificacoes/ler", methods=["POST"])
def api_notificacoes_ler():
    init_db()
    uid = session.get("usuario_id")
    if not uid:
        return jsonify({"erro": "Faça login primeiro."}), 401
    consultar("UPDATE notificacoes SET lida = 1 WHERE destinatario_id = ?", (uid,))
    return jsonify({"estado": obter_estado_json()})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)