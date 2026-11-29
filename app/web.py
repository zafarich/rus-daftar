"""Veb-daftar: statik sahifa + JSON API.

Kirish ikki yo'l bilan:
  - Telegram Mini App: sahifa har so'rovda X-Telegram-Init-Data sarlavhasini yuboradi (imzo tekshiriladi);
  - brauzer: botdagi shaxsiy havola (/login?t=...) imzolangan cookie qo'yadi.
"""
import json
import pathlib

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from . import auth, checker, config, db, vocab

STATIC = pathlib.Path(__file__).parent / "static"
COOKIE = "daftar_uid"
LOCKED = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
          "<title>Rus daftari</title><body style='font-family:system-ui;padding:2rem;max-width:32rem'>"
          "<h1>Rus daftari</h1><p>Havola eskirgan yoki noto'g'ri. Telegram botda <b>/daftar</b> "
          "buyrug'ini yuboring.</p>")

# Daftardagi holat (kartochka, mashq va ramka navbati, qaysi savolda to'xtalgani) kv jadvalida turadi:
#   web:<uid>:<topic_id> — shu mavzudagi holat;  web:last:<uid> — oxirgi ochilgan mavzu va bo'lim.
SESSION_MAX = 40_000   # bayt; bitta mavzuning navbatlari bir necha kilobaytdan oshmaydi
TABS = ("rule", "cards", "ex", "drill", "plan")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def _user_id(req: Request) -> int | None:
    init_data = req.headers.get("x-telegram-init-data")
    if init_data:
        u = auth.parse_init_data(init_data)
        if not u:
            return None
        db.ensure_user(u["id"], u.get("first_name"), u.get("username"))
        return u["id"]
    uid = auth.uid_from_token(req.cookies.get(COOKIE, ""))
    if uid:
        db.ensure_user(uid)
    return uid


@app.middleware("http")
async def authenticate(req: Request, call_next):
    if req.url.path.startswith("/api/"):
        uid = _user_id(req)
        if not uid:
            return JSONResponse({"error": "auth"}, 401)
        req.state.uid = uid
    return await call_next(req)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/login")
def login(t: str = ""):
    if not auth.uid_from_token(t):
        return HTMLResponse(LOCKED, 401)
    r = RedirectResponse("/", 303)
    r.set_cookie(COOKIE, t, max_age=180 * 86400, httponly=True,
                 secure=config.COOKIE_SECURE, samesite="lax")
    return r


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/me")
def me(req: Request):
    uid = req.state.uid
    u = db.q1("SELECT id, first_name, username FROM users WHERE id=?", (uid,))
    return {**u, "browser_url": auth.login_url(uid), "last": db.kv_get(f"web:last:{uid}")}


@app.get("/api/topics")
def topics(req: Request):
    return db.list_topics(req.state.uid)


@app.get("/api/topics/{slug}")
def topic(slug: str, req: Request):
    uid = req.state.uid
    t = db.user_topic(uid, slug)
    if not t:
        raise HTTPException(404, "Mavzu topilmadi")
    return {
        "slug": t["slug"], "title": t["title"], "summary": t["summary"],
        "active": bool(t["active"]), "started_on": t["started_on"],
        "plan": db.plan_of(t), "today": db.plan_day(t),
        "items": db.topic_items(uid, t["id"]),
        "session": db.kv_get(f"web:{uid}:{t['id']}", {}),
    }


@app.put("/api/topics/{slug}/session")
async def save_session(slug: str, req: Request):
    """Sahifa har o'zgarishda shu mavzudagi holatini yuboradi; keyingi ochilishda o'sha joydan davom etadi."""
    uid = req.state.uid
    t = db.topic_by_slug(slug)
    if not t:
        raise HTTPException(404, "Mavzu topilmadi")
    raw = await req.body()
    if len(raw) > SESSION_MAX:
        raise HTTPException(413, "Holat juda katta")
    try:
        state = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "JSON emas")
    if not isinstance(state, dict):
        raise HTTPException(400, "Obyekt kutilgan")
    db.kv_set(f"web:{uid}:{t['id']}", state)
    tab = state.get("tab")
    db.kv_set(f"web:last:{uid}", {"slug": t["slug"], "tab": tab if tab in TABS else "rule"})
    return {"ok": True}


class CheckIn(BaseModel):
    item_id: int
    answer: str


@app.post("/api/check")
async def check(body: CheckIn, req: Request):
    it = db.get_item(body.item_id)
    if not it:
        raise HTTPException(404, "Savol topilmadi")
    res = await checker.check(it, body.answer)
    db.review(req.state.uid, it["id"], res["correct"], "web", body.answer)
    return res


class ReviewIn(BaseModel):
    item_id: int
    correct: bool


@app.post("/api/review")
def review(body: ReviewIn, req: Request):
    if not db.get_item(body.item_id):
        raise HTTPException(404, "Savol topilmadi")
    return {"box": db.review(req.state.uid, body.item_id, body.correct, "web-self")}


# ---------- lug'at ----------
class VocabNextIn(BaseModel):
    mode: str = "learn"          # learn — takrorlash va yangi so'zlar; sift — to'plamni saralash
    set: str | None = None


class VocabAnswerIn(BaseModel):
    word_id: int
    facet: str
    answer: str = ""


class NoteIn(BaseModel):
    note: str = ""


class MyWordIn(BaseModel):
    ru: str
    uz: str


def _vset(slug: str, uid: int):
    s = vocab.set_for(uid, slug)
    if not s:
        raise HTTPException(404, "To'plam topilmadi")
    return s


@app.get("/api/vocab")
def vocab_home(req: Request):
    return vocab.overview(req.state.uid)


@app.get("/api/vocab/sets/{slug}")
def vocab_set(slug: str, req: Request):
    return vocab.set_detail(req.state.uid, _vset(slug, req.state.uid))


@app.post("/api/vocab/next")
def vocab_next(body: VocabNextIn, req: Request):
    """Navbatdagi qadam: {question}, {intro} (yangi so'z kartochkasi) yoki {done}."""
    uid = req.state.uid
    step = vocab.sift_next(uid, _vset(body.set or "", uid)) if body.mode == "sift" else vocab.learn_next(uid)
    return step or {"done": True, "overview": vocab.overview(uid)}


@app.post("/api/vocab/answer")
def vocab_answer(body: VocabAnswerIn, req: Request):
    try:
        return vocab.answer(req.state.uid, body.word_id, body.facet, body.answer)
    except db.TopicError as e:
        raise HTTPException(404, str(e))


@app.put("/api/vocab/words/{word_id}/note")
def vocab_note(word_id: int, body: NoteIn, req: Request):
    if not vocab.word_for(req.state.uid, word_id):
        raise HTTPException(404, "So'z topilmadi")
    vocab.set_note(req.state.uid, word_id, body.note)
    return {"ok": True}


@app.post("/api/vocab/my")
def vocab_add(body: MyWordIn, req: Request):
    """Foydalanuvchining o'z so'zi: «Mening so'zlarim»ga qo'shiladi va darhol o'rganishga kiradi."""
    try:
        return vocab.add_my_word(req.state.uid, body.ru, body.uz)
    except db.TopicError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/vocab/words/{word_id}")
def vocab_delete(word_id: int, req: Request):
    if not vocab.delete_my_word(req.state.uid, word_id):
        raise HTTPException(404, "Faqat o'zingiz qo'shgan so'zni o'chirish mumkin")
    return {"ok": True}


class ActIn(BaseModel):
    restart: bool = False


@app.post("/api/topics/{slug}/activate")
def activate(slug: str, body: ActIn, req: Request):
    try:
        db.activate_topic(req.state.uid, slug, restart=body.restart)
    except db.TopicError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}
