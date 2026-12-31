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
from app import db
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
        self.ok(self.own.post("/api/backup", json={}))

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
