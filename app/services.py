"""กฎการทำงานของร้าน (ย้ายมาจากสูตรในไฟล์ Excel)"""
import hashlib, hmac, json, os, re
from . import sync
from .db import AppError, iso, norm, now, period, satang, today, tx
from .sync import new_id

METHODS = {"cash": "เงินสด", "transfer": "เงินโอน", "card": "บัตรเครดิต", "gift": "Siam Gift Card", "other": "อื่นๆ"}
KINDS = {"import": "ยกมาจาก Excel", "receive": "รับเข้า", "out": "ตัดออก", "adjust": "ปรับยอดตรวจนับ", "sale": "ขาย",
         "sale_undo": "คืนจากแก้ไข/ยกเลิกบิล", "transfer_out": "โอนออก", "transfer_in": "รับโอน"}
JOB_STATUS = {"waiting": "รอสินค้า", "ready": "พร้อมรับ", "done": "รับแล้ว", "cancelled": "ยกเลิก"}
RX = ["exam_date", "frame", "lens", "type", "r", "r_cyl", "r_ax", "r_va", "r_add", "l", "l_cyl", "l_ax", "l_va", "l_add", "pd"]
CUST = ["first_name", "last_name", "addr1", "addr2", "province", "postcode", "phone", "email", "line_id", "note"]
WALKIN = "900001"


# ---------- ผู้ใช้ ----------
def hash_pw(pw, salt=None):
    salt = salt or os.urandom(16)
    return salt.hex() + "$" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def check_pw(pw, stored):
    return hmac.compare_digest(hash_pw(pw, bytes.fromhex(stored.split("$")[0])), stored)


def add_user(c, d):
    if not norm(d.get("username")) or not norm(d.get("name")):
        raise AppError("กรอกชื่อผู้ใช้และชื่อที่แสดง")
    if len(d.get("password") or "") < 8:
        raise AppError("รหัสผ่านต้องยาวอย่างน้อย 8 ตัว")
    if c.execute("SELECT 1 FROM users WHERE username=?", [norm(d["username"])]).fetchone():
        raise AppError("มีชื่อผู้ใช้นี้แล้ว")
    if not str(d.get("branch_id") or "").isdecimal() or not c.execute("SELECT 1 FROM branches WHERE id=?", [int(d["branch_id"])]).fetchone():
        raise AppError("เลือกสาขา")
    c.execute("INSERT INTO users(username,name,pw,role,branch_id) VALUES(?,?,?,?,?)",
              [norm(d["username"]), norm(d["name"]), hash_pw(d["password"]), "owner" if d.get("role") == "owner" else "staff", int(d["branch_id"])])


def edit_user(c, u, uid, d):
    """ผู้ดูแลระบบแก้บัญชี: ชื่อผู้ใช้ สาขา สิทธิ์ รหัสผ่าน ; ห้ามปิดหรือลดสิทธิ์ตัวเอง จึงเหลือผู้ดูแลอย่างน้อยหนึ่งคนเสมอ"""
    old = c.execute("SELECT * FROM users WHERE id=?", [uid]).fetchone()
    if not old:
        raise AppError("ไม่พบบัญชีนี้")
    v = {k: norm(d[k]) if k in d else old[k] for k in ("username", "name")}
    v["role"] = ("owner" if d["role"] == "owner" else "staff") if "role" in d else old["role"]
    v["active"] = int(bool(d["active"])) if "active" in d else old["active"]
    try:
        v["branch_id"] = int(d["branch_id"]) if "branch_id" in d else old["branch_id"]
    except (TypeError, ValueError):
        v["branch_id"] = 0
    if not v["username"] or not v["name"]:
        raise AppError("กรอกชื่อผู้ใช้และชื่อที่แสดง")
    if not c.execute("SELECT 1 FROM branches WHERE id=?", [v["branch_id"]]).fetchone():
        raise AppError("เลือกสาขา")
    if uid == u["id"] and (v["role"] != "owner" or not v["active"]):
        raise AppError("ลดสิทธิ์หรือปิดบัญชีของตัวเองไม่ได้")
    if c.execute("SELECT 1 FROM users WHERE username=? AND id<>?", [v["username"], uid]).fetchone():
        raise AppError("มีชื่อผู้ใช้นี้แล้ว")
    c.execute("UPDATE users SET username=?,name=?,role=?,active=?,branch_id=? WHERE id=?", [*(v[k] for k in ("username", "name", "role", "active", "branch_id")), uid])
    if d.get("password"):
        if len(d["password"]) < 8:
            raise AppError("รหัสผ่านต้องยาวอย่างน้อย 8 ตัว")
        c.execute("UPDATE users SET pw=? WHERE id=?", [hash_pw(d["password"]), uid])
    c.execute("DELETE FROM sessions WHERE user_id=? AND token<>?", [uid, u["token"]])  # สิทธิ์ใหม่มีผลทันที
    log(c, u, "แก้ไขบัญชีผู้ใช้", {**{k: x for k, x in v.items()}, "password_changed": bool(d.get("password"))})


def log(c, u, action, detail):
    c.execute("INSERT INTO audit_log(id,at,user_id,action,detail) VALUES(?,?,?,?,?)",
              [new_id(c, "audit_log"), now(), u["id"], action, detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)])


# ---------- สาขา ----------
BRANCH_FIELDS = ("name", "company", "tax_branch", "address", "phone", "tax_id")


def branch_values(c, d, bid=0):
    v = {k: norm(d.get(k)) for k in BRANCH_FIELDS}
    if not v["name"]:
        raise AppError("กรอกชื่อสาขา")
    if v["tax_branch"] and not re.fullmatch(r"[0-9]{5}", v["tax_branch"]):
        raise AppError("เลขสาขาภาษีต้องเป็นตัวเลข 5 หลัก เช่น 00003")
    for b in c.execute("SELECT * FROM branches WHERE id<>?", [bid]):
        if b["name"].casefold() == v["name"].casefold():  # รายงานแยกยอดตามชื่อสาขา
            raise AppError(f"มีสาขาชื่อ {v['name']} อยู่แล้ว")
        # แต่ละสาขารันเลขใบเสร็จของตัวเอง ถ้าเลขสาขาภาษีซ้ำ เลขเอกสารจะซ้ำกัน
        if v["tax_branch"] and (b["tax_id"], b["tax_branch"]) == (v["tax_id"], v["tax_branch"]):
            raise AppError(f"เลขสาขาภาษี {v['tax_branch']} ใช้กับสาขา {b['name']} แล้ว")
    return v


def add_branch(c, u, d):
    v = branch_values(c, d)
    code = norm(d.get("code")).upper()
    if not code:
        n = 3
        while c.execute("SELECT 1 FROM branches WHERE code=?", [f"B{n}"]).fetchone():
            n += 1
        code = f"B{n}"
    if not re.fullmatch(r"[A-Z0-9]{2,8}", code):
        raise AppError("รหัสย่อใช้ตัวอักษรอังกฤษหรือตัวเลข 2-8 ตัว")
    if c.execute("SELECT 1 FROM branches WHERE code=?", [code]).fetchone():
        raise AppError(f"รหัสย่อ {code} มีสาขาอื่นใช้แล้ว")
    bid = c.execute("INSERT INTO branches(code,name,company,tax_branch,address,phone,tax_id) VALUES(?,?,?,?,?,?,?)", [code, *v.values()]).lastrowid
    log(c, u, "เพิ่มสาขา", {"code": code, **v})
    return bid


def used_branches(c):
    """สาขาที่มีพนักงานหรือรายการแล้ว จะลบไม่ได้"""
    return {r[0] for r in c.execute("""SELECT branch_id FROM users UNION SELECT branch_id FROM sales UNION SELECT branch_id FROM stock_moves
        UNION SELECT branch_id FROM jobs UNION SELECT branch_id FROM customers WHERE branch_id IS NOT NULL UNION SELECT from_branch FROM transfers UNION SELECT to_branch FROM transfers UNION SELECT branch_id FROM sync_nodes""")}


def delete_branch(c, u, bid):
    b = c.execute("SELECT * FROM branches WHERE id=?", [bid]).fetchone()
    if not b:
        raise AppError("ไม่พบสาขานี้")
    if bid in used_branches(c):
        raise AppError("ลบไม่ได้ เพราะสาขานี้มีเจ้าหน้าที่ ลูกค้า หรือรายการแล้ว")
    # ผู้ดูแลระบบที่กำลังเปิดดูสาขานี้อยู่ ให้กลับไปสาขาประจำของตัวเอง
    c.execute("UPDATE sessions SET branch_id=(SELECT branch_id FROM users WHERE id=user_id) WHERE branch_id=?", [bid])
    c.execute("DELETE FROM doc_sequences WHERE branch_id=?", [bid])
    c.execute("DELETE FROM branches WHERE id=?", [bid])
    log(c, u, "ลบสาขา", {"code": b["code"], "name": b["name"]})


# ---------- เลขที่เอกสาร ----------
# เลขใบเสร็จของแต่ละสาขาตามเล่มเดิมใน Excel: (คำขึ้นต้น, จำนวนหลัก) ; สาขาที่ไม่อยู่ในนี้ใช้ BC 4 หลัก
RECEIPT_NO = {"SPO": ("SP", 5)}


def next_no(c, branch, kind, day):
    p, tr = period(day), "TR"
    if kind == "transfer" and sync.node(c):  # เลขใบโอนใช้ร่วมกันทุกสาขา เครื่องประจำสาขาจึงใส่รหัสสาขานำหน้ากันซ้ำ
        branch = sync.node(c)
        tr = f"TR-{c.execute('SELECT code FROM branches WHERE id=?', [branch]).fetchone()[0]}-"
    n = c.execute("""INSERT INTO doc_sequences VALUES(?,?,?,1) ON CONFLICT(branch_id,kind,period)
                     DO UPDATE SET last_no=last_no+1 RETURNING last_no""", [branch, kind, p]).fetchone()[0]
    code = c.execute("SELECT code FROM branches WHERE id=?", [branch]).fetchone()
    pre, w = RECEIPT_NO.get(code[0].upper() if code else "", ("BC", 4))
    return {"sale": f"{p}{n:06d}", "receipt": f"{pre}{p}{n:0{w}d}", "tax": f"RC{p}{n:05d}",
            "transfer": f"{tr}{p}{n:04d}", "job": f"JB{p}{n:04d}"}[kind]


# ---------- ลูกค้า ----------
def cust_name(r):
    return norm(f"{r['first_name']} {r['last_name']}")


def cust_address(r):
    a = norm(" ".join([r["addr1"], r["addr2"], r["province"], r["postcode"]]))
    return norm(a + (f" โทร.{r['phone']}" if r["phone"] else ""))


def visible(u):
    """เงื่อนไข SQL ของลูกค้าที่ผู้ใช้เห็นได้: เจ้าของเห็นทุกคน พนักงานเห็นเฉพาะลูกค้าที่สาขาตัวเองบันทึกหรือเคยขาย/รับงานให้"""
    if u["role"] == "owner":
        return "1=1", []
    return """(customers.branch_id=? OR customers.code=? OR customers.id IN(SELECT customer_id FROM sales WHERE branch_id=?
        UNION SELECT x.customer_id FROM sale_lines x JOIN sales s ON s.id=x.sale_id WHERE s.branch_id=? AND x.customer_id IS NOT NULL
        UNION SELECT customer_id FROM jobs WHERE branch_id=?))""", [u["branch_id"], WALKIN] + [u["branch_id"]] * 3


def get_customer(c, u, cid):
    w, a = visible(u)
    r = c.execute(f"SELECT * FROM customers WHERE id=? AND {w}", [cid, *a]).fetchone()
    if not r:
        raise AppError("ไม่พบลูกค้า")
    return r


def save_customer(c, u, d, cid=None):
    v = [norm(d.get(k)) for k in CUST]
    if not v[0]:
        raise AppError("กรอกชื่อลูกค้า")
    if cid:
        sync.guard(c, get_customer(c, u, cid)["branch_id"])
        c.execute(f"UPDATE customers SET {','.join(k + '=?' for k in CUST)} WHERE id=?", v + [cid])
        return cid
    sync.guard(c, u["branch_id"])
    if sync.node(c):
        pre = c.execute("SELECT code FROM branches WHERE id=?", [u["branch_id"]]).fetchone()[0] + "-"
        n = c.execute("SELECT COALESCE(MAX(CAST(substr(code,?) AS INTEGER)),0)+1 FROM customers WHERE code GLOB ?", [len(pre) + 1, pre + "[0-9]" * 5]).fetchone()[0]
        return _add_customer(c, u, f"{pre}{n:05d}", v)
    code = c.execute("SELECT COALESCE(MAX(CAST(code AS INTEGER)),100000)+1 FROM customers WHERE code NOT GLOB '*[^0-9]*' AND CAST(code AS INTEGER)<900000").fetchone()[0]
    if code >= 900000:
        raise AppError("รหัสลูกค้าเต็มช่วงแล้ว")
    return _add_customer(c, u, str(code), v)


def _add_customer(c, u, code, v):
    return c.execute(f"INSERT INTO customers(id,branch_id,code,{','.join(CUST)}) VALUES(?,?,?{',?' * len(CUST)})", [new_id(c, "customers"), u["branch_id"], code] + v).lastrowid


def save_rx(c, cid, d):
    sync.guard(c, c.execute("SELECT branch_id FROM customers WHERE id=?", [cid]).fetchone()[0])
    v = [norm(d.get(k)) for k in RX]
    if not any(v[1:]):
        raise AppError("ยังไม่ได้กรอกค่าสายตา")
    return c.execute(f"INSERT INTO prescriptions(customer_id,{','.join(RX)}) VALUES(?{',?' * len(RX)})", [cid] + v).lastrowid


# ---------- สินค้า / สต็อก ----------
def balance(c, branch, lot_id):
    return c.execute("SELECT COALESCE(SUM(qty),0) FROM stock_moves WHERE lot_id=? AND branch_id=?", [lot_id, branch]).fetchone()[0]


def move(c, u, branch, lot_id, qty, kind, **k):
    c.execute("INSERT INTO stock_moves(id,branch_id,lot_id,qty,kind,unit_cost,ref,box,note,sale_id,transfer_id,at,by_name) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
              [new_id(c, "stock_moves"), branch, lot_id, qty, kind, k.get("cost"), norm(k.get("ref")), norm(k.get("box")), norm(k.get("note")), k.get("sale"), k.get("transfer"), now(), u["name"]])


def product_info(c, branch, rows, owner):
    """พนักงานเห็นจำนวนและราคาที่ขายครั้งก่อนของสาขาตัวเองเท่านั้น"""
    out = []
    for p in rows:
        lots = [dict(r) for r in c.execute("""SELECT l.id,l.lot,l.cost,COALESCE((SELECT SUM(qty) FROM stock_moves m WHERE m.lot_id=l.id AND m.branch_id=?),0) bal
                 FROM lots l WHERE product_id=? ORDER BY l.lot<>'',l.id""", [branch, p["id"]])]
        last = c.execute("""SELECT x.price FROM sale_lines x JOIN lots l ON l.id=x.lot_id JOIN sales s ON s.id=x.sale_id
                 WHERE l.product_id=? AND x.price>0 AND s.status='ok' AND (? OR s.branch_id=?) ORDER BY s.created_at DESC,x.id DESC LIMIT 1""", [p["id"], bool(owner), branch]).fetchone()
        if not owner:
            for l in lots:
                l.pop("cost")
        out.append({**dict(p), "lots": lots, "stock": sum(l["bal"] for l in lots), "last_price": last[0] if last else None})
    return out


def find_products(c, branch, q, owner, limit=15):
    q = norm(q)
    like = f"%{q}%"
    rows = c.execute("""SELECT * FROM products WHERE active=1 AND (code LIKE ? OR name LIKE ? OR model LIKE ?
         OR id IN(SELECT l.product_id FROM stock_moves m JOIN lots l ON l.id=m.lot_id WHERE m.box=? AND m.box<>'' AND (? OR m.branch_id=?)))
         ORDER BY code=? DESC, code LIKE ? DESC, name LIMIT ?""", [like, like, like, q, bool(owner), branch, q, q + "%", limit]).fetchall()
    return product_info(c, branch, rows, owner)


def receive(c, u, branch, d):
    """รับเข้า / ตัดออก = เพิ่มแถวในชีต 000 ; สร้างสินค้าใหม่ให้อัตโนมัติถ้ายังไม่มีรหัส"""
    sync.guard(c, branch)
    code, lot = norm(d.get("code")), norm(d.get("lot"))
    try:
        qty = int(d.get("qty") or 0)
    except ValueError:
        raise AppError("จำนวนต้องเป็นจำนวนเต็ม")
    kind = d.get("kind") if d.get("kind") in ("receive", "out") else "receive"
    if not code or qty <= 0:
        raise AppError("กรอกรหัสสินค้าและจำนวนที่มากกว่า 0")
    cost, has_cost = satang(d.get("cost"), "ต้นทุน"), str(d.get("cost") or "").strip() != ""
    if cost < 0 or satang(d.get("list_price")) < 0:
        raise AppError("ราคาต้องไม่ติดลบ")
    p = c.execute("SELECT * FROM products WHERE code=?", [code]).fetchone()
    if not p:
        if kind == "out":
            raise AppError("ไม่พบรหัสสินค้านี้")
        if not norm(d.get("name")):
            raise AppError("สินค้าใหม่ ต้องกรอกชื่อสินค้า")
        pid = c.execute("INSERT INTO products(code,name,category,model,supplier,list_price) VALUES(?,?,?,?,?,?)",
                        [code, norm(d["name"]), norm(d.get("category")), norm(d.get("model")) or norm(d["name"]), norm(d.get("supplier")), satang(d.get("list_price"), "ราคาขาย")]).lastrowid
    else:
        pid = p["id"]
        if not p["track_stock"]:
            raise AppError("รหัสนี้ไม่นับสต็อก")
        if kind == "receive" and str(d.get("list_price") or "").strip() and satang(d["list_price"], "ราคาขาย") != p["list_price"]:
            if p["list_price"] and sync.node(c):
                raise AppError("สินค้านี้มีราคาขายแล้ว แก้ราคาได้ที่เครื่องแอดมินเท่านั้น เว้นช่องราคาขายว่างไว้แล้วบันทึกใหม่")
            c.execute("UPDATE products SET list_price=? WHERE id=?", [satang(d["list_price"], "ราคาขาย"), pid])
    l = c.execute("SELECT * FROM lots WHERE product_id=? AND lot=?", [pid, lot]).fetchone()
    if not l:
        if kind == "out":
            raise AppError("ไม่พบ Lot นี้")
        lid = c.execute("INSERT INTO lots(product_id,lot,cost) VALUES(?,?,?)", [pid, lot, cost]).lastrowid
    else:
        lid = l["id"]
        if kind == "receive" and has_cost:
            c.execute("UPDATE lots SET cost=? WHERE id=?", [cost, lid])
    move(c, u, branch, lid, qty if kind == "receive" else -qty, kind, cost=cost if has_cost else None, ref=d.get("ref"), box=d.get("box"), note=d.get("note"))
    return pid


def count_stock(c, u, branch, lot_id, counted, note):
    sync.guard(c, branch)
    diff = int(counted) - balance(c, branch, lot_id)
    if diff:
        move(c, u, branch, lot_id, diff, "adjust", note=note or f"นับได้ {int(counted)}")
    return diff


# ---------- การขาย ----------
def _lines(c, u, d, old_cost):
    out = []
    for i, x in enumerate(d.get("lines") or [], 1):
        l = c.execute("SELECT l.*,p.name,p.track_stock,p.code FROM lots l JOIN products p ON p.id=l.product_id WHERE l.id=?", [x.get("lot_id")]).fetchone()
        if not l:
            raise AppError(f"บรรทัด {i}: ไม่พบสินค้า")
        try:
            qty = int(x.get("qty"))
        except (TypeError, ValueError):
            raise AppError(f"บรรทัด {i}: จำนวนต้องเป็นจำนวนเต็ม")
        price, disc = satang(x.get("price"), "ราคาขาย"), satang(x.get("discount"), "ส่วนลด")
        if qty == 0 or abs(qty) > 100000 or price < 0:
            raise AppError(f"บรรทัด {i}: ราคาหรือจำนวนไม่ถูกต้อง")
        if qty < 0 and l["track_stock"] and u["role"] != "owner":
            raise AppError(f"บรรทัด {i}: จำนวนติดลบใช้ได้เฉพาะการหักมัดจำ")
        gross = price * qty
        if disc < 0 or disc > max(gross, 0):
            raise AppError(f"บรรทัด {i}: ส่วนลดมากกว่าราคา")
        cust = None
        if norm(x.get("customer_code")):
            w, a = visible(u)
            r = c.execute(f"SELECT id FROM customers WHERE code=? AND {w}", [norm(x["customer_code"]), *a]).fetchone()
            if not r:
                raise AppError(f"บรรทัด {i}: ไม่พบรหัสลูกค้า {x['customer_code']}")
            cust = r[0]
        out.append(dict(line_no=i, customer_id=cust, lot_id=l["id"], description=norm(x.get("description")) or l["name"], price=price, qty=qty,
                        discount=disc, net=gross - disc, unit_cost=old_cost.get(l["id"], l["cost"]), box=norm(x.get("box")), note=norm(x.get("note")), track=l["track_stock"]))
    if not out:
        raise AppError("ยังไม่มีรายการสินค้า")
    return out


def _payments(d, total):
    out = []
    for p in d.get("payments") or []:
        m, amt, card = p.get("method"), satang(p.get("amount")), norm(p.get("card_last4"))
        if m not in METHODS:
            raise AppError("เลือกวิธีชำระเงิน")
        if amt == 0:
            continue
        if m == "card" and not (len(card) == 4 and card.isdecimal()):
            raise AppError("บัตรเครดิต: กรอกเลข 4 ตัวท้าย")
        out.append((m, amt, card if m == "card" else ""))
    if sum(p[1] for p in out) != total:
        raise AppError("ยอดชำระไม่เท่ากับยอดสุทธิ")
    return out


def _write(c, u, sid, branch, lines, pays, doc):
    for x in lines:
        t = x.pop("track")
        c.execute(f"INSERT INTO sale_lines(sale_id,{','.join(x)}) VALUES(?{',?' * len(x)})", [sid, *x.values()])
        if t:
            move(c, u, branch, x["lot_id"], -x["qty"], "sale", sale=sid, ref=doc)
    c.executemany("INSERT INTO payments(sale_id,method,amount,card_last4) VALUES(?,?,?,?)", [(sid, *p) for p in pays])


def _undo_stock(c, u, s, note):
    for r in c.execute("SELECT lot_id,SUM(qty) q FROM stock_moves WHERE sale_id=? GROUP BY lot_id HAVING q<>0", [s["id"]]).fetchall():
        move(c, u, s["branch_id"], r["lot_id"], -r["q"], "sale_undo", sale=s["id"], ref=s["doc_no"], note=note)


def _customer(c, u, d):
    if not d.get("customer_id"):
        raise AppError("เลือกลูกค้า")
    return get_customer(c, u, d["customer_id"])["id"]


def _sale_date(u, d, keep=None):
    day = iso(d.get("sale_date") or keep or today(), "วันขาย")
    if day > today():
        raise AppError("วันขายเป็นวันล่วงหน้าไม่ได้")
    if day not in (today(), keep) and u["role"] != "owner":
        raise AppError("ห้ามออกเอกสารย้อนหลัง (เฉพาะผู้ดูแลระบบทำได้)")
    return day


def _free_sale_id(c):
    """เลขภายในของบิลใหม่ ; ข้ามเลขที่ยังมีรายการค้างอยู่ (เช่น มีคนลบบิลด้วยโปรแกรมอื่น) ไม่ให้บิลใหม่ชนหรือรับของบิลเก่ามา"""
    lo, hi = sync.id_range(c)
    return 1 + max(c.execute(f"SELECT COALESCE(MAX({k}),?) FROM {t} WHERE {k}>=? AND {k}<?", [lo, lo, hi]).fetchone()[0]
                   for t, k in (("sales", "id"), ("sale_lines", "sale_id"), ("payments", "sale_id"), ("stock_moves", "sale_id")))


def create_sale(c, u, branch, d):
    sync.guard(c, branch)
    token = norm(d.get("client_token")) or None
    if token:  # เน็ตหลุดแล้วกดซ้ำ จะได้บิลเดิม ไม่เกิดบิลซ้ำ
        r = c.execute("SELECT id FROM sales WHERE client_token=? AND branch_id=?", [token, branch]).fetchone()
        if r:
            return r[0]
    day, cust = _sale_date(u, d), _customer(c, u, d)
    lines = _lines(c, u, d, {})
    total = sum(x["net"] for x in lines)
    pays = _payments(d, total)
    doc = next_no(c, branch, "sale", day)
    sid = c.execute("INSERT INTO sales(id,branch_id,doc_no,sale_date,customer_id,total,created_at,created_by,client_token) VALUES(?,?,?,?,?,?,?,?,?)",
                    [_free_sale_id(c), branch, doc, day, cust, total, now(), u["id"], token]).lastrowid
    _write(c, u, sid, branch, lines, pays, doc)
    if d.get("receipt"):
        issue(c, u, sid, "receipt")
    if d.get("tax"):
        issue(c, u, sid, "tax")
    return sid


def get_sale(c, sid, u=None):
    s = c.execute("SELECT * FROM sales WHERE id=?", [sid]).fetchone()
    if not s or (u and u["role"] != "owner" and s["branch_id"] != u["branch_id"]):
        raise AppError("ไม่พบบิลนี้")
    return s


def update_sale(c, u, sid, d):
    s = get_sale(c, sid, u)
    sync.guard(c, s["branch_id"])
    if s["status"] == "void":
        raise AppError("บิลนี้ยกเลิกแล้ว")
    if s["receipt_no"] or s["tax_no"]:
        raise AppError("ออกใบเสร็จ/ใบกำกับภาษีแล้ว แก้ไขไม่ได้ ให้ยกเลิกบิลแล้วออกใหม่")
    if u["role"] != "owner" and s["sale_date"] != today():
        raise AppError("แก้ไขได้เฉพาะบิลของวันนี้ (นอกนั้นให้ผู้ดูแลระบบแก้)")
    day = _sale_date(u, d, s["sale_date"])
    if period(day) != period(s["sale_date"]):
        raise AppError("เปลี่ยนวันขายข้ามเดือนไม่ได้ เพราะเลขที่เอกสารผูกกับเดือน")
    old = c.execute("SELECT * FROM sale_lines WHERE sale_id=? ORDER BY line_no", [sid]).fetchall()
    cust = _customer(c, u, d)
    lines = _lines(c, u, d, {r["lot_id"]: r["unit_cost"] for r in old})
    total = sum(x["net"] for x in lines)
    pays = _payments(d, total)
    log(c, u, "แก้ไขบิล", {"doc": s["doc_no"], "before": {**dict(s), "lines": [dict(r) for r in old],
        "payments": [dict(r) for r in c.execute("SELECT * FROM payments WHERE sale_id=?", [sid])]}})
    _undo_stock(c, u, s, "แก้ไขบิล")
    c.execute("DELETE FROM sale_lines WHERE sale_id=?", [sid])
    c.execute("DELETE FROM payments WHERE sale_id=?", [sid])
    c.execute("UPDATE sales SET customer_id=?,sale_date=?,total=? WHERE id=?", [cust, day, total, sid])
    _write(c, u, sid, s["branch_id"], lines, pays, s["doc_no"])
    return sid


def void_sale(c, u, sid, reason):
    s = get_sale(c, sid, u)
    sync.guard(c, s["branch_id"])
    if s["status"] == "void":
        raise AppError("บิลนี้ยกเลิกแล้ว")
    if not norm(reason):
        raise AppError("ระบุเหตุผลที่ยกเลิก")
    if u["role"] != "owner" and s["sale_date"] != today():
        raise AppError("ยกเลิกได้เฉพาะบิลของวันนี้ (นอกนั้นให้ผู้ดูแลระบบยกเลิก)")
    _undo_stock(c, u, s, "ยกเลิกบิล")
    c.execute("UPDATE sales SET status='void',void_reason=? WHERE id=?", [norm(reason), sid])
    log(c, u, "ยกเลิกบิล", {"doc": s["doc_no"], "reason": norm(reason)})


def issue(c, u, sid, kind):
    """ออกเลขใบเสร็จ (BC หรือ SP ของสาขา SPO) หรือใบกำกับภาษีอย่างย่อ (RC) ; วันที่เอกสาร = วันที่ออกจริง ห้ามย้อนหลัง"""
    s = get_sale(c, sid, u)
    sync.guard(c, s["branch_id"])
    col = "receipt" if kind == "receipt" else "tax"
    if s["status"] == "void":
        raise AppError("บิลนี้ยกเลิกแล้ว")
    if s[col + "_no"]:
        return s[col + "_no"]
    if s["receipt_no"] or s["tax_no"]:
        raise AppError("บิลนี้ออกเอกสารภาษีไปแล้ว ออกซ้ำอีกแบบไม่ได้")
    b = c.execute("SELECT * FROM branches WHERE id=?", [s["branch_id"]]).fetchone()
    if not (b["address"] and b["tax_branch"] and b["tax_id"]):
        raise AppError(f"สาขา {b['name']} ยังไม่มีที่อยู่/เลขสาขาภาษี ให้ผู้ดูแลระบบกรอกในหน้าผู้ใช้และสาขาก่อน")
    no = next_no(c, s["branch_id"], col, today())
    c.execute(f"UPDATE sales SET {col}_no=?,{col}_date=? WHERE id=?", [no, today(), sid])
    return no


# ---------- โอนสินค้าระหว่างสาขา ----------
def send_transfer(c, u, branch, d):
    sync.guard(c, branch)
    to = int(d.get("to_branch") or 0)
    if to == branch or not c.execute("SELECT 1 FROM branches WHERE id=?", [to]).fetchone():
        raise AppError("เลือกสาขาปลายทาง")
    want = {}
    for x in d.get("lines") or []:
        want[int(x["lot_id"])] = want.get(int(x["lot_id"]), 0) + int(x["qty"])
    if not want or min(want.values()) <= 0:
        raise AppError("กรอกรายการและจำนวนที่จะโอน")
    doc = next_no(c, 0, "transfer", today())
    tid = c.execute("INSERT INTO transfers(id,doc_no,from_branch,to_branch,note,sent_at,sent_by) VALUES(?,?,?,?,?,?,?)", [new_id(c, "transfers"), doc, branch, to, norm(d.get("note")), now(), u["id"]]).lastrowid
    for lot, q in want.items():
        l = c.execute("SELECT p.code,p.track_stock FROM lots l JOIN products p ON p.id=l.product_id WHERE l.id=?", [lot]).fetchone()
        if not l or not l["track_stock"]:
            raise AppError("มีรายการที่โอนไม่ได้")
        if balance(c, branch, lot) < q:
            raise AppError(f"{l['code']}: มีไม่พอโอน (เหลือ {balance(c, branch, lot)})")
        c.execute("INSERT INTO transfer_lines(transfer_id,lot_id,qty) VALUES(?,?,?)", [tid, lot, q])
        move(c, u, branch, lot, -q, "transfer_out", transfer=tid, ref=doc, note=d.get("note"))
    return tid


def finish_transfer(c, u, tid, action):
    t = c.execute("SELECT * FROM transfers WHERE id=?", [tid]).fetchone()
    if not t or t["status"] != "sent":
        raise AppError("ใบโอนนี้ดำเนินการไปแล้ว")
    side = t["to_branch"] if action == "receive" else t["from_branch"]
    if u["role"] != "owner" and u["branch_id"] != side:
        raise AppError("ต้องเป็นสาขาปลายทางจึงจะรับได้" if action == "receive" else "ต้องเป็นสาขาต้นทางจึงจะยกเลิกได้")
    sync.guard(c, side)
    if action != "receive" and sync.handed_out(c, t):
        raise AppError("ใบโอนนี้ส่งถึงระบบของปลายทางแล้ว ยกเลิกไม่ได้ ให้ปลายทางกดรับของ แล้วทำใบโอนส่งกลับมา")
    for x in c.execute("SELECT * FROM transfer_lines WHERE transfer_id=?", [tid]).fetchall():
        move(c, u, side, x["lot_id"], x["qty"], "transfer_in", transfer=tid, ref=t["doc_no"], note="" if action == "receive" else "ยกเลิกการโอน")
    c.execute("UPDATE transfers SET status=?,done_at=?,done_by=? WHERE id=?", ["received" if action == "receive" else "cancelled", now(), u["id"], tid])


# ---------- ใบรับสินค้า ----------
def create_job(c, u, branch, d):
    sync.guard(c, branch)
    cust, price, dep = _customer(c, u, d), satang(d.get("price")), satang(d.get("deposit"))
    if price < 0 or dep < 0 or dep > price:
        raise AppError("มัดจำต้องไม่เกินราคา")
    due = iso(d["due_date"], "วันรับสินค้า") if d.get("due_date") else ""
    rx = {k: norm(d.get(k)) for k in RX + ["seg_h", "r2", "r2_cyl", "r2_ax", "r2_va", "r2_add", "l2", "l2_cyl", "l2_ax", "l2_va", "l2_add"] if norm(d.get(k))}
    return c.execute("""INSERT INTO jobs(id,branch_id,doc_no,customer_id,order_date,due_date,rx,frame,frame_no,lens,lens_no,price,deposit,note,examiner)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", [new_id(c, "jobs"), branch, next_no(c, branch, "job", today()), cust, today(), due, json.dumps(rx, ensure_ascii=False),
        norm(d.get("frame")), norm(d.get("frame_no")), norm(d.get("lens")), norm(d.get("lens_no")), price, dep, norm(d.get("note")), norm(d.get("examiner"))]).lastrowid


# ---------- รายงาน ----------
SALE_SQL = """SELECT s.*,b.code branch,b.name branch_name,k.code cust_code,k.first_name,k.last_name,
  (SELECT group_concat(method||':'||card_last4,',') FROM payments p WHERE p.sale_id=s.id) pays
  FROM sales s JOIN branches b ON b.id=s.branch_id JOIN customers k ON k.id=s.customer_id"""


def pay_text(pays):
    out = []
    for p in (pays or "").split(","):
        if p:
            m, card = p.split(":")
            out.append(METHODS[m] + (f" ({card})" if card else ""))
    return " + ".join(out)


def report(c, branch, d1, d2):
    """branch=None คือรวมทุกสาขา"""
    w, a = "s.status='ok' AND s.sale_date BETWEEN ? AND ?", [d1, d2]
    if branch:
        w, a = w + " AND s.branch_id=?", a + [branch]
    q = lambda sql: [dict(r) for r in c.execute(sql.replace("{w}", w), a)]
    days = {(r["day"], r["branch"]): {**r, **dict.fromkeys(METHODS, 0)} for r in q("""SELECT s.sale_date day,b.name branch,COUNT(*) bills,SUM(s.total) total,
        SUM(s.remitted IS NULL) unsent FROM sales s JOIN branches b ON b.id=s.branch_id WHERE {w} GROUP BY 1,2 ORDER BY 1,2""")}
    for r in q("""SELECT s.sale_date day,b.name branch,p.method,SUM(p.amount) amt FROM payments p JOIN sales s ON s.id=p.sale_id JOIN branches b ON b.id=s.branch_id
                  WHERE {w} GROUP BY 1,2,3"""):
        days[r["day"], r["branch"]][r["method"]] = r["amt"]
    base = "FROM sale_lines x JOIN sales s ON s.id=x.sale_id JOIN lots l ON l.id=x.lot_id JOIN products p ON p.id=l.product_id"
    cats = q(f"SELECT COALESCE(NULLIF(p.category,''),'ไม่ระบุ') name,SUM(x.qty) qty,SUM(x.net) net,SUM(x.unit_cost*x.qty) cost {base} WHERE {{w}} GROUP BY 1 HAVING net<>0 OR cost<>0 ORDER BY net DESC")
    top = q(f"SELECT p.code,p.name,SUM(x.qty) qty,SUM(x.net) net {base} WHERE {{w}} AND x.net<>0 GROUP BY p.id ORDER BY net DESC LIMIT 15")
    nocost = q(f"SELECT COUNT(*) n,COALESCE(SUM(x.net),0) net {base} WHERE {{w}} AND x.unit_cost=0 AND x.net>0")[0]
    rows = list(days.values())
    tot = {k: sum(r[k] for r in rows) for k in ["bills", "total", *METHODS]}
    return dict(days=rows, cats=cats, top=top, nocost=nocost, tot=tot, cost=sum(r["cost"] for r in cats))
