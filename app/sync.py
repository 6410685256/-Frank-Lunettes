"""แต่ละสาขาเก็บข้อมูลของตัวเอง แล้วซิงก์กับเครื่องแอดมิน

   เครื่องแอดมิน = มีข้อมูลทุกสาขา ; เครื่องสาขา (node) = มีเฉพาะของสาขาตัวเอง ขายได้แม้เครื่องแอดมินปิดหรือเน็ตหลุด
   กติกาหลัก: บิล สต็อก ลูกค้า งานตัดแว่น แก้ได้ที่เครื่องของสาขานั้นที่เดียว ; สินค้า ราคา ผู้ใช้ สาขา แก้ที่เครื่องแอดมินที่เดียว
   - sync_log จดว่าแถวไหนเปลี่ยนล่าสุดเมื่อ rev เท่าไร (ทริกเกอร์จดให้เอง) ส่งเป็น "สภาพล่าสุดของแถว" จึงส่งซ้ำได้ไม่เบิ้ล
   - สินค้าและล็อตอ้างด้วย รหัส+ล็อต ไม่ใช้เลขภายใน เพราะสองสาขาอาจสร้างรหัสเดียวกัน
   - tip = รหัสของการส่งครั้งล่าสุด ใช้จับเครื่องสาขาที่ถูกทำสำเนาหรือย้อนไปใช้ข้อมูลเก่า"""
import gzip, hashlib, hmac, json, os, secrets, sqlite3, threading, time, urllib.error, urllib.request, zlib
from datetime import datetime, timedelta
from pathlib import Path
from . import db
from .db import AppError, now, tx

PROTO = 1
SPAN = 10**9            # เลขภายในของเครื่องสาขา n อยู่ช่วง n*SPAN ถึง (n+1)*SPAN ; เครื่องแอดมินใช้ต่ำกว่า SPAN
LIMIT = 400 * 2**20
LIVE = "('joined','active')"
RX = "exam_date frame lens type r r_cyl r_ax r_va r_add l l_cyl l_ax l_va l_add pd".split()
COLS = {
    "branches": "code name company tax_branch address phone tax_id vat_rate".split(),
    "users": "username name pw role branch_id active".split(),
    "products": "code name category model supplier list_price track_stock active".split(),
    "customers": "branch_id code first_name last_name addr1 addr2 province postcode phone email line_id note".split(),
    "sales": "branch_id doc_no sale_date customer_id total status void_reason receipt_no receipt_date tax_no tax_date remitted created_at created_by client_token".split(),
    "sale_lines": "line_no customer_id lot_id description price qty discount net unit_cost box note".split(),
    "payments": "method amount card_last4".split(),
    "stock_moves": "branch_id lot_id qty kind unit_cost ref box note sale_id transfer_id at by_name".split(),
    "transfers": "doc_no from_branch to_branch status note sent_at sent_by done_at done_by".split(),
    "jobs": "branch_id doc_no customer_id order_date due_date rx frame frame_no lens lens_no price deposit note examiner status".split(),
    "audit_log": "at user_id action detail".split()}
KEYED = ("branches", "users", "products", "lots", "customers", "transfers", "sales", "stock_moves", "jobs", "audit_log")


# ---------- โครงสร้างในฐานข้อมูล ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_meta(k TEXT PRIMARY KEY, v);
CREATE TABLE IF NOT EXISTS sync_log(tbl TEXT NOT NULL, key, rev INTEGER NOT NULL, PRIMARY KEY(tbl,key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_sync_rev ON sync_log(rev);
CREATE TABLE IF NOT EXISTS sync_nodes(
  branch_id INTEGER PRIMARY KEY REFERENCES branches(id), state TEXT NOT NULL CHECK(state IN('pending','joined','active','off')),
  code TEXT, code_until TEXT, skip INTEGER NOT NULL DEFAULT 0, token TEXT, tip TEXT,
  rev_in INTEGER NOT NULL DEFAULT 0, offered INTEGER NOT NULL DEFAULT 0, last_seen TEXT /* ข้อมูลครบถึงเวลานี้ */, version INTEGER);
"""


def _triggers():
    def log(name, event, tbl, key):
        return f"""CREATE TRIGGER sync_{name} AFTER {event} WHEN COALESCE((SELECT v FROM sync_meta WHERE k='applying'),'')<>'down' BEGIN
            UPDATE sync_meta SET v=v+1 WHERE k='rev'; DELETE FROM sync_log WHERE tbl='{tbl}' AND key={key};
            INSERT INTO sync_log VALUES('{tbl}',{key},(SELECT v FROM sync_meta WHERE k='rev')); END"""
    for t in KEYED:
        yield log(f"{t}_i", f"INSERT ON {t}", t, "NEW.id")
        if t not in ("stock_moves", "audit_log"):
            yield log(f"{t}_u", f"UPDATE ON {t}", t, "NEW.id")
    yield log("branches_d", "DELETE ON branches", "branches", "OLD.id")
    for t, parent, fk in (("sale_lines", "sales", "sale_id"), ("payments", "sales", "sale_id"), ("prescriptions", "customers", "customer_id"), ("transfer_lines", "transfers", "transfer_id")):
        for e, r in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            yield log(f"{t}_{e[0].lower()}", f"{e} ON {t}", parent, f"{r}.{fk}")
    for e in ("INSERT", "UPDATE"):
        yield log(f"seq_{e[0].lower()}", f"{e} ON doc_sequences", "doc_sequences", "NEW.branch_id||':'||NEW.kind||':'||NEW.period")
    # ด่านสุดท้าย: ต่อให้หน้าจอหรือโปรแกรมอื่นพลาด ก็บันทึกข้อมูลของสาขาที่เครื่องนี้ไม่ได้ดูแลไม่ได้
    for t, events in (("sales", ("INSERT", "UPDATE")), ("stock_moves", ("INSERT",)), ("jobs", ("INSERT", "UPDATE"))):
        for e in events:
            yield f"""CREATE TRIGGER sync_guard_{t}_{e[0].lower()} BEFORE {e} ON {t} WHEN NOT EXISTS(SELECT 1 FROM sync_meta WHERE k='applying') AND (
                EXISTS(SELECT 1 FROM sync_meta WHERE k='blocked') OR EXISTS(SELECT 1 FROM sync_meta WHERE k='node' AND v<>NEW.branch_id)
                OR EXISTS(SELECT 1 FROM sync_nodes WHERE branch_id=NEW.branch_id AND state IN{LIVE})) BEGIN SELECT RAISE(ABORT,'สาขานี้บันทึกที่เครื่องนี้ไม่ได้'); END"""


def drop_triggers(c, like="sync\\_%"):
    for r in c.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE ? ESCAPE '\\'", [like]).fetchall():
        c.execute(f'DROP TRIGGER "{r[0]}"')


def install(c):
    """เรียกทุกครั้งที่เปิดโปรแกรม (อยู่ใน transaction แล้ว) ; ฐานข้อมูลเดิมถูกจดครบทุกแถวครั้งแรกครั้งเดียว"""
    for s in SCHEMA.split(";\n"):
        if s.strip():
            c.execute(s)
    drop_triggers(c)
    if get(c, "epoch") is None:
        put(c, "epoch", secrets.token_hex(8))
        put(c, "rev", 0)
        seed(c, KEYED + ("doc_sequences",))
    for s in _triggers():
        c.execute(s)


def seed(c, tables):
    for t in tables:
        key = "branch_id||':'||kind||':'||period" if t == "doc_sequences" else "id"
        c.execute(f"INSERT INTO sync_log SELECT '{t}',{key},(SELECT v FROM sync_meta WHERE k='rev')+ROW_NUMBER() OVER(ORDER BY {key}) FROM {t}")
        c.execute("UPDATE sync_meta SET v=MAX(v,(SELECT COALESCE(MAX(rev),0) FROM sync_log)) WHERE k='rev'")


def get(c, k, default=None):
    r = c.execute("SELECT v FROM sync_meta WHERE k=?", [k]).fetchone()
    return default if r is None else r[0]


def put(c, k, v):
    if v is None:
        c.execute("DELETE FROM sync_meta WHERE k=?", [k])
    else:
        c.execute("INSERT INTO sync_meta VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", [k, v])


# ---------- ใครบันทึกอะไรได้ ----------
def node(c):
    """เลขสาขาถ้าเครื่องนี้เป็นเครื่องประจำสาขา ; None = เครื่องแอดมิน"""
    return get(c, "node")


def remote(c, branch):
    """สาขานี้ใช้เครื่องของตัวเองแล้ว เครื่องแอดมินจึงดูได้อย่างเดียว"""
    return bool(c.execute(f"SELECT 1 FROM sync_nodes WHERE branch_id=? AND state IN{LIVE}", [branch]).fetchone())


def why_not(c, branch):
    """ข้อความเหตุผลที่บันทึกข้อมูลของสาขานี้จากเครื่องนี้ไม่ได้ ; ว่าง = บันทึกได้"""
    n = node(c)
    if n:
        if get(c, "blocked"):
            return get(c, "blocked")
        return "" if branch == n else "ข้อมูลนี้เป็นของสาขาอื่นหรือของส่วนกลาง แก้ที่เครื่องนี้ไม่ได้"
    if branch and remote(c, branch):
        name = c.execute("SELECT name FROM branches WHERE id=?", [branch]).fetchone()[0]
        return f"สาขา {name} ใช้เครื่องของสาขาเอง เครื่องแอดมินดูได้อย่างเดียว ถ้าจะแก้ให้ทำที่เครื่องของสาขา"
    return ""


def guard(c, branch):
    if m := why_not(c, branch):
        raise AppError(m)


def hub_only(c):
    if node(c):
        raise AppError("รายการนี้แก้ได้ที่เครื่องแอดมินเท่านั้น แล้วจะส่งมาเครื่องนี้เองตอนซิงก์")


def id_range(c):
    lo = (node(c) or 0) * SPAN
    return lo, lo + SPAN


def new_id(c, tbl):
    """เลขภายในของแถวใหม่ แยกช่วงตามเครื่อง ไม่ให้สองเครื่องที่ไม่ได้ต่อกันใช้เลขเดียวกัน"""
    lo, hi = id_range(c)
    return 1 + c.execute(f"SELECT COALESCE(MAX(id),?) FROM {tbl} WHERE id>=? AND id<?", [lo, lo, hi]).fetchone()[0]


def handed_out(c, t):
    """ใบโอนนี้อาจถึงเครื่องอื่นแล้วหรือยัง ; ถ้าถึงแล้วปลายทางอาจกดรับไปแล้วโดยเรายังไม่รู้ จึงยกเลิกฝั่งเดียวไม่ได้"""
    rev = c.execute("SELECT rev FROM sync_log WHERE tbl='transfers' AND key=?", [t["id"]]).fetchone()[0]
    if node(c):
        return rev <= get(c, "offered", 0)
    r = c.execute(f"SELECT offered FROM sync_nodes WHERE branch_id=? AND state IN{LIVE}", [t["to_branch"]]).fetchone()
    return bool(r and rev <= r[0])


# ---------- แปลงแถวเป็นข้อมูลที่ส่ง ----------
def _pick(r, cols):
    return {k: r[k] for k in cols}


def _changed(c, since):
    out = {}
    for t, k in c.execute("SELECT tbl,key FROM sync_log WHERE rev>? ORDER BY rev", [since]):
        out.setdefault(t, []).append(k)
    return out


class Pack:
    """รวบรวมข้อมูลที่จะส่ง พร้อมสินค้า/ล็อต/ลูกค้าที่ถูกอ้างถึง เพื่อให้ปลายทางบันทึกได้แม้ไม่เคยเห็นมาก่อน"""
    def __init__(self, c):
        self.c, self.lots, self.prods, self.people = c, {}, {}, {}

    def one(self, t, i):
        return self.c.execute(f"SELECT * FROM {t} WHERE id=?", [i]).fetchone()

    def product(self, pid):
        r = self.one("products", pid)
        if r:
            self.prods[r["code"]] = _pick(r, COLS["products"])
        return r

    def lot(self, lid, own=False):
        r = self.one("lots", lid)
        if r:
            p = self.product(r["product_id"])
            k = (p["code"], r["lot"])
            self.lots[k] = [*k, r["cost"], own or (self.lots.get(k) or [0] * 4)[3]]
            return list(k)

    def person(self, cid, full=False):
        if cid is None or (cid in self.people and not full):
            return
        r = self.one("customers", cid)
        if r:
            self.people[cid] = {"id": cid, **_pick(r, COLS["customers"]), "rx": [_pick(x, RX) for x in self.c.execute("SELECT * FROM prescriptions WHERE customer_id=? ORDER BY id", [cid])]}

    def row(self, t, r):
        d = {"id": r["id"], **_pick(r, [k for k in COLS[t] if k != "lot_id"])}
        if "lot_id" in COLS[t]:
            d["lot"] = self.lot(r["lot_id"])
        return d

    def transfer(self, r):
        return self.row("transfers", r) | {"lines": [[self.lot(x["lot_id"]), x["qty"]] for x in self.c.execute("SELECT * FROM transfer_lines WHERE transfer_id=? ORDER BY id", [r["id"]])]}

    def done(self, **k):
        return {**k, "products": list(self.prods.values()), "lots": list(self.lots.values()), "customers": list(self.people.values())}


def pack_up(c, n, since):
    """เครื่องสาขา -> เครื่องแอดมิน"""
    ch, p = _changed(c, since), Pack(c)
    sales, moves, jobs, trs, seqs, audit = [], [], [], [], [], []
    for i in ch.get("products", []):
        p.product(i)
    for i in ch.get("lots", []):
        p.lot(i, True)
    for i in ch.get("customers", []):
        r = p.one("customers", i)
        if r and r["branch_id"] == n:
            p.person(i, True)
    for i in ch.get("transfers", []):
        if r := p.one("transfers", i):
            trs.append(p.transfer(r))
    for i in ch.get("sales", []):
        r = p.one("sales", i)
        if not r or r["branch_id"] != n:
            continue
        p.person(r["customer_id"])
        lines = c.execute("SELECT * FROM sale_lines WHERE sale_id=? ORDER BY line_no", [i]).fetchall()
        for x in lines:
            p.person(x["customer_id"])
        sales.append(p.row("sales", r) | {"lines": [p.row("sale_lines", x) for x in lines],
                                          "pays": [_pick(x, COLS["payments"]) for x in c.execute("SELECT * FROM payments WHERE sale_id=? ORDER BY id", [i])]})
    for i in ch.get("stock_moves", []):
        r = p.one("stock_moves", i)
        if r and r["branch_id"] == n:
            moves.append(p.row("stock_moves", r))
    for i in ch.get("jobs", []):
        r = p.one("jobs", i)
        if r and r["branch_id"] == n:
            p.person(r["customer_id"])
            jobs.append(p.row("jobs", r))
    for k in ch.get("doc_sequences", []):
        b, kind, per = k.split(":")
        if int(b) == n:
            seqs.append([kind, per, c.execute("SELECT last_no FROM doc_sequences WHERE branch_id=? AND kind=? AND period=?", [n, kind, per]).fetchone()[0]])
    for i in ch.get("audit_log", []):
        if r := p.one("audit_log", i):
            audit.append(p.row("audit_log", r))
    return p.done(sales=sales, moves=moves, jobs=jobs, transfers=trs, seqs=seqs, audit=audit)


def _refs(n):
    """ลูกค้าที่สาขา n เคยขายหรือรับงานให้"""
    n = int(n)
    return f"""SELECT customer_id FROM sales WHERE branch_id={n} UNION SELECT customer_id FROM jobs WHERE branch_id={n}
        UNION SELECT x.customer_id FROM sale_lines x JOIN sales s ON s.id=x.sale_id WHERE s.branch_id={n} AND x.customer_id IS NOT NULL"""


def _user_for(r, n):
    """บัญชีของสาขาอื่นส่งไปแค่ชื่อ (ใบโอนต้องอ้างถึง) ไม่ส่งรหัสผ่านและล็อกอินไม่ได้"""
    d = {"id": r["id"], **_pick(r, COLS["users"])}
    return d if r["role"] == "owner" or r["branch_id"] == n else d | {"pw": "!", "active": 0}


def pack_down(c, n, since):
    """เครื่องแอดมิน -> เครื่องสาขา"""
    ch, p = _changed(c, since), Pack(c)
    branches, gone, users, trs = [], [], [], []
    for i in ch.get("branches", []):
        r = p.one("branches", i)
        branches.append({"id": i, **_pick(r, COLS["branches"])}) if r else gone.append(i)
    for i in ch.get("users", []):
        if r := p.one("users", i):
            users.append(_user_for(r, n))
    for i in ch.get("products", []):
        p.product(i)
    for i in ch.get("lots", []):
        p.lot(i, True)
    known = {r[0] for r in c.execute(_refs(n))} if ch.get("customers") else ()
    for i in ch.get("customers", []):
        r = p.one("customers", i)
        if r and r["branch_id"] != n and (i in known or r["branch_id"] is None):
            p.person(i, True)
    for i in ch.get("transfers", []):
        r = p.one("transfers", i)
        if r and n in (r["from_branch"], r["to_branch"]):
            trs.append(p.transfer(r))
    return p.done(branches=branches, gone=gone, users=users, transfers=trs)


# ---------- บันทึกข้อมูลที่ได้รับ ----------
class Unpack:
    def __init__(self, c):
        self.c, self.users = c, {r[0] for r in c.execute("SELECT id FROM users")}

    def put(self, t, d):
        cols = ["id"] + COLS[t]
        self.c.execute(f"INSERT INTO {t}({','.join(cols)}) VALUES({','.join('?' * len(cols))}) ON CONFLICT(id) DO UPDATE SET {','.join(f'{k}=excluded.{k}' for k in COLS[t])}", [d[k] for k in cols])

    def add(self, t, d, **k):
        d = {x: d[x] for x in COLS.get(t, []) if x in d} | k
        self.c.execute(f"INSERT INTO {t}({','.join(d)}) VALUES({','.join('?' * len(d))})", list(d.values()))

    def who(self, i):
        return i if i in self.users else None

    def lot(self, k):
        r = self.c.execute("SELECT l.id FROM lots l JOIN products p ON p.id=l.product_id WHERE p.code=? AND l.lot=?", k).fetchone()
        if not r:
            raise AppError(f"ข้อมูลที่ส่งมาไม่ครบ: ไม่พบสินค้า {k[0]} ล็อต {k[1] or '-'}")
        return r[0]

    def lots(self, rows, skip=()):
        for code, lot, cost, own in rows:
            pid = self.c.execute("SELECT id FROM products WHERE code=?", [code]).fetchone()[0]
            r = self.c.execute("SELECT id,cost FROM lots WHERE product_id=? AND lot=?", [pid, lot]).fetchone()
            if not r:
                self.c.execute("INSERT INTO lots(product_id,lot,cost) VALUES(?,?,?)", [pid, lot, cost])
            elif own and r["cost"] != cost and r["id"] not in skip:
                self.c.execute("UPDATE lots SET cost=? WHERE id=?", [cost, r["id"]])

    def person(self, d):
        self.put("customers", d)
        self.c.execute("DELETE FROM prescriptions WHERE customer_id=?", [d["id"]])
        for x in d["rx"]:
            x = _pick(x, RX)
            self.c.execute(f"INSERT INTO prescriptions(customer_id,{','.join(x)}) VALUES(?{',?' * len(x)})", [d["id"], *x.values()])

    def transfer(self, d, n=None):
        """สถานะเดินหน้าอย่างเดียว: กำลังส่ง -> รับแล้ว/ยกเลิก ; n = สาขาที่ส่งข้อมูลนี้มา"""
        if n and n not in (d["from_branch"], d["to_branch"]):
            raise AppError("ใบโอนนี้ไม่ใช่ของสาขาที่ส่งมา")
        old = self.c.execute("SELECT * FROM transfers WHERE id=?", [d["id"]]).fetchone()
        d = d | {"sent_by": self.who(d["sent_by"]), "done_by": self.who(d["done_by"])}
        if not old:
            self.put("transfers", d)
            for k, q in d["lines"]:
                self.c.execute("INSERT INTO transfer_lines(transfer_id,lot_id,qty) VALUES(?,?,?)", [d["id"], self.lot(k), q])
        elif old["status"] == "sent" and d["status"] != "sent" and (not n or n == d["to_branch" if d["status"] == "received" else "from_branch"]):
            self.c.execute("UPDATE transfers SET status=?,done_at=?,done_by=? WHERE id=?", [d["status"], d["done_at"], d["done_by"], d["id"]])


def unpack_up(c, n, p):
    """เครื่องแอดมินรับข้อมูลของสาขา n ; ทุกแถวต้องเป็นของสาขา n เท่านั้น"""
    u = Unpack(c)
    if any(r["branch_id"] != n for k in ("sales", "moves", "jobs") for r in p[k]):
        raise AppError("มีข้อมูลของสาขาอื่นปนมา")

    def mine(t, d):
        r = c.execute(f"SELECT branch_id FROM {t} WHERE id=?", [d["id"]]).fetchone()
        if r and r[0] != n:
            raise AppError("เลขภายในชนกับข้อมูลของสาขาอื่น")
    for d in p["products"]:  # สินค้าที่มีอยู่แล้วยึดข้อมูลของเครื่องแอดมิน ยกเว้นยังไม่เคยตั้งราคา
        r = c.execute("SELECT id,list_price FROM products WHERE code=?", [d["code"]]).fetchone()
        if not r:
            u.add("products", d)
        elif not r["list_price"] and d["list_price"]:
            c.execute("UPDATE products SET list_price=? WHERE id=?", [d["list_price"], r["id"]])
    u.lots(p["lots"])
    for d in p["customers"]:
        if d["branch_id"] == n:
            mine("customers", d)
            u.person(d)
        elif not c.execute("SELECT 1 FROM customers WHERE id=?", [d["id"]]).fetchone():
            u.person(d)
    for d in p["transfers"]:
        u.transfer(d, n)
    for d in p["sales"]:
        mine("sales", d)
        u.put("sales", d | {"created_by": u.who(d["created_by"])})
        c.execute("DELETE FROM sale_lines WHERE sale_id=?", [d["id"]])
        c.execute("DELETE FROM payments WHERE sale_id=?", [d["id"]])
        for x in d["lines"]:
            u.add("sale_lines", x, sale_id=d["id"], lot_id=u.lot(x["lot"]))
        for x in d["pays"]:
            u.add("payments", x, sale_id=d["id"])
    for d in p["moves"]:
        old = c.execute("SELECT branch_id,qty,kind,at FROM stock_moves WHERE id=?", [d["id"]]).fetchone()
        if not old:
            sale = d["sale_id"] if c.execute("SELECT 1 FROM sales WHERE id=?", [d["sale_id"]]).fetchone() else None  # บิลที่เคยถูกลบด้วยโปรแกรมอื่น
            u.add("stock_moves", d | {"sale_id": sale}, id=d["id"], lot_id=u.lot(d["lot"]))
        elif tuple(old) != (d["branch_id"], d["qty"], d["kind"], d["at"]):
            raise AppError("สมุดสต็อกของสาขาไม่ตรงกับที่เคยส่งมา")
    for d in p["jobs"]:
        mine("jobs", d)
        u.put("jobs", d)
    for kind, per, last in p["seqs"]:
        c.execute("INSERT INTO doc_sequences VALUES(?,?,?,?) ON CONFLICT(branch_id,kind,period) DO UPDATE SET last_no=MAX(last_no,excluded.last_no)", [n, kind, per, last])
    for d in p["audit"]:
        if not c.execute("SELECT 1 FROM audit_log WHERE id=?", [d["id"]]).fetchone():
            u.add("audit_log", d | {"user_id": u.who(d["user_id"])}, id=d["id"])


def unpack_down(c, n, p, acked):
    """เครื่องสาขารับสินค้า ราคา ผู้ใช้ สาขา และใบโอนจากเครื่องแอดมิน"""
    u = Unpack(c)
    for d in p["branches"]:
        u.put("branches", d)
    for d in p["users"]:  # พักชื่อก่อน เผื่อแอดมินสลับชื่อผู้ใช้กันสองบัญชี
        c.execute("UPDATE users SET username='~'||id WHERE id=?", [d["id"]])
    for d in p["users"]:
        old = c.execute("SELECT pw FROM users WHERE id=?", [d["id"]]).fetchone()
        u.put("users", d)
        if old and old[0] != d["pw"]:
            c.execute("DELETE FROM sessions WHERE user_id=?", [d["id"]])
    u.users = {r[0] for r in c.execute("SELECT id FROM users")}
    for d in p["products"]:
        r = c.execute("SELECT id FROM products WHERE code=?", [d["code"]]).fetchone()
        if r:
            u.put("products", d | {"id": r[0]})
        else:
            u.add("products", d)
    # ต้นทุนล็อตที่เพิ่งแก้ที่สาขาและยังไม่ได้ส่ง ห้ามถูกค่าเก่าทับ
    u.lots(p["lots"], {r[0] for r in c.execute("SELECT key FROM sync_log WHERE tbl='lots' AND rev>?", [acked])})
    for d in p["customers"]:
        if d["branch_id"] != n:
            u.person(d)
    for d in p["transfers"]:
        u.transfer(d)
    if p["gone"]:
        from .services import used_branches
        for i in set(p["gone"]) - used_branches(c):
            c.execute("DELETE FROM branches WHERE id=?", [i])


class applying:
    """ระหว่างบันทึกข้อมูลที่รับมา: ปิดด่านกันแก้ข้อมูลสาขาอื่น และฝั่งสาขาไม่จดเป็นการแก้ไขของตัวเอง"""
    def __init__(self, c, way):
        self.c, self.way = c, way

    def __enter__(self):
        self.c.execute("PRAGMA defer_foreign_keys=ON")
        put(self.c, "applying", self.way)

    def __exit__(self, *e):
        if not e[0]:
            put(self.c, "applying", None)


# ---------- เครื่องแอดมิน ----------
def _hash(s):
    return hashlib.sha256(s.encode()).hexdigest()


ABC = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def make_code(c, branch, skip):
    """รหัสเชื่อมต่อใช้ได้ 24 ชั่วโมง ; เครื่องเดิมของสาขา (ถ้ามี) ยังใช้ได้จนกว่าเครื่องใหม่จะเชื่อมต่อ"""
    hub_only(c)
    if not c.execute("SELECT 1 FROM branches WHERE id=?", [branch]).fetchone():
        raise AppError("เลือกสาขา")
    code = "".join(secrets.choice(ABC) for _ in range(10))
    until = (datetime.now() + timedelta(hours=24)).isoformat(" ", "seconds")
    c.execute("""INSERT INTO sync_nodes(branch_id,state,code,code_until,skip) VALUES(?,'pending',?,?,?) ON CONFLICT(branch_id) DO UPDATE SET
        state=CASE state WHEN 'off' THEN 'pending' ELSE state END,code=excluded.code,code_until=excluded.code_until,skip=excluded.skip""", [branch, _hash(code), until, 100 if skip else 0])
    return f"{code[:5]}-{code[5:]}"


def take_back(c, branch):
    """เลิกใช้เครื่องของสาขา: เครื่องแอดมินกลับมาบันทึกแทนได้ และเครื่องเดิมของสาขาจะหยุดขายเมื่อต่อเข้ามา"""
    c.execute("UPDATE sync_nodes SET state='off',code=NULL WHERE branch_id=?", [branch])


FAILS = []


def join(code):
    """เครื่องสาขาขอข้อมูลตั้งต้น ; ตั้งแต่วินาทีนี้เครื่องแอดมินบันทึกแทนสาขานี้ไม่ได้ คืนไฟล์ฐานข้อมูลเฉพาะของสาขา"""
    FAILS[:] = [t for t in FAILS if time.time() - t < 60]
    if len(FAILS) >= 10:
        raise AppError("ใส่รหัสผิดหลายครั้ง รอ 1 นาทีแล้วลองใหม่")
    out = db.DATA / f"download_{secrets.token_hex(8)}.db"
    c = db.connect()
    try:
        with tx(c):
            hub_only(c)
            r = c.execute("SELECT * FROM sync_nodes WHERE code=? AND code_until>?", [_hash("".join(x for x in str(code).upper() if x.isalnum())), now()]).fetchone()
            if not r:
                FAILS.append(time.time())
                raise AppError("รหัสเชื่อมต่อไม่ถูกต้องหรือหมดอายุ ให้แอดมินสร้างรหัสใหม่")
            token, tip = secrets.token_hex(32), secrets.token_hex(8)
            db.export(out)  # ถือล็อกเขียนอยู่ ไฟล์นี้จึงตรงกับวินาทีที่ส่งมอบสาขาพอดี
            rev_in, rev = _carve(out, r["branch_id"], token, tip, r["skip"])
            c.execute("UPDATE sync_nodes SET state='joined',token=?,tip=?,rev_in=?,offered=?,last_seen=? WHERE branch_id=?", [_hash(token), tip, rev_in, rev, now(), r["branch_id"]])
            c.execute("INSERT INTO audit_log(id,at,action,detail) VALUES(?,?,?,?)", [new_id(c, "audit_log"), now(), "ส่งมอบข้อมูลให้เครื่องสาขา", str(r["branch_id"])])
        return out
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    finally:
        c.close()


def _carve(path, n, token, tip, skip):
    """ตัดสำเนาฐานข้อมูลให้เหลือเฉพาะของสาขา n"""
    c = sqlite3.connect(path, isolation_level=None)
    c.row_factory = sqlite3.Row
    try:
        with tx(c):
            drop_triggers(c, "%")  # db.init() ที่เครื่องสาขาสร้างให้ใหม่
            other = f"SELECT id FROM sales WHERE branch_id<>{int(n)}"
            for q in (f"DELETE FROM stock_moves WHERE branch_id<>{int(n)}", f"DELETE FROM sale_lines WHERE sale_id IN({other})", f"DELETE FROM payments WHERE sale_id IN({other})",
                      f"DELETE FROM sales WHERE branch_id<>{int(n)}", f"DELETE FROM jobs WHERE branch_id<>{int(n)}", f"DELETE FROM doc_sequences WHERE branch_id<>{int(n)}",
                      f"DELETE FROM transfers WHERE {int(n)} NOT IN(from_branch,to_branch)", "DELETE FROM transfer_lines WHERE transfer_id NOT IN(SELECT id FROM transfers)",
                      f"DELETE FROM customers WHERE branch_id<>{int(n)} AND id NOT IN({_refs(n)})", "DELETE FROM prescriptions WHERE customer_id NOT IN(SELECT id FROM customers)",
                      "DELETE FROM audit_log", "DELETE FROM sessions", "DELETE FROM sync_nodes", "DELETE FROM sync_log",
                      f"UPDATE users SET pw='!',active=0 WHERE role<>'owner' AND branch_id<>{int(n)}"):
                c.execute(q)
            rev, epoch = get(c, "rev"), get(c, "epoch")
            c.execute("DELETE FROM sync_meta")
            if skip:  # เครื่องเก่าหาย: ข้ามเลขเอกสารที่อาจออกไปแล้วแต่ยังไม่ได้ส่งมา
                d = datetime.now().date()
                for day in (d, d.replace(day=1) - timedelta(1)):
                    for kind in ("sale", "receipt", "tax", "job", "transfer"):
                        c.execute("INSERT INTO doc_sequences VALUES(?,?,?,?) ON CONFLICT(branch_id,kind,period) DO UPDATE SET last_no=last_no+excluded.last_no", [n, kind, db.period(day.isoformat()), skip])
            put(c, "rev", 0)
            seed(c, [t for t in KEYED if t not in ("branches", "users", "audit_log")])
            got = get(c, "rev")
            seed(c, ["doc_sequences"])
            for k, v in dict(epoch=secrets.token_hex(8), node=n, token=token, tip=tip, acked=got, offered=got, hub_epoch=epoch, rev_down=rev).items():
                put(c, k, v)
        c.execute("VACUUM")  # ไม่ให้ข้อมูลสาขาอื่นที่ลบแล้วค้างอยู่ในไฟล์
        return got, rev
    finally:
        c.close()


def _auth(c, d, token):
    r = c.execute("SELECT * FROM sync_nodes WHERE branch_id=?", [d.get("branch")]).fetchone()
    if d.get("proto") != PROTO:
        raise AppError("โปรแกรมคนละรุ่นกัน อัปเดตโปรแกรมทั้งเครื่องแอดมินและเครื่องสาขาให้เป็นรุ่นเดียวกัน")
    if not r or not r["token"]:
        raise AppError("เครื่องแอดมินยังไม่รู้จักเครื่องนี้ อาจใช้ข้อมูลสำรองเก่า ให้แจ้งผู้ดูแลระบบ")
    if r["state"] not in ("joined", "active") or not hmac.compare_digest(r["token"], _hash(token)):
        return r, "เครื่องนี้ไม่ใช่เครื่องประจำสาขาแล้ว เพราะแอดมินเลิกใช้หรือเชื่อมต่อเครื่องใหม่แทน หยุดขายที่เครื่องนี้และแจ้งผู้ดูแลระบบ"
    return r, ""


def serve(act, d, token):
    """คำขอจากเครื่องสาขา: hello -> push -> pull"""
    c = db.connect()
    try:
        with tx(c):
            r, stop = _auth(c, d, token)
            if stop:
                return {"stop": stop}
            n = r["branch_id"]
            if act == "hello":
                if r["tip"] and r["tip"] not in (d.get("tip"), d.get("pending")):
                    return {"stop": "ข้อมูลในเครื่องนี้เก่ากว่าที่เคยส่งให้เครื่องแอดมิน อาจเปิดใช้สองเครื่องหรือย้อนข้อมูลเก่า หยุดขายที่เครื่องนี้และแจ้งผู้ดูแลระบบ"}
                c.execute("UPDATE sync_nodes SET last_seen=CASE WHEN ? THEN ? ELSE last_seen END,version=? WHERE branch_id=?", [d["rev"] <= r["rev_in"], now(), d.get("version"), n])
                return {"epoch": get(c, "epoch"), "rev_in": r["rev_in"], "first": r["state"] == "joined", "moved": bool(r["tip"] and r["tip"] == d.get("pending"))}
            if act == "push":
                if d["since"] != r["rev_in"] or (r["tip"] and r["tip"] != d["tip"]):
                    raise AppError("ลำดับข้อมูลเปลี่ยนระหว่างส่ง จะลองใหม่เอง")
                with applying(c, "up"):
                    unpack_up(c, n, d["data"])
                c.execute("UPDATE sync_nodes SET state='active',code=NULL,rev_in=?,tip=?,last_seen=? WHERE branch_id=?", [d["rev"], d["pending"], now(), n])
                return {"ok": 1}
            if act == "pull":
                rev = get(c, "rev")
                since = d["since"] if d["epoch"] == get(c, "epoch") else 0
                if rev == since:
                    return {"rev": rev}
                c.execute("UPDATE sync_nodes SET offered=? WHERE branch_id=?", [rev, n])
                return {"rev": rev, "data": pack_down(c, n, since)}
            raise AppError("คำสั่งไม่ถูกต้อง")
    finally:
        c.close()


def nodes_of(path):
    """รายชื่อเครื่องสาขาในฐานข้อมูลปัจจุบัน เก็บไว้ก่อนกู้ไฟล์สำรองทับ"""
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute("SELECT * FROM sync_nodes")]
    except sqlite3.Error:
        return []
    finally:
        c.close()


def after_restore(c, old):
    """เครื่องแอดมินกู้ข้อมูลเก่า: ยังจำว่าสาขาไหนใช้เครื่องตัวเอง แล้วขอให้ทุกสาขาส่งข้อมูลของตัวเองมาใหม่ทั้งหมด"""
    if node(c):
        return
    put(c, "epoch", secrets.token_hex(8))
    if old:
        c.execute("DELETE FROM sync_nodes")
        for r in old:
            if c.execute("SELECT 1 FROM branches WHERE id=?", [r["branch_id"]]).fetchone():
                c.execute(f"INSERT INTO sync_nodes({','.join(r)}) VALUES({','.join('?' * len(r))})", list(r.values()))
    c.execute("UPDATE sync_nodes SET rev_in=0,tip=NULL,offered=?", [get(c, "rev")])


# ---------- การส่งข้อมูลผ่านเครือข่าย ----------
def encode(d):
    return gzip.compress(json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode(), 5)


def decode(raw):
    z = zlib.decompressobj(31)
    try:
        out = z.decompress(raw, LIMIT)
        if z.unconsumed_tail or not z.eof:
            raise ValueError
        d = json.loads(out)
        if not isinstance(d, dict):
            raise ValueError
        return d
    except (ValueError, zlib.error):
        raise AppError("ข้อมูลที่ส่งมาไม่สมบูรณ์")


def _open(url, body, token="", timeout=60):
    """ไม่ผ่านพร็อกซีของ Windows เพราะเครื่องแอดมินอยู่ในเครือข่ายหรือ VPN เดียวกัน"""
    q = urllib.request.Request(url, body, {"Content-Type": "application/octet-stream", "Authorization": "Bearer " + token})
    try:
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            m = json.loads(e.read()).get("error")
        except ValueError:
            m = None
        raise AppError("เครื่องแอดมินแจ้งว่า: " + (m or f"ผิดพลาด {e.code}"))


OFFLINE = "ต่อกับเครื่องแอดมินไม่ได้ ขายต่อได้ตามปกติ จะส่งให้เองเมื่อต่อได้"
LOCK = threading.Lock()


def run_once():
    """เครื่องสาขา: ส่งของใหม่ให้เครื่องแอดมินก่อน แล้วค่อยรับของใหม่กลับ ; ล้มกลางทางตรงไหนก็เริ่มใหม่ได้"""
    with LOCK:
        c = db.connect()
        try:
            n = node(c)
            if not n:
                return
            if get(c, "blocked"):
                raise AppError(get(c, "blocked"))
            base = {"branch": n, "proto": PROTO}

            def call(act, timeout=60, **k):
                with _open(f"{get(c, 'hub')}/api/sync/{act}", encode(base | k), get(c, "token"), timeout) as r:
                    j = decode(r.read())
                if j.get("stop"):
                    put(c, "blocked", j["stop"])
                    raise AppError(j["stop"])
                return j
            try:
                from .version import VERSION
                h = call("hello", 10, rev=get(c, "rev"), tip=get(c, "tip"), pending=get(c, "pending"), version=VERSION)
                with tx(c):
                    if h["moved"]:  # ครั้งก่อนเครื่องแอดมินรับไปแล้ว แต่คำตอบมาไม่ถึง
                        put(c, "tip", get(c, "pending"))
                    put(c, "pending", None)
                    put(c, "acked", h["rev_in"])
                    if h["epoch"] != get(c, "hub_epoch"):
                        put(c, "hub_epoch", h["epoch"])
                        put(c, "rev_down", 0)
                if h["first"] or get(c, "rev") > h["rev_in"]:
                    with tx(c):
                        rev, pend = get(c, "rev"), secrets.token_hex(8)
                        put(c, "pending", pend)
                        put(c, "offered", rev)
                        data = pack_up(c, n, h["rev_in"])
                    call("push", 300, since=h["rev_in"], rev=rev, tip=get(c, "tip"), pending=pend, data=data)
                    with tx(c):
                        put(c, "tip", pend)
                        put(c, "pending", None)
                        put(c, "acked", rev)
                r = call("pull", 300, since=get(c, "rev_down"), epoch=get(c, "hub_epoch"))
                with tx(c):
                    if "data" in r:
                        with applying(c, "down"):
                            unpack_down(c, n, r["data"], get(c, "acked"))
                    put(c, "rev_down", r["rev"])
                    put(c, "last_ok", now())
                    put(c, "last_err", None)
            except AppError as e:
                put(c, "last_err", str(e))
                raise
            except (OSError, EOFError, ValueError) as e:  # ต่อไม่ได้ / หลุดกลางทาง
                put(c, "last_err", OFFLINE)
                raise AppError(OFFLINE) from e
        finally:
            c.close()


def status(c):
    """สิ่งที่แสดงบนหน้าจอเครื่องสาขา"""
    acked = get(c, "acked", 0)
    return {"ok": get(c, "last_ok"), "err": get(c, "last_err"), "blocked": get(c, "blocked"), "hub": get(c, "hub"),
            "bills": c.execute("SELECT COUNT(*) FROM sync_log WHERE tbl='sales' AND rev>?", [acked]).fetchone()[0], "wait": get(c, "rev", 0) > acked}


class Loop(threading.Thread):
    """ซิงก์เบื้องหลังตลอดเวลาที่เปิดโปรแกรม"""
    def __init__(self):
        super().__init__(daemon=True)
        self.off, self.every = threading.Event(), float(os.environ.get("FRANK_SYNC_SECS") or 30)

    def run(self):
        while not self.off.wait(min(self.every, 3) if not hasattr(self, "once") else self.every):
            self.once = True
            try:
                run_once()
            except AppError:
                pass
            except Exception:
                import traceback
                with open(db.DATA / "log.txt", "a", encoding="utf-8") as f:
                    f.write(f"{now()} sync\n{traceback.format_exc()}\n")


def address(text):
    """100.64.0.1 -> http://100.64.0.1:8000"""
    import re
    m = re.fullmatch(r"(?:https?://)?([A-Za-z0-9.-]+)(?::(\d{1,5}))?/?", text or "")
    return f"http://{m[1]}:{m[2] or 8000}" if m else ""


def unsent():
    """(เป็นเครื่องสาขา, จำนวนบิลที่ยังไม่ได้ส่ง) ของข้อมูลที่อยู่ในเครื่องนี้ ; ใช้เตือนก่อนเขียนทับ"""
    if not db.DB.exists():
        return False, 0
    c = db.connect()
    try:
        return bool(node(c)), status(c)["bills"] if node(c) else 0
    except sqlite3.Error:
        return False, 0
    finally:
        c.close()


def setup_node(hub, code):
    """ตั้งเครื่องนี้เป็นเครื่องประจำสาขา: ขอข้อมูลตั้งต้นจากเครื่องแอดมินมาใช้แทนของเดิม (ของเดิมถูกสำรองไว้)"""
    db.DATA.mkdir(parents=True, exist_ok=True)
    f = db.DATA / f"upload_{secrets.token_hex(16)}.db"
    try:
        try:
            with _open(hub + "/api/sync/join", encode({"code": code}), timeout=300) as r, open(f, "wb") as out:
                size = int(r.headers["Content-Length"])
                while b := r.read(1 << 20):
                    out.write(b)
        except (OSError, EOFError, ValueError):
            raise AppError("ต่อกับเครื่องแอดมินไม่ได้ หรือเน็ตหลุดระหว่างรับข้อมูล ใช้รหัสเดิมลองใหม่ได้")
        if f.stat().st_size != size:
            raise AppError("รับข้อมูลไม่ครบ ใช้รหัสเดิมลองใหม่ได้")
        c = sqlite3.connect(f)
        c.execute("INSERT INTO sync_meta VALUES('hub',?)", [hub])
        c.commit()
        c.close()
        db.restore(f)
    finally:
        Path(f).unlink(missing_ok=True)
    try:
        run_once()  # ยืนยันกับเครื่องแอดมินว่ารับครบแล้ว
    except AppError:
        pass  # ข้อมูลครบแล้ว โปรแกรมจะยืนยันใหม่เองตอนซิงก์ครั้งถัดไป
