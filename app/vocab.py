"""Lug'at: so'zlar, ularning qirralari, saralash va oraliq bilan takrorlash.

So'z bitta narsa emas, bir nechta «qirra»dan (facet) iborat:
  know — ruschasini ko'rib tushunish (tarjimani tanlash)
  say  — o'zbekchasidan ruschasini o'zi yozish
  use  — misol gapdagi bo'sh joyga to'g'ri shaklni qo'yish
  g, conj, pair, past, gov, pl, gpl, gen, comp — oldindan aytib bo'lmaydigan shakllar (so'zning «pasporti»)

Har bir (foydalanuvchi, so'z, qirra) uchun vprog jadvalida bitta satr turadi:
  satr yo'q   — qirra hali saralanmagan;
  box = -1    — navbatda: bilmasligi aniqlangan, o'rganish hali boshlanmagan;
  box = 0…6   — Leitner qutisi, db.INTERVALS bo'yicha qaytadi.
Saralashda to'g'ri javob berilgan qirra birdan uzoq qutiga (FAR) tushadi: bir marta to'g'ri javob
tasodif bo'lishi mumkin, shuning uchun u keyinroq yana bir marta so'raladi.
"""
import hashlib
import json
import random
import re

from . import checker, config, db

ACUTE = "́"   # urg'u belgisi; fayllarda urg'uli unlidan keyin «'» yoziladi
FORMS = ("g", "conj", "pair", "past", "gov", "pl", "gpl", "gen", "comp")
QUEUED, KNOWN, FAR = -1, 3, 5
TOP = len(db.INTERVALS) - 1
GENDER = {"m": "мой", "f": "моя", "n": "моё"}
PRONOUNS = {"я", "ты", "он", "она"}
FACET_UZ = {"g": "jinsi", "conj": "tuslanishi", "pair": "tugallangan jufti", "past": "o'tgan zamoni",
            "gov": "boshqaruvi", "pl": "ko'pligi", "gpl": "«много»dan keyingi shakli",
            "gen": "o'zak o'zgarishi", "comp": "qiyosiy shakli"}
MY_TITLE = "Mening so'zlarim"
MY_LIMIT = 3000                  # bitta foydalanuvchi qo'sha oladigan so'zlar soni
CYR, LAT = re.compile(r"[А-Яа-яЁё]"), re.compile(r"[A-Za-z]")
PAIR_SEP = re.compile(r"\s+[-–]\s+|\s*[—=]\s*")   # «слово - tarjima», «слово — tarjima», «слово = tarjima»
RU_PHRASE = re.compile(r"[А-Яа-яЁё][А-Яа-яЁё'\u0301 -]{0,48}")
STATUS_UZ = {"new": "saralanmagan", "none": "bilmayman", "know": "taniyman", "say": "ayta olaman", "full": "to'liq"}


def stress(s: str) -> str:
    return s.replace("'", ACUTE)


def plain(s: str) -> str:
    return (s or "").replace(ACUTE, "")


def _n(s: str) -> str:
    return checker.norm(plain(s))


def _two(s: str) -> list[str]:
    return [p.strip() for p in s.split(",")]


def _gov(s: str) -> tuple[str, str]:
    sent, _, a = s.partition("=")
    return sent.strip(), a.strip()


# ---------- import ----------
def _prepare(w: dict) -> dict:
    """Fayldagi so'zni tekshiradi va saqlanadigan ko'rinishga keltiradi («'» -> urg'u belgisi)."""
    ru, uz = (w.get("ru") or "").strip(), (w.get("uz") or "").strip()
    if not ru or not uz:
        raise db.TopicError(f"So'zda ru yoki uz yo'q: {w}")
    d = {k: v for k, v in w.items() if k not in ("ru", "uz") and v not in (None, "", [])}
    for k in ("conj", "pair", "past", "pl", "gpl", "gen", "comp", "gov"):
        if k in d:
            d[k] = stress(str(d[k]).strip())
    if "alt" in d:
        d["alt"] = [stress(a.strip()) for a in d["alt"]]
    for k in ("conj", "past"):
        if k in d and len(_two(d[k])) != 2:
            raise db.TopicError(f"{ru}: {k} ikki shakldan iborat bo'lsin (vergul bilan)")
    if "gov" in d and ("___" not in d["gov"] or not _gov(d["gov"])[1]):
        raise db.TopicError(f"{ru}: gov «Gap ___. (so'z) = javob» ko'rinishida bo'lsin")
    if "g" in d and d["g"] not in GENDER:
        raise db.TopicError(f"{ru}: g faqat m, f yoki n")
    if "ex" in d and "|" not in d["ex"]:
        raise db.TopicError(f"{ru}: ex «ruscha | o'zbekcha» ko'rinishida bo'lsin")
    return {"ru": stress(ru), "uz": uz, "data": d}


def _key(ru: str) -> str:
    return hashlib.sha1(_n(ru).encode()).hexdigest()[:16]


def check_set(data: dict) -> list[dict]:
    slug = data.get("slug")
    if not slug or not re.fullmatch(r"[a-z0-9_-]+", slug):
        raise db.TopicError("slug faqat kichik lotin harf, raqam, - va _ dan iborat bo'lsin")
    if not data.get("title"):
        raise db.TopicError("title yo'q")
    words = [_prepare(w) for w in data.get("words", [])]
    if not words:
        raise db.TopicError("words bo'sh")
    keys = [_key(w["ru"]) for w in words]
    dups = sorted({plain(w["ru"]) for w, k in zip(words, keys) if keys.count(k) > 1})
    if dups:
        raise db.TopicError(f"Takroriy so'zlar: {dups[:8]}")
    return words


def import_set(data: dict) -> dict:
    words = check_set(data)
    old = set_by_slug(data["slug"])
    if old and old["owner_id"] is not None:
        raise db.TopicError("Bu slug foydalanuvchining shaxsiy to'plamiga tegishli")
    with db._lock:
        c = db.conn()
        try:
            c.execute("INSERT INTO vsets(slug,title,sort) VALUES(?,?,?) ON CONFLICT(slug) DO UPDATE SET "
                      "title=excluded.title, sort=excluded.sort",
                      (data["slug"], data["title"], int(data.get("sort", 0))))
            sid = c.execute("SELECT id FROM vsets WHERE slug=?", (data["slug"],)).fetchone()[0]
            keys = []
            for pos, w in enumerate(words):
                k = _key(w["ru"])
                keys.append(k)
                c.execute("INSERT INTO vwords(set_id,key,ru,uz,data_json,pos) VALUES(?,?,?,?,?,?) "
                          "ON CONFLICT(set_id,key) DO UPDATE SET ru=excluded.ru, uz=excluded.uz, "
                          "data_json=excluded.data_json, pos=excluded.pos",
                          (sid, k, w["ru"], w["uz"], json.dumps(w["data"], ensure_ascii=False), pos))
            ph = ",".join("?" * len(keys))
            removed = c.execute(f"DELETE FROM vwords WHERE set_id=? AND key NOT IN ({ph})", (sid, *keys)).rowcount
            c.commit()
        except Exception:
            c.rollback()
            raise
    return {"slug": data["slug"], "words": len(words), "removed": removed}


# ---------- o'qish ----------
def _word(r):
    if not r:
        return None
    r = dict(r)
    r["data"] = json.loads(r.pop("data_json") or "{}")
    return r


def get_word(word_id: int):
    return _word(db.q1("SELECT * FROM vwords WHERE id=?", (word_id,)))


def set_by_slug(slug: str):
    return db.q1("SELECT * FROM vsets WHERE slug=?", (slug,))


def set_for(uid: int, slug: str):
    """To'plam, agar u umumiy yoki shu foydalanuvchiniki bo'lsa."""
    s = set_by_slug(slug)
    return s if s and s["owner_id"] in (None, uid) else None


def word_for(uid: int, word_id: int):
    """So'z, agar u umumiy to'plamda yoki shu foydalanuvchining shaxsiy to'plamida bo'lsa."""
    return _word(db.q1("SELECT w.* FROM vwords w JOIN vsets s ON s.id=w.set_id "
                       "WHERE w.id=? AND (s.owner_id IS NULL OR s.owner_id=?)", (word_id, uid)))


def set_words(set_id: int) -> list[dict]:
    return [_word(r) for r in db.q("SELECT * FROM vwords WHERE set_id=? ORDER BY pos, id", (set_id,))]


def forms_of(w) -> list[str]:
    return [f for f in FORMS if w["data"].get(f)]


def _example(w) -> dict:
    """«Я [пишу] письмо. | Men xat yozyapman.» -> gap, tarjima, belgilangan shakl va bo'sh joyli gap."""
    ru, _, uz = (w["data"].get("ex") or "").partition("|")
    m = re.search(r"\[(.+?)\]", ru)
    return {"ru": re.sub(r"[\[\]]", "", ru).strip(), "uz": uz.strip(),
            "form": m.group(1) if m else None, "gap": re.sub(r"\[.+?\]", "___", ru).strip()}


def facets_of(w) -> list[str]:
    return ["know", "say", *forms_of(w), *(["use"] if _example(w)["form"] else [])]


def shown(w, f: str) -> str:
    """Shaklning ko'rsatiladigan ko'rinishi: «я пишу́, ты пи́шешь», «мно́го друзе́й»."""
    d, ru = w["data"], w["ru"]
    if f == "g":
        return f"{GENDER[d['g']]} {ru}"
    if f == "conj":
        a, b = _two(d["conj"])
        return f"я {a}, ты {b}"
    if f == "past":
        a, b = _two(d["past"])
        return f"он {a}, она {b}"
    if f == "gov":
        sent, a = _gov(d["gov"])
        return re.sub(r"\s*\(.+?\)", "", sent.replace("___", a))
    if f == "gpl":
        return f"много {d['gpl']}"
    if f == "gen":
        return f"нет {d['gen']}"
    return d[f]


def _options(w) -> list[str]:
    pool = [x for x in set_words(w["set_id"]) if x["id"] != w["id"] and x["uz"] != w["uz"]]
    same = [x for x in pool if x["data"].get("p") == w["data"].get("p")]
    pick = random.sample(same, 3) if len(same) >= 3 else random.sample(pool, min(3, len(pool)))
    opts = [w["uz"], *(x["uz"] for x in pick)]
    if len(opts) < 4:   # kichik (shaxsiy) to'plam: yetishmagan variantlar umumiy lug'atdan olinadi
        for r in db.q("SELECT w.uz FROM vwords w JOIN vsets s ON s.id=w.set_id "
                      "WHERE s.owner_id IS NULL ORDER BY RANDOM() LIMIT 12"):
            if r["uz"] not in opts and len(opts) < 4:
                opts.append(r["uz"])
    random.shuffle(opts)
    return opts


def question(w, f: str) -> dict:
    """Bitta qirra bo'yicha savol. answers — qabul qilinadigan javoblar, expected — ko'rsatiladigan to'g'ri javob."""
    d, ru, uz = w["data"], w["ru"], w["uz"]
    q = {"word_id": w["id"], "facet": f, "kind": "type", "sub": uz, "options": None}
    if f == "know":
        q.update(kind="choice", label="Tarjimasini tanlang", prompt=ru, sub=None, options=_options(w),
                 answers=[uz], expected=f"{ru} — {uz}", speak=ru)
    elif f == "say":
        q.update(label="Ruschasini yozing", prompt=uz, sub=d.get("hint"),
                 answers=[ru, *d.get("alt", []), *([d["pair"]] if d.get("pair") else [])], expected=ru, speak=ru)
    elif f == "use":
        ex = _example(w)
        q.update(label="Bo'sh joyni to'ldiring", prompt=ex["gap"], sub=f"{ex['uz']} ({plain(ru)})",
                 answers=[ex["form"]], expected=ex["ru"], speak=ex["ru"], full=ex["ru"])
    elif f == "g":
        q.update(kind="choice", label="Qaysi biri to'g'ri: мой, моя yoki моё?", prompt=ru,
                 options=list(GENDER.values()), answers=[GENDER[d["g"]], shown(w, f)])
    elif f == "gov":
        sent, a = _gov(d["gov"])
        q.update(label="Qavsdagi so'zni to'g'ri shaklda yozing", prompt=plain(sent), answers=[a], full=shown(w, f))
    else:
        label, prompt = {
            "conj": ("Tuslang: я …, ты …", ru),
            "past": ("O'tgan zamon: он …, она …", ru),
            "pair": ("Tugallangan juftini yozing", ru),
            "pl": ("Ko'pligini yozing", ru),
            "gpl": ("«много»dan keyin qanday bo'ladi?", f"много … ({ru})"),
            "gen": ("«нет»dan keyin qanday bo'ladi?", f"нет … ({ru})"),
            "comp": ("Qiyosiy shaklini yozing (…roq)", ru),
        }[f]
        q.update(label=label, prompt=prompt, answers=[d[f]])
    if "expected" not in q:
        q.update(expected=shown(w, f), speak=shown(w, f))
    return q


def public(q: dict) -> dict:
    """Mijozga yuboriladigan qism: javoblar chiqarilmaydi."""
    return {k: q[k] for k in ("word_id", "facet", "kind", "label", "prompt", "sub", "options")}


def check(q: dict, text: str) -> bool:
    a, f = _n(text), q["facet"]
    if not a:
        return False
    if f in ("conj", "past"):   # «я пишу, ты пишешь» ham, «пишу пишешь» ham to'g'ri
        a = " ".join(t for t in a.split() if t not in PRONOUNS)
    if f == "gpl" and a.startswith("много "):
        a = a[6:]
    if f == "gen" and a.startswith("нет "):
        a = a[4:]
    good = {_n(ans) for ans in q["answers"]} | {_n(alt) for ans in q["answers"] for alt in ans.split("/")}
    if q.get("full"):           # butun gapni yozsa ham qabul qilinadi
        good.add(_n(q["full"]))
    return a in good


# ---------- natijalar ----------
def _prog(uid: int, set_id: int | None = None) -> dict[int, dict[str, dict]]:
    sql = "SELECT p.* FROM vprog p"
    args: list = [uid]
    if set_id is not None:
        sql += " JOIN vwords w ON w.id=p.word_id AND w.set_id=?"
        args.insert(0, set_id)
    out: dict[int, dict[str, dict]] = {}
    for r in db.q(sql + " WHERE p.user_id=?", tuple(args)):
        out.setdefault(r["word_id"], {})[r["facet"]] = r
    return out


def _put(uid, word_id, facet, box, due=None, started=None, ok=None, at=None):
    db.x("INSERT INTO vprog(user_id,word_id,facet,box,due_at,started_on,correct,wrong,last_at) "
         "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id,word_id,facet) DO UPDATE SET box=excluded.box, "
         "due_at=excluded.due_at, started_on=COALESCE(vprog.started_on, excluded.started_on), "
         "correct=vprog.correct+excluded.correct, wrong=vprog.wrong+excluded.wrong, "
         "last_at=COALESCE(excluded.last_at, vprog.last_at)",
         (uid, word_id, facet, box, due, started, int(ok is True), int(ok is False), db.iso(at) if at else None))


def status(w, p: dict) -> tuple[str, list[str]]:
    """So'zning holati va yetishmayotgan shakllari. p — shu so'zning qirra -> satr lug'ati."""
    if not p:
        return "new", []

    def known(f):
        return f in p and p[f]["box"] >= KNOWN

    if known("say"):
        missing = [f for f in forms_of(w) if not known(f)]
        return ("say" if missing else "full"), missing
    return ("know" if known("know") else "none"), []


def _sift_facet(w, p: dict):
    """Saralashda shu so'z bo'yicha navbatdagi qirra; so'z saralab bo'lingan bo'lsa None."""
    say = p.get("say")
    if not say:
        return "say"
    if say["started_on"]:            # o'rganish boshlangan: qolgan shakllar o'sha yerda navbatga tushadi
        return None
    if say["box"] == QUEUED:         # yoza olmadi: taniydimi?
        return None if "know" in p else "know"
    return next((f for f in forms_of(w) if f not in p), None)


def card(uid: int, w, p: dict | None = None) -> dict:
    """So'z kartochkasi: tarjima, misol, shakllar, foydalanuvchining izohi."""
    if p is None:
        p = _prog(uid).get(w["id"], {})
    ex = _example(w)
    st, missing = status(w, p)
    note = db.q1("SELECT note FROM vnotes WHERE user_id=? AND word_id=?", (uid, w["id"]))
    return {"id": w["id"], "ru": w["ru"], "uz": w["uz"], "status": st,
            "ex": {"ru": ex["ru"], "uz": ex["uz"]} if ex["ru"] else None,
            "forms": [{"k": f, "label": FACET_UZ[f], "text": shown(w, f),
                       "known": f in p and p[f]["box"] >= KNOWN} for f in forms_of(w)],
            "missing": [FACET_UZ[f] for f in missing],
            "hard": sum(r["wrong"] for r in p.values()) >= 4,
            "note": note["note"] if note else "", "tip": w["data"].get("note")}


def set_note(uid: int, word_id: int, note: str):
    note = (note or "").strip()[:500]
    if note:
        db.x("INSERT INTO vnotes(user_id,word_id,note) VALUES(?,?,?) ON CONFLICT(user_id,word_id) "
             "DO UPDATE SET note=excluded.note", (uid, word_id, note))
    else:
        db.x("DELETE FROM vnotes WHERE user_id=? AND word_id=?", (uid, word_id))


# ---------- saralash ----------
def sift_next(uid: int, vset) -> dict | None:
    words, prog = set_words(vset["id"]), _prog(uid, vset["id"])
    left = [(w, f) for w in words if (f := _sift_facet(w, prog.get(w["id"], {})))]
    if not left:
        return None
    w, f = left[0]
    return {"question": public(question(w, f)), "pos": len(words) - len(left) + 1, "total": len(words)}


# ---------- o'rganish va takrorlash ----------
def _count_started(uid: int, day: str, base: bool) -> int:
    cond = "facet='say'" if base else "facet NOT IN ('say','know','use')"
    return db.q1(f"SELECT COUNT(*) n FROM vprog WHERE user_id=? AND started_on=? AND {cond}", (uid, day))["n"]


def due_count(uid: int) -> int:
    """Hozir so'rash mumkin bo'lgan savollar soni. Hali tanilmagan so'zning «yozing» savoli sanalmaydi:
    u «tarjimasini tanlang» savolidan keyin ochiladi (learn_next ham shunday qiladi)."""
    return db.q1("SELECT COUNT(*) n FROM vprog p WHERE p.user_id=? AND p.box>=0 AND p.due_at<=? "
                 "AND NOT (p.facet='say' AND EXISTS(SELECT 1 FROM vprog k WHERE k.user_id=p.user_id "
                 "AND k.word_id=p.word_id AND k.facet='know' AND k.box=0))",
                 (uid, db.iso(db.now())))["n"]


def learn_next(uid: int, activate: bool = True) -> dict | None:
    """Navbatdagi savol: avval vaqti kelganlar, keyin (kunlik me'yor ichida) yangi so'z yoki yangi shakl."""
    t = db.now()
    rows = db.q("SELECT word_id, facet FROM vprog WHERE user_id=? AND box>=0 AND due_at<=? "
                "ORDER BY box, due_at LIMIT 60", (uid, db.iso(t)))
    unseen = {r["word_id"] for r in db.q(
        "SELECT word_id FROM vprog WHERE user_id=? AND facet='know' AND box=0", (uid,))}
    for r in rows:
        if r["facet"] == "say" and r["word_id"] in unseen:
            continue                 # avval tanisin, keyin o'zi yozadi
        w = get_word(r["word_id"])
        if w and r["facet"] in facets_of(w):
            return {"question": public(question(w, r["facet"]))}
    if not activate:
        return None
    day = db.today().isoformat()
    order = "t.sort, t.id, w.pos, w.id"
    if _count_started(uid, day, base=True) < config.VOCAB_NEW:
        r = db.q1("SELECT s.word_id FROM vprog s JOIN vwords w ON w.id=s.word_id JOIN vsets t ON t.id=w.set_id "
                  "LEFT JOIN vprog k ON k.user_id=s.user_id AND k.word_id=s.word_id AND k.facet='know' "
                  "WHERE s.user_id=? AND s.facet='say' AND s.box=? "
                  f"ORDER BY (COALESCE(k.box,-1)>=?) DESC, {order} LIMIT 1", (uid, QUEUED, KNOWN))
        if r:                        # «taniyman» so'zlar birinchi keladi
            w = get_word(r["word_id"])
            _start(uid, w, t)
            return {"intro": card(uid, w)}
    if _count_started(uid, day, base=False) < config.VOCAB_FORMS:
        r = db.q1("SELECT p.word_id, p.facet FROM vprog p JOIN vprog s ON s.user_id=p.user_id "
                  "AND s.word_id=p.word_id AND s.facet='say' AND s.box>=? "
                  "JOIN vwords w ON w.id=p.word_id JOIN vsets t ON t.id=w.set_id "
                  "WHERE p.user_id=? AND p.box=? AND p.facet NOT IN ('say','know') "
                  f"ORDER BY {order} LIMIT 1", (KNOWN, uid, QUEUED))
        if r:
            w = get_word(r["word_id"])
            if r["facet"] in facets_of(w):
                _put(uid, w["id"], r["facet"], 0, db.iso(t), day)
                return {"question": public(question(w, r["facet"]))}
            db.x("DELETE FROM vprog WHERE user_id=? AND word_id=? AND facet=?", (uid, w["id"], r["facet"]))
            return learn_next(uid, activate)
    return None


def _start(uid: int, w, t):
    """So'zni o'rganishga kiritadi: avval «tanish» (agar hali tanimasa), keyin «yozish» so'raladi."""
    now, day = db.iso(t), db.today().isoformat()
    _put(uid, w["id"], "say", 0, now, day)
    know = db.q1("SELECT box FROM vprog WHERE user_id=? AND word_id=? AND facet='know'", (uid, w["id"]))
    if not know or know["box"] < KNOWN:
        _put(uid, w["id"], "know", 0, now, day)


def answer(uid: int, word_id: int, facet: str, text: str) -> dict:
    w = word_for(uid, word_id)
    if not w or facet not in facets_of(w):
        raise db.TopicError("Savol topilmadi")
    q = question(w, facet)
    ok = check(q, text)
    row = db.q1("SELECT box FROM vprog WHERE user_id=? AND word_id=? AND facet=?", (uid, word_id, facet))
    t = db.now()
    sift = row is None
    if sift:    # saralash: bilgani uzoq qutiga, bilmagani navbatga
        _put(uid, word_id, facet, FAR if ok else QUEUED, db.iso(t + db.INTERVALS[FAR]) if ok else None, None, ok, t)
    else:
        box = min(max(row["box"], 0) + 1, TOP) if ok else 0
        _put(uid, word_id, facet, box, db.iso(t + db.INTERVALS[box]), None, ok, t)
        if facet == "say" and ok:
            _after_say(uid, w, box, t)
    # Saralashda yoza olmagan so'zning javobi ochilmaydi: keyingi savol «taniysizmi?» bo'ladi
    hide = sift and facet == "say" and not ok
    res = {"correct": ok, "sift": sift, "hide": hide, "facet": facet}
    if not hide:
        res.update(expected=q["expected"], speak=plain(q["speak"]), word=card(uid, w))
    return res


def _after_say(uid: int, w, box: int, t):
    """So'zni o'zi yoza boshlagach, qolgan qirralari navbatga qo'shiladi."""
    have = _prog(uid).get(w["id"], {})
    if box >= KNOWN:
        for f in forms_of(w):
            if f not in have:
                _put(uid, w["id"], f, QUEUED)
    if box >= 2 and "use" in facets_of(w) and "use" not in have:
        _put(uid, w["id"], "use", 0, db.iso(t + db.INTERVALS[1]))


# ---------- ko'rinishlar ----------
def overview(uid: int) -> dict:
    prog = _prog(uid)
    sets = []
    total = dict.fromkeys(STATUS_UZ, 0)
    for s in db.q("SELECT * FROM vsets WHERE owner_id IS NULL OR owner_id=? ORDER BY sort, id", (uid,)):
        counts, to_sift = dict.fromkeys(STATUS_UZ, 0), 0
        words = set_words(s["id"])
        for w in words:
            p = prog.get(w["id"], {})
            counts[status(w, p)[0]] += 1
            to_sift += _sift_facet(w, p) is not None
        for k, v in counts.items():
            total[k] += v
        sets.append({"slug": s["slug"], "title": s["title"], "n": len(words), "counts": counts,
                     "to_sift": to_sift, "mine": s["owner_id"] is not None})
    now = db.iso(db.now())
    nxt = db.q1("SELECT MIN(due_at) d FROM vprog WHERE user_id=? AND box>=0 AND due_at>?", (uid, now))
    day = db.today().isoformat()
    queued = db.q1("SELECT COUNT(*) n FROM vprog WHERE user_id=? AND facet='say' AND box=?", (uid, QUEUED))["n"]
    return {"sets": sets, "total": total, "due": due_count(uid), "next_due": nxt["d"] if nxt else None,
            "new_today": _count_started(uid, day, base=True), "new_limit": config.VOCAB_NEW, "queued": queued}


def set_detail(uid: int, vset) -> dict:
    prog = _prog(uid, vset["id"])
    words = set_words(vset["id"])
    cards = [card(uid, w, prog.get(w["id"], {})) for w in words]
    return {"slug": vset["slug"], "title": vset["title"], "words": cards, "mine": vset["owner_id"] is not None,
            "to_sift": sum(_sift_facet(w, prog.get(w["id"], {})) is not None for w in words)}


# ---------- foydalanuvchining o'z so'zlari ----------
def parse_pair(text: str):
    """«кошелёк - hamyon» yoki «hamyon — кошелёк» -> (ruscha, o'zbekcha). Boshqa matn uchun None."""
    text = (text or "").strip()
    if not text or "\n" in text or len(text) > 170:
        return None
    parts = PAIR_SEP.split(text, maxsplit=1)
    if len(parts) != 2:
        return None
    a, b = (p.strip(" .!?") for p in parts)
    if not a or not b:
        return None
    ru_a, ru_b = bool(CYR.search(a)) and not LAT.search(a), bool(CYR.search(b)) and not LAT.search(b)
    uz_a, uz_b = bool(LAT.search(a)) and not CYR.search(a), bool(LAT.search(b)) and not CYR.search(b)
    if ru_a and uz_b:
        return a, b
    if ru_b and uz_a:
        return b, a
    return None


def is_ru_phrase(text: str) -> bool:
    """Faqat kirill harflaridan iborat qisqa so'z yoki ibora (tarjimasi keyin so'raladi)."""
    t = (text or "").strip()
    return bool(RU_PHRASE.fullmatch(t)) and len(t.split()) <= 4


def my_set(uid: int, create: bool = False):
    s = db.q1("SELECT * FROM vsets WHERE owner_id=?", (uid,))
    if not s and create:
        db.x("INSERT INTO vsets(slug,title,sort,owner_id) VALUES(?,?,0,?)", (f"my-{uid}", MY_TITLE, uid))
        s = db.q1("SELECT * FROM vsets WHERE owner_id=?", (uid,))
    return s


def add_my_word(uid: int, ru: str, uz: str) -> dict:
    """Foydalanuvchi yuborgan so'zni lug'atiga qo'shadi va darhol o'rganishga kiritadi.

    status: added — yangi so'z; updated — o'z so'zining tarjimasi yangilandi;
            activated — so'z umumiy lug'atda bor edi, o'rganishga kiritildi;
            exists — umumiy lug'atda bor va allaqachon o'rganilmoqda yoki bilinadi."""
    ru = re.sub(r"\s+", " ", (ru or "").strip())
    uz = re.sub(r"\s+", " ", (uz or "").strip())
    if not ru or len(ru) > 60 or not CYR.search(ru) or LAT.search(ru):
        raise db.TopicError("Ruscha so'zni kirill harflarida yozing (60 belgigacha).")
    if not uz or len(uz) > 100:
        raise db.TopicError("Tarjimasini yozing (100 belgigacha).")
    ru = stress(ru)
    key, t = _key(ru), db.now()
    g = db.q1("SELECT w.*, s.title AS set_title FROM vwords w JOIN vsets s ON s.id=w.set_id "
              "WHERE w.key=? AND s.owner_id IS NULL ORDER BY s.sort, s.id LIMIT 1", (key,))
    if g:
        title = g.pop("set_title")
        w = _word(g)
        say = db.q1("SELECT box FROM vprog WHERE user_id=? AND word_id=? AND facet='say'", (uid, w["id"]))
        fresh = say is None or say["box"] == QUEUED
        if fresh:
            _start(uid, w, t)
        return {"status": "activated" if fresh else "exists", "ru": w["ru"], "uz": w["uz"], "set": title}
    s = my_set(uid, create=True)
    old = db.q1("SELECT id FROM vwords WHERE set_id=? AND key=?", (s["id"], key))
    if old:
        db.x("UPDATE vwords SET ru=?, uz=? WHERE id=?", (ru, uz, old["id"]))
        return {"status": "updated", "ru": ru, "uz": uz, "set": s["title"]}
    n = db.q1("SELECT COUNT(*) n, COALESCE(MAX(pos), -1) m FROM vwords WHERE set_id=?", (s["id"],))
    if n["n"] >= MY_LIMIT:
        raise db.TopicError(f"Shaxsiy lug'at to'ldi ({MY_LIMIT} ta so'z).")
    cur = db.x("INSERT INTO vwords(set_id,key,ru,uz,data_json,pos) VALUES(?,?,?,?,'{}',?)",
               (s["id"], key, ru, uz, n["m"] + 1))
    _start(uid, get_word(cur.lastrowid), t)
    return {"status": "added", "ru": ru, "uz": uz, "set": s["title"]}


def delete_my_word(uid: int, word_id: int) -> bool:
    """Faqat o'zi qo'shgan so'zni o'chiradi (natijalari va izohi bilan birga)."""
    s = my_set(uid)
    return bool(s) and db.x("DELETE FROM vwords WHERE id=? AND set_id=?", (word_id, s["id"])).rowcount > 0
