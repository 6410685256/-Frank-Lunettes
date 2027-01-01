"""python -m unittest discover tests   (ใช้ฐานข้อมูลชั่วคราว ไม่แตะข้อมูลจริง)"""
import io, os, sys, tempfile, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
TMP = tempfile.mkdtemp()
os.environ["FRANK_DATA"], os.environ["FRANK_BACKUPS"] = TMP, TMP + "/bk"
from datetime import date, timedelta
import openpyxl
from fastapi.testclient import TestClient
from app import db, services
from app.main import app


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(k):
        k.cm = TestClient(app); k.cm.__enter__()
        k.own = TestClient(app); k.bn = TestClient(app); k.spo = TestClient(app)
        k.ok(k.own.post("/api/setup", json=dict(name="เจ้าของ", username="own", password="testpass1", password2="testpass1", branch_id=1)))
        for n, b in (("a", 1), ("b", 2)):
            k.ok(k.own.post("/api/settings/users", json=dict(name=n, username=n, password="testpass1", branch_id=b, role="staff")))
            k.ok((k.bn if b == 1 else k.spo).post("/api/login", json=dict(username=n, password="testpass1")))
        k.ok(k.bn.post("/api/stock/receive", json=dict(code="F1", name="กรอบ", lot="Q", qty="100", cost="1300.5", list_price="4745", box="Q-681")))
        k.lot = k.bn.get("/api/products?q=f1").json()[0]["lots"][0]["id"]

    @classmethod
    def tearDownClass(k):
        k.cm.__exit__(None, None, None)

    @staticmethod
    def ok(r):
        assert r.status_code == 200, r.text
        return r.json()

    def bad(self, r, word):
        self.assertEqual(r.status_code, 400, r.text); self.assertIn(word, r.json()["error"])

    def sale(self, price=1000, qty=1, disc=0, lot=None, **k):
        t = price * qty - disc
        return dict(customer_id=1, lines=[dict(lot_id=lot or self.lot, price=price, qty=qty, discount=disc)], payments=[dict(method="cash", amount=t)]) | k

    def stock(self, cl):
        return cl.get("/api/products?q=F1").json()[0]["stock"]

    def test_sale_rules(self):
        n = self.stock(self.bn)
        s = self.ok(self.bn.post("/api/sales", json=self.sale(4745, 1, 2372.5)))
        self.assertEqual(s["total"], 237250); self.assertEqual(self.stock(self.bn), n - 1)
        self.bad(self.bn.post("/api/sales", json=self.sale(payments=[dict(method="cash", amount=1)])), "ยอดชำระ")
        self.bad(self.bn.post("/api/sales", json=self.sale(payments=[dict(method="card", amount=1000, card_last4="12")])), "4 ตัวท้าย")
        self.bad(self.bn.post("/api/sales", json=self.sale(100, 1, 200)), "ส่วนลด")
        self.bad(self.bn.post("/api/sales", json=self.sale(sale_date=(date.today() - timedelta(1)).isoformat())), "ย้อนหลัง")
        self.bad(self.bn.post("/api/sales", json=self.sale(qty=-1)), "ติดลบ")
        self.bad(self.bn.post("/api/sales", json=self.sale() | {"lines": [dict(lot_id=self.lot, price="nan", qty=1)]}), "ไม่ถูกต้อง")
        self.ok(self.bn.post("/api/sales", json=self.sale(1000, 1, lot=1)))   # มัดจำ
        x = self.sale(5000); x["lines"].append(dict(lot_id=1, price=1000, qty=-1)); x["payments"] = [dict(method="cash", amount=1000), dict(method="card", amount=3000, card_last4="0505")]
        self.assertEqual(self.ok(self.bn.post("/api/sales", json=x))["total"], 400000)

    def test_retry_makes_one_bill(self):
        a, b = [self.ok(self.bn.post("/api/sales", json=self.sale(client_token="t1"))) for _ in "12"]
        self.assertEqual(a["doc_no"], b["doc_no"])

    def test_two_branches_at_once(self):
        with ThreadPoolExecutor(12) as ex:
            r = list(ex.map(lambda i: self.ok((self.bn if i % 2 else self.spo).post("/api/sales", json=self.sale())), range(40)))
        for k in (0, 1):
            nos = sorted(int(x["doc_no"]) for x in r[k::2])
            self.assertEqual(nos, list(range(nos[0], nos[0] + 20)))  # ไม่ซ้ำ ไม่ข้าม
        self.assertLess(self.stock(self.spo), 0)

    def test_edit_void_receipt(self):
        n = self.stock(self.bn)
        s = self.ok(self.bn.post("/api/sales", json=self.sale(qty=2)))
        self.ok(self.bn.post("/api/sales", json=self.sale(qty=5, edit=s["id"]))); self.assertEqual(self.stock(self.bn), n - 5)
        self.ok(self.bn.post(f"/api/sales/{s['id']}/issue", json=dict(kind="receipt")))
        self.bad(self.bn.post("/api/sales", json=self.sale(edit=s["id"])), "ใบเสร็จ")
        self.bad(self.bn.post(f"/api/sales/{s['id']}/issue", json=dict(kind="tax")), "ออกซ้ำ")
        h = self.bn.get(f"/print/receipt/{s['id']}").text
        for w in ("BC", "ห้าพันบาทถ้วน", "327.10", "4,672.90", "สำเนา"): self.assertIn(w, h)
        self.ok(self.bn.post(f"/api/sales/{s['id']}/void", json=dict(reason="ทดสอบ"))); self.assertEqual(self.stock(self.bn), n)
        self.bad(self.bn.post(f"/api/sales/{s['id']}/void", json=dict(reason="ซ้ำ")), "ยกเลิกแล้ว")
        t = self.ok(self.spo.post("/api/sales", json=self.sale()))
        self.bad(self.spo.post(f"/api/sales/{t['id']}/issue", json=dict(kind="receipt")), "ที่อยู่")

    def test_branch_separation(self):
        s = self.ok(self.bn.post("/api/sales", json=self.sale()))
        self.assertEqual(self.spo.get(f"/sales/{s['id']}").status_code, 400)
        self.bad(self.spo.post(f"/api/sales/{s['id']}/void", json=dict(reason="x")), "ไม่พบ")
        self.assertEqual(self.bn.get("/settings").status_code, 400); self.assertNotIn("กำไร", self.bn.get("/reports").text)
        self.assertNotIn("cost", self.bn.get("/api/products?q=F1").json()[0]["lots"][0])
        self.assertEqual(TestClient(app).get("/api/products?q=F1").status_code, 401)

    def test_transfer(self):
        a, b = self.stock(self.bn), self.stock(self.spo)
        self.ok(self.bn.post("/api/transfers", json=dict(to_branch=2, lines=[dict(lot_id=self.lot, qty=3)])))
        c = db.connect(); tid = c.execute("SELECT MAX(id) FROM transfers").fetchone()[0]; c.close()
        self.assertEqual((self.stock(self.bn), self.stock(self.spo)), (a - 3, b))
        self.bad(self.bn.post(f"/api/transfers/{tid}/receive", json={}), "ปลายทาง")
        self.ok(self.spo.post(f"/api/transfers/{tid}/receive", json={})); self.assertEqual(self.stock(self.spo), b + 3)
        self.bad(self.spo.post(f"/api/transfers/{tid}/receive", json={}), "ไปแล้ว")
        self.bad(self.bn.post("/api/transfers", json=dict(to_branch=2, lines=[dict(lot_id=self.lot, qty=9999)])), "ไม่พอ")

    def test_staff_see_only_own_branch(self):
        """ทุกทางที่พนักงาน SPO อาจเห็นข้อมูลบางนา ต้องปิด ; เจ้าของเห็นครบ"""
        k = self.ok(self.bn.post("/api/customers", json=dict(first_name="ลับบางนา", phone="0899998888"))); i = k["id"]
        self.ok(self.bn.post(f"/api/customers/{i}/rx", json=dict(r="-9.75")))
        self.ok(self.bn.post("/api/stock/receive", json=dict(code="BNONLY", name="ของบางนา", qty="7", box="BOXBN", list_price="555")))
        lot = self.bn.get("/api/products?q=BNONLY").json()[0]["lots"][0]["id"]
        s = self.ok(self.bn.post("/api/sales", json=self.sale(4321, lot=lot, customer_id=i)))
        j = self.ok(self.bn.post("/api/jobs", json=dict(customer_id=i, price="2000")))["open"]
        for q in ("ลับ", k["code"], "0899998888"):
            self.assertEqual([len(x.get(f"/api/customers?q={q}").json()) for x in (self.bn, self.spo, self.own)], [1, 0, 1])
        for p in (f"/customers/{i}", f"/sell?customer={i}", f"/jobs?customer={i}", f"/print/envelope/{i}", f"/api/customers/{i}/rx", f"/sales/{s['id']}", f"/print/sale/{s['id']}", f"/sell?edit={s['id']}", j):
            r = self.spo.get(p); self.assertEqual(r.status_code, 400, p); self.assertNotIn("ลับบางนา", r.text); self.assertEqual(self.bn.get(p).status_code, 200, p)
        for url, d in ((f"/api/customers/{i}/rx", dict(r="1")), ("/api/customers", dict(id=i, first_name="x")), ("/api/sales", self.sale(customer_id=i)), ("/api/jobs", dict(customer_id=i, price="1"))):
            self.bad(self.spo.post(url, json=d), "ไม่พบลูกค้า")
        x = self.sale(); x["lines"][0]["customer_code"] = k["code"]; self.bad(self.spo.post("/api/sales", json=x), "ไม่พบรหัสลูกค้า")
        pid = self.bn.get("/api/products?q=BNONLY").json()[0]["id"]
        self.assertEqual(self.spo.get("/api/products?q=BOXBN").json(), [])
        p = self.spo.get("/api/products?q=BNONLY").json()[0]; self.assertEqual((p["stock"], p["last_price"]), (0, None))
        t = self.spo.get(f"/stock/{pid}").text
        for w in ("คงเหลือ บางนา", "BOXBN", s["doc_no"] + "</a>"): self.assertNotIn(w, t)
        for url in ("/", "/sales?branch=1", "/sales?branch=0&q=" + "ลับ", "/reports?branch=1", "/stock", "/stock?q=BNONLY", "/customers", "/jobs?all=1", "/transfers"):
            t = self.spo.get(url).text
            for w in ("ลับบางนา", "ของบางนา", "คงเหลือ บางนา", "4,321.00"): self.assertNotIn(w, t, url)
        wb = openpyxl.load_workbook(io.BytesIO(self.spo.get("/export?branch=1").content)); self.assertNotIn("ลับบางนา", str([[v.value for v in r] for w in wb for r in w]))
        for url, w in (("/sales", "ลับบางนา"), ("/reports", "ของบางนา"), ("/stock", "คงเหลือ SPO"), ("/stock", "คงเหลือ บางนา"), ("/customers", "ลับบางนา"), ("/", "รวมทุกสาขา")):
            self.assertIn(w, self.own.get(url).text, url)
        m = self.ok(self.spo.post("/api/customers", json=dict(first_name="ลูกค้าเอสพีโอ"))); self.assertEqual(self.bn.get(f"/customers/{m['id']}").status_code, 400)
        self.ok(self.spo.post("/api/sales", json=self.sale(customer_id=m["id"]))); self.ok(self.spo.post("/api/sales", json=self.sale()))

    def test_system_pages_admin_only(self):
        for url in ("/settings", "/system", "/api/system/backup"):
            self.assertEqual(self.bn.get(url).status_code, 400, url); self.assertEqual(self.own.get(url).status_code, 200, url)
        for url in ("restore/check", "restore", "excel?branch=BN", "share", "quit", "move"):
            r = self.bn.post(f"/api/system/{url}", json={}); self.assertEqual(r.status_code, 400, url); self.assertIn("ผู้ดูแลระบบ", r.text)
            self.assertEqual(TestClient(app).post(f"/api/system/{url}", json={}).status_code, 401, url)
        self.bad(self.own.post("/api/system/quit", json={}), "FrankLunettes.exe")
        self.bad(self.own.post("/api/system/restore/check", content=b"junk" * 999), "ไฟล์"); self.bad(self.own.post("/api/system/restore", json=dict(id="../x")), "เลือกไฟล์")
        self.bad(self.own.post("/api/system/excel?branch=SPO", content=b"junk" * 999), "Excel")
        nav = self.bn.get("/").text; self.assertNotIn("/system", nav); self.assertNotIn("/settings", nav)
        self.assertEqual(list(Path(TMP).glob("upload_*")) + list(Path(TMP).glob("download_*")), [])
        from unittest import mock
        ctl = mock.Mock(token="k" * 48)
        with mock.patch.object(app.state, "ctl", ctl, create=True):
            self.bad(self.own.post("/api/system/upgrade", json=dict(token="x")), "อนุญาต"); ctl.send.assert_not_called()
            self.ok(TestClient(app).post("/api/system/upgrade", json=dict(token="k" * 48))); ctl.send.assert_called_once_with("quit")
            self.ok(self.own.post("/api/system/share", json=dict(on=True))); ctl.send.assert_called_with("share", True)
            far = TestClient(app, client=("192.168.1.9", 1)); self.ok(far.post("/api/login", json=dict(username="own", password="testpass1")))
            self.bad(far.post("/api/system/quit", json={}), "เครื่องหลัก")

    def test_admin_manages_accounts(self):
        o, url = self.own, "/api/settings/users"
        self.bad(o.post(url, json=dict(name="x", username="x1", password="testpass1", branch_id=99)), "สาขา")
        self.ok(o.post(url, json=dict(name="เจ้าหน้าที่ SPO", username="Cspo", password="testpass1", branch_id=2, role="staff")))
        c = db.connect(); i = c.execute("SELECT id FROM users WHERE username='Cspo'").fetchone()[0]; c.close()
        s = TestClient(app); self.ok(s.post("/api/login", json=dict(username="cspo", password="testpass1"))); self.assertIn("สาขา SPO", s.get("/").text)
        self.assertEqual(s.post(f"{url}/{i}", json=dict(role="owner")).status_code, 400)
        self.ok(o.post(f"{url}/{i}", json=dict(username="Cbn", name="ใหม่", branch_id="1", role="staff", password="")))
        self.assertEqual(s.get("/api/products?q=F1").status_code, 401)   # ย้ายสาขาแล้วต้องล็อกอินใหม่
        self.ok(s.post("/api/login", json=dict(username="Cbn", password="testpass1"))); self.assertIn("สาขา บางนา", s.get("/").text)
        self.ok(o.post(f"{url}/{i}", json=dict(password="newpass99"))); self.bad(s.post("/api/login", json=dict(username="Cbn", password="testpass1")), "ไม่ถูกต้อง")
        self.ok(s.post("/api/login", json=dict(username="Cbn", password="newpass99")))
        self.bad(o.post(f"{url}/{i}", json=dict(username="OWN")), "มีชื่อผู้ใช้นี้แล้ว"); self.bad(o.post(f"{url}/1", json=dict(role="staff")), "ตัวเอง"); self.bad(o.post(f"{url}/1", json=dict(active=False)), "ตัวเอง")
        self.ok(o.post(f"{url}/{i}", json=dict(active=False))); self.bad(s.post("/api/login", json=dict(username="Cbn", password="newpass99")), "ไม่ถูกต้อง")

    def test_sell_after_bill_deleted_outside(self):
        """มีคนลบบิลด้วย DBeaver แต่รายการย่อยยังค้าง: ต้องขายต่อได้ และบิลใหม่ไม่รับของเก่ามา"""
        db.init(); c = db.connect(); u = dict(c.execute("SELECT * FROM users WHERE role='staff' AND branch_id=1 AND active=1").fetchone())
        lot = c.execute("SELECT l.id FROM lots l JOIN products p ON p.id=l.product_id WHERE p.code='other'").fetchone()[0]; cu = c.execute("SELECT id FROM customers WHERE code='900001'").fetchone()[0]
        d = dict(customer_id=cu, lines=[dict(lot_id=lot, qty=1, price="100")], payments=[dict(method="cash", amount="100")])
        c.execute("BEGIN"); c.execute("PRAGMA defer_foreign_keys=ON")
        try:
            old = services.create_sale(c, u, 1, d); c.execute("DELETE FROM sales WHERE id=?", [old])
            new = services.create_sale(c, u, 1, d); self.assertGreater(new, old)
            for t in ("sale_lines", "payments"): self.assertEqual(c.execute(f"SELECT COUNT(*) FROM {t} WHERE sale_id=?", [new]).fetchone()[0], 1)
        finally:
            c.execute("ROLLBACK"); c.close()

    def test_sale_slip_a4(self):
        from app.main import doc_pages
        L = lambda n, d="ก": [dict(description=d) for _ in range(n)]
        self.assertEqual([[len(p) for p, _ in doc_pages(x, 9, 46)] for x in ([], L(9), L(10), L(5, "ก" * 60), L(1, "ก" * 999))], [[0], [9], [9, 1], [4, 1], [1]])
        c = db.connect(); lot = c.execute("SELECT l.id FROM lots l JOIN products p ON p.id=l.product_id WHERE p.code='other'").fetchone()[0]; cu = c.execute("SELECT id FROM customers WHERE code='900001'").fetchone()[0]; c.close()
        r = self.ok(self.bn.post("/api/sales", json=dict(customer_id=cu, lines=[dict(lot_id=lot, qty=1, price="10", description=f"รายการ{i}") for i in range(10)], payments=[dict(method="cash", amount="100")])))
        h = self.bn.get(f"/print/sale/{r['id']}").text
        self.assertEqual(h.count('class="sheet"'), 2); self.assertEqual(h.count(">สำเนา<"), 2); self.assertEqual(h.count("***หนึ่งร้อยบาทถ้วน***"), 2); self.assertIn("size:A4", h); self.assertIn("รายการ9", h)
        self.assertEqual(self.spo.get(f"/print/sale/{r['id']}").status_code, 400); self.assertEqual(self.bn.get("/print/blank/sale").text.count('class="sheet"'), 1)

    def test_receipt_and_tax_a4(self):
        c = db.connect(); lot = c.execute("SELECT l.id FROM lots l JOIN products p ON p.id=l.product_id WHERE p.code='other'").fetchone()[0]; cu = c.execute("SELECT id FROM customers WHERE code='900001'").fetchone()[0]; c.close()
        r = self.ok(self.bn.post("/api/sales", json=dict(customer_id=cu, lines=[dict(lot_id=lot, qty=2, price="3640")], payments=[dict(method="transfer", amount="7280")], receipt=True)))
        h = self.bn.get(f"/print/receipt/{r['id']}").text
        for t in (r["receipt_no"], "7,280.00", "476.26", "6,803.74", "เงินโอน"): self.assertGreaterEqual(h.count(t), 2, t)
        self.assertEqual(h.count("ผู้รับเงิน :"), 1); self.assertEqual(h.count(">สำเนา<"), 1); self.assertEqual(self.bn.get(f"/print/tax/{r['id']}").status_code, 400)
        r = self.ok(self.bn.post("/api/sales", json=dict(customer_id=cu, lines=[dict(lot_id=lot, qty=2, price="1145")], payments=[dict(method="cash", amount="2290")], tax=True)))
        h = self.bn.get(f"/print/tax/{r['id']}").text
        for t in (r["tax_no"], "2,290.00", "149.81", "2,140.19", "<span>2.00</span>", "<span>35</span>"): self.assertIn(t, h)
        self.assertNotIn(">สำเนา<", h); self.assertNotIn("<span>36</span>", h)
        self.assertEqual(self.bn.get("/print/blank/receipt").text.count('class="sheet"'), 1)

    def test_unexpected_error_is_logged(self):
        from unittest import mock
        import sqlite3
        k = TestClient(app, raise_server_exceptions=False); self.ok(k.post("/api/login", json=dict(username="own", password="testpass1")))
        for e, word in ((RuntimeError("boom-1"), "log.txt"), (sqlite3.OperationalError("database is locked"), "DBeaver")):
            with mock.patch("app.services.create_sale", side_effect=e):
                r = k.post("/api/sales", json={}); self.assertEqual(r.status_code, 500); self.assertIn(word, r.json()["error"])
        self.assertIn("boom-1", (db.DATA / "log.txt").read_text("utf-8"))

    def test_old_database_upgrade(self):
        """ฐานข้อมูลรุ่นก่อน (ไม่มีสาขาของลูกค้า) เปิดด้วยรุ่นนี้แล้วแบ่งสาขาให้เอง"""
        import subprocess
        d = tempfile.mkdtemp()
        code = ("from app import db;db.init();c=db.connect();c.execute('DROP INDEX ix_cust_branch');c.execute('ALTER TABLE customers DROP COLUMN branch_id');"
                "c.execute(\"INSERT INTO customers(code,first_name) VALUES('1','A'),('2','B')\");"
                "c.execute(\"INSERT INTO sales(branch_id,doc_no,sale_date,customer_id,total,created_at) SELECT 2,'x','2026-01-01',id,0,'' FROM customers WHERE code='2'\");"
                "c.close();db.init();db.init();c=db.connect();print([r[0] for r in c.execute('SELECT branch_id FROM customers ORDER BY code')],c.execute('PRAGMA integrity_check').fetchone()[0],c.execute('PRAGMA foreign_key_check').fetchall())")
        r = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent.parent, env={**os.environ, "FRANK_DATA": d, "FRANK_BACKUPS": d + "/bk"}, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "[1, 2, None] ok []", r.stderr)

    def test_add_branch(self):
        o, url = self.own, "/api/settings/branch"
        self.assertEqual(self.bn.post(url, json=dict(name="แอบเพิ่ม")).status_code, 400)
        self.ok(o.post(url, json=dict(name="ลาดพร้าว", code="lp", tax_id="1", tax_branch="00003", address="กทม", company="บ")))
        self.bad(o.post(url, json=dict(name="ลาดพร้าว")), "อยู่แล้ว"); self.bad(o.post(url, json=dict(name="x", code="LP")), "รหัสย่อ")
        self.bad(o.post(url, json=dict(name="x", tax_id="1", tax_branch="00003")), "เลขสาขาภาษี"); self.bad(o.post(url, json=dict(name="x", tax_branch="3")), "5 หลัก")
        self.ok(o.post(url, json=dict(name="กรอกผิด")))
        c = db.connect(); ids = {r["name"]: r["id"] for r in c.execute("SELECT * FROM branches")}; c.close()
        n, wrong = ids["ลาดพร้าว"], ids["กรอกผิด"]
        self.bad(o.post(f"{url}/2", json=dict(name="ลาดพร้าว")), "อยู่แล้ว")
        self.ok(o.post("/api/branch", json=dict(branch_id=wrong))); self.ok(o.post(f"{url}/{wrong}/delete", json={}))
        self.assertIn("สาขา บางนา", o.get("/").text); self.assertNotIn("กรอกผิด", o.get("/stock").text)
        self.bad(o.post(f"{url}/1/delete", json={}), "ลบไม่ได้")
        self.ok(o.post("/api/settings/users", json=dict(name="c", username="c", password="testpass1", branch_id=n, role="staff")))
        lp = TestClient(app); self.ok(lp.post("/api/login", json=dict(username="c", password="testpass1")))
        self.assertEqual(self.stock(lp), 0)
        self.ok(self.bn.post("/api/transfers", json=dict(to_branch=n, note="ของลาดพร้าว", lines=[dict(lot_id=self.lot, qty=3)])))
        c = db.connect(); tid = c.execute("SELECT MAX(id) FROM transfers").fetchone()[0]; c.close()
        self.assertNotIn("ของลาดพร้าว", self.spo.get("/transfers").text); self.assertIn("ของลาดพร้าว", lp.get("/transfers").text)
        self.bad(self.spo.post(f"/api/transfers/{tid}/receive", json={}), "ปลายทาง")
        self.ok(lp.post(f"/api/transfers/{tid}/receive", json={})); self.assertEqual(self.stock(lp), 3)
        s = self.ok(lp.post("/api/sales", json=self.sale(receipt=True)))
        self.assertTrue(s["doc_no"].endswith("000001")); self.assertEqual(self.stock(lp), 2)
        self.assertEqual(self.bn.get(f"/sales/{s['id']}").status_code, 400)
        self.assertIn("ลาดพร้าว", o.get("/reports?branch=0").text); self.assertIn("ลาดพร้าว", o.get("/stock").text)
        self.bad(o.post(f"{url}/{n}/delete", json={}), "ลบไม่ได้")

    def test_customers_jobs_pages_export(self):
        k = self.ok(self.bn.post("/api/customers", json=dict(first_name="<b>ทดสอบ</b>", phone="081-234-5678")))
        self.ok(self.bn.post(f"/api/customers/{k['id']}/rx", json=dict(r="-1.00", l="-1.25", pd="62")))
        self.assertEqual(self.bn.get("/api/customers?q=0812345678").json()[0]["id"], k["id"])
        self.ok(self.bn.post("/api/jobs", json=dict(customer_id=k["id"], price="2000", deposit="500", r="-1.00")))
        self.ok(self.bn.post("/api/stock/count", json=dict(lot_id=self.lot, counted="50"))); self.assertEqual(self.stock(self.bn), 50)
        s = self.ok(self.bn.post("/api/sales", json=self.sale(tax=True) | {"lines": [dict(lot_id=self.lot, price=1000, qty=1, description="=1+1")]}))
        for p in ("/", "/sell", f"/sell?customer={k['id']}", f"/sell?edit={s['id']}", "/sales", "/sales?q=69", f"/sales/{s['id']}", "/customers", f"/customers/{k['id']}", "/stock", "/stock?q=Q-681&low=1", "/stock/3", "/transfers",
                  "/jobs?all=1", f"/jobs?customer={k['id']}", "/reports", "/settings", f"/print/sale/{s['id']}", f"/print/tax/{s['id']}", "/print/job/1", "/print/blank/job", "/print/blank/info", "/print/blank/sale", "/print/blank/receipt", f"/print/envelope/{k['id']}"):
            r = self.own.get(p); self.assertEqual(r.status_code, 200, p); self.assertNotIn("<b>ทดสอบ", r.text)
        ws = openpyxl.load_workbook(io.BytesIO(self.bn.get("/export").content)).active
        self.assertEqual(ws["A1"].value, "เอกสาร"); self.assertNotIn("f", {x.data_type for r in ws for x in r})

    def test_receipt_prefix_per_branch(self):
        """SPO ออก SP + 5 หลัก ต่อจากเลขเดิม ; บางนายังเป็น BC + 4 หลัก"""
        c = db.connect()
        c.execute("UPDATE branches SET tax_branch='00001',address='ที่อยู่',tax_id='1' WHERE id=2")
        c.close()
        p = db.period(db.today())
        c = db.connect()
        c.execute("INSERT INTO doc_sequences VALUES(2,'receipt',?,76) ON CONFLICT(branch_id,kind,period) DO UPDATE SET last_no=76", [p])
        c.close()
        for cl, want in ((self.spo, rf"SP{p}00077"), (self.spo, rf"SP{p}00078"), (self.bn, rf"BC{p}\d{{4}}")):
            s = self.ok(cl.post("/api/sales", json=self.sale(receipt=True)))
            self.assertRegex(s["receipt_no"], f"^{want}$")
            self.assertIn(s["receipt_no"], cl.get(f"/print/receipt/{s['id']}").text)
        s = self.ok(self.spo.post("/api/sales", json=self.sale(tax=True)))
        self.assertRegex(s["tax_no"], rf"^RC{p}\d{{5}}$")

    def test_import_spo_layout(self):
        """ไฟล์ของ SPO วางต้นทุน/หมายเหตุ และวันที่/ประเภทสลับกับบางนา ; ราคาที่ตั้งไว้แล้วต้องไม่ถูกทับ"""
        wb = openpyxl.Workbook()
        p, k, t = wb.active, wb.create_sheet("001-ประวัติลูกค้า"), wb.create_sheet("002-รายการขาย")
        p.title = "000-รายการสินค้า"
        p.append(["UPC"]), p.append(["F1", "กรอบ", 9, None, None, "สายตา", "", "", "", "", 5, 9999, "", "Q"]), p.append(["IMPX", "ใหม่", 3, None, None, "สายตา", "", "", "", "", 7, 250, "", "R"])
        k.append(["รหัส", "ชื่อ", "", "", "", "", "", "", "", "Frame", "Lens", "Type", "วัน/เดือน/ปี"])
        k.append(["770001", "ทดสอบ", "นำเข้า", "", "", "", "", "", "", "กรอบ1", "เลนส์1", "Reading", "1/2/2569", "+1.00"]), k.append(["900001", "ลูกค้าทั่วไป"])
        h = [""] * 30
        h[25], h[26] = "หมายเหตุ", "ต้นทุน"
        t.append(h)
        def line(doc, no, net, cash=None, tr=None, card=None, gift=None):
            t.append([doc, "770001", "", "", no, "IMPX", "ของ", net, 1, net, None, net, cash, tr, card, gift, "SP691200009", 20261205, "Y", "", "", None, "", "R", "R-1", "1+1", 7, 0, 0, "ไทย"])
        line("6912000901", 1, 100, tr="Y", gift="60"), line("6912000901", 2, 50, card="1111")
        f = Path(TMP) / "spo.xlsx"
        wb.save(f)
        from app import importer
        r = importer.run(f, "SPO", True)
        self.assertEqual((r["bills"], r["total"], r["moves"]), (1, 150, 0))
        c = db.connect()
        s = c.execute("SELECT * FROM sales WHERE branch_id=2 AND doc_no='6912000901'").fetchone()
        self.assertEqual((s["receipt_no"], s["remitted"]), ("SP691200009", "2026-12-05"))
        self.assertEqual([tuple(x) for x in c.execute("SELECT unit_cost,note FROM sale_lines WHERE sale_id=?", [s["id"]])], [(700, "1+1")] * 2)
        self.assertEqual({tuple(x) for x in c.execute("SELECT method,amount,card_last4 FROM payments WHERE sale_id=?", [s["id"]])}, {("transfer", 4000, ""), ("gift", 6000, ""), ("card", 5000, "1111")})
        self.assertEqual(tuple(c.execute("SELECT exam_date,type,r FROM prescriptions ORDER BY id DESC LIMIT 1").fetchone()), ("1/2/2569", "Reading", "+1.00"))
        self.assertEqual([x[0] for x in c.execute("SELECT list_price FROM products WHERE code IN('F1','IMPX') ORDER BY code")], [474500, 25000])
        self.assertEqual(importer.run(f, "SPO", True)["skipped_bills"], 1)
        c.close()

    def test_bahttext(self):
        for s, t in ((0, "ศูนย์บาทถ้วน"), (728000, "เจ็ดพันสองร้อยแปดสิบบาทถ้วน"), (2150, "ยี่สิบเอ็ดบาทห้าสิบสตางค์"), (110000000, "หนึ่งล้านหนึ่งแสนบาทถ้วน"), (1100, "สิบเอ็ดบาทถ้วน"), (25, "ยี่สิบห้าสตางค์")):
            self.assertEqual(db.bahttext(s), t)

    def test_move_to_other_machine(self):
        """ส่งออก -> นำเข้าในโฟลเดอร์ว่าง (เหมือนเครื่องใหม่) ในอีก process"""
        import subprocess
        self.ok(self.bn.post("/api/sales", json=self.sale()))
        out = Path(TMP) / "ย้าย เครื่อง.db"
        db.export(out)
        n = db.inspect(out)["bills"]
        self.assertGreater(n, 0)
        bad = Path(TMP) / "bad.db"
        bad.write_bytes(b"not a database" * 99)
        with self.assertRaises(db.AppError):
            db.inspect(bad)
        code = ("import sys;from app import db;print(db.restore(sys.argv[1])['bills']);print(db.restore(sys.argv[1])['bills']);c=db.connect();"
                "print(c.execute('select count(*) from sessions').fetchone()[0],c.execute('select count(*) from users').fetchone()[0],len(list(db.BACKUPS.glob('before*'))))")
        d = tempfile.mkdtemp()
        r = subprocess.run([sys.executable, "-c", code, str(out)], cwd=Path(__file__).parent.parent, env={**os.environ, "FRANK_DATA": d + "/x", "FRANK_BACKUPS": d + "/bk"}, capture_output=True, text=True)
        self.assertEqual(r.stdout.split(), [str(n), str(n), "0", str(len(db.connect().execute("select 1 from users").fetchall())), "1"], r.stderr)


if __name__ == "__main__":
    unittest.main()
