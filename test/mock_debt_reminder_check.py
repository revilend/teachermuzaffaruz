"""Bajarilmagan vazifalar eslatmasi (har kuni 08:00) — mustaqil tekshiruv.

bot_check.py botning eski menyu API'siga bog'lanib qolgani uchun bu tekshiruv
alohida faylda: faqat mock_debt_reminder_tick() ni fake Supabase/bot bilan yuradi.

Run:  /tmp/botvenv/bin/python test/mock_debt_reminder_check.py
"""

import asyncio
import glob
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _sp in glob.glob(os.path.join(ROOT, ".venv", "lib", "python*", "site-packages")):
    sys.path.insert(0, _sp)

os.environ.setdefault("PORT", "10998")

import bot as B  # noqa: E402

ROWS = {}
failed = 0
passed = 0


def check(cond, msg):
    global failed, passed
    if cond:
        passed += 1
        print("ok   - " + msg)
    else:
        failed += 1
        print("FAIL - " + msg)


class R:
    def __init__(self, data):
        self.data = data
        self.error = None


class Q:
    def __init__(self, table, payload=None, op="select"):
        self.table, self.payload, self.op = table, payload, op
        self.filters = []

    def select(self, *a, **k):
        return self

    def eq(self, col, val):
        self.filters.append(("eq", col, val))
        return self

    def in_(self, col, vals):
        self.filters.append(("in", col, list(vals)))
        return self

    def order(self, *a, **k):
        return self

    def limit(self, *a, **k):
        return self

    def execute(self):
        rows = ROWS.setdefault(self.table, [])
        if self.op == "select":
            out = []
            for r in rows:
                keep = True
                for op, col, val in self.filters:
                    if op == "eq" and r.get(col) != val:
                        keep = False
                    if op == "in" and r.get(col) not in val:
                        keep = False
                if keep:
                    out.append(dict(r))
            return R(out)
        if self.op == "upsert":
            key = self.payload.get("key")
            for r in rows:
                if r.get("key") == key:
                    r.update(self.payload)
                    break
            else:
                rows.append(dict(self.payload))
            return R([self.payload])
        return R([])


class Table:
    def __init__(self, name):
        self.name = name

    def select(self, *a, **k):
        return Q(self.name)

    def upsert(self, payload, **k):
        return Q(self.name, payload, "upsert")


class Supa:
    def table(self, name):
        return Table(name)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text=None, parse_mode=None, disable_notification=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": None,
                          "disable_notification": disable_notification})


def reset_rows():
    ROWS.clear()
    ROWS.update({
        "groups": [
            {"id": 1, "name": "IELTS", "group_type": "tutoring"},
            {"id": 2, "name": "5-A", "group_type": "school"},
        ],
        "students": [
            {"id": 1, "name": "Jasur Karimov", "group_id": 1, "telegram_chat_id": 555, "speaking_debt": 2},
            {"id": 2, "name": "Nilufar Ergasheva", "group_id": 1, "telegram_chat_id": 666, "speaking_debt": 0},
            {"id": 3, "name": "Malika Yusupova", "group_id": 2, "telegram_chat_id": 777, "speaking_debt": 3},
            {"id": 4, "name": "Alisher", "group_id": 1, "telegram_chat_id": None, "speaking_debt": 1},
        ],
        "mock_tests": [
            {"id": "m1", "title": "Reading Practice 1", "category": "reading", "group_ids": ["g1"],
             "payload": {"kind": "mock", "category": "reading", "title": "Reading Practice 1"}},
            {"id": "m2", "title": "Reading Practice 2", "category": "reading", "group_ids": [1],
             "payload": {"kind": "mock", "category": "reading", "title": "Reading Practice 2"}},
            {"id": "m3", "title": "Listening Test 1", "category": "listening", "group_ids": ["g1"],
             "payload": {"kind": "mock", "category": "listening", "title": "Listening Test 1"}},
            {"id": "m4", "title": "Writing Task", "category": "writing", "group_ids": ["g1"],
             "payload": {"kind": "mock", "category": "writing", "title": "Writing Task"}},
            {"id": "m_del", "title": "O'chirilgan mock", "category": "reading", "group_ids": ["g1"],
             "payload": {"kind": "mock", "deleted": True}},
            {"id": "m_school", "title": "School mock", "category": "reading", "group_ids": ["g2"],
             "payload": {"kind": "mock", "category": "reading", "title": "School mock"}},
        ],
        "mock_attempts": [
            # Jasur faqat 1-Reading mavzusini bajardi
            {"id": "a1", "student_id": 1, "sid": "s1", "category": "reading",
             "payload": {"mockId": "m1", "sid": "s1"}},
            # Nilufar hammasini bajardi
            {"id": "a2", "student_id": 2, "sid": "s2", "category": "reading",
             "payload": {"mockId": "m1", "sid": "s2"}},
            {"id": "a3", "student_id": 2, "sid": "s2", "category": "reading",
             "payload": {"mockId": "m2", "sid": "s2"}},
            {"id": "a4", "student_id": 2, "sid": "s2", "category": "listening",
             "payload": {"mockId": "m3", "sid": "s2"}},
            {"id": "a5", "student_id": 2, "sid": "s2", "category": "writing",
             "payload": {"mockId": "m4", "sid": "s2"}},
        ],
        "bot_settings": [],
    })


reset_rows()
B.supabase = Supa()
B.bot = FakeBot()
B._reminder_sent.clear()
TZ = timezone(timedelta(hours=5))


async def main():
    fb = B.bot

    # 08:00 dan boshqa vaqtda yuborilmaydi
    n = await B.mock_debt_reminder_tick(datetime(2026, 12, 1, 7, 0, tzinfo=TZ))
    check(n == 0 and not fb.sent, "mock qarz eslatma: 08:00 dan boshqa vaqtda yuborilmaydi")

    # 08:00 — faqat bajarilmagan ishi bor repetitorlik o'quvchisiga
    n = await B.mock_debt_reminder_tick(datetime(2026, 12, 1, 8, 0, tzinfo=TZ))
    msgs = [s for s in fb.sent if "Bajarilmagan vazifalar eslatmasi" in (s.get("text") or "")]
    check(n == 1 and len(msgs) == 1,
          f"mock qarz eslatma: faqat qarzi bor repetitorlik o'quvchisiga (keldi={n})")
    txt = msgs[0].get("text") if msgs else ""
    check(msgs and msgs[0]["chat_id"] == 555,
          "mock qarz eslatma: o'quvchining telegram chatiga ketdi")
    check("<b>Reading</b>" in txt and "<b>Listening</b>" in txt and
          "<b>Writing</b>" in txt and "<b>Speaking</b>" in txt,
          "mock qarz eslatma: bo'lim nomlari QALIN yozilgan")
    check("Reading Practice 2" in txt and "Listening Test 1" in txt and "Writing Task" in txt,
          "mock qarz eslatma: bajarilmagan mavzular ko'rsatilgan")
    check("Reading Practice 1" not in txt,
          "mock qarz eslatma: bajarilgan mavzu xabarga kiritilmagan")
    check("O'chirilgan mock" not in txt and "School mock" not in txt,
          "mock qarz eslatma: o'chirilgan mock va boshqa guruh vazifasi kirmaydi")
    check("Qarz: 2 ta topshiriq" in txt,
          "mock qarz eslatma: speaking qarzi ko'rsatilgan")
    check(txt.index("<b>Reading</b>") < txt.index("<b>Listening</b>") <
          txt.index("<b>Writing</b>") < txt.index("<b>Speaking</b>"),
          "mock qarz eslatma: Reading → Listening → Writing → Speaking tartibida")
    check(txt.rstrip().endswith("<b>Berilgan vazifalarni o'z vaqtida topshirishni unutmang!</b>"),
          "mock qarz eslatma: oxirida 'o'z vaqtida topshirishni unutmang!' yozuvi")
    check(all(s.get("reply_markup") is None for s in msgs),
          "mock qarz eslatma: qo'shimcha tugma yo'q")
    check(not any(s["chat_id"] == 777 for s in fb.sent),
          "mock qarz eslatma: maktab guruhi o'quvchisiga yuborilmaydi")

    # Takror yuborilmaydi, keyingi kun yana ketadi
    fb.sent.clear()
    same_day = await B.mock_debt_reminder_tick(datetime(2026, 12, 1, 8, 20, tzinfo=TZ))
    check(same_day == 0 and not fb.sent, "mock qarz eslatma: bir kunda takror yuborilmaydi")
    next_day = await B.mock_debt_reminder_tick(datetime(2026, 12, 2, 8, 0, tzinfo=TZ))
    check(next_day == 1, "mock qarz eslatma: keyingi kun qayta yuboriladi")


asyncio.run(main())
print(f"\nJAMI: ok={passed} fail={failed}")
sys.exit(1 if failed else 0)
