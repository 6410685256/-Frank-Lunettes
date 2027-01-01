"""การเชื่อมต่อฐานข้อมูล, สำรองข้อมูล และตัวช่วยเรื่องเงิน/วันที่"""
import os, re, secrets, shutil, sqlite3, sys
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# ห้ามเก็บไฟล์ฐานข้อมูลที่กำลังใช้งานไว้ใน OneDrive (การซิงก์อาจทำให้ไฟล์เสีย) จึงเก็บไว้ในโฟลเดอร์ผู้ใช้
DATA = Path(os.environ.get("FRANK_DATA") or Path.home() / "FrankLunettesData")
DB = DATA / "frank_pos.db"
# รันจาก .exe: สำรองไว้ข้างฐานข้อมูล ; รันจากซอร์สโค้ด: โฟลเดอร์ backups ของโปรเจกต์
BACKUPS = Path(os.environ.get("FRANK_BACKUPS") or (DATA if getattr(sys, "frozen", False) else ROOT) / "backups")


class AppError(Exception):
    """ข้อผิดพลาดที่แสดงให้ผู้ใช้เห็นได้"""


def connect():
    # FastAPI อาจเปิด/ปิด connection คนละ thread กัน แต่ใช้ทีละ request เท่านั้น
    c = sqlite3.connect(DB, timeout=15, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA synchronous=FULL")
    return c


def init():
    from . import sync
    DATA.mkdir(parents=True, exist_ok=True)
    c = connect()
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript((Path(__file__).parent / "schema.sql").read_text("utf-8"))
    with tx(c):
        # ลูกค้าอยู่กับสาขาที่บันทึก ; ฐานข้อมูลรุ่นก่อนไม่มีคอลัมน์นี้
        if "branch_id" not in {r["name"] for r in c.execute("PRAGMA table_info(customers)")}:
            c.execute("ALTER TABLE customers ADD COLUMN branch_id INTEGER REFERENCES branches(id)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_cust_branch ON customers(branch_id)")
        if not c.execute("SELECT 1 FROM branches").fetchone():
            c.execute("""INSERT INTO branches(code,name,company,tax_branch,address,phone,tax_id) VALUES
              ('BN','บางนา','บริษัท มัสแตง วิชั่น จำกัด','00002','เลขที่ 611 ถนนเทพรัตน แขวงบางนาเหนือ เขตบางนา กรุงเทพฯ 10260','081-427-1197','0-1055-63121-73-8')""")
            c.execute("INSERT INTO branches(code,name,company,tax_id) VALUES('SPO','SPO','บริษัท มัสแตง วิชั่น จำกัด','0-1055-63121-73-8')")
        # รายการพื้นฐานที่หน้าขายต้องใช้ แม้เป็นเครื่องใหม่ที่ยังไม่มีข้อมูล
        c.execute("INSERT OR IGNORE INTO customers(code,first_name) VALUES('900001','ลูกค้าทั่วไป')")
        # ลูกค้าเดิมที่ยังไม่ระบุสาขา: ใช้สาขาที่ซื้อครั้งแรก ไม่เคยซื้อก็ใช้สาขาที่นำเข้า Excel ไว้
        c.execute("""UPDATE customers SET branch_id=COALESCE(
            (SELECT s.branch_id FROM sales s WHERE s.customer_id=customers.id ORDER BY s.id LIMIT 1),
            (SELECT branch_id FROM stock_moves WHERE kind='import' ORDER BY id LIMIT 1),
            (SELECT MIN(id) FROM branches)) WHERE branch_id IS NULL AND code<>'900001'""")
        for v in (("Deposit", "ค่ามัดจำสินค้า", "ค่ามัดจำ", "FRANK"), ("other", "อื่นๆ", "อื่นๆ", "Other")):
            c.execute("INSERT OR IGNORE INTO products(code,name,category,supplier,track_stock) VALUES(?,?,?,?,0)", v)
        c.execute("INSERT INTO lots(product_id) SELECT id FROM products p WHERE NOT EXISTS(SELECT 1 FROM lots WHERE product_id=p.id)")
        sync.install(c)
    c.close()


@contextmanager
def tx(c):
    """ล็อกการเขียนทันที เพื่อให้สองสาขาที่กดขายพร้อมกันไม่ได้เลขที่เอกสารซ้ำ"""
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def backup(keep=30, daily=False):
    BACKUPS.mkdir(parents=True, exist_ok=True)
    out = BACKUPS / f"frank_pos_{datetime.now():%Y%m%d}{'' if daily else datetime.now().strftime('_%H%M%S')}.db"
    if daily and out.exists():
        return out
    export(out)
    for old in sorted(BACKUPS.glob("frank_pos_*.db"), key=lambda p: p.stat().st_mtime)[:-keep]:
        old.unlink()
    return out


def export(out):
    """คัดลอกฐานข้อมูลทั้งก้อนเป็นไฟล์เดียว (ทำได้แม้กำลังขายอยู่)"""
    tmp = DATA / f"backup_{secrets.token_hex(4)}.tmp"
    src, dst = connect(), sqlite3.connect(tmp)
    try:
        src.backup(dst)
        dst.execute("DELETE FROM sessions")
        dst.commit()
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        dst.close(), src.close()
    shutil.move(tmp, out)
    return out


def inspect(path):
    """ตรวจว่าเป็นไฟล์ข้อมูลของโปรแกรมนี้และไม่เสีย คืนสรุปให้ผู้ใช้ดูก่อนยืนยัน"""
    c = None
    try:
        c = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"branches", "users", "customers", "products", "sales", "stock_moves"} <= names:
            raise AppError("ไฟล์นี้ไม่ใช่ข้อมูลของโปรแกรม Frank Lunettes")
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise AppError("ไฟล์ข้อมูลเสียหาย ลองใช้ไฟล์สำรองอื่น")
        n = c.execute("SELECT COUNT(*),MAX(sale_date) FROM sales").fetchone()
        return {"node": bool("sync_meta" in names and c.execute("SELECT 1 FROM sync_meta WHERE k='node'").fetchone()), "bills": n[0], "last": thdate(n[1]), "customers": c.execute("SELECT COUNT(*) FROM customers").fetchone()[0]}
    except sqlite3.Error:
        raise AppError("เปิดไฟล์นี้ไม่ได้ ไม่ใช่ไฟล์ข้อมูลของโปรแกรม หรือไฟล์เสียหาย")
    finally:
        if c:
            c.close()


def restore(path):
    """ใช้ข้อมูลจากไฟล์แทนของเดิมในครั้งเดียว (ผู้เรียกต้องกันไม่ให้มีคนใช้งานระหว่างนี้) ; ของเดิมถูกเก็บสำรองไว้เสมอ"""
    from . import sync
    info, nodes = inspect(path), []
    DATA.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        nodes = sync.nodes_of(DB)
        BACKUPS.mkdir(parents=True, exist_ok=True)
        export(BACKUPS / f"before_restore_{datetime.now():%Y%m%d_%H%M%S}.db")
    src, dst = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True), sqlite3.connect(DB, timeout=15)
    try:
        src.backup(dst)
        dst.execute("DELETE FROM sessions")
        dst.commit()
    finally:
        src.close(), dst.close()
    init()
    c = connect()
    with tx(c):
        sync.after_restore(c, nodes)
    c.close()
    return info


def satang(v, what="จำนวนเงิน"):
    if v in (None, ""):
        return 0
    try:
        d = Decimal(str(v).replace(",", "").strip())
        if not d.is_finite() or abs(d) > 10**9:
            raise InvalidOperation
    except InvalidOperation:
        raise AppError(f"{what}ไม่ถูกต้อง: {v}")
    return int((d * 100).quantize(Decimal(1), ROUND_HALF_UP))


def baht(s):
    """12345600 -> 123,456.00"""
    return f"{(s or 0) / 100:,.2f}"


def now():
    return datetime.now().isoformat(" ", "seconds")


def today():
    return date.today().isoformat()


def iso(v, what="วันที่"):
    try:
        return date.fromisoformat(str(v)).isoformat()
    except ValueError:
        raise AppError(f"{what}ไม่ถูกต้อง")


def thdate(v):
    """2026-12-31 -> 31/12/2569"""
    if not v:
        return ""
    y, m, d = v[:10].split("-")
    return f"{d}/{m}/{int(y) + 543}"


def period(d):
    return f"{(int(d[:4]) + 543) % 100:02d}{d[5:7]}"


def norm(v):
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()


_N = ["ศูนย์", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า"]
_P = ["", "สิบ", "ร้อย", "พัน", "หมื่น", "แสน"]


def _read(n):
    if n >= 1_000_000:
        return _read(n // 1_000_000) + "ล้าน" + (_read(n % 1_000_000) if n % 1_000_000 else "")
    s, out = str(n), ""
    for i, ch in enumerate(s):
        p, k = len(s) - i - 1, int(ch)
        if not k:
            continue
        if p == 1:
            out += {1: "", 2: "ยี่"}.get(k, _N[k]) + "สิบ"
        elif p == 0 and k == 1 and len(s) > 1:
            out += "เอ็ด"
        else:
            out += _N[k] + _P[p]
    return out


def bahttext(s):
    """เทียบเท่า BAHTTEXT() ของ Excel"""
    if s == 0:
        return "ศูนย์บาทถ้วน"
    b, st = divmod(abs(s), 100)
    return ("ลบ" if s < 0 else "") + (_read(b) + "บาท" if b else "") + (_read(st) + "สตางค์" if st else "ถ้วน")
