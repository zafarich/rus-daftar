"""Mavzularni boshqarish.

  python manage.py import topics/01_predlozhny.json [--activate]
  python manage.py import vocab/01_odamlar.json   # lug'at to'plami ("words" bor fayl)
  python manage.py check  topics/02_xxx.json      # faqat tekshirish, bazaga yozmaydi
  python manage.py list                           # * — yangi foydalanuvchilar uchun standart mavzu
  python manage.py activate <slug>                # standart mavzuni almashtirish
  python manage.py users                          # foydalanuvchilar soni

--activate va activate faqat YANGI foydalanuvchilarga ta'sir qiladi. Har kim o'z mavzusini
botda (/topic slug) yoki daftarda o'zi tanlaydi.
"""
import json
import sys

from app import db, vocab


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd, args = argv[1], argv[2:]
    try:
        if cmd == "import":
            data = load(args[0])
            if "words" in data:      # lug'at to'plami
                r = vocab.import_set(data)
                print(f"✔ lug'at {r['slug']}: {r['words']} ta so'z yozildi, {r['removed']} ta eskisi o'chirildi")
            else:
                r = db.import_topic(data, activate="--activate" in args)
                print(f"✔ {r['slug']}: {r['items']} ta savol yozildi, {r['removed']} ta eskisi o'chirildi")
        elif cmd == "check":
            data = load(args[0])
            if "words" in data:
                words = vocab.check_set(data)
                forms = sum(len(vocab.forms_of(w)) for w in words)
                print(f"✔ Lug'at fayli to'g'ri: {len(words)} ta so'z, {forms} ta qo'shimcha shakl")
            else:
                kinds = {}
                for it in db._items_from(data):
                    kinds[it["kind"]] = kinds.get(it["kind"], 0) + 1
                print("✔ Fayl to'g'ri:", ", ".join(f"{k}={v}" for k, v in kinds.items()))
        elif cmd == "list":
            for t in db.list_topics():
                print(f"{'*' if t['active'] else ' '} {t['slug']:<24} {t['n_items']:>4} savol  {t['title']}")
            for s in db.q("SELECT s.slug, s.title, COUNT(w.id) n FROM vsets s LEFT JOIN vwords w "
                          "ON w.set_id=s.id WHERE s.owner_id IS NULL GROUP BY s.id ORDER BY s.sort, s.id"):
                print(f"  lug'at/{s['slug']:<17} {s['n']:>4} so'z   {s['title']}")
            mine = db.q1("SELECT COUNT(DISTINCT s.owner_id) u, COUNT(w.id) n FROM vsets s JOIN vwords w "
                         "ON w.set_id=s.id WHERE s.owner_id IS NOT NULL")
            if mine["n"]:
                print(f"  foydalanuvchilar o'zi qo'shgan: {mine['n']} ta so'z ({mine['u']} kishi)")
        elif cmd == "activate":
            t = db.set_default_topic(args[0])
            print(f"✔ Yangi foydalanuvchilar uchun standart mavzu: {t['title']}")
        elif cmd == "users":
            c = db.user_count()
            print(f"Jami: {c['total']}, avtomatik xabar oladi: {c['auto']}, botni bloklagan: {c['blocked']}")
        else:
            print(__doc__)
            return 1
    except (db.TopicError, FileNotFoundError, json.JSONDecodeError, KeyError, IndexError) as e:
        print("✘", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
