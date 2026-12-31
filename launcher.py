"""โปรแกรมที่ผู้ใช้เปิด: หน้าต่างควบคุมเล็กๆ ที่เปิดเซิร์ฟเวอร์ในเครื่องและหน้าขายให้
   ใช้เป็นตัวหลักของ FrankLunettes.exe (สร้างด้วย build.bat) หรือ  python launcher.py"""
import json, os, re, shutil, socket, subprocess, sys, threading, time, traceback, urllib.request
from datetime import date
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from app import db

FROZEN = getattr(sys, "frozen", False)
CFG = db.DATA / "config.json"
PORT = int(os.environ.get("FRANK_PORT") or 8000)
HOME = Path(os.environ.get("FRANK_INSTALL") or Path.home() / "FrankLunettes")
EXE = HOME / "FrankLunettes.exe"
NOWIN = 0x08000000


def log(text):
    db.DATA.mkdir(parents=True, exist_ok=True)
    f = db.DATA / "log.txt"
    if f.exists() and f.stat().st_size > 1_000_000:
        f.replace(db.DATA / "log_old.txt")
    with open(f, "a", encoding="utf-8") as h:
        h.write(f"{db.now()} {text}\n")


def load():
    try:
        return json.loads(CFG.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save(**k):
    db.DATA.mkdir(parents=True, exist_ok=True)
    tmp = CFG.with_suffix(".tmp")
    tmp.write_text(json.dumps(k, ensure_ascii=False), "utf-8")
    tmp.replace(CFG)


def alive(url, timeout=3):
    try:
        with urllib.request.urlopen(url + "/health", timeout=timeout) as r:
            return json.load(r).get("app") == "frank-pos"
    except Exception:
        return False


def address(text):
    """192.168.1.10 -> http://192.168.1.10:8000"""
    t = re.sub(r"\s", "", text).rstrip("/")
    if not t:
        return ""
    t = t if re.match(r"https?://", t) else "http://" + t
    return t if t.startswith("https") or re.search(r":\d+$", t) else f"{t}:{PORT}"


def my_ips():
    try:
        ips = {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        ips = set()
    main = ""
    try:  # การ์ดที่ใช้ออกเน็ตจริงขึ้นก่อน (UDP connect ไม่ส่งข้อมูลออกไป)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            main = s.getsockname()[0]
    except OSError:
        pass
    return sorted((i for i in ips | {main} if i and not i.startswith(("127.", "169.254."))), key=lambda i: (i != main, i))


def show(url):
    """เปิดเป็นหน้าต่างโปรแกรมด้วย Edge (มีใน Windows ทุกเครื่อง) ถ้าไม่มีใช้เบราว์เซอร์ปกติ"""
    if os.environ.get("FRANK_NOWINDOW"):
        return
    for base in ("ProgramFiles(x86)", "ProgramFiles"):
        e = Path(os.environ.get(base, "")) / "Microsoft/Edge/Application/msedge.exe"
        if e.is_file():
            subprocess.Popen([str(e), f"--app={url}", "--start-maximized"])
            return
    import webbrowser
    webbrowser.open(url)


def install():
    """คัดลอกตัวโปรแกรมลงเครื่อง + ไอคอนบนหน้าจอ เพื่อให้ถอดแฟลชไดรฟ์ได้"""
    if not FROZEN:
        return
    me = Path(sys.executable).resolve()
    if me != EXE.resolve():
        HOME.mkdir(parents=True, exist_ok=True)
        new = EXE.with_suffix(".new")
        shutil.copy2(me, new)
        new.replace(EXE)
    # บันทึกในโฟลเดอร์โปรแกรมก่อนแล้วค่อยคัดลอก เพราะ WScript.Shell เขียนลงพาธภาษาไทย (เช่น เดสก์ท็อป) ไม่ได้ทุกเครื่อง
    ps = ("$ErrorActionPreference='Stop';$f=Join-Path $env:FL_DIR 'Frank Lunettes.lnk';"
          "$l=(New-Object -ComObject WScript.Shell).CreateShortcut($f);"
          "$l.TargetPath=$env:FL_EXE;$l.WorkingDirectory=$env:FL_DIR;$l.Save();"
          "$to=if($env:FRANK_SHORTCUTS){,$env:FRANK_SHORTCUTS}else{'Desktop','Programs'|%{[Environment]::GetFolderPath($_)}};"
          "foreach($d in $to){Copy-Item -LiteralPath $f -Destination $d -Force}")
    if not os.environ.get("FRANK_NOSHORTCUT"):
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], env={**os.environ, "FL_EXE": str(EXE), "FL_DIR": str(HOME)}, creationflags=NOWIN, check=True, timeout=60)


class Server:
    def __init__(self):
        self.s = self.t = None
        self.port, self.error = PORT, ""

    def start(self, share):
        import uvicorn
        from app.main import app
        self.error = ""
        host = "0.0.0.0" if share else "127.0.0.1"
        sock = socket.socket()
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((host, PORT))
        except OSError:
            sock.close()
            raise db.AppError(f"ช่องทาง {PORT} ถูกโปรแกรมอื่นใช้อยู่ ปิดโปรแกรมนั้นหรือเปิดเครื่องใหม่แล้วลองอีกครั้ง")
        # log_config=None จำเป็นสำหรับ .exe แบบไม่มีหน้าต่างดำ (ไม่มี stdout ให้เขียน)
        self.s = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, timeout_graceful_shutdown=3))

        def run():
            try:
                self.s.run(sockets=[sock])
            except BaseException:
                self.error = traceback.format_exc()
                log(self.error)
            finally:
                sock.close()
        self.t = threading.Thread(target=run, daemon=True)
        self.t.start()
        for _ in range(150):
            if self.s.started and alive(f"http://127.0.0.1:{PORT}", 1):
                return
            if not self.t.is_alive():
                break
            time.sleep(0.1)
        self.stop()
        raise db.AppError(f"เปิดระบบไม่สำเร็จ ดูรายละเอียดที่ {db.DATA / 'log.txt'}")

    def stop(self):
        if self.s:
            self.s.should_exit = True
            self.t.join(10)
        self.s = None


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Frank Lunettes")
        self.configure(bg="white", padx=28, pady=22)
        self.resizable(False, False)
        self.option_add("*Font", ("Leelawadee UI", 12))
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("TButton", padding=(14, 9), background="#f3f4f5")
        st.configure("Go.TButton", padding=(14, 13), background="#8c3b12", foreground="white", font=("Leelawadee UI", 15, "bold"))
        st.map("Go.TButton", background=[("active", "#732f0d"), ("disabled", "#c9a08c")])
        self.logo = tk.PhotoImage(file=str(Path(db.__file__).parent / "static" / "logo.png")).subsample(6)
        self.iconphoto(True, self.logo)
        self.srv, self.cfg, self.busy = Server(), load(), False
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.report_callback_exception = self.oops
        self.body = None
        if self.cfg.get("mode") == "main":
            self.after(50, self.run_main)
        elif self.cfg.get("mode") == "client":
            self.after(50, self.run_client)
        else:
            self.choose()

    # ---- ตัวช่วยวาด ----
    def page(self, title, text=""):
        if self.body:
            self.body.destroy()
        self.body = tk.Frame(self, bg="white")
        self.body.pack()
        tk.Label(self.body, image=self.logo, bg="white").pack(anchor="w")
        tk.Label(self.body, text=title, bg="white", font=("Leelawadee UI", 17, "bold")).pack(anchor="w", pady=(10, 2))
        self.msg = tk.Label(self.body, text=text, bg="white", fg="#53575e", justify="left", wraplength=470)
        self.msg.pack(anchor="w", pady=(0, 12))

    def btn(self, text, cmd, go=False, parent=None, note=""):
        b = ttk.Button(parent or self.body, text=text, command=cmd, style="Go.TButton" if go else "TButton")
        b.pack(fill="x", pady=(5, 0))
        if note:
            tk.Label(parent or self.body, text=note, bg="white", fg="#53575e", font=("Leelawadee UI", 10), justify="left", wraplength=470).pack(anchor="w", pady=(1, 7))
        return b

    def oops(self, *exc):
        log("".join(traceback.format_exception(*exc)))
        messagebox.showerror("Frank Lunettes", str(exc[1]) if isinstance(exc[1], db.AppError) else f"ทำรายการไม่สำเร็จ\n{exc[1]}\n\nรายละเอียดอยู่ใน {db.DATA / 'log.txt'}", parent=self)

    def work(self, text, job, done):
        """งานที่ใช้เวลานาน ทำเบื้องหลังเพื่อไม่ให้หน้าต่างค้าง"""
        self.busy = True
        self.page(text, "รอสักครู่ อย่าเพิ่งปิดหน้าต่างนี้")
        out = {}

        def run():
            try:
                out["ok"] = job()
            except BaseException as e:
                if not isinstance(e, db.AppError):
                    log(traceback.format_exc())
                out["err"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                return self.after(100, poll)
            self.busy = False
            done(out.get("ok"), out.get("err"))
        self.after(100, poll)

    # ---- เปิดครั้งแรก ----
    def choose(self):
        moved = self.cfg.get("moved")
        self.page("เครื่องนี้จะใช้ทำอะไร?", f"ข้อมูลของเครื่องนี้ถูกย้ายไปเครื่องใหม่แล้วเมื่อ {db.thdate(moved)} อย่าใช้เครื่องนี้เป็นเครื่องหลักอีก" if moved else "ทำครั้งเดียวตอนเปิดครั้งแรก เปลี่ยนทีหลังได้")
        self.btn("เป็นเครื่องหลักของร้าน", self.pick_main, note="เก็บข้อมูลทั้งหมดไว้ที่เครื่องนี้ มีได้เครื่องเดียวเท่านั้น")
        self.btn("ย้ายข้อมูลมาจากเครื่องเก่า", self.pick_restore, note="เลือกไฟล์ข้อมูลที่ได้จากเครื่องเก่า แล้วใช้เครื่องนี้เป็นเครื่องหลักแทน")
        self.btn("เป็นเครื่องขายอีกเครื่อง หรืออีกสาขา", self.pick_client, note="ใช้ข้อมูลร่วมกับเครื่องหลัก ต้องต่อถึงเครื่องหลักได้")

    def pick_main(self):
        if self.cfg.get("moved") and not messagebox.askyesno("Frank Lunettes", "ข้อมูลถูกย้ายไปเครื่องใหม่แล้ว ถ้าใช้สองเครื่องเป็นเครื่องหลักพร้อมกัน บิลและสต็อกจะไม่ตรงกัน\n\nยืนยันจะกลับมาใช้เครื่องนี้หรือไม่?", icon="warning", default="no", parent=self):
            return
        self.setup(mode="main", share=False)

    def setup(self, **cfg):
        def done(_, err):
            save(**cfg)
            self.cfg = cfg
            if err:
                messagebox.showwarning("Frank Lunettes", f"ใช้งานได้ แต่สร้างไอคอนบนหน้าจอไม่สำเร็จ\n{err}\n\nถ้าโปรแกรมเปิดซ้อนอยู่ ให้ปิดก่อนแล้วลองใหม่", parent=self)
            self.run_main() if cfg["mode"] == "main" else self.run_client()
        self.work("กำลังติดตั้ง", install, done)

    def pick_restore(self):
        f = filedialog.askopenfilename(parent=self, title="เลือกไฟล์ข้อมูลจากเครื่องเก่า", filetypes=[("ไฟล์ข้อมูล Frank Lunettes", "*.db")])
        if not f:
            return
        i = db.inspect(f)
        have = ""
        if db.DB.exists():
            try:
                now = db.inspect(db.DB)
                have = f"\n\nข้อมูลเดิมในเครื่องนี้ ({now['bills']} บิล ล่าสุด {now['last'] or '-'}) จะถูกแทนที่ โดยเก็บสำรองไว้ให้"
            except db.AppError:
                have = "\n\nข้อมูลเดิมในเครื่องนี้จะถูกแทนที่"
        if not messagebox.askyesno("ใช้ข้อมูลจากไฟล์นี้?", f"บิล {i['bills']:,} ใบ ล่าสุดวันที่ {i['last'] or '-'}\nลูกค้า {i['customers']:,} คน{have}", parent=self):
            return
        self.srv.stop()

        def done(_, err):
            if err:
                messagebox.showerror("Frank Lunettes", f"นำข้อมูลเข้าไม่สำเร็จ ข้อมูลเดิมยังอยู่ในโฟลเดอร์สำรอง\n{err}", parent=self)
                return self.run_main() if self.cfg.get("mode") == "main" else self.choose()
            self.setup(mode="main", share=self.cfg.get("share", False))
        self.work("กำลังนำข้อมูลเข้า", lambda: db.restore(f), done)

    def pick_client(self):
        self.page("ต่อกับเครื่องหลัก", "ที่เครื่องหลัก ให้ติ๊ก \"ให้เครื่องอื่นใช้ด้วย\" แล้วนำที่อยู่ที่แสดงมาพิมพ์ตรงนี้")
        e = tk.Entry(self.body, font=("Consolas", 16), relief="solid", bd=1)
        e.insert(0, self.cfg.get("server", ""))
        e.pack(fill="x", ipady=7, pady=(0, 8))
        e.focus()

        def go(_=None):
            url = address(e.get())
            if not url:
                return
            self.work("กำลังหาเครื่องหลัก", lambda: alive(url, 6), lambda ok, err: self.setup(mode="client", server=url) if ok else (self.cfg.update(server=url), self.pick_client(),
                      messagebox.showerror("Frank Lunettes", f"ต่อกับ {url} ไม่ได้\n\n• เครื่องหลักเปิดโปรแกรมอยู่ไหม\n• ติ๊ก \"ให้เครื่องอื่นใช้ด้วย\" แล้วหรือยัง\n• สองเครื่องอยู่ Wi-Fi หรือ VPN เดียวกันไหม\n• Windows ถามเรื่องไฟร์วอลล์ ต้องกดอนุญาต", parent=self)))
        e.bind("<Return>", go)
        self.btn("เชื่อมต่อ", go, go=True)
        self.btn("ย้อนกลับ", self.choose)

    # ---- เครื่องหลัก ----
    def run_main(self):
        def done(_, err):
            if err:
                self.page("เปิดระบบไม่สำเร็จ", str(err))
                self.btn("ลองใหม่", self.run_main, go=True)
                self.btn("เปลี่ยนการตั้งค่าเครื่องนี้", self.reset)
                return
            self.main_page()
            self.open()
        self.work("กำลังเปิดระบบ", lambda: self.srv.start(self.cfg.get("share", False)), done)

    def open(self):
        show(f"http://localhost:{PORT}" if self.cfg["mode"] == "main" else self.cfg["server"])

    def main_page(self):
        self.page("เครื่องหลัก พร้อมใช้งาน", "เปิดหน้าต่างนี้ทิ้งไว้ตลอดเวลาขาย ย่อเก็บได้ ถ้าปิด ทุกเครื่องจะใช้งานไม่ได้")
        self.btn("เปิดหน้าขาย", self.open, go=True)
        v = tk.BooleanVar(value=self.cfg.get("share", False))

        def toggle():
            self.cfg["share"] = v.get()
            save(**self.cfg)

            def job():
                self.srv.stop()
                self.srv.start(self.cfg["share"])
            self.work("กำลังเปลี่ยนการตั้งค่า", job, lambda _, e: self.main_page() if not e else self.run_main())
        tk.Checkbutton(self.body, text="ให้เครื่องอื่นใช้ด้วย (เครื่องที่สอง หรืออีกสาขา)", variable=v, command=toggle, bg="white", activebackground="white").pack(anchor="w", pady=(14, 0))
        if self.cfg.get("share"):
            ips = my_ips()
            tk.Label(self.body, text="พิมพ์ที่อยู่นี้ในเครื่องอื่น" + (" (ลองทีละอันจนกว่าจะต่อได้)" if len(ips) > 1 else ""), bg="white", fg="#53575e").pack(anchor="w", padx=24)
            for ip in ips or ["เครื่องนี้ยังไม่ได้ต่อเครือข่าย"]:
                x = tk.Entry(self.body, font=("Consolas", 15, "bold"), relief="flat", readonlybackground="white")
                x.insert(0, ip)
                x.config(state="readonly")
                x.pack(anchor="w", padx=24)
        tk.Label(self.body, text="ข้อมูล", bg="white", font=("Leelawadee UI", 13, "bold")).pack(anchor="w", pady=(18, 0))
        g = tk.Frame(self.body, bg="white")
        g.pack(fill="x")
        for n, (t, cmd) in enumerate((("สำรองลงแฟลชไดรฟ์", self.do_backup), ("ย้ายไปเครื่องใหม่", self.do_move), ("นำเข้าไฟล์ Excel", self.do_excel),
                                      ("ใช้ข้อมูลจากไฟล์สำรอง", self.pick_restore), ("เปลี่ยนการตั้งค่าเครื่องนี้", self.reset))):
            g.columnconfigure(n % 2, weight=1, uniform="a")
            ttk.Button(g, text=t, command=cmd).grid(row=n // 2, column=n % 2, columnspan=2 if n == 4 else 1, sticky="ew", padx=2, pady=2)

    def ask_out(self, title):
        return filedialog.asksaveasfilename(parent=self, title=title, defaultextension=".db", initialfile=f"FrankLunettes_{date.today():%Y-%m-%d}.db", filetypes=[("ไฟล์ข้อมูล Frank Lunettes", "*.db")])

    def do_backup(self):
        f = self.ask_out("เก็บไฟล์สำรองไว้ที่ไหน")
        if f:
            self.guard(f)
            self.work("กำลังสำรองข้อมูล", lambda: db.inspect(db.export(Path(f))), lambda i, e: (self.main_page(), messagebox.showerror("Frank Lunettes", str(e), parent=self) if e else
                      messagebox.showinfo("สำรองเรียบร้อย", f"บิล {i['bills']:,} ใบ ลูกค้า {i['customers']:,} คน\n{f}\n\nไฟล์นี้มีข้อมูลลูกค้า เก็บให้ปลอดภัย", parent=self)))

    @staticmethod
    def guard(f):
        if Path(f).resolve().parent == db.DATA.resolve():
            raise db.AppError("เลือกที่เก็บอื่น เช่น แฟลชไดรฟ์ เพราะโฟลเดอร์นี้เป็นที่เก็บข้อมูลจริง")

    def do_move(self):
        if not messagebox.askyesno("ย้ายไปเครื่องใหม่", "โปรแกรมจะหยุดขายที่เครื่องนี้ แล้วบันทึกข้อมูลทั้งหมดและตัวโปรแกรมลงโฟลเดอร์ที่เลือก เช่น แฟลชไดรฟ์\n\nทุกเครื่องขายเสร็จแล้วใช่ไหม?", parent=self):
            return
        d = filedialog.askdirectory(parent=self, title="เลือกแฟลชไดรฟ์หรือโฟลเดอร์ที่จะเก็บ")
        if not d:
            return
        out = Path(d) / f"FrankLunettes_ย้ายเครื่อง_{date.today():%Y-%m-%d}"

        def job():
            self.srv.stop()
            out.mkdir(parents=True, exist_ok=True)
            i = db.inspect(db.export(out / "ข้อมูลร้าน.db"))
            if FROZEN:
                shutil.copy2(sys.executable, out / "FrankLunettes.exe")
            return i

        def done(i, err):
            if err:
                messagebox.showerror("ย้ายไม่สำเร็จ", f"{err}\n\nข้อมูลในเครื่องนี้ยังใช้ได้ตามเดิม", parent=self)
                return self.run_main()
            self.cfg = {"moved": db.today()}
            save(**self.cfg)
            self.choose()
            messagebox.showinfo("พร้อมย้ายแล้ว", f"บันทึกครบ {i['bills']:,} บิล ไว้ที่\n{out}\n\nที่เครื่องใหม่:\n1. เปิด FrankLunettes.exe จากโฟลเดอร์นี้\n2. กด \"ย้ายข้อมูลมาจากเครื่องเก่า\"\n3. เลือกไฟล์ \"ข้อมูลร้าน.db\"", parent=self)
        self.work("กำลังเตรียมข้อมูลสำหรับย้าย", job, done)

    def do_excel(self):
        f = filedialog.askopenfilename(parent=self, title="เลือกไฟล์ Excel ยอดขาย", filetypes=[("Excel", "*.xlsx")])
        if not f:
            return
        self.page("นำเข้าไฟล์ Excel", Path(f).name)
        c = db.connect()
        bs = c.execute("SELECT code,name FROM branches ORDER BY id").fetchall()
        c.close()
        b, only = tk.StringVar(value=bs[0]["code"]), tk.BooleanVar()
        tk.Label(self.body, text="ไฟล์นี้เป็นของสาขาไหน", bg="white").pack(anchor="w")
        for r in bs:
            tk.Radiobutton(self.body, text=r["name"], value=r["code"], variable=b, bg="white", activebackground="white").pack(anchor="w", padx=16)
        tk.Checkbutton(self.body, text="เอาเฉพาะบิล ไม่ยุ่งกับสต็อก (ใช้กับไฟล์เดือนเก่า)", variable=only, bg="white", activebackground="white").pack(anchor="w", pady=8)

        def go():
            from app import importer
            code, o = b.get(), only.get()

            def job():
                db.backup()
                return importer.run(f, code, o)
            self.work("กำลังนำเข้าไฟล์ Excel", job, lambda r, e: (self.main_page(), messagebox.showerror("นำเข้าไม่สำเร็จ", f"{e}\n\nข้อมูลเดิมไม่เปลี่ยน", parent=self) if e else messagebox.showinfo("นำเข้าเรียบร้อย",
                      f"บิลใหม่ {r['bills']:,} ใบ รวม {r['total']:,.2f} บาท\nบิลที่มีอยู่แล้ว (ข้าม) {r['skipped_bills']:,} ใบ\nลูกค้าใหม่ {r['customers']:,} คน", parent=self)))
        self.btn("นำเข้า", go, go=True)
        self.btn("ยกเลิก", self.main_page)

    # ---- เครื่องลูก ----
    def run_client(self):
        url = self.cfg["server"]

        def done(ok, err):
            if ok:
                self.page("ต่อกับเครื่องหลักแล้ว", url)
                self.btn("เปิดหน้าขาย", self.open, go=True)
                self.btn("เปลี่ยนการตั้งค่าเครื่องนี้", self.reset)
                self.open()
            else:
                self.page("ต่อกับเครื่องหลักไม่ได้", f"{url}\nเช็กว่าเครื่องหลักเปิดโปรแกรมอยู่ และเครื่องนี้ต่อ Wi-Fi หรือ VPN แล้ว")
                self.btn("ลองใหม่", self.run_client, go=True)
                self.btn("เปลี่ยนการตั้งค่าเครื่องนี้", self.reset)
        self.work("กำลังต่อกับเครื่องหลัก", lambda: alive(url, 6), done)

    def reset(self):
        if self.srv.s and not messagebox.askyesno("เปลี่ยนการตั้งค่า", "ระบบจะหยุดชั่วคราว เครื่องอื่นจะใช้ไม่ได้จนกว่าจะตั้งค่าเสร็จ ข้อมูลไม่หาย\n\nทำต่อหรือไม่?", parent=self):
            return
        self.work("กำลังหยุดระบบ", self.srv.stop, lambda *_: self.choose())

    def close(self):
        if self.busy:
            return
        if self.srv.s and not messagebox.askyesno("ปิดโปรแกรม", "ปิดแล้วทุกเครื่องจะขายไม่ได้จนกว่าจะเปิดใหม่\n\nปิดเลยหรือไม่?", parent=self):
            return
        self.srv.stop()
        self.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    if load().get("mode") == "main" and alive(f"http://127.0.0.1:{PORT}", 1):
        return show(f"http://localhost:{PORT}")  # เปิดอยู่แล้ว แค่เปิดหน้าขายเพิ่ม
    App().mainloop()


if __name__ == "__main__":
    main()
