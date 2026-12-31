-- ฐานข้อมูล Frank Lunettes POS   (จำนวนเงินทุกช่องเก็บเป็น "สตางค์" แบบจำนวนเต็ม)
CREATE TABLE IF NOT EXISTS branches(
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL,
  company TEXT NOT NULL DEFAULT '', tax_branch TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '', tax_id TEXT NOT NULL DEFAULT '', vat_rate INTEGER NOT NULL DEFAULT 7);

CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL, pw TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN('owner','staff')), branch_id INTEGER NOT NULL REFERENCES branches(id),
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  branch_id INTEGER NOT NULL REFERENCES branches(id), expires TEXT NOT NULL);

-- ชีต 001-ประวัติลูกค้า (ใช้ร่วมกันทุกสาขา) ; ค่าสายตาแยกเป็นตารางของตัวเอง ไม่จำกัดจำนวนครั้ง
CREATE TABLE IF NOT EXISTS customers(
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE, first_name TEXT NOT NULL, last_name TEXT NOT NULL DEFAULT '',
  addr1 TEXT NOT NULL DEFAULT '', addr2 TEXT NOT NULL DEFAULT '', province TEXT NOT NULL DEFAULT '', postcode TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '', line_id TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_cust_phone ON customers(phone);
CREATE TABLE IF NOT EXISTS prescriptions(
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id), exam_date TEXT NOT NULL DEFAULT '',
  frame TEXT NOT NULL DEFAULT '', lens TEXT NOT NULL DEFAULT '', type TEXT NOT NULL DEFAULT '',
  r TEXT NOT NULL DEFAULT '', r_cyl TEXT NOT NULL DEFAULT '', r_ax TEXT NOT NULL DEFAULT '', r_va TEXT NOT NULL DEFAULT '', r_add TEXT NOT NULL DEFAULT '',
  l TEXT NOT NULL DEFAULT '', l_cyl TEXT NOT NULL DEFAULT '', l_ax TEXT NOT NULL DEFAULT '', l_va TEXT NOT NULL DEFAULT '', l_add TEXT NOT NULL DEFAULT '',
  pd TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_rx ON prescriptions(customer_id);

-- ชีต 000-รายการสินค้า : แยกเป็น สินค้า / Lot (ต้นทุน) / การเคลื่อนไหวสต็อก
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL, category TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '', supplier TEXT NOT NULL DEFAULT '', list_price INTEGER NOT NULL DEFAULT 0,
  track_stock INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS lots(
  id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id), lot TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
  cost INTEGER NOT NULL DEFAULT 0, UNIQUE(product_id,lot));

-- ชีต 002-รายการขาย : หัวบิล / บรรทัด / การชำระเงิน
CREATE TABLE IF NOT EXISTS sales(
  id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id), doc_no TEXT NOT NULL, sale_date TEXT NOT NULL,
  customer_id INTEGER NOT NULL REFERENCES customers(id), total INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'ok' CHECK(status IN('ok','void')), void_reason TEXT NOT NULL DEFAULT '',
  receipt_no TEXT, receipt_date TEXT, tax_no TEXT, tax_date TEXT, remitted TEXT,
  created_at TEXT NOT NULL, created_by INTEGER REFERENCES users(id), client_token TEXT UNIQUE,
  UNIQUE(branch_id,doc_no), UNIQUE(branch_id,receipt_no), UNIQUE(branch_id,tax_no));
CREATE INDEX IF NOT EXISTS ix_sales_cust ON sales(customer_id);
CREATE INDEX IF NOT EXISTS ix_sales_date ON sales(branch_id,sale_date);
CREATE TABLE IF NOT EXISTS sale_lines(
  id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id), line_no INTEGER NOT NULL,
  customer_id INTEGER REFERENCES customers(id), lot_id INTEGER NOT NULL REFERENCES lots(id), description TEXT NOT NULL,
  price INTEGER NOT NULL, qty INTEGER NOT NULL CHECK(qty<>0), discount INTEGER NOT NULL DEFAULT 0, net INTEGER NOT NULL,
  unit_cost INTEGER NOT NULL DEFAULT 0, box TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  UNIQUE(sale_id,line_no), CHECK(net = price*qty-discount));
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id),
  method TEXT NOT NULL CHECK(method IN('cash','transfer','card','gift','other')), amount INTEGER NOT NULL, card_last4 TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_pay ON payments(sale_id);

CREATE TABLE IF NOT EXISTS transfers(
  id INTEGER PRIMARY KEY, doc_no TEXT NOT NULL UNIQUE, from_branch INTEGER NOT NULL REFERENCES branches(id),
  to_branch INTEGER NOT NULL REFERENCES branches(id), status TEXT NOT NULL DEFAULT 'sent' CHECK(status IN('sent','received','cancelled')),
  note TEXT NOT NULL DEFAULT '', sent_at TEXT NOT NULL, sent_by INTEGER REFERENCES users(id), done_at TEXT, done_by INTEGER REFERENCES users(id),
  CHECK(from_branch<>to_branch));
CREATE TABLE IF NOT EXISTS transfer_lines(
  id INTEGER PRIMARY KEY, transfer_id INTEGER NOT NULL REFERENCES transfers(id), lot_id INTEGER NOT NULL REFERENCES lots(id),
  qty INTEGER NOT NULL CHECK(qty>0));

-- สมุดสต็อก: บันทึกเพิ่มอย่างเดียว ยอดคงเหลือ = ผลรวม qty ของสาขานั้น
CREATE TABLE IF NOT EXISTS stock_moves(
  id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id), lot_id INTEGER NOT NULL REFERENCES lots(id),
  qty INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN('import','receive','out','adjust','sale','sale_undo','transfer_out','transfer_in')),
  unit_cost INTEGER, ref TEXT NOT NULL DEFAULT '', box TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  sale_id INTEGER REFERENCES sales(id), transfer_id INTEGER REFERENCES transfers(id), at TEXT NOT NULL, by_name TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_moves ON stock_moves(lot_id,branch_id,qty);
CREATE INDEX IF NOT EXISTS ix_moves_sale ON stock_moves(sale_id);
CREATE TRIGGER IF NOT EXISTS moves_no_update BEFORE UPDATE ON stock_moves BEGIN SELECT RAISE(ABORT,'สมุดสต็อกแก้ไขไม่ได้'); END;
CREATE TRIGGER IF NOT EXISTS moves_no_delete BEFORE DELETE ON stock_moves BEGIN SELECT RAISE(ABORT,'สมุดสต็อกลบไม่ได้'); END;

-- ใบรับสินค้า (สั่งตัดแว่น)
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id), doc_no TEXT NOT NULL, customer_id INTEGER NOT NULL REFERENCES customers(id),
  order_date TEXT NOT NULL, due_date TEXT NOT NULL DEFAULT '', rx TEXT NOT NULL DEFAULT '{}', frame TEXT NOT NULL DEFAULT '', frame_no TEXT NOT NULL DEFAULT '',
  lens TEXT NOT NULL DEFAULT '', lens_no TEXT NOT NULL DEFAULT '', price INTEGER NOT NULL DEFAULT 0, deposit INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '', examiner TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'waiting' CHECK(status IN('waiting','ready','done','cancelled')),
  UNIQUE(branch_id,doc_no));

CREATE TABLE IF NOT EXISTS doc_sequences(branch_id INTEGER NOT NULL, kind TEXT NOT NULL, period TEXT NOT NULL, last_no INTEGER NOT NULL,
  PRIMARY KEY(branch_id,kind,period));
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY, at TEXT NOT NULL, user_id INTEGER, action TEXT NOT NULL, detail TEXT NOT NULL);
