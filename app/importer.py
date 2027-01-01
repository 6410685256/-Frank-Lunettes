"""นำเข้าไฟล์ Excel เดิม:  python -m app.importer "ยอดขาย12-2569.xlsx" --branch BN
   --sales-only  นำเข้าเฉพาะบิลย้อนหลังของเดือนอื่น โดยไม่กระทบสต็อก"""
import argparse, io, json, re, sys, warnings
from collections import defaultdict
from datetime import datetime
from pathlib import Path
import openpyxl
from . import db, sync
from .db import norm, now
from .services import CUST, RX, _free_sale_id

P, C, S = "000-รายการสินค้า", "001-ประวัติลูกค้า", "002-รายการขาย"
FIX = {"คอลแทคเลนส์": "คอนแทคเลนส์", "optical": "OPTICAL"}


def read(ws):
    ws.reset_dimensions()
    for n, r in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if any(v is not None for v in r):
            yield n, (list(r) + [None] * 70)[:70]


def num(v):
    if isinstance(v, (int, float)):
        return v
    try:
        return float(norm(v).replace(",", ""))
    except ValueError:
        return None


def money(v):
    return db.satang(round(num(v) or 0, 4))


def text(v):
    v = norm(v)
    return "" if v.startswith("#N/A") or v.startswith("#VALUE") else v


def columns(ws):
    """ตำแหน่งคอลัมน์ที่แต่ละสาขาวางสลับกัน ดูจากหัวตาราง ; ไม่เจอหัว = ตำแหน่งของไฟล์บางนา"""
    ws.reset_dimensions()
    return [norm(v) for v in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]


def gift_amount(rows):
    """บิลที่จ่ายด้วยบัตรของขวัญบางส่วน: ช่อง Gift Card พิมพ์เป็นยอดเงินของทั้งบิล"""
    return next((money(r[15]) for _, r in rows if num(r[15])), 0)


def run(path, branch_code, sales_only=False):
    warnings.simplefilter("ignore")
    db.init()
    rep = {"notes": []}
    note = rep["notes"].append
    raw = Path(path).read_bytes()  # อ่านเข้าหน่วยความจำ ไม่เปิดไฟล์ค้างไว้
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    if missing := [n for n in (P, C, S) if n not in wb.sheetnames]:
        raise db.AppError("ไฟล์นี้ไม่มีชีต " + ", ".join(missing))
    sheets = {n: list(read(wb[n])) for n in (P, C, S)}
    hs, hc = columns(wb[S]), columns(wb[C])
    i_cost = hs.index("ต้นทุน") if "ต้นทุน" in hs else 25
    i_note = hs.index("หมายเหตุ") if "หมายเหตุ" in hs else 26
    type_first = "Type" in hc and hc.index("Type") == 11  # SPO วาง Type ก่อนวันที่
    # ช่อง "ขาย" (D) ที่เป็นสูตร = ยอดขายเดือนนี้ ซึ่งจะถูกหักจากบิลอยู่แล้ว ; ที่พิมพ์มือ = ถือเป็นยอดหักถาวร
    auto_sold = set()
    if not sales_only:
        ws = openpyxl.load_workbook(io.BytesIO(raw), read_only=True)[P]
        auto_sold = {n for n, r in read(ws) if str(r[3] or "").startswith("=")}
    c = db.connect()
    with db.tx(c):
        b = c.execute("SELECT * FROM branches WHERE code=?", [branch_code]).fetchone()
        if not b:
            raise db.AppError(f"ไม่พบสาขา {branch_code}")
        bid = b["id"]
        sync.hub_only(c)
        sync.guard(c, bid)
        if not sales_only and c.execute("SELECT 1 FROM stock_moves WHERE branch_id=? AND kind='import'", [bid]).fetchone():
            raise db.AppError("สาขานี้เคยนำเข้าสต็อกแล้ว ให้เลือกเอาเฉพาะบิล")

        # ---- ลูกค้า ----
        cmap, blank, made = {}, 0, 0
        for n, r in sheets[C]:
            code, first, last = norm(r[0]), norm(r[1]), norm(r[2])
            if not code or not (first or last):
                blank += bool(code)
                continue
            key = code
            old = c.execute("SELECT * FROM customers WHERE code=?", [code]).fetchone()
            if old and (old["first_name"], old["last_name"]) == (first or last, last if first else "") and code not in cmap:
                cmap[code] = old["id"]
                continue
            if old:  # รหัสซ้ำแต่คนละคน (VLOOKUP เดิมเห็นแค่แถวแรก)
                k = 2
                pre = code if code in cmap else f"{branch_code}-{code}"
                code = pre if code not in cmap else f"{pre}-{k}"
                while c.execute("SELECT 1 FROM customers WHERE code=?", [code]).fetchone():
                    code, k = f"{pre}-{k}", k + 1
                note(f"รหัสลูกค้า {key} ซ้ำ (แถว {n}) เก็บเป็น {code}")
            cid = c.execute(f"INSERT INTO customers(id,branch_id,code,{','.join(CUST)}) VALUES(?,?,?{',?' * len(CUST)})",
                            [sync.new_id(c, "customers"), bid, code, first or last, last if first else "", *[norm(v) for v in r[3:9]], "", ""]).lastrowid
            cmap.setdefault(key, cid)
            made += 1
            for g in range(4):  # 4 ชุดคอลัมน์ J:X, Y:AM, AN:BB, BC:BQ
                x = r[9 + g * 15: 24 + g * 15]
                if type_first:
                    x[2], x[3] = x[3], x[2]
                d = x[2]
                x = [norm(v) for v in x]
                if isinstance(d, datetime):
                    x[2] = f"{d.day}/{d.month}/{d.year + (543 if d.year < 2400 else 0)}"
                if any(x):
                    v = dict(zip(["frame", "lens", "exam_date"] + RX[3:], x))
                    c.execute(f"INSERT INTO prescriptions(customer_id,{','.join(v)}) VALUES(?{',?' * len(v)})", [cid, *v.values()])
        rep["customers"], rep["blank_customers"] = made, blank

        # ---- สินค้า / สต็อก ----
        pmap = {r["code"].upper(): r["id"] for r in c.execute("SELECT id,code FROM products")}
        lmap = {(r["product_id"], r["lot"].upper()): r["id"] for r in c.execute("SELECT * FROM lots")}
        costs, latest, moves, odd = defaultdict(set), {}, 0, []

        def lot_id(pid, lot, cost):
            if (pid, lot.upper()) not in lmap:
                lmap[pid, lot.upper()] = c.execute("INSERT INTO lots(product_id,lot,cost) VALUES(?,?,?)", [pid, lot, cost]).lastrowid
            return lmap[pid, lot.upper()]

        for n, r in sheets[P]:
            code = norm(r[0])
            if not code:
                continue
            k = code.upper()
            if k not in pmap:  # เหมือน VLOOKUP: ข้อมูลสินค้ายึดแถวแรกที่เจอ
                cat = norm(r[5])
                pmap[k] = c.execute("INSERT INTO products(code,name,category,model,supplier,track_stock) VALUES(?,?,?,?,?,?)",
                    [code, text(r[1]) or code, FIX.get(cat, FIX.get(cat.lower(), cat)), text(r[6]), text(r[12]), 0 if k in ("OTHER", "DEPOSIT") else 1]).lastrowid
            pid, cost, price = pmap[k], money(r[10]), money(r[11])
            if price:
                latest[pid] = price
            lid = lot_id(pid, norm(r[13]), cost)
            costs[k, norm(r[13]).upper()].add(cost)
            qty, left, sold = num(r[2]), num(r[4]), num(r[3]) or 0
            if left is not None:  # ยึดช่อง "คงเหลือ" ที่ร้านเห็น แล้วบวกยอดขายเดือนนี้กลับ
                qty2 = left + (sold if n in auto_sold else 0)
                if qty2 != (qty or 0):
                    odd.append(f"{n}:{code} จำนวน {norm(r[2]) or '-'} คงเหลือ {norm(r[4])}")
                qty = qty2
            if qty and not sales_only and k not in ("OTHER", "DEPOSIT"):
                extra = [norm(v) for v in r[16:20]]
                box = next((x for x in extra + [norm(r[15])] if re.fullmatch(r"[A-Za-z]{1,3}-\d+", x)), "")
                c.execute("INSERT INTO stock_moves(id,branch_id,lot_id,qty,kind,unit_cost,ref,box,note,at,by_name) VALUES(?,?,?,?,'import',?,?,?,?,?,?)",
                    [sync.new_id(c, "stock_moves"), bid, lid, int(qty), cost, norm(r[15]), box, norm(r[14]) + "".join(f" | {x}" for x in extra if x and x != box) + f" [แถว {n}]", now(), ""])
                moves += 1
        for pid, price in latest.items():
            # ราคาใช้ร่วมกันทุกสาขา: ใส่ให้เฉพาะสินค้าที่ยังไม่มีราคา ไม่ทับราคาที่ตั้งไว้แล้ว
            c.execute("UPDATE products SET list_price=? WHERE id=? AND list_price=0", [price, pid])
        rep["stock_rows_where_typed_balance_was_used"] = odd
        rep["products"], rep["moves"] = len(pmap), moves
        rep["lots_with_mixed_cost"] = sum(len(v) > 1 for v in costs.values())

        # ---- บิลขาย ----
        docs = defaultdict(list)
        for n, r in sheets[S]:
            if norm(r[0]) and norm(r[5]):
                docs[norm(r[0])].append((n, r))
        seq, lines, total, skipped = defaultdict(int), 0, 0, 0
        for doc, rows in docs.items():
            if c.execute("SELECT 1 FROM sales WHERE branch_id=? AND doc_no=?", [bid, doc]).fetchone():
                skipped += 1
                continue
            gift = gift_amount(rows)
            out, pays, day = [], {}, str(int(num(rows[0][1][17])))
            day = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
            for n, r in rows:
                pid = pmap.get(norm(r[5]).upper())
                if not pid:
                    note(f"บิล {doc} แถว {n}: ไม่พบรหัสสินค้า {r[5]} สร้างให้ใหม่")
                    pid = pmap[norm(r[5]).upper()] = c.execute("INSERT INTO products(code,name) VALUES(?,?)", [norm(r[5]), text(r[6]) or norm(r[5])]).lastrowid
                lot, qty, price, disc = norm(r[23]), int(num(r[8]) or 1), money(r[7]), money(r[10])
                lid = lmap.get((pid, lot.upper()))
                if not lid:  # Excel ขึ้น #N/A เพราะไม่มีคู่ รหัส|Lot
                    f = c.execute("SELECT * FROM lots WHERE product_id=? ORDER BY id LIMIT 1", [pid]).fetchone()
                    lid = f["id"] if f else lot_id(pid, lot, 0)
                    note(f"บิล {doc} แถว {n}: ไม่มี Lot '{lot}' ของ {norm(r[5])} ใช้ Lot '{f['lot'] if f else lot}' แทน")
                cost = c.execute("SELECT cost FROM lots WHERE id=?", [lid]).fetchone()[0]
                if num(r[i_cost]) is not None and qty:
                    cost = money(num(r[i_cost]) / qty)
                cid = cmap.get(norm(r[1]))
                if not cid:
                    note(f"บิล {doc} แถว {n}: ไม่พบลูกค้า {r[1]} ใช้ลูกค้าทั่วไปแทน")
                    cid = cmap["900001"]
                net = price * qty - disc
                out.append((cid, lid, text(r[6]) or norm(r[5]), price, qty, disc, net, cost, norm(r[24]), norm(r[i_note]), pid))
                m = next((m for m, i in (("cash", 12), ("transfer", 13), ("card", 14), ("gift", 15)) if norm(r[i])), "other")
                k = m, norm(r[14])[-4:] if m == "card" else ""  # บิลเดียวจ่ายสองบัตรได้
                pays[k] = pays.get(k, 0) + net
                if m == "cash" and norm(r[14]):
                    note(f"บิล {doc} แถว {n}: ลงทั้งเงินสดและบัตร {norm(r[14])} ไม่บอกยอดแยก บันทึกเป็นเงินสดทั้งหมด")
            tot = sum(x[6] for x in out)
            if gift:
                k = max((k for k in pays if k[0] != "gift"), key=lambda k: pays[k], default=None)
                if k and gift <= pays[k]:
                    pays[k] -= gift
                    pays["gift", ""] = pays.get(("gift", ""), 0) + gift
                else:
                    note(f"บิล {doc}: ยอดบัตรของขวัญ {gift / 100:,.2f} ไม่ตรงกับยอดบิล ตรวจวิธีจ่ายเงินอีกครั้ง")
            rc = next((norm(r[16]) for _, r in rows if norm(r[16])), None)
            tax = next((norm(r[21]) for _, r in rows if norm(r[21])), None)
            sent = any(norm(r[18]) for _, r in rows) and day
            sid = c.execute("""INSERT INTO sales(id,branch_id,doc_no,sale_date,customer_id,total,receipt_no,receipt_date,tax_no,tax_date,remitted,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", [_free_sale_id(c), bid, doc, day, out[0][0], tot, rc, rc and day, tax, tax and day, sent or None, now()]).lastrowid
            for i, x in enumerate(out, 1):
                c.execute("""INSERT INTO sale_lines(sale_id,line_no,customer_id,lot_id,description,price,qty,discount,net,unit_cost,box,note)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", [sid, i, x[0] if x[0] != out[0][0] else None, *x[1:10]])
                if not sales_only and c.execute("SELECT track_stock FROM products WHERE id=?", [x[10]]).fetchone()[0]:
                    c.execute("INSERT INTO stock_moves(id,branch_id,lot_id,qty,kind,ref,sale_id,at,note) VALUES(?,?,?,?,'sale',?,?,?,'')", [sync.new_id(c, "stock_moves"), bid, x[1], -x[4], doc, sid, day])
            for (m, card), amt in pays.items():
                if amt:
                    c.execute("INSERT INTO payments(sale_id,method,amount,card_last4) VALUES(?,?,?,?)", [sid, m, amt, card])
            lines, total = lines + len(out), total + tot
            for kind, no, pre in (("sale", doc, ""), ("receipt", rc, "(?:BC|SP)"), ("tax", tax, "RC")):
                g = re.fullmatch(pre + r"(\d{4})(\d+)", no or "")
                if g:
                    seq[kind, g[1]] = max(seq[kind, g[1]], int(g[2]))
        for (kind, p), v in seq.items():
            c.execute("""INSERT INTO doc_sequences VALUES(?,?,?,?) ON CONFLICT(branch_id,kind,period)
                DO UPDATE SET last_no=MAX(last_no,excluded.last_no)""", [bid, kind, p, v])
        rep.update(bills=len(docs) - skipped, skipped_bills=skipped, lines=lines, total=total / 100)
        c.execute("INSERT INTO audit_log(id,at,action,detail) VALUES(?,?,?,?)", [sync.new_id(c, "audit_log"), now(), "นำเข้า Excel", json.dumps(rep, ensure_ascii=False)])
    c.close()
    return rep


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("file")
    a.add_argument("--branch", required=True, help="รหัสย่อสาขา เช่น BN, SPO")
    a.add_argument("--sales-only", action="store_true")
    a = a.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(run(a.file, a.branch, a.sales_only), ensure_ascii=False, indent=2))
