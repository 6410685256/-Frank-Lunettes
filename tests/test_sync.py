"""จำลองสามเครื่องจริงๆ (สามโปรเซส สามฐานข้อมูล): แอดมิน บางนา SPO  ต่อกันผ่านพร็อกซีที่สั่งให้เน็ตหลุดได้
   python -m unittest tests.test_sync   ; ตั้ง FRANK_SIM_DB=ไฟล์.db เพื่อเริ่มจากสำเนาข้อมูลจริง (ไฟล์ต้นทางไม่ถูกแก้)"""
import json, os, random, shutil, socket, sqlite3, subprocess, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
PW = "testpass1"
RUN = "import sys,uvicorn;from app.main import app;uvicorn.run(app,host='127.0.0.1',port=int(sys.argv[1]),log_level='error')"


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Net:
    """เครือข่ายระหว่างเครื่อง ; mode: ok, down=ต่อไม่ได้, lost=ส่งถึงแต่คำตอบหาย, cut=ส่งไปครึ่งเดียว"""
    def __init__(self, target):
        net = self
        self.mode, self.act, self.hits = "ok", "", []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                act = self.path.rsplit("/", 1)[-1]
                mode = net.mode if not net.act or net.act == act else "ok"
                body = self.rfile.read(int(self.headers["Content-Length"]))
                net.hits.append((act, mode))
                if mode == "down":
                    return self.drop()
                if mode == "cut":
                    with socket.create_connection(("127.0.0.1", target)) as s:
                        s.sendall(f"POST {self.path} HTTP/1.1\r\nHost: x\r\nAuthorization: {self.headers['Authorization']}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body[:len(body) // 2])
                    return self.drop()
                try:
                    r = urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{target}{self.path}", body, {"Authorization": self.headers["Authorization"] or "", "Content-Type": "application/octet-stream"}), timeout=60)
                    code, out = r.status, r.read()
                except urllib.error.HTTPError as e:
                    code, out = e.code, e.read()
                except OSError:
                    return self.drop()
                if mode == "lost":
                    return self.drop()
                self.send_response(code)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def drop(self):
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
        self.s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.s.server_port}"
        threading.Thread(target=self.s.serve_forever, daemon=True).start()


class PC:
    def __init__(self, path, secs=9999):
        self.dir, self.port, self.p, self.ck, self.secs = Path(path), free(), None, {}, secs
        self.dir.mkdir(parents=True, exist_ok=True)

    @property
    def env(self):
        return {**os.environ, "FRANK_DATA": str(self.dir), "FRANK_BACKUPS": str(self.dir / "bk"), "FRANK_SYNC_SECS": str(self.secs), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}

    def py(self, code, *a):
        r = subprocess.run([sys.executable, "-c", code, *map(str, a)], env=self.env, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            raise AssertionError(r.stderr[-1500:])
        return r.stdout.strip()

    def up(self):
        self.p = subprocess.Popen([sys.executable, "-c", RUN, str(self.port)], env=self.env, cwd=ROOT)
        for _ in range(200):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=1).close()
                return self
            except OSError:
                time.sleep(.05)
        raise AssertionError("เปิดไม่ขึ้น")

    def kill(self):
        """ไฟดับ: ปิดทันทีไม่บอกล่วงหน้า"""
        if self.p:
            self.p.kill()
            self.p.wait()
            self.p = None

    def call(self, path, body=None, who="admin", ok=True):
        q = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json", "Cookie": self.ck.get(who, "")})
        try:
            with urllib.request.urlopen(q, timeout=90) as r:
                raw, code, ck = r.read(), 200, r.headers.get("Set-Cookie")
        except urllib.error.HTTPError as e:
            raw, code, ck = e.read(), e.code, None
        if ck:
            self.ck[who] = ck.split(";")[0]
        try:
            j = json.loads(raw)
        except ValueError:
            j = raw.decode("utf-8", "replace")
        if ok and code != 200:
            raise AssertionError((path, code, j if isinstance(j, dict) else j[:300]))
        return j if ok else (code, j if isinstance(j, str) else j.get("error", ""))

    def login(self, *names, pw=PW):
        for n in names:
            self.call("/api/login", dict(username=n, password=pw), n)
        return self

    def sync(self, ok=True):
        return self.call("/api/system/sync", {}, next(iter(self.ck)), ok)

    def db(self):
        c = sqlite3.connect((self.dir / "frank_pos.db").as_uri() + "?mode=ro", uri=True, timeout=20)
        c.row_factory = sqlite3.Row
        return c

    def q(self, sql, *a):
        c = self.db()
        try:
            return [tuple(r) for r in c.execute(sql, a)]
        finally:
            c.close()

    # ---- งานหน้าร้าน ----
    def receive(self, who, code, qty, **k):
        return self.call("/api/stock/receive", dict(code=code, qty=qty) | k, who)

    def lot(self, who, code):
        return next(p for p in self.call(f"/api/products?q={code}", None, who) if p["code"].lower() == code.lower())["lots"][0]["id"]

    def walkin(self):
        return self.q("SELECT id FROM customers WHERE code='900001'")[0][0]

    def sell(self, who, code, price=100, qty=1, cust=None, **k):
        return self.call("/api/sales", dict(customer_id=cust or self.walkin(), lines=[dict(lot_id=self.lot(who, code), price=price, qty=qty)], payments=[dict(method="cash", amount=price * qty)]) | k, who)

    def stock(self, branch, code):
        return self.q("SELECT COALESCE(SUM(qty),0) FROM stock_moves m JOIN lots l ON l.id=m.lot_id JOIN products p ON p.id=l.product_id WHERE p.code=? AND m.branch_id=?", code, branch)[0][0]


def facts(pc, b):
    """ทุกอย่างของสาขา b ในเครื่องนี้ แบบไม่อิงเลขภายในของสินค้า"""
    P = "JOIN lots l ON l.id=x.lot_id JOIN products p ON p.id=l.product_id"
    S = "id,branch_id,doc_no,sale_date,customer_id,total,status,void_reason,receipt_no,receipt_date,tax_no,tax_date,remitted,created_at,created_by,client_token"
    return {
        "sales": pc.q(f"SELECT {S} FROM sales WHERE branch_id=? ORDER BY id", b),
        "lines": pc.q(f"SELECT x.sale_id,x.line_no,x.customer_id,upper(p.code),l.lot,x.description,x.price,x.qty,x.discount,x.net,x.unit_cost,x.box,x.note FROM sale_lines x {P} JOIN sales s ON s.id=x.sale_id WHERE s.branch_id=? ORDER BY 1,2", b),
        "pays": pc.q("SELECT x.sale_id,x.method,x.amount,x.card_last4 FROM payments x JOIN sales s ON s.id=x.sale_id WHERE s.branch_id=? ORDER BY 1,2,3", b),
        "moves": pc.q(f"SELECT x.id,upper(p.code),l.lot,x.qty,x.kind,x.unit_cost,x.ref,x.box,x.note,x.sale_id,x.transfer_id,x.at,x.by_name FROM stock_moves x {P} WHERE x.branch_id=? ORDER BY x.id", b),
        "cust": pc.q("SELECT * FROM customers WHERE branch_id=? ORDER BY id", b),
        "rx": pc.q("SELECT x.customer_id,x.exam_date,x.r,x.l,x.pd FROM prescriptions x JOIN customers k ON k.id=x.customer_id WHERE k.branch_id=? ORDER BY x.customer_id,x.id", b),
        "jobs": pc.q("SELECT * FROM jobs WHERE branch_id=? ORDER BY id", b),
        "seq": pc.q("SELECT * FROM doc_sequences WHERE branch_id=? ORDER BY 2,3", b),
        "tr": pc.q("SELECT id,doc_no,from_branch,to_branch,status,note,sent_at,sent_by,done_at,done_by FROM transfers WHERE ? IN(from_branch,to_branch) ORDER BY id", b)}


class Sim(unittest.TestCase):
    maxDiff = 1500

    def setUp(self):
        self.tmp, self.pcs, self.nets = Path(tempfile.mkdtemp(prefix="frank_sim_")), [], []
        self.hub = self.pc("hub")
        if os.environ.get("FRANK_SIM_DB"):
            a, b = sqlite3.connect(Path(os.environ["FRANK_SIM_DB"]).as_uri() + "?mode=ro", uri=True), sqlite3.connect(self.hub.dir / "frank_pos.db")
            a.backup(b), a.close(), b.close()
        self.hub.py("""import sys;from app import db,services as s
db.init();c=db.connect()
with db.tx(c):
    c.execute("UPDATE users SET active=0")
    c.execute("UPDATE branches SET address='x',tax_branch='00009' WHERE id=2")
    if not c.execute("SELECT 1 FROM branches WHERE id=3").fetchone(): c.execute("INSERT INTO branches(code,name) VALUES('TEST','test')")
    for n,b,r in (('simadmin',1,'owner'),('simbn',1,'staff'),('simspo',2,'staff'),('simtest',3,'staff')): s.add_user(c,dict(name=n,username=n,password=sys.argv[1],branch_id=b,role=r))""", PW)
        self.hub.up().login("simadmin", "simbn", "simspo", "simtest")
        h = self.hub
        for who, n in (("simbn", 50), ("simspo", 30), ("simtest", 5)):
            h.receive(who, "SIM1", n, name="กรอบทดลอง", cost="10", list_price="100")
        self.kb = h.call("/api/customers", dict(first_name="ลูกค้าบางนาคนเดียว", phone="0811111111"), "simbn")["id"]
        self.ks = h.call("/api/customers", dict(first_name="ลูกค้าเอสพีโอคนเดียว"), "simspo")["id"]
        h.sell("simbn", "SIM1", cust=self.kb), h.sell("simspo", "SIM1", cust=self.ks)

    def tearDown(self):
        for p in self.pcs:
            p.kill()
        for n in self.nets:
            n.s.shutdown(), n.s.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pc(self, name, secs=9999):
        p = PC(self.tmp / name, secs)
        self.pcs.append(p)
        return p

    def join(self, branch, name, who, skip=False, secs=9999):
        code = self.hub.call("/api/system/node", dict(branch=branch, skip=skip), "simadmin")["code"]
        net, p = Net(self.hub.port), self.pc(name, secs)
        self.nets.append(net)
        p.net, p.code, p.who = net, code, who
        p.py("import sys;from app import sync;sync.setup_node(sys.argv[1],sys.argv[2])", net.url, code)
        return p.up().login(who, "simadmin")

    def both(self):
        self.bn, self.spo = self.join(1, "bn", "simbn"), self.join(2, "spo", "simspo")
        return self.bn, self.spo

    def same(self, pc, b):
        x, y = facts(pc, b), facts(self.hub, b)
        for k in x:
            self.assertEqual(x[k], y[k], k)
        for p in (pc, self.hub):
            self.assertEqual(p.q("PRAGMA integrity_check"), [("ok",)])
            known = 3 if os.environ.get("FRANK_SIM_DB") else 0  # แถวค้างของบิลที่เคยถูกลบเอง มีอยู่ก่อนแล้วในข้อมูลจริง
            self.assertLessEqual(len(p.q("PRAGMA foreign_key_check")), known)
        self.assertEqual(pc.q("SELECT 1 FROM sync_meta WHERE k='applying'"), [])

    def refused(self, r, word):
        self.assertEqual(r[0], 400, r)
        self.assertIn(word, r[1])

    def test_branches_work_while_admin_is_off(self):
        h, (bn, spo) = self.hub, self.both()
        # สาขาได้เฉพาะข้อมูลของตัวเอง แม้เปิดดูไฟล์ดิบ
        raw = (spo.dir / "frank_pos.db").read_bytes()
        self.assertNotIn("ลูกค้าบางนาคนเดียว".encode(), raw)
        self.assertIn("ลูกค้าเอสพีโอคนเดียว".encode(), raw)
        self.assertEqual(spo.q("SELECT COUNT(*) FROM sales WHERE branch_id<>2"), [(0,)])
        self.assertEqual(spo.q("SELECT pw,active FROM users WHERE username='simbn'"), [("!", 0)])
        self.refused(spo.call("/api/login", dict(username="simbn", password=PW), "x", False), "ไม่ถูกต้อง")
        # เครื่องแอดมินดูได้อย่างเดียว แต่สาขาที่ยังไม่แยกขายได้ตามเดิม
        sid = h.q("SELECT MAX(id) FROM sales WHERE branch_id=1")[0][0]
        for path, d in ((f"/api/sales/{sid}/void", dict(reason="x")), ("/api/stock/receive", dict(code="SIM1", qty=1)), ("/api/customers", dict(first_name="x")), ("/api/customers", dict(id=self.kb, first_name="x")),
                        (f"/api/customers/{self.kb}/rx", dict(r="1")), (f"/api/sales/{sid}/issue", dict(kind="receipt")), ("/api/remit", dict(day="2026-12-31")), ("/api/jobs", dict(customer_id=self.kb))):
            self.refused(h.call(path, d, "simbn", False), "เครื่องของสาขาเอง")
        self.assertIn("ดูได้อย่างเดียว", h.call(f"/sales/{sid}", None, "simadmin"))
        with self.assertRaises(sqlite3.IntegrityError):  # ต่อให้ใช้โปรแกรมอื่นเขียนตรงๆ
            c = sqlite3.connect(h.dir / "frank_pos.db")
            try:
                c.execute("UPDATE sales SET total=0 WHERE id=?", [sid])
            finally:
                c.close()
        h.sell("simtest", "SIM1")
        for p in ("/settings", "/api/settings/users"):
            self.refused(bn.call(p, None if p == "/settings" else dict(username="z", name="z", password=PW, branch_id=1), "simadmin", False), "แอดมิน")
        for p in ("/", "/sell", "/sales", "/customers", "/stock", "/transfers", "/jobs", "/reports", "/system"):
            self.assertIn("ส่งครบแล้ว", bn.call(p, None, "simadmin"), p)
        for p in ("/", "/sales", "/customers", "/stock", "/transfers", "/jobs", "/reports", "/system", "/settings"):
            h.call(p, None, "simadmin")
        # ปิดเครื่องแอดมิน: ทั้งสองสาขาทำงานทุกอย่างได้
        h.kill()
        docs = []
        for p, other in ((bn, "1.25"), (spo, "2.50")):
            w = p.who
            k = p.call("/api/customers", dict(first_name="ใหม่ " + w), w)
            p.call(f"/api/customers/{k['id']}/rx", dict(exam_date="1/1/2570", r=other, pd="60"), w)
            s = p.sell(w, "SIM1", 100, 2, k["id"], receipt=True)
            docs.append((k["code"], k["id"], s["id"]))
            e = p.sell(w, "SIM1", 100, 1)
            p.call("/api/sales", dict(edit=e["id"], customer_id=p.walkin(), lines=[dict(lot_id=p.lot(w, "SIM1"), price=90, qty=3)], payments=[dict(method="transfer", amount=270)]), w)
            v = p.sell(w, "SIM1", 55)
            p.call(f"/api/sales/{v['id']}/void", dict(reason="ลองยกเลิก"), w)
            p.receive(w, "NEW-" + w, 4, name="ของใหม่", cost=7, list_price=70), p.sell(w, "NEW-" + w, 70)
            p.receive(w, "TWIN", 3, name="ชื่อจาก " + w, cost=5 if p is bn else 6, list_price=50), p.sell(w, "TWIN", 50)
            p.call("/api/jobs", dict(customer_id=k["id"], price=900, deposit=100), w)
            j = p.q("SELECT MAX(id) FROM jobs")[0][0]
            p.call(f"/api/jobs/{j}/status", dict(status="ready"), w)
            self.refused(p.sync(False), "ขายต่อได้ตามปกติ")
            self.assertIn("รอส่ง 5 บิล", p.call("/", None, w))
        self.assertTrue(all(x != y for x, y in zip(*docs)), docs)  # รหัสลูกค้า เลขภายในลูกค้า และเลขภายในบิล ไม่ชนกัน
        h.up()
        for p, b in ((bn, 1), (spo, 2), (bn, 1)):
            p.sync()
            self.same(p, b)
        self.assertEqual(h.q("SELECT name,COUNT(*) FROM products WHERE code='TWIN'"), [("ชื่อจาก simbn", 1)])
        self.assertEqual(spo.q("SELECT name FROM products WHERE code='TWIN'"), [("ชื่อจาก simbn",)])
        self.assertEqual([h.stock(b, "TWIN") for b in (1, 2)], [2, 2])
        # ซิงก์ซ้ำโดยไม่มีของใหม่ ต้องไม่ส่งอะไร
        bn.net.hits.clear(), bn.sync()
        self.assertEqual([a for a, _ in bn.net.hits], ["hello", "pull"])

    def test_branch_starts_without_internet(self):
        """เน็ตสาขาล่มทั้งวัน: เปิดเครื่องใหม่ ล็อกอิน ขาย ออกใบเสร็จ พิมพ์ ปิดแล้วเปิดอีกรอบ ได้ทั้งหมด"""
        bn = self.join(1, "bn", "simbn")
        bn.net.mode = "down"
        for _ in range(2):
            bn.kill(), bn.up().login("simbn")
            for _ in range(3):
                s = bn.sell("simbn", "SIM1", receipt=True)
                self.assertIn(s["receipt_no"], bn.call(f"/print/receipt/{s['id']}", None, "simbn"))
            for p in ("/", "/sell", "/sales", "/customers", "/stock", "/transfers", "/jobs", "/reports"):
                t = time.time()
                bn.call(p, None, "simbn")
                self.assertLess(time.time() - t, 2, p)
        self.assertIn("รอส่ง 6 บิล", bn.call("/", None, "simbn"))
        bn.net.mode = "ok"
        bn.sync(), self.same(bn, 1)

    def test_bad_network_never_duplicates(self):
        bn = self.join(1, "bn", "simbn")
        for act in ("hello", "push", "pull"):
            for mode in ("down", "lost", "cut"):
                bn.sell("simbn", "SIM1", receipt=mode == "lost")
                bn.net.mode, bn.net.act = mode, act
                self.hub_seen(act, mode)
                self.refused(bn.sync(False), "ขายต่อได้ตามปกติ")
                bn.sell("simbn", "SIM1", 77)
                bn.net.mode = "ok"
                bn.sync()
                self.same(bn, 1)

    def hub_seen(self, act, mode):
        """เวลา "ข้อมูลครบถึง" ต้องไม่ขยับถ้าบิลยังมาไม่ถึง"""
        if (act, mode) == ("push", "down"):
            c = sqlite3.connect(self.hub.dir / "frank_pos.db", timeout=20)
            c.execute("UPDATE sync_nodes SET last_seen='2000-01-01 00:00:00'"), c.commit(), c.close()
            self.quiet(self.pcs[1].sync)
            self.assertEqual(self.hub.q("SELECT last_seen FROM sync_nodes"), [("2000-01-01 00:00:00",)])

    def test_power_cut_during_sync(self):
        """ไฟดับระหว่างซิงก์ ทั้งฝั่งแอดมินและฝั่งสาขา ที่จังหวะต่างๆ"""
        h, bn = self.hub, self.join(1, "bn", "simbn")
        rnd = random.Random(7)
        for i in range(8):
            for _ in range(5):
                bn.sell("simbn", "SIM1", 10 + i)
            victim = h if i % 2 else bn
            t = threading.Thread(target=lambda: self.quiet(bn.sync))
            t.start(), time.sleep(rnd.uniform(0, .12)), victim.kill(), t.join()
            victim.up()
            bn.sync()
            self.same(bn, 1)

    @staticmethod
    def quiet(f):
        try:
            f(False)
        except (OSError, AssertionError):
            pass

    def test_transfer_between_branches(self):
        h, (bn, spo) = self.hub, self.both()
        total = lambda: sum(h.stock(b, "SIM1") for b in (1, 2, 3)) + (h.q("SELECT COALESCE(SUM(x.qty),0) FROM transfer_lines x JOIN transfers t ON t.id=transfer_id WHERE status='sent'")[0][0])
        t0 = total()
        send = lambda p, to, q: (p.call("/api/transfers", dict(to_branch=to, lines=[dict(lot_id=p.lot(p.who, "SIM1"), qty=q)]), p.who), p.q("SELECT MAX(id) FROM transfers WHERE from_branch<>?", to)[0][0])[1]
        a = send(bn, 2, 5)
        bn.call(f"/api/transfers/{a}/cancel", {}, "simbn")  # ยังไม่เคยส่งให้ใคร ยกเลิกได้
        b = send(bn, 2, 4)
        s = send(spo, 1, 2)
        bn.sync(), spo.sync(), bn.sync()
        self.refused(bn.call(f"/api/transfers/{b}/cancel", {}, "simbn", False), "ยกเลิกไม่ได้")
        self.refused(spo.call(f"/api/transfers/{a}/receive", {}, "simspo", False), "ดำเนินการไปแล้ว")
        n = spo.stock(2, "SIM1")
        spo.call(f"/api/transfers/{b}/receive", {}, "simspo")
        self.refused(spo.call(f"/api/transfers/{b}/receive", {}, "simspo", False), "ดำเนินการไปแล้ว")
        self.refused(h.call(f"/api/transfers/{b}/receive", {}, "simadmin", False), "เครื่องของสาขาเอง")
        self.assertEqual(spo.stock(2, "SIM1"), n + 4)
        bn.call(f"/api/transfers/{s}/receive", {}, "simbn")
        spo.sync(), bn.sync(), spo.sync()
        self.same(bn, 1), self.same(spo, 2)
        self.assertEqual(bn.q("SELECT status FROM transfers WHERE id=?", b), [("received",)])
        self.assertEqual(total(), t0)
        # แอดมินส่งจากสาขาที่ยังไม่แยก: ยกเลิกได้จนกว่าเครื่องปลายทางจะรับข้อมูลไป
        lot = h.lot("simtest", "SIM1")
        for late in (0, 1):
            h.call("/api/transfers", dict(to_branch=1, lines=[dict(lot_id=lot, qty=1)]), "simtest")
            i = h.q("SELECT MAX(id) FROM transfers WHERE from_branch=3")[0][0]
            if late:
                bn.sync()
                self.refused(h.call(f"/api/transfers/{i}/cancel", {}, "simtest", False), "ยกเลิกไม่ได้")
                bn.call(f"/api/transfers/{i}/receive", {}, "simbn")
            else:
                h.call(f"/api/transfers/{i}/cancel", {}, "simtest")
        bn.sync()
        self.same(bn, 1)
        self.assertEqual(total(), t0)

    def test_admin_changes_reach_branches(self):
        h, (bn, spo) = self.hub, self.both()
        pid = h.q("SELECT id FROM products WHERE code='SIM1'")[0][0]
        ids = dict(h.q("SELECT username,id FROM users"))
        h.call(f"/api/products/{pid}", dict(name="ชื่อใหม่", list_price=250), "simadmin")
        h.call("/api/settings/branch/2", dict(name="เอสพีโอ", address="ที่อยู่ใหม่", tax_branch="00007", tax_id="1"), "simadmin")
        h.call(f"/api/settings/users/{ids['simspo']}", dict(username="tmp"), "simadmin")
        h.call(f"/api/settings/users/{ids['simtest']}", dict(username="simspo", branch_id=2), "simadmin")
        h.call(f"/api/settings/users/{ids['tmp'] if 'tmp' in ids else ids['simspo']}", dict(username="simtest", password="changed99"), "simadmin")
        self.refused(spo.call("/api/stock/receive", dict(code="SIM1", qty=1, list_price=5), "simspo", False), "เครื่องแอดมินเท่านั้น")
        self.refused(spo.call("/api/products/1", dict(name="x"), "simadmin", False), "เครื่องแอดมินเท่านั้น")
        spo.sync(), bn.sync()
        for p in (bn, spo):
            self.assertEqual(p.q("SELECT name,list_price FROM products WHERE code='SIM1'"), [("ชื่อใหม่", 25000)])
        self.assertEqual(spo.q("SELECT name,address FROM branches WHERE id=2"), [("เอสพีโอ", "ที่อยู่ใหม่")])
        self.assertEqual(spo.call("/sales", None, "simspo")[:0], "")  # รหัสผ่านเปลี่ยนแล้ว เซสชันเดิมหลุด ต้องล็อกอินใหม่
        self.assertIn("เข้าสู่ระบบ", spo.call("/", None, "simspo"))
        spo.login("simspo"), spo.login("simtest", pw="changed99")
        h.call(f"/api/settings/users/{ids['simtest']}", dict(active=False), "simadmin")
        spo.sync()
        self.refused(spo.call("/api/login", dict(username="simspo", password=PW), "x", False), "ไม่ถูกต้อง")

    def test_copied_or_replaced_machine(self):
        h = self.hub
        bn = self.join(1, "bn", "simbn")
        self.assertRaises(AssertionError, bn.py, "import sys;from app import sync;sync.setup_node(sys.argv[1],sys.argv[2])", bn.net.url, bn.code)  # รหัสใช้ซ้ำไม่ได้
        self.assertRaises(AssertionError, bn.py, "import sys;from app import sync;sync.setup_node(sys.argv[1],'AAAAA-AAAAA')", bn.net.url)
        bn.sell("simbn", "SIM1"), bn.sync()
        # ทำสำเนาฐานข้อมูลสาขาไปเปิดอีกเครื่อง แล้วขายทั้งสองเครื่อง
        bn.kill()
        shutil.copytree(bn.dir, self.tmp / "clone")
        bn.up(), bn.sell("simbn", "SIM1", 11), bn.sync()
        bn.net.mode = "down"  # เครื่องสำเนาขายตอนยังต่อไม่ได้ (ถ้าต่อได้จะถูกหยุดตั้งแต่ซิงก์ครั้งแรก)
        clone = self.pc("clone").up().login("simbn")
        clone.sell("simbn", "SIM1", 999)
        bn.net.mode = "ok"
        self.refused(clone.sync(False), "สองเครื่อง")
        self.refused(clone.call("/api/stock/receive", dict(code="SIM1", qty=1), "simbn", False), "หยุดขาย")
        self.assertIn("หยุดใช้งาน", clone.call("/", None, "simbn"))
        self.assertEqual(h.q("SELECT COUNT(*) FROM sales WHERE total=99900"), [(0,)])
        bn.sync(), self.same(bn, 1)
        # เครื่องบางนาพังทั้งที่ยังมีบิลไม่ได้ส่ง: เครื่องใหม่ต้องไม่ออกเลขซ้ำ
        lost = bn.sell("simbn", "SIM1", 12, receipt=True)
        new = self.join(1, "bn2", "simbn", skip=True)
        s = new.sell("simbn", "SIM1", 13, receipt=True)
        self.assertGreater(int(s["doc_no"]), int(lost["doc_no"])), self.assertGreater(s["receipt_no"], lost["receipt_no"])
        new.sync(), self.same(new, 1)
        self.refused(bn.sync(False), "ไม่ใช่เครื่องประจำสาขาแล้ว")
        # เลิกใช้เครื่องสาขา: แอดมินกลับมาขายแทนได้ เลขเดินต่อ
        h.call("/api/system/node/off", dict(branch=1), "simadmin")
        x = h.sell("simbn", "SIM1", 14)
        self.assertEqual(int(x["doc_no"]), int(s["doc_no"]) + 1)
        self.refused(new.sync(False), "ไม่ใช่เครื่องประจำสาขาแล้ว")

    def test_admin_restores_old_backup(self):
        h, (bn, spo) = self.hub, self.both()
        old = self.tmp / "old.db"
        h.py("import sys;from app import db;db.export(sys.argv[1])", old)
        bn.sell("simbn", "SIM1", 21, receipt=True), spo.receive("simspo", "LATE", 2, name="มาทีหลัง", list_price=9), spo.sell("simspo", "LATE", 9)
        lot = spo.lot("simspo", "LATE")
        spo.call("/api/transfers", dict(to_branch=1, lines=[dict(lot_id=lot, qty=1)]), "simspo")
        spo.sync(), bn.sync()
        bn.call(f"/api/transfers/{bn.q('SELECT MAX(id) FROM transfers')[0][0]}/receive", {}, "simbn")
        bn.sell("simbn", "LATE", 9), bn.sync()
        h.kill()
        h.py("import sys;from app import db;db.restore(sys.argv[1])", old)
        h.up().login("simadmin", "simbn")
        self.refused(h.call("/api/stock/receive", dict(code="SIM1", qty=1), "simbn", False), "เครื่องของสาขาเอง")  # ยังจำว่าแยกเครื่องแล้ว
        bn.sync(), spo.sync(), bn.sync()
        self.same(bn, 1), self.same(spo, 2)
        self.assertEqual([h.stock(b, "LATE") for b in (1, 2)], [0, 0])

    def test_random_day(self):
        """ขายมั่วๆ พร้อมซิงก์อัตโนมัติถี่ๆ และเน็ตติดๆ ดับๆ แล้วทุกเครื่องต้องตรงกัน"""
        h = self.hub
        bn, spo = self.join(1, "bn", "simbn", secs=.15), self.join(2, "spo", "simspo", secs=.2)
        err, stop = [], time.time() + 12

        def shop(p, b, seed):
            r, mine = random.Random(seed), []
            try:
                while time.time() < stop:
                    x = r.random()
                    if x < .6:
                        mine.append(p.sell(p.who, "SIM1", r.randint(1, 500), r.randint(1, 3))["id"])
                    elif x < .7 and mine:
                        p.call(f"/api/sales/{mine.pop()}/void", dict(reason="x"), p.who)
                    elif x < .8:
                        p.receive(p.who, f"R{r.randint(1, 9)}", 3, name=p.who, cost=r.randint(1, 9))
                    elif x < .9:
                        p.call("/api/transfers", dict(to_branch=3 - b, lines=[dict(lot_id=p.lot(p.who, "SIM1"), qty=1)]), p.who) if p.stock(b, "SIM1") > 0 else p.receive(p.who, "SIM1", 20)
                    else:
                        for (i,) in p.q("SELECT id FROM transfers WHERE to_branch=? AND status='sent'", b):
                            p.call(f"/api/transfers/{i}/receive", {}, p.who)
                    p.net.mode, p.net.act = r.choice(["ok", "ok", "ok", "lost", "down", "cut"]), r.choice(["", "push", "pull"])
            except BaseException as e:
                err.append(e)
        ts = [threading.Thread(target=shop, args=a) for a in ((bn, 1, 1), (spo, 2, 2))]
        [t.start() for t in ts], time.sleep(5), h.kill(), time.sleep(1), h.up(), [t.join() for t in ts]
        self.assertEqual(err, [])
        for p in (bn, spo, bn, spo):
            p.net.mode = "ok"
            p.sync()
        self.same(bn, 1), self.same(spo, 2)
        n = h.q("SELECT COUNT(*) FROM sales WHERE branch_id IN(1,2)")[0][0]
        self.assertGreater(n, 40)
        self.assertEqual(h.q("SELECT (SELECT SUM(qty) FROM stock_moves m JOIN lots l ON l.id=lot_id JOIN products p ON p.id=product_id WHERE code='SIM1' AND kind IN('transfer_in','transfer_out'))+(SELECT COALESCE(SUM(x.qty),0) FROM transfer_lines x JOIN transfers t ON t.id=transfer_id WHERE status='sent')"), [(0,)])


if __name__ == "__main__":
    unittest.main()
