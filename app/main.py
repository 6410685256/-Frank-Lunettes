import hashlib, hmac, io, json, re, secrets, sqlite3, time, traceback
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from fastapi import Body, Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect
from . import db, services as sv, sync
from .db import AppError, baht, norm, thdate, today, tx
from .version import VERSION

HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(_):
    db.init()
    db.backup(daily=True)
    c = db.connect()
    loop = sync.Loop() if sync.node(c) else None
    c.close()
    if loop:
        loop.start()
    yield
    if loop:
        loop.off.set()


app = FastAPI(title="Frank Lunettes POS", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
app.state.ctl = None    # launcher.py ใส่ตัวควบคุมโปรแกรมไว้ตรงนี้ (เปิด/ปิดระบบ ให้เครื่องอื่นใช้)
app.state.busy = ""     # มีข้อความ = กำลังเปลี่ยนฐานข้อมูล ห้ามใช้งานชั่วคราว
T = Jinja2Templates(directory=HERE / "templates")
T.env.filters.update(baht=baht, thdate=thdate, bahttext=db.bahttext, custname=sv.cust_name, custaddr=sv.cust_address, pay=sv.pay_text,
                     num=lambda s: f"{(s or 0) / 100:.2f}".rstrip("0").rstrip("."))
T.env.globals.update(METHODS=sv.METHODS, KINDS=sv.KINDS, JOB_STATUS=sv.JOB_STATUS, WALKIN=sv.WALKIN,
                     ver=int(max(f.stat().st_mtime for f in (HERE / "static").iterdir())))


class NeedLogin(Exception):
    pass


@app.middleware("http")
async def _busy(req, call_next):
    if app.state.busy and not req.url.path.startswith(("/static", "/health")):
        return JSONResponse({"error": app.state.busy}, 503) if req.url.path.startswith("/api") else Response(app.state.busy, 503, media_type="text/plain; charset=utf-8")
    return await call_next(req)


@app.exception_handler(NeedLogin)
async def _login(req, e):
    return JSONResponse({"error": "หมดเวลาใช้งาน กรุณาเข้าสู่ระบบใหม่"}, 401) if req.url.path.startswith("/api") else RedirectResponse("/login", 303)


@app.exception_handler(Exception)
async def _crash(req, e):
    """ข้อผิดพลาดที่ไม่ได้คาดไว้: จดรายละเอียดไว้หาสาเหตุ (ไม่จดข้อมูลที่ผู้ใช้กรอก) แล้วบอกผู้ใช้เป็นภาษาคน"""
    try:
        with open(db.DATA / "log.txt", "a", encoding="utf-8") as f:
            f.write(f"{db.now()} {req.method} {req.url.path}\n{''.join(traceback.format_exception(e))}\n")
    except OSError:
        pass
    locked = isinstance(e, sqlite3.OperationalError) and "locked" in str(e)
    msg = ("มีโปรแกรมอื่นใช้ฐานข้อมูลค้างอยู่ เช่น DBeaver ปิดโปรแกรมนั้นแล้วลองใหม่" if locked else
           "โปรแกรมขัดข้อง รายการนี้ยังไม่ถูกบันทึก แจ้งผู้ดูแลระบบให้ดูไฟล์ log.txt ในโฟลเดอร์ข้อมูล")
    return JSONResponse({"error": msg}, 500) if req.url.path.startswith("/api") else T.TemplateResponse(req, "message.html", {"msg": msg}, status_code=500)


@app.exception_handler(AppError)
async def _err(req, e):
    if req.url.path.startswith("/api"):
        return JSONResponse({"error": str(e)}, 400)
    return T.TemplateResponse(req, "message.html", {"msg": str(e)}, status_code=400)


def conn():
    c = db.connect()
    try:
        yield c
    finally:
        c.close()


def user(req: Request, c=Depends(conn)):
    tok = hashlib.sha256((req.cookies.get("frank") or "").encode()).hexdigest()
    r = c.execute("""SELECT u.id,u.name,u.role,s.branch_id,b.name branch_name,b.code branch_code FROM sessions s JOIN users u ON u.id=s.user_id
        JOIN branches b ON b.id=s.branch_id WHERE s.token=? AND s.expires>? AND u.active=1""", [tok, db.now()]).fetchone()
    if not r:
        raise NeedLogin
    return dict(r) | {"token": tok, "owner": r["role"] == "owner"}


def owner(u=Depends(user)):
    if not u["owner"]:
        raise AppError("หน้านี้สำหรับผู้ดูแลระบบเท่านั้น")
    return u


def is_local(req):
    return req.client.host in ("127.0.0.1", "::1", "testclient")


def quick():
    t = date.today()
    first = t.replace(day=1)
    last = first - timedelta(1)
    return [(n, a.isoformat(), z.isoformat()) for n, a, z in [("วันนี้", t, t), ("เมื่อวาน", t - timedelta(1), t - timedelta(1)), ("เดือนนี้", first, t), ("เดือนก่อน", last.replace(day=1), last)]]


def all_branches(c):
    return c.execute("SELECT * FROM branches ORDER BY id").fetchall()


def page(req, c, u, name, **k):
    """node = สถานะการส่งข้อมูล (เฉพาะเครื่องประจำสาขา) ; ro = เหตุผลที่หน้านี้ดูได้อย่างเดียว"""
    n = sync.node(c)
    return T.TemplateResponse(req, name, {"u": u, "node": sync.status(c) if n else None, "ro": sync.why_not(c, u["branch_id"]), "branches": [b for b in all_branches(c) if not n or b["id"] == n], "today": today(), "quick": quick(), "path": req.url.path, **k})


def start_session(c, uid, branch):
    tok, branch = secrets.token_urlsafe(32), sync.node(c) or branch
    with tx(c):
        c.execute("DELETE FROM sessions WHERE expires<?", [db.now()])
        c.execute("INSERT INTO sessions VALUES(?,?,?,?)", [hashlib.sha256(tok.encode()).hexdigest(), uid, branch, (datetime.now() + timedelta(hours=14)).isoformat(" ", "seconds")])
    r = JSONResponse({"go": "/"})
    r.set_cookie("frank", tok, httponly=True, samesite="lax", max_age=14 * 3600)
    return r


# ---------- เข้าระบบ ----------
def no_users(c):
    return not c.execute("SELECT 1 FROM users").fetchone()


@app.get("/health")
def health():
    return {"app": "frank-pos", "version": VERSION}


@app.get("/login")
def login_page(req: Request, c=Depends(conn)):
    return T.TemplateResponse(req, "login.html", {"first": no_users(c), "local": is_local(req),
                                                  "branches": c.execute("SELECT * FROM branches").fetchall()})


@app.post("/api/setup")
def setup(req: Request, d: dict = Body(), c=Depends(conn)):
    if not is_local(req):
        raise AppError("ตั้งค่าครั้งแรกต้องทำที่เครื่องหลักเท่านั้น")
    if d.get("password") != d.get("password2"):
        raise AppError("รหัสผ่านสองช่องไม่ตรงกัน")
    with tx(c):
        if not no_users(c):
            raise AppError("มีผู้ใช้อยู่แล้ว")
        sv.add_user(c, d | {"role": "owner"})
    r = c.execute("SELECT * FROM users").fetchone()
    return start_session(c, r["id"], r["branch_id"])


FAILS = {}


@app.post("/api/login")
def login(d: dict = Body(), c=Depends(conn)):
    name = norm(d.get("username")).lower()
    n, t = FAILS.get(name, (0, 0))
    if n >= 5 and time.time() - t < 60:
        raise AppError("ใส่รหัสผิดหลายครั้ง รอ 1 นาทีแล้วลองใหม่")
    r = c.execute("SELECT * FROM users WHERE username=? AND active=1", [name]).fetchone()
    if not r or not sv.check_pw(d.get("password") or "", r["pw"]):
        if len(FAILS) > 1000:
            FAILS.clear()
        FAILS[name] = (n + 1, time.time())
        raise AppError("ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")
    FAILS.pop(name, None)
    return start_session(c, r["id"], r["branch_id"])


@app.post("/api/logout")
def logout(u=Depends(user), c=Depends(conn)):
    c.execute("DELETE FROM sessions WHERE token=?", [u["token"]])
    return {"go": "/login"}


@app.post("/api/branch")
def switch(d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    sync.hub_only(c)
    c.execute("UPDATE sessions SET branch_id=? WHERE token=?", [int(d["branch_id"]), u["token"]])
    return {"go": "/"}


def no_staff(c):
    """สาขาที่ยังไม่มีบัญชีเจ้าหน้าที่ พร้อมชื่อผู้ใช้ที่แนะนำ"""
    used = {r[0].lower() for r in c.execute("SELECT username FROM users")}
    out = []
    for b in c.execute("SELECT id,code,name FROM branches b WHERE NOT EXISTS(SELECT 1 FROM users WHERE role='staff' AND active=1 AND branch_id=b.id) ORDER BY id"):
        name = {"BN": "Cbana"}.get(b["code"], b["code"].lower())
        out.append({"id": b["id"], "name": b["name"], "username": "" if name.lower() in used else name})
    return out


# ---------- ขาย ----------
@app.get("/")
def home(req: Request, u=Depends(user), c=Depends(conn)):
    b, hub = u["branch_id"], u["owner"] and not sync.node(c)
    one = lambda q, *a: c.execute(q, a).fetchone()
    return page(req, c, u, "home.html",
        day=one("SELECT COUNT(*) n,COALESCE(SUM(total),0) t FROM sales WHERE branch_id=? AND sale_date=? AND status='ok'", b, today()),
        every=c.execute("""SELECT b.id,b.name,COUNT(s.id) n,COALESCE(SUM(s.total),0) t FROM branches b LEFT JOIN sales s ON s.branch_id=b.id AND s.sale_date=? AND s.status='ok'
            GROUP BY b.id ORDER BY b.id""", [today()]).fetchall() if hub else [],
        seen={r["branch_id"]: r["last_seen"] for r in c.execute("SELECT * FROM sync_nodes WHERE state IN('joined','active')")},
        incoming=one("SELECT COUNT(*) FROM transfers WHERE to_branch=? AND status='sent'", b)[0],
        ready=one("SELECT COUNT(*) FROM jobs WHERE branch_id=? AND status='ready'", b)[0],
        late=one("SELECT COUNT(*) FROM jobs WHERE branch_id=? AND status='waiting' AND due_date<>'' AND due_date<=?", b, today())[0],
        nostaff=no_staff(c) if hub else [],
        noaddr=c.execute("SELECT name FROM branches WHERE address='' OR tax_branch=''").fetchall() if hub else [])


@app.get("/sell")
def sell(req: Request, edit: int = 0, customer: int = 0, u=Depends(user), c=Depends(conn)):
    sync.guard(c, u["branch_id"])
    init = {"edit": None}
    cust = sv.get_customer(c, u, customer) if customer else c.execute("SELECT * FROM customers WHERE code=?", [sv.WALKIN]).fetchone()
    if edit:
        s = sv.get_sale(c, edit, u)
        if s["branch_id"] != u["branch_id"]:
            raise AppError("สลับไปสาขาของบิลนี้ก่อนแก้ไข")
        cust = c.execute("SELECT * FROM customers WHERE id=?", [s["customer_id"]]).fetchone()
        lines = []
        for x in c.execute("""SELECT x.*,p.id pid,k.code customer_code FROM sale_lines x JOIN lots l ON l.id=x.lot_id JOIN products p ON p.id=l.product_id
                LEFT JOIN customers k ON k.id=x.customer_id WHERE sale_id=? ORDER BY line_no""", [edit]):
            p = sv.product_info(c, u["branch_id"], c.execute("SELECT * FROM products WHERE id=?", [x["pid"]]).fetchall(), u["owner"])[0]
            lines.append(dict(x) | {"product": p})
        init = {"edit": edit, "doc": s["doc_no"], "date": s["sale_date"], "lines": lines, "payments": [dict(r) for r in c.execute("SELECT * FROM payments WHERE sale_id=?", [edit])]}
    init["customer"] = cust_json(cust) if cust else None
    return page(req, c, u, "sell.html", init=init)


@app.post("/api/sales")
def api_sell(d: dict = Body(), u=Depends(user), c=Depends(conn)):
    with tx(c):
        sid = sv.update_sale(c, u, int(d["edit"]), d) if d.get("edit") else sv.create_sale(c, u, u["branch_id"], d)
    s = c.execute("SELECT * FROM sales WHERE id=?", [sid]).fetchone()
    return {"id": sid, "doc_no": s["doc_no"], "total": s["total"], "receipt_no": s["receipt_no"], "tax_no": s["tax_no"]}


@app.get("/api/products")
def api_products(q: str = "", u=Depends(user), c=Depends(conn)):
    return sv.find_products(c, u["branch_id"], q, u["owner"]) if norm(q) else []


def cust_json(r):
    return {"id": r["id"], "code": r["code"], "name": sv.cust_name(r), "phone": r["phone"], "address": sv.cust_address(r)}


def find_customers(c, u, q, limit=15):
    q = norm(q)
    w, a = sv.visible(u)
    digits = "".join(ch for ch in q if ch.isdigit())
    return c.execute(f"""SELECT * FROM customers WHERE {w} AND (code LIKE ? OR first_name||' '||last_name LIKE ?
        OR (?<>'' AND length(?)>=4 AND replace(replace(phone,'-',''),' ','') LIKE ?)) ORDER BY code=? DESC,CAST(code AS INTEGER) DESC LIMIT ?""",
        [*a, q + "%", f"%{q}%", digits, digits, f"%{digits}%", q, limit]).fetchall()


@app.get("/api/customers")
def api_customers(q: str = "", u=Depends(user), c=Depends(conn)):
    return [cust_json(r) for r in find_customers(c, u, q)] if norm(q) else []


@app.get("/api/customers/{cid}/rx")
def api_rx(cid: int, u=Depends(user), c=Depends(conn)):
    sv.get_customer(c, u, cid)
    r = c.execute("SELECT * FROM prescriptions WHERE customer_id=? ORDER BY id DESC LIMIT 1", [cid]).fetchone()
    return dict(r) if r else {}


# ---------- รายการขาย ----------
def scope(u, branch):
    """พนักงานเห็นเฉพาะสาขาตัวเองเสมอ ; เจ้าของเห็นทุกสาขา (None) หรือเลือกดูทีละสาขา"""
    return (branch or None) if u["owner"] else u["branch_id"]


def rng(d1, d2):
    d1 = db.iso(d1) if d1 else today()[:8] + "01"
    d2 = db.iso(d2) if d2 else today()
    return d1, d2


def sales_rows(c, b, d1, d2, q=""):
    w, a = "s.sale_date BETWEEN ? AND ?", [d1, d2]
    if b:
        w, a = w + " AND s.branch_id=?", a + [b]
    if norm(q):
        w = "(s.doc_no LIKE ? OR s.receipt_no LIKE ? OR s.tax_no LIKE ? OR k.code=? OR k.first_name||' '||k.last_name LIKE ? OR k.phone LIKE ?)" + (" AND s.branch_id=?" if b else "")
        a = [f"%{norm(q)}%"] * 3 + [norm(q)] + [f"%{norm(q)}%"] * 2 + ([b] if b else [])
    return c.execute(f"{sv.SALE_SQL} WHERE {w} ORDER BY s.sale_date DESC,s.doc_no DESC LIMIT 2000", a).fetchall()


@app.get("/sales")
def sales(req: Request, d1: str = "", d2: str = "", q: str = "", branch: int | None = None, u=Depends(user), c=Depends(conn)):
    d1, d2 = rng(d1, d2)
    b = scope(u, branch)
    rows = sales_rows(c, b, d1, d2, q)
    return page(req, c, u, "sales.html", rows=rows, d1=d1, d2=d2, q=q, sel=b or 0, total=sum(r["total"] for r in rows if r["status"] == "ok"))


def sale_ctx(c, u, sid):
    sv.get_sale(c, sid, u)
    s = c.execute(sv.SALE_SQL + " WHERE s.id=?", [sid]).fetchone()
    return dict(s=s, cust=c.execute("SELECT * FROM customers WHERE id=?", [s["customer_id"]]).fetchone(),
                b=c.execute("SELECT * FROM branches WHERE id=?", [s["branch_id"]]).fetchone(),
                pays=c.execute("SELECT * FROM payments WHERE sale_id=?", [sid]).fetchall(),
                lines=c.execute("""SELECT x.*,p.code,l.lot,k.first_name,k.last_name,k.code cust_code FROM sale_lines x JOIN lots l ON l.id=x.lot_id
                    JOIN products p ON p.id=l.product_id LEFT JOIN customers k ON k.id=x.customer_id WHERE sale_id=? ORDER BY line_no""", [sid]).fetchall())


@app.get("/sales/{sid}")
def sale_page(req: Request, sid: int, u=Depends(user), c=Depends(conn)):
    x = sale_ctx(c, u, sid)
    return page(req, c, u, "sale.html", **x, ro=sync.why_not(c, x["s"]["branch_id"]))


@app.post("/api/sales/{sid}/void")
def api_void(sid: int, d: dict = Body(), u=Depends(user), c=Depends(conn)):
    with tx(c):
        sv.void_sale(c, u, sid, d.get("reason"))
    return {"go": f"/sales/{sid}"}


@app.post("/api/sales/{sid}/issue")
def api_issue(sid: int, d: dict = Body(), u=Depends(user), c=Depends(conn)):
    kind = "receipt" if d.get("kind") == "receipt" else "tax"
    with tx(c):
        sv.issue(c, u, sid, kind)
    return {"go": f"/sales/{sid}", "open": f"/print/{kind}/{sid}"}


# ---------- พิมพ์ ----------
@app.get("/print/blank/{kind}")
def print_blank(req: Request, kind: str, u=Depends(user), c=Depends(conn)):
    b = c.execute("SELECT * FROM branches WHERE id=?", [u["branch_id"]]).fetchone()
    if kind in ("sale", "receipt"):
        return page(req, c, u, "print_doc.html", kind=kind, s=None, pages=[([], 0)], b=b, cust=None)
    return page(req, c, u, "print_form.html", kind="info" if kind == "info" else "job", b=b, j=None, cust=None, rx={})


@app.get("/print/envelope/{cid}")
def print_env(req: Request, cid: int, u=Depends(user), c=Depends(conn)):
    return page(req, c, u, "print_envelope.html", cust=sv.get_customer(c, u, cid), b=c.execute("SELECT * FROM branches WHERE id=?", [u["branch_id"]]).fetchone())


@app.get("/print/job/{jid}")
def print_job(req: Request, jid: int, u=Depends(user), c=Depends(conn)):
    j = c.execute("SELECT * FROM jobs WHERE id=?", [jid]).fetchone()
    if not j or (not u["owner"] and j["branch_id"] != u["branch_id"]):
        raise AppError("ไม่พบใบรับสินค้า")
    return page(req, c, u, "print_form.html", kind="job", j=j, rx=json.loads(j["rx"]), cust=c.execute("SELECT * FROM customers WHERE id=?", [j["customer_id"]]).fetchone(),
                b=c.execute("SELECT * FROM branches WHERE id=?", [j["branch_id"]]).fetchone())


DOC_ROWS = {"sale": (9, 46), "receipt": (9, 50), "tax": (35, 66)}  # บรรทัดต่อแผ่น, ตัวอักษรต่อบรรทัดในช่องรายละเอียด


def doc_pages(lines, room, width):
    """แบ่งรายการลงเอกสารทีละแผ่น คืน [(รายการ, บรรทัดว่างที่เหลือ)] ; ชื่อยาวที่ต้องขึ้นบรรทัดใหม่นับเพิ่ม (สระบน/ล่างและวรรณยุกต์ไม่กินความกว้าง)"""
    pages, left = [([], room)], room
    for x in lines:
        need = min(room, max(1, -(-len(re.sub("[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]", "", x["description"])) // width)))
        if need > left and pages[-1][0]:
            pages.append(([], room))
            left = room
        left -= need
        pages[-1] = (pages[-1][0] + [x], left)
    return pages


@app.get("/print/{kind}/{sid}")
def print_doc(req: Request, kind: str, sid: int, u=Depends(user), c=Depends(conn)):
    x = sale_ctx(c, u, sid)
    if kind not in ("sale", "receipt", "tax") or (kind != "sale" and not x["s"][kind + "_no"]):
        raise AppError("บิลนี้ยังไม่ได้ออกเอกสารนี้")
    return page(req, c, u, "print_doc.html", kind=kind, pages=doc_pages(x["lines"], *DOC_ROWS[kind]), **x)


# ---------- ลูกค้า ----------
@app.get("/customers")
def customers(req: Request, q: str = "", u=Depends(user), c=Depends(conn)):
    w, a = sv.visible(u)
    rows = find_customers(c, u, q, 100) if norm(q) else c.execute(f"SELECT * FROM customers WHERE code<>? AND {w} ORDER BY id DESC LIMIT 50", [sv.WALKIN, *a]).fetchall()
    return page(req, c, u, "customers.html", rows=rows, q=q, n=c.execute(f"SELECT COUNT(*) FROM customers WHERE code<>? AND {w}", [sv.WALKIN, *a]).fetchone()[0])


@app.get("/customers/{cid}")
def customer(req: Request, cid: int, u=Depends(user), c=Depends(conn)):
    k = sv.get_customer(c, u, cid)
    lines = c.execute("""SELECT s.id,s.doc_no,s.sale_date,b.name branch,x.description,x.qty,x.net,s.branch_id FROM sale_lines x JOIN sales s ON s.id=x.sale_id JOIN branches b ON b.id=s.branch_id
        WHERE s.status='ok' AND COALESCE(x.customer_id,s.customer_id)=? AND (? OR s.branch_id=?) ORDER BY s.sale_date DESC,s.id DESC,x.line_no LIMIT 200""", [cid, u["owner"], u["branch_id"]]).fetchall()
    return page(req, c, u, "customer.html", k=k, ro=sync.why_not(c, k["branch_id"]), rx=c.execute("SELECT * FROM prescriptions WHERE customer_id=? ORDER BY id DESC", [cid]).fetchall(), lines=lines)


@app.post("/api/customers")
def api_cust(d: dict = Body(), u=Depends(user), c=Depends(conn)):
    with tx(c):
        cid = sv.save_customer(c, u, d, int(d["id"]) if d.get("id") else None)
        if d.get("id"):
            sv.log(c, u, "แก้ไขลูกค้า", {"id": cid})
    return cust_json(c.execute("SELECT * FROM customers WHERE id=?", [cid]).fetchone()) | {"go": f"/customers/{cid}"}


@app.post("/api/customers/{cid}/rx")
def api_add_rx(cid: int, d: dict = Body(), u=Depends(user), c=Depends(conn)):
    with tx(c):
        sv.get_customer(c, u, cid)
        sv.save_rx(c, cid, d)
    return {"go": f"/customers/{cid}"}


# ---------- สต็อก ----------
def own_branches(c, u):
    return c.execute("SELECT * FROM branches WHERE ? OR id=? ORDER BY id", [u["owner"] and not sync.node(c), u["branch_id"]]).fetchall()


@app.get("/stock")
def stock(req: Request, q: str = "", cat: str = "", low: str = "", u=Depends(user), c=Depends(conn)):
    bs = own_branches(c, u)
    w, a = "p.track_stock=1", []
    if not u["owner"]:  # พนักงานเห็นเฉพาะสินค้าที่เคยเข้าสาขาตัวเอง
        w, a = w + " AND p.id IN(SELECT l.product_id FROM stock_moves m JOIN lots l ON l.id=m.lot_id WHERE m.branch_id=?)", [u["branch_id"]]
    if norm(q):
        w += """ AND (p.code LIKE ? OR p.name LIKE ? OR p.model LIKE ? OR p.supplier LIKE ? OR p.id IN(SELECT l.product_id FROM stock_moves m JOIN lots l ON l.id=m.lot_id WHERE m.box=? AND m.box<>'' AND (? OR m.branch_id=?)))"""
        a += [f"%{norm(q)}%"] * 4 + [norm(q), u["owner"], u["branch_id"]]
    if cat:
        w, a = w + " AND p.category=?", a + [cat]
    if low:
        w += f" AND b{int(u['branch_id'])}<0"
    cols = ",".join(f"COALESCE(SUM(CASE WHEN m.branch_id={int(b['id'])} THEN m.qty END),0) b{int(b['id'])}" for b in bs)
    rows = c.execute(f"""SELECT * FROM (SELECT l.product_id,{cols} FROM lots l LEFT JOIN stock_moves m ON m.lot_id=l.id GROUP BY l.product_id) t
        JOIN products p ON p.id=t.product_id WHERE {w} ORDER BY p.name,p.code LIMIT 300""", a).fetchall()
    cats = [r[0] for r in c.execute("SELECT DISTINCT category FROM products WHERE category<>'' ORDER BY 1")]
    return page(req, c, u, "stock.html", branches=bs, rows=rows, q=q, cat=cat, low=low, cats=cats)


@app.get("/stock/{pid}")
def product(req: Request, pid: int, u=Depends(user), c=Depends(conn)):
    p = c.execute("SELECT * FROM products WHERE id=?", [pid]).fetchone()
    if not p:
        raise AppError("ไม่พบสินค้า")
    lots = c.execute("SELECT * FROM lots WHERE product_id=? ORDER BY id", [pid]).fetchall()
    bal = {(r[0], r[1]): r[2] for r in c.execute("SELECT lot_id,branch_id,SUM(qty) FROM stock_moves WHERE lot_id IN(SELECT id FROM lots WHERE product_id=?) AND (? OR branch_id=?) GROUP BY 1,2", [pid, u["owner"], u["branch_id"]])}
    moves = c.execute("""SELECT m.*,l.lot,b.name branch FROM stock_moves m JOIN lots l ON l.id=m.lot_id JOIN branches b ON b.id=m.branch_id WHERE l.product_id=? AND (? OR m.branch_id=?) ORDER BY m.at DESC,m.id DESC LIMIT 300""", [pid, u["owner"], u["branch_id"]]).fetchall()
    return page(req, c, u, "product.html", branches=own_branches(c, u), p=p, lots=lots, bal=bal, moves=moves)


@app.post("/api/stock/receive")
def api_receive(d: dict = Body(), u=Depends(user), c=Depends(conn)):
    with tx(c):
        pid = sv.receive(c, u, u["branch_id"], d)
    return {"go": f"/stock/{pid}"}


@app.post("/api/stock/count")
def api_count(d: dict = Body(), u=Depends(user), c=Depends(conn)):
    try:
        lot, n = int(d["lot_id"]), int(d["counted"])
    except (ValueError, KeyError, TypeError):
        raise AppError("กรอกจำนวนที่นับได้")
    if n < 0:
        raise AppError("จำนวนที่นับได้ต้องไม่ติดลบ")
    with tx(c):
        r = c.execute("SELECT product_id FROM lots WHERE id=?", [lot]).fetchone()
        if not r:
            raise AppError("ไม่พบ Lot นี้")
        sv.count_stock(c, u, u["branch_id"], lot, n, norm(d.get("note")))
    return {"go": f"/stock/{r[0]}"}


@app.post("/api/products/{pid}")
def api_product(pid: int, d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    if not norm(d.get("name")) or db.satang(d.get("list_price")) < 0:
        raise AppError("กรอกชื่อและราคาให้ถูกต้อง")
    with tx(c):
        sync.hub_only(c)
        c.execute("UPDATE products SET name=?,category=?,model=?,supplier=?,list_price=? WHERE id=?", [*[norm(d.get(k)) for k in ("name", "category", "model", "supplier")], db.satang(d.get("list_price")), pid])
        for k, v in d.items():
            if k.startswith("cost_") and k[5:].isdigit():
                c.execute("UPDATE lots SET cost=? WHERE id=? AND product_id=?", [max(db.satang(v), 0), int(k[5:]), pid])
        sv.log(c, u, "แก้ไขสินค้า", d | {"id": pid})
    return {"go": f"/stock/{pid}"}


# ---------- โอนระหว่างสาขา ----------
@app.get("/transfers")
def transfers(req: Request, u=Depends(user), c=Depends(conn)):
    rows = [dict(r) for r in c.execute("""SELECT t.*,a.name f,b.name t,x.name sender,y.name receiver FROM transfers t JOIN branches a ON a.id=from_branch JOIN branches b ON b.id=to_branch
        LEFT JOIN users x ON x.id=sent_by LEFT JOIN users y ON y.id=done_by WHERE ? OR t.from_branch=? OR t.to_branch=? ORDER BY t.sent_at DESC,t.id DESC LIMIT 100""", [u["owner"], u["branch_id"], u["branch_id"]])]
    for r in rows:
        r["lines"] = c.execute("SELECT x.qty,l.lot,p.code,p.name FROM transfer_lines x JOIN lots l ON l.id=x.lot_id JOIN products p ON p.id=l.product_id WHERE transfer_id=?", [r["id"]]).fetchall()
    return page(req, c, u, "transfers.html", rows=rows, branches=all_branches(c))


@app.post("/api/transfers")
def api_send(d: dict = Body(), u=Depends(user), c=Depends(conn)):
    with tx(c):
        sv.send_transfer(c, u, u["branch_id"], d)
    return {"go": "/transfers"}


@app.post("/api/transfers/{tid}/{action}")
def api_finish(tid: int, action: str, u=Depends(user), c=Depends(conn)):
    if action not in ("receive", "cancel"):
        raise AppError("คำสั่งไม่ถูกต้อง")
    with tx(c):
        sv.finish_transfer(c, u, tid, action)
    return {"go": "/transfers"}


# ---------- ใบรับสินค้า ----------
@app.get("/jobs")
def jobs(req: Request, customer: int = 0, all: int = 0, u=Depends(user), c=Depends(conn)):
    rows = c.execute(f"""SELECT j.*,k.first_name,k.last_name,k.phone FROM jobs j JOIN customers k ON k.id=j.customer_id WHERE j.branch_id=? {'' if all else "AND j.status IN('waiting','ready')"}
        ORDER BY j.due_date='',j.due_date,j.id DESC LIMIT 300""", [u["branch_id"]]).fetchall()
    k = sv.get_customer(c, u, customer) if customer else None
    rx = c.execute("SELECT * FROM prescriptions WHERE customer_id=? ORDER BY id DESC LIMIT 1", [customer]).fetchone() if customer else None
    return page(req, c, u, "jobs.html", rows=rows, all=all, k=cust_json(k) if k else None, rx=dict(rx) if rx else {})


@app.post("/api/jobs")
def api_job(d: dict = Body(), u=Depends(user), c=Depends(conn)):
    with tx(c):
        jid = sv.create_job(c, u, u["branch_id"], d)
    return {"go": "/jobs", "open": f"/print/job/{jid}"}


@app.post("/api/jobs/{jid}/status")
def api_job_status(jid: int, d: dict = Body(), u=Depends(user), c=Depends(conn)):
    if d.get("status") not in sv.JOB_STATUS:
        raise AppError("สถานะไม่ถูกต้อง")
    sync.guard(c, u["branch_id"])
    c.execute("UPDATE jobs SET status=? WHERE id=? AND branch_id=?", [d["status"], jid, u["branch_id"]])
    return {"go": "/jobs"}


# ---------- รายงาน ----------
@app.get("/reports")
def reports(req: Request, d1: str = "", d2: str = "", branch: int | None = None, u=Depends(user), c=Depends(conn)):
    d1, d2 = rng(d1, d2)
    b = scope(u, branch)
    return page(req, c, u, "reports.html", d1=d1, d2=d2, sel=b or 0, r=sv.report(c, b, d1, d2))


@app.post("/api/remit")
def api_remit(d: dict = Body(), u=Depends(user), c=Depends(conn)):
    day = db.iso(d.get("day"))
    sync.guard(c, u["branch_id"])
    c.execute("UPDATE sales SET remitted=? WHERE branch_id=? AND sale_date=? AND remitted IS NULL AND status='ok'", [db.now(), u["branch_id"], day])
    return {"reload": 1}


@app.get("/export")
def export(d1: str = "", d2: str = "", branch: int | None = None, u=Depends(user), c=Depends(conn)):
    """ส่งออก Excel หน้าตาเดียวกับชีต 002-รายการขาย"""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    d1, d2 = rng(d1, d2)
    b = scope(u, branch)
    wb = Workbook()
    ws = wb.active
    ws.title = "002-รายการขาย"
    head = ["เอกสาร", "รหัสลูกค้า", "ชื่อลูกค้า", "ที่อยู่", "ลำดับ", "รหัสสินค้า", "รายละเอียด", "ราคาขาย", "จำนวน", "รวม", "ส่วนลด", "รวมทั้งสิ้น", "เงินสด", "โอนเงิน", "บัตรเครดิต",
            "Siam Gift Card", "ใบเสร็จ", "วันขาย", "ส่งยอด", "ประเภทสินค้า", "รุ่น", "ใบกำกับภาษีแบบย่อ", "จาก Supplier", "LotNo", "กล่อง", "ต้นทุน", "หมายเหตุ", "สาขา"]
    ws.append(head)
    a = [d1, d2] + ([b] if b else [])
    pays = {}
    for r in c.execute("SELECT * FROM payments"):
        pays.setdefault(r["sale_id"], []).append(r)
    for r in c.execute(f"""SELECT s.*,x.*,s.id sid,p.code,p.category,p.model,p.supplier,l.lot,b.name branch,k.code kcode,k.first_name,k.last_name,k.addr1,k.addr2,k.province,k.postcode,k.phone
            FROM sale_lines x JOIN sales s ON s.id=x.sale_id JOIN lots l ON l.id=x.lot_id JOIN products p ON p.id=l.product_id JOIN branches b ON b.id=s.branch_id
            JOIN customers k ON k.id=COALESCE(x.customer_id,s.customer_id) WHERE s.status='ok' AND s.sale_date BETWEEN ? AND ? {'AND s.branch_id=?' if b else ''}
            ORDER BY s.branch_id,s.doc_no,x.line_no""", a):
        ps = pays.get(r["sid"], [])
        # บิลที่จ่ายหลายวิธีให้แสดงยอดแต่ละวิธี ส่วนบิลปกติใช้ Y / เลขบัตร แบบเดิม
        f = lambda m: next((("Y" if m != "card" else p["card_last4"]) if len(ps) == 1 else (p["amount"] / 100 if r["line_no"] == 1 else "Y") for p in ps if p["method"] == m), None)
        ws.append([r["doc_no"], r["kcode"], sv.cust_name(r), sv.cust_address(r), r["line_no"], r["code"], r["description"], r["price"] / 100, r["qty"], r["price"] * r["qty"] / 100, r["discount"] / 100, r["net"] / 100,
                   f("cash"), f("transfer"), f("card"), f("gift"), r["receipt_no"], int(r["sale_date"].replace("-", "")), "Y" if r["remitted"] else None, r["category"], r["model"], r["tax_no"], r["supplier"], r["lot"], r["box"],
                   r["unit_cost"] * r["qty"] / 100 if u["owner"] else None, r["note"], r["branch"]])
    ws["L1"] = f"รวมทั้งสิ้น {sum(x[0] or 0 for x in ws.iter_rows(min_row=2, min_col=12, max_col=12, values_only=True)):g}"
    for row in ws.iter_rows():
        for x in row:
            if x.data_type == "f":
                x.data_type = "s"  # กันข้อความที่ขึ้นต้นด้วย = กลายเป็นสูตร
    for i, w in enumerate([12, 9, 24, 30, 6, 16, 34, 10, 7, 10, 10, 12, 7, 7, 9, 9, 13, 10, 7, 13, 24, 15, 13, 7, 8, 10, 24, 8], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
        ws.cell(1, i).font = Font(bold=True)
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="sales_{d1}_{d2}.xlsx"'})


# ---------- ตั้งค่า ----------
@app.get("/settings")
def settings(req: Request, u=Depends(owner), c=Depends(conn)):
    if sync.node(c):
        raise AppError("ผู้ใช้และสาขาแก้ได้ที่เครื่องแอดมินเท่านั้น แล้วจะส่งมาเครื่องนี้เองตอนซิงก์")
    return page(req, c, u, "settings.html", used=sv.used_branches(c), users=c.execute("SELECT u.*,b.name branch FROM users u JOIN branches b ON b.id=u.branch_id ORDER BY u.role<>'owner',u.branch_id,u.id").fetchall(), nostaff=no_staff(c), me=c.execute("SELECT username FROM users WHERE id=?", [u["id"]]).fetchone()[0],
                noadmin=not c.execute("SELECT 1 FROM users WHERE username='admin'").fetchone(), logs=c.execute("SELECT a.*,u.name FROM audit_log a LEFT JOIN users u ON u.id=a.user_id ORDER BY a.at DESC,a.id DESC LIMIT 30").fetchall())


@app.post("/api/settings/branch")
def api_branch_add(d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    with tx(c):
        sync.hub_only(c)
        sv.add_branch(c, u, d)
    return {"reload": 1, "msg": f"เพิ่มสาขา {norm(d.get('name'))} แล้ว ต่อไปสร้างบัญชีเจ้าหน้าที่ของสาขานี้"}


@app.post("/api/settings/branch/{bid}/delete")
def api_branch_delete(bid: int, u=Depends(owner), c=Depends(conn)):
    with tx(c):
        sync.hub_only(c)
        sv.delete_branch(c, u, bid)
    return {"reload": 1, "msg": "ลบสาขาแล้ว"}


@app.post("/api/settings/branch/{bid}")
def api_branch(bid: int, d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    with tx(c):
        sync.hub_only(c)
        v = sv.branch_values(c, d, bid)
        c.execute("UPDATE branches SET name=?,company=?,tax_branch=?,address=?,phone=?,tax_id=? WHERE id=?", [*v.values(), bid])
        sv.log(c, u, "แก้ไขสาขา", d)
    return {"reload": 1}


@app.post("/api/settings/users")
def api_users(d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    with tx(c):
        sync.hub_only(c)
        sv.add_user(c, d)
    return {"reload": 1}


@app.post("/api/settings/users/{uid}")
def api_user(uid: int, d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    with tx(c):
        sync.hub_only(c)
        sv.edit_user(c, u, uid, d)
    return {"reload": 1, "msg": "บันทึกแล้ว"}


# ---------- ดูแลระบบ (ผู้ดูแลระบบเท่านั้น) ----------
@app.get("/system")
def system(req: Request, u=Depends(owner), c=Depends(conn)):
    baks = sorted(db.BACKUPS.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True)[:5] if db.BACKUPS.exists() else []
    return page(req, c, u, "system.html", baks=[p.name for p in baks], bakdir=db.BACKUPS, dbfile=db.DB, local=is_local(req), ctl=app.state.ctl, version=VERSION,
                nodes={r["branch_id"]: r for r in c.execute("SELECT * FROM sync_nodes")})


def drop(f, age=0):
    """ลบไฟล์ชั่วคราว ; ถ้า Windows ยังล็อกอยู่ ปล่อยไว้ให้รอบหน้าลบ ไม่ให้งานที่สำเร็จแล้วกลายเป็นข้อผิดพลาด"""
    try:
        if not age or time.time() - f.stat().st_mtime >= age:
            f.unlink()
    except OSError:
        pass


def uploads():
    """ที่พักไฟล์ชั่วคราว ; เก็บกวาดของค้างจากครั้งก่อน"""
    for p in [*db.DATA.glob("upload_*"), *db.DATA.glob("download_*"), *db.DATA.glob("backup_*.tmp")]:
        drop(p, 3600)
    return db.DATA


async def save_upload(req, ext, limit_mb):
    """เนื้อไฟล์ส่งมาเป็น body ตรงๆ เขียนลงดิสก์ทีละส่วน"""
    out, size = uploads() / f"upload_{secrets.token_hex(16)}{ext}", 0
    try:
        with open(out, "wb") as f:
            async for chunk in req.stream():
                size += len(chunk)
                if size > limit_mb * 2**20:
                    raise AppError(f"ไฟล์ใหญ่เกิน {limit_mb} MB")
                f.write(chunk)
        if not size:
            raise AppError("เลือกไฟล์ก่อน")
    except BaseException:
        drop(out)
        raise
    return out


@app.get("/api/system/backup")
def sys_backup(u=Depends(owner), c=Depends(conn)):
    out = db.export(db.DATA / f"download_{secrets.token_hex(8)}.db")
    sv.log(c, u, "สำรองข้อมูล", "ดาวน์โหลดไฟล์ข้อมูลทั้งหมด")
    return FileResponse(out, filename=f"FrankLunettes_{today()}.db", media_type="application/octet-stream", background=BackgroundTask(drop, out))


@app.post("/api/system/restore/check")
async def sys_restore_check(req: Request, u=Depends(owner), c=Depends(conn)):
    if sync.node(c):
        raise AppError("เครื่องประจำสาขากู้ไฟล์เองไม่ได้ เพราะเลขเอกสารอาจซ้ำ ให้แอดมินสร้างรหัสเชื่อมต่อใหม่แทน")
    f = await save_upload(req, ".db", 1000)
    try:
        i = await run_in_threadpool(db.inspect, f)
        if i["node"]:
            raise AppError("ไฟล์นี้เป็นข้อมูลของเครื่องประจำสาขา มีแค่สาขาเดียว ใช้กับเครื่องแอดมินไม่ได้")
        return {"id": f.stem, **i}
    except AppError:
        drop(f)
        raise


@app.post("/api/system/restore")
def sys_restore(d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    sync.hub_only(c)
    c.close()
    f = db.DATA / f"{d.get('id')}.db"
    if not re.fullmatch(r"upload_[0-9a-f]{32}", str(d.get("id"))) or not f.exists():
        raise AppError("เลือกไฟล์ใหม่อีกครั้ง")
    app.state.busy = "กำลังนำข้อมูลเข้า รอสักครู่แล้วลองใหม่"
    try:
        db.restore(f)
    finally:
        app.state.busy = ""
        drop(f)
    c = db.connect()
    c.execute("INSERT INTO audit_log(id,at,user_id,action,detail) VALUES(?,?,NULL,'ใช้ข้อมูลจากไฟล์สำรอง',?)", [sync.new_id(c, "audit_log"), db.now(), f"โดย {u['name']}"])
    c.close()
    return {"go": "/login"}


@app.post("/api/system/excel")
async def sys_excel(req: Request, branch: str, only: int = 0, u=Depends(owner)):
    f = await save_upload(req, ".xlsx", 100)

    def job():
        from . import importer
        db.backup()
        try:
            r = importer.run(f, branch, bool(only))
        except AppError:
            raise
        except Exception as e:
            raise AppError(f"อ่านไฟล์ Excel นี้ไม่ได้ ข้อมูลเดิมไม่เปลี่ยน ({type(e).__name__})")
        c = db.connect()
        sv.log(c, u, "นำเข้า Excel", {"branch": branch, "bills": r["bills"], "customers": r["customers"]})
        c.close()
        return r
    try:
        r = await run_in_threadpool(job)
    finally:
        drop(f)
    return {"text": f"บิลใหม่ {r['bills']:,} ใบ รวม {r['total']:,.2f} บาท ข้ามบิลที่มีอยู่แล้ว {r['skipped_bills']:,} ใบ ลูกค้าใหม่ {r['customers']:,} คน"}


# ---------- ซิงก์ระหว่างเครื่องแอดมินกับเครื่องประจำสาขา ----------
@app.post("/api/system/node")
def node_code(d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    with tx(c):
        bid = int(d.get("branch") or 0)
        code = sync.make_code(c, bid, bool(d.get("skip")))
        sv.log(c, u, "สร้างรหัสเชื่อมต่อเครื่องสาขา", {"branch": bid, "skip": bool(d.get("skip"))})
    return {"code": code}


@app.post("/api/system/node/off")
def node_off(d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    with tx(c):
        sync.hub_only(c)
        sync.take_back(c, int(d.get("branch") or 0))
        sv.log(c, u, "เลิกใช้เครื่องประจำสาขา", {"branch": d.get("branch")})
    return {"reload": 1, "msg": "เครื่องแอดมินบันทึกแทนสาขานี้ได้แล้ว"}


@app.post("/api/system/sync")
def sync_now(u=Depends(user)):
    sync.run_once()
    return {"reload": 1, "msg": "ส่งและรับข้อมูลเรียบร้อย"}


@app.post("/api/system/hub")
def sync_hub(d: dict = Body(), u=Depends(owner), c=Depends(conn)):
    url = sync.address(norm(d.get("hub")))
    if not sync.node(c) or not url:
        raise AppError("กรอกที่อยู่เครื่องแอดมิน เช่น 100.64.0.1")
    sync.put(c, "hub", url)
    sync.run_once()
    return {"reload": 1, "msg": "ต่อกับเครื่องแอดมินได้แล้ว"}


async def packed(req):
    out = bytearray()
    try:
        async for chunk in req.stream():
            out += chunk
            if len(out) > 200 * 2**20:
                raise AppError("ข้อมูลใหญ่เกินไป")
    except ClientDisconnect:  # เน็ตหลุดกลางทาง เครื่องสาขาจะส่งใหม่เอง
        raise AppError("เน็ตหลุดระหว่างส่ง")
    return bytes(out)


@app.post("/api/sync/join")
async def sync_join(req: Request):
    d = sync.decode(await packed(req))
    f = await run_in_threadpool(sync.join, str(d.get("code")))
    return FileResponse(f, media_type="application/octet-stream", background=BackgroundTask(drop, f))


@app.post("/api/sync/{act}")
async def sync_api(act: str, req: Request):
    """เครื่องสาขายืนยันตัวด้วยโทเคนที่ได้ตอนเชื่อมต่อ ไม่ใช้บัญชีผู้ใช้"""
    raw, tok = await packed(req), (req.headers.get("authorization") or "").removeprefix("Bearer ")
    r = await run_in_threadpool(lambda: sync.encode(sync.serve(act, sync.decode(raw), tok)))
    return Response(r, media_type="application/octet-stream")


def control(req):
    if not is_local(req):
        raise AppError("ปุ่มนี้ต้องกดที่เครื่องหลักเท่านั้น")
    if not app.state.ctl:
        raise AppError("ใช้ได้เมื่อเปิดด้วย FrankLunettes.exe")
    return app.state.ctl


@app.post("/api/system/share")
def sys_share(req: Request, d: dict = Body(), u=Depends(owner)):
    control(req).send("share", bool(d.get("on")))
    return {"wait": 1}


@app.post("/api/system/quit")
def sys_quit(req: Request, u=Depends(owner)):
    control(req).send("quit")
    return {"closed": "ปิดระบบแล้ว ปิดหน้าต่างนี้ได้เลย เปิดใหม่จากไอคอน Frank Lunettes บนหน้าจอ"}


@app.post("/api/system/move")
def sys_move(req: Request, u=Depends(owner)):
    ctl = control(req)
    app.state.busy = "เครื่องหลักกำลังย้ายไปเครื่องใหม่ หยุดขายชั่วคราว"
    try:
        out, i = ctl.move()
    except BaseException:
        app.state.busy = ""
        raise
    ctl.send("quit")
    return {"closed": f"พร้อมย้ายแล้ว บันทึกครบ {i['bills']:,} บิล ไว้ที่โฟลเดอร์ {out}  คัดลอกทั้งโฟลเดอร์ไปเครื่องใหม่ เปิด FrankLunettes.exe แล้วเลือก \"ย้ายข้อมูลมาจากเครื่องเก่า\""}


@app.post("/api/system/upgrade")
def sys_upgrade(req: Request, d: dict = Body()):
    """โปรแกรมรุ่นใหม่ในเครื่องเดียวกันขอให้รุ่นนี้หยุด ; ยืนยันด้วยรหัสในโฟลเดอร์ข้อมูลของผู้ใช้ Windows คนเดียวกัน"""
    ctl = control(req)
    if not hmac.compare_digest(str(d.get("token") or "").encode(), ctl.token.encode()):
        raise AppError("ไม่ได้รับอนุญาต")
    ctl.send("quit")
    return {"ok": 1}
