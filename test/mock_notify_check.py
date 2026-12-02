"""Mock test → guruh bildirishnomasi — mustaqil tekshiruv.

Talab: mock testga YANGI guruh biriktirilganda faqat shu yangi guruh
o'quvchilariga Telegram xabari boradi; oldin biriktirilgan guruhlarga
(barcha bo'limlarda ham) takror xabar ketmaydi.

Run:  /tmp/botvenv/bin/python test/mock_notify_check.py
"""

import asyncio
import glob
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _sp in glob.glob(os.path.join(ROOT, ".venv", "lib", "python*", "site-packages")):
    sys.path.insert(0, _sp)

os.environ.setdefault("PORT", "10997")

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


def mock_row(mid, title, category, groups, payload_groups=None):
    payload = {"kind": "mock", "id": mid, "title": title, "category": category}
    if payload_groups is not None:
        payload["groupIds"] = list(payload_groups)
    return {"id": mid, "title": title, "category": category,
            "group_ids": list(groups) if groups is not None else None, "payload": payload}


def reset_rows():
    ROWS.clear()
    ROWS.update({
        "groups": [
            {"id": 1, "name": "IELTS", "group_type": "tutoring"},
            {"id": 2, "name": "5-A", "group_type": "school"},
        ],
        "students": [
            {"id": 1, "name": "Jasur Karimov", "group_id": 1, "telegram_chat_id": 555},
            {"id": 2, "name": "Nilufar Ergasheva", "group_id": 2, "telegram_chat_id": 777},
            {"id": 3, "name": "Alisher", "group_id": 2, "telegram_chat_id": None},
        ],
        "mock_tests": [
            # Oddiy mock — faqat 1-guruh
            mock_row("m1", "Reading Practice 1", "reading", [1], [1]),
            # Eski yozuv: group_ids ustuni bo'sh, guruh payload'da
            mock_row("m2", "Listening Test 1", "listening", None, [1]),
            # Podcast ham shu qoidaga bo'ysunadi
            mock_row("m3", "Podcast 1", "podcasts", [1], [1]),
        ],
        "telegram_outbox": [],
        "bot_settings": [],
    })


reset_rows()
B.supabase = Supa()
B.bot = FakeBot()
B._mock_tests_state = None


def chats():
    return [s["chat_id"] for s in B.bot.sent]


async def main():
    fb = B.bot

    # 1) Birinchi ishga tushish: mavjud mocklar SPAM qilinmaydi
    n = await B.mock_tests_tick()
    check(n == 0 and not fb.sent,
          "mock xabar: birinchi ishga tushishda mavjud mocklar uchun xabar ketmaydi")
    check(B._mock_tests_state.get("m1") == ["1"] and B._mock_tests_state.get("m2") == ["1"],
          "mock xabar: holatda ustun bo'sh bo'lsa ham payload'dagi guruh saqlanadi")

    # 2) m1 ga yangi guruh (2) qo'shildi — faqat unga xabar
    ROWS["mock_tests"][0] = mock_row("m1", "Reading Practice 1", "reading", [1, 2], [1, 2])
    fb.sent.clear()
    n = await B.mock_tests_tick()
    check(n == 1 and chats() == [777],
          f"mock xabar: yangi guruh o'quvchisigagina ketdi (keldi={n}, chatlar={chats()})")
    txt = fb.sent[0]["text"] if fb.sent else ""
    check("YANGI MOCK TEST" in txt and "Reading Practice 1" in txt,
          "mock xabar: xabar matnida mock nomi bor")
    check("5-A" in txt and "IELTS" not in txt,
          "mock xabar: faqat yangi guruh nomi ko'rsatilgan")
    check(555 not in chats(),
          "mock xabar: oldin biriktirilgan guruhga takror xabar ketmadi")

    # 3) O'sha holatda yana tick — takror yuborilmaydi
    fb.sent.clear()
    n = await B.mock_tests_tick()
    check(n == 0 and not fb.sent, "mock xabar: guruh o'zgarmasa takror yuborilmaydi")

    # 4) Eski mock (ustun bo'sh edi, guruh payload'da) — guruh qo'shilganda
    #    eski guruhga xabar ketmasligi kerak
    ROWS["mock_tests"][1] = mock_row("m2", "Listening Test 1", "listening", [1, 2], [1, 2])
    fb.sent.clear()
    n = await B.mock_tests_tick()
    check(n == 1 and chats() == [777],
          f"mock xabar: eski yozuvga guruh qo'shilganda faqat yangi guruhga ketdi ({chats()})")
    check(555 not in chats(),
          "mock xabar: eski yozuvdagi eski guruhga xabar qayta ketmadi")

    # 5) Podcast bo'limi ham xuddi shunday
    ROWS["mock_tests"][2] = mock_row("m3", "Podcast 1", "podcasts", [1, 2], [1, 2])
    fb.sent.clear()
    n = await B.mock_tests_tick()
    check(n == 1 and chats() == [777],
          f"mock xabar: podcasts bo'limida ham faqat yangi guruhga ketdi ({chats()})")

    # 6) Sayt o'zi navbatga yozgan bo'lsa (telegram_outbox) — bot takrorlamaydi
    ROWS["mock_tests"].append(mock_row("m4", "Writing Task 1", "writing", [1], [1]))
    fb.sent.clear()
    await B.mock_tests_tick()  # m4 holatga tushadi, xabar yo'q
    fb.sent.clear()
    ROWS["mock_tests"][3] = mock_row("m4", "Writing Task 1", "writing", [1, 2], [1, 2])
    ROWS["telegram_outbox"].append({
        "id": 1, "chat_id": "777", "status": "pending",
        "text": "📝 <b>YANGI MOCK TEST!</b>\n\n<b>Writing Task 1</b> · Writing",
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    n = await B.mock_tests_tick()
    check(n == 0 and not fb.sent,
          "mock xabar: sayt allaqachon yozgan bo'lsa bot ikkinchi marta yubormaydi")


asyncio.run(main())
print(f"\nJAMI: ok={passed} fail={failed}")
sys.exit(1 if failed else 0)
