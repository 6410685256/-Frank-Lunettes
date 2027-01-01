"""โปรแกรมที่ผู้ใช้เปิด: ไม่มีหน้าต่างควบคุม เปิดแล้วเจอหน้าล็อกอินเลย ทุกอย่างที่เหลือทำในหน้าเว็บตามสิทธิ์ของบัญชี
   ครั้งแรกของแต่ละเครื่องเท่านั้นที่ถามว่าเป็นเครื่องหลักหรือเครื่องขาย
   ใช้เป็นตัวหลักของ FrankLunettes.exe (สร้างด้วย build.bat) หรือ  python launcher.py"""
import ctypes, json, os, queue, re, secrets, shutil, socket, subprocess, sys, threading, time, traceback, urllib.request
from datetime import date
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from app import db, sync
from app.version import VERSION

FROZEN = getattr(sys, "frozen", False)
CFG = db.DATA / "config.json"
TOKEN = db.DATA / "control.key"
PORT = int(os.environ.get("FRANK_PORT") or 8000)
HOME = Path(os.environ.get("FRANK_INSTALL") or Path.home() / "FrankLunettes")
EXE = HOME / "FrankLunettes.exe"
QUIET = bool(os.environ.get("FRANK_NOWINDOW"))  # ใช้ตอนทดสอบ: ไม่เปิดหน้าต่างใดๆ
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


def health(url, timeout=3):
    """ข้อมูลของระบบที่เปิดอยู่ หรือ None ; รุ่นแรกๆ ไม่มีเลขรุ่น"""
    try:
        with urllib.request.urlopen(url + "/health", timeout=timeout) as r:
            j = json.load(r)
            return j if j.get("app") == "frank-pos" else None
    except Exception:
        return None


def alive(url, timeout=3):
    return bool(health(url, timeout))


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


def tell(text, title="Frank Lunettes", error=True):
    log(text)
    if not QUIET:
        ctypes.windll.user32.MessageBoxW(None, text, title, (0x10 if error else 0x40) | 0x40000)


def install():
    """คัดลอกตัวโปรแกรมลงเครื่อง + ไอคอนบนหน้าจอ เพื่อให้ถอดแฟลชไดรฟ์ได้"""
    HOME.mkdir(parents=True, exist_ok=True)
    new = EXE.with_suffix(".new")
    shutil.copy2(sys.executable, new)
    for n in range(20):  # ตัวเก่าเพิ่งปิด Windows อาจยังไม่ปล่อยไฟล์
        try:
            new.replace(EXE)
            break
        except PermissionError:
            if n == 19:
                raise
            time.sleep(0.5)
    # บันทึกในโฟลเดอร์โปรแกรมก่อนแล้วค่อยคัดลอก เพราะ WScript.Shell เขียนลงพาธภาษาไทย (เช่น เดสก์ท็อป) ไม่ได้ทุกเครื่อง
    ps = ("$ErrorActionPreference='Stop';$f=Join-Path $env:FL_DIR 'Frank Lunettes.lnk';"
          "$l=(New-Object -ComObject WScript.Shell).CreateShortcut($f);"
          "$l.TargetPath=$env:FL_EXE;$l.WorkingDirectory=$env:FL_DIR;$l.Save();"
          "$to=if($env:FRANK_SHORTCUTS){,$env:FRANK_SHORTCUTS}else{'Desktop','Programs'|%{[Environment]::GetFolderPath($_)}};"
          "foreach($d in $to){Copy-Item -LiteralPath $f -Destination $d -Force}")
    if not os.environ.get("FRANK_NOSHORTCUT"):
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], env={**os.environ, "FL_EXE": str(EXE), "FL_DIR": str(HOME)}, creationflags=NOWIN, check=True, timeout=60)


def use_installed():
    """เปิดจากแฟลชไดรฟ์หรือโฟลเดอร์ดาวน์โหลด: ติดตั้ง (ถ้าใหม่กว่า) แล้วให้ตัวที่ติดตั้งทำงานแทน ; คืน True เมื่อส่งต่อแล้ว"""
    if not FROZEN or Path(sys.executable).resolve() == EXE.resolve():
        return False
    cfg = load()
    if not EXE.exists() or VERSION > cfg.get("version", 0):
        try:
            waiting("กำลังติดตั้ง", install)
        except Exception as e:
            log(traceback.format_exc())
            if EXE.with_suffix(".new").exists() or not EXE.exists():
                tell(f"ติดตั้งไม่สำเร็จ ปิดโปรแกรม Frank Lunettes ที่เปิดอยู่ให้หมดแล้วลองใหม่\n\n{e}")
                return True
            tell("ติดตั้งแล้ว แต่สร้างไอคอนบนหน้าจอไม่สำเร็จ เปิดได้จาก " + str(EXE), error=False)
        save(**{**load(), "version": VERSION})
    release()
    # ให้ตัวใหม่แตกไฟล์ของตัวเอง ไม่ใช้โฟลเดอร์ชั่วคราวของตัวนี้ที่กำลังจะถูกลบ
    subprocess.Popen([str(EXE)], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, cwd=str(HOME))
    return True


MUTEX = None


def only_one():
    """กันเปิดซ้อน: ดับเบิลคลิกซ้ำตอนกำลังเปิด"""
    global MUTEX
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    MUTEX = k.CreateMutexW(None, False, f"FrankLunettes-{PORT}")
    if ctypes.get_last_error() == 183:
        release()
        return False
    return True


def release():
    global MUTEX
    if MUTEX:
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(MUTEX))
    MUTEX = None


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


class Control:
    """สิ่งที่หน้า "ดูแลระบบ" สั่งโปรแกรมได้ ; คำสั่งทำหลังตอบหน้าเว็บแล้ว เพราะต้องหยุดเซิร์ฟเวอร์"""
    def __init__(self, share):
        self.share, self.q, self.token = share, queue.Queue(), secrets.token_hex(24)

    def send(self, act, arg=None):
        self.q.put((act, arg))

    @staticmethod
    def ips():
        return my_ips()

    @staticmethod
    def move():
        out = HOME.parent / f"FrankLunettes_ย้ายเครื่อง_{date.today():%Y-%m-%d}"
        out.mkdir(parents=True, exist_ok=True)
        i = db.inspect(db.export(out / "ข้อมูลร้าน.db"))
        if FROZEN:
            shutil.copy2(sys.executable, out / "FrankLunettes.exe")
        cfg = load()
        save(moved=db.today(), **({"version": cfg["version"]} if "version" in cfg else {}))
        if not QUIET:
            subprocess.Popen(["explorer", str(out)])
        return out, i


# ---------- หน้าต่างเล็กที่ใช้เฉพาะตอนเปิดและครั้งแรก ----------
KEEP = []  # ถ้าหน้าต่างที่ปิดแล้วถูกเก็บกวาดจากเธรดอื่น Tcl จะทำให้ทั้งโปรแกรมล้ม จึงเก็บอ้างอิงไว้จนปิดโปรแกรม


class Window(tk.Tk):
    def __init__(self):
        super().__init__()
        KEEP.append(self)
        self.title("Frank Lunettes")
        self.configure(bg="white", padx=28, pady=22)
        self.resizable(False, False)
        self.option_add("*Font", ("Leelawadee UI", 12))
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("TButton", padding=(14, 9), background="#f3f4f5")
        st.configure("Go.TButton", padding=(14, 13), background="#8c3b12", foreground="white", font=("Leelawadee UI", 15, "bold"))
        st.map("Go.TButton", background=[("active", "#732f0d"), ("disabled", "#c9a08c")])
        self.logo = tk.PhotoImage(master=self, file=str(Path(db.__file__).parent / "static" / "logo.png")).subsample(6)
        self.iconphoto(True, self.logo)
        self.body, self.busy, self.result = None, False, None
        self.protocol("WM_DELETE_WINDOW", lambda: None if self.busy else self.destroy())
        self.report_callback_exception = self.oops

    def page(self, title, text=""):
        if self.body:
            self.body.destroy()
        self.body = tk.Frame(self, bg="white")
        self.body.pack()
        tk.Label(self.body, image=self.logo, bg="white").pack(anchor="w")
        tk.Label(self.body, text=title, bg="white", font=("Leelawadee UI", 17, "bold")).pack(anchor="w", pady=(10, 2))
        tk.Label(self.body, text=text, bg="white", fg="#53575e", justify="left", wraplength=470).pack(anchor="w", pady=(0, 12))

    def btn(self, text, cmd, go=False, note=""):
        ttk.Button(self.body, text=text, command=cmd, style="Go.TButton" if go else "TButton").pack(fill="x", pady=(5, 0))
        if note:
            tk.Label(self.body, text=note, bg="white", fg="#53575e", font=("Leelawadee UI", 10), justify="left", wraplength=470).pack(anchor="w", pady=(1, 7))

    def oops(self, *exc):
        log("".join(traceback.format_exception(*exc)))
        messagebox.showerror("Frank Lunettes", str(exc[1]) if isinstance(exc[1], db.AppError) else f"ทำรายการไม่สำเร็จ\n{exc[1]}", parent=self)

    def work(self, text, job, done):
        """งานที่ใช้เวลานาน ทำเบื้องหลังเพื่อไม่ให้หน้าต่างค้าง"""
        self.busy = True
        self.page(text, "รอสักครู่")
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
                return self.after(80, poll)
            self.busy = False
            done(out.get("ok"), out.get("err"))
        self.after(80, poll)

    def finish(self, **cfg):
        self.result = cfg
        self.destroy()


def waiting(text, job):
    """แสดงหน้าต่าง "รอสักครู่" ระหว่างทำงาน แล้วปิดเอง"""
    if QUIET:
        return job()
    w, out = Window(), {}
    w.work(text, job, lambda ok, err: (out.update(ok=ok, err=err), w.destroy()))
    w.mainloop()
    if out.get("err"):
        raise out["err"]
    return out.get("ok")


class Setup(Window):
    """ถามครั้งเดียวต่อเครื่อง"""
    def __init__(self):
        super().__init__()
        self.cfg = load()
        self.choose()

    def choose(self):
        moved = self.cfg.get("moved")
        self.page("ติดตั้งครั้งแรก: เครื่องนี้คือเครื่องไหน?", f"ข้อมูลของเครื่องนี้ถูกย้ายไปเครื่องใหม่แล้วเมื่อ {db.thdate(moved)} อย่าใช้เป็นเครื่องหลักอีก" if moved else "ถามครั้งนี้ครั้งเดียว ครั้งต่อไปเปิดแล้วจะเจอหน้าล็อกอินเลย")
        self.btn("เครื่องหลักของร้าน", self.pick_main, note="เก็บข้อมูลของทุกสาขา มีได้เครื่องเดียว")
        self.btn("เครื่องประจำสาขา", self.pick_node, note="เก็บข้อมูลของสาขาไว้ในเครื่องนี้ ขายได้แม้เครื่องแอดมินปิดหรือเน็ตหลุด (ต้องมีรหัสเชื่อมต่อจากแอดมิน)")
        self.btn("เครื่องขายอีกเครื่อง", self.pick_client, note="ใช้ข้อมูลจากเครื่องหลักหรือเครื่องประจำสาขา เครื่องนั้นต้องเปิดอยู่ตลอด")
        self.btn("ย้ายข้อมูลมาจากเครื่องเก่า", self.pick_restore, note="เลือกไฟล์ข้อมูลจากเครื่องเก่า แล้วใช้เครื่องนี้เป็นเครื่องหลักแทน")

    def pick_main(self):
        if self.cfg.get("moved") and not messagebox.askyesno("Frank Lunettes", "ข้อมูลถูกย้ายไปเครื่องใหม่แล้ว ถ้าใช้สองเครื่องเป็นเครื่องหลักพร้อมกัน บิลและสต็อกจะไม่ตรงกัน\n\nยืนยันจะกลับมาใช้เครื่องนี้หรือไม่?", icon="warning", default="no", parent=self):
            return
        self.finish(mode="main", share=False)

    def pick_restore(self):
        f = filedialog.askopenfilename(parent=self, title="เลือกไฟล์ข้อมูลจากเครื่องเก่า", filetypes=[("ไฟล์ข้อมูล Frank Lunettes", "*.db")])
        if not f:
            return
        i = db.inspect(f)
        have = "\n\nข้อมูลเดิมในเครื่องนี้จะถูกแทนที่ โดยเก็บสำรองไว้ให้" if db.DB.exists() else ""
        if not messagebox.askyesno("ใช้ข้อมูลจากไฟล์นี้?", f"บิล {i['bills']:,} ใบ ล่าสุดวันที่ {i['last'] or '-'}\nลูกค้า {i['customers']:,} คน{have}", parent=self):
            return

        def done(_, err):
            if err:
                messagebox.showerror("Frank Lunettes", f"นำข้อมูลเข้าไม่สำเร็จ\n{err}", parent=self)
                return self.choose()
            self.finish(mode="main", share=False)
        self.work("กำลังนำข้อมูลเข้า", lambda: db.restore(f), done)

    def pick_node(self, problem="", hub="", code=""):
        self.page("เชื่อมต่อเป็นเครื่องประจำสาขา", problem or "ที่เครื่องแอดมิน เข้าหน้า \"ดูแลระบบ\" กด \"สร้างรหัสเชื่อมต่อ\" ของสาขานี้ แล้วนำที่อยู่และรหัสมาพิมพ์ตรงนี้")
        box = []
        for label, v in (("ที่อยู่เครื่องแอดมิน เช่น 100.64.0.1", hub), ("รหัสเชื่อมต่อ", code)):
            tk.Label(self.body, text=label, bg="white").pack(anchor="w")
            e = tk.Entry(self.body, font=("Consolas", 16), relief="solid", bd=1)
            e.insert(0, v)
            e.pack(fill="x", ipady=7, pady=(0, 8))
            box.append(e)
        box[0].focus()

        def go(_=None):
            url, key = address(box[0].get()), box[1].get().strip()
            if not url or not key:
                return
            if db.DB.exists():
                is_node, left = sync.unsent()
                extra = f"\n\nเครื่องนี้มีบิลที่ยังไม่ได้ส่งให้แอดมิน {left} ใบ ถ้าทำต่อ บิลเหล่านี้จะไม่เข้าระบบ" if left else ""
                if not messagebox.askyesno("Frank Lunettes", "ข้อมูลเดิมในเครื่องนี้จะถูกแทนที่ด้วยข้อมูลของสาขาจากเครื่องแอดมิน โดยเก็บสำรองของเดิมไว้ให้" + extra + "\n\nทำต่อหรือไม่?", icon="warning", default="no", parent=self):
                    return
            self.work("กำลังรับข้อมูลของสาขา", lambda: sync.setup_node(url, key), lambda _, err: done(url, key, err))

        def done(url, key, err):
            if err:
                return self.pick_node(str(err) if isinstance(err, db.AppError) else f"เชื่อมต่อไม่สำเร็จ {err}", url, key)
            self.finish(mode="main", share=False)
        box[1].bind("<Return>", go)
        self.btn("เชื่อมต่อ", go, go=True)
        self.btn("เลือกแบบอื่น", self.choose)

    def pick_client(self, problem=""):
        self.page("ต่อกับเครื่องหลัก", problem or "ที่เครื่องหลัก ให้ admin เข้าหน้า \"ดูแลระบบ\" กด \"เปิดให้เครื่องอื่นใช้\" แล้วนำที่อยู่ที่แสดงมาพิมพ์ตรงนี้")
        e = tk.Entry(self.body, font=("Consolas", 16), relief="solid", bd=1)
        e.insert(0, self.cfg.get("server", ""))
        e.pack(fill="x", ipady=7, pady=(0, 8))
        e.focus()

        def go(_=None):
            url = address(e.get())
            if url:
                self.cfg["server"] = url
                self.work("กำลังหาเครื่องหลัก", lambda: alive(url, 6), lambda ok, err: self.finish(mode="client", server=url) if ok else self.pick_client(
                    f"ต่อกับ {url} ไม่ได้ เช็กว่าเครื่องหลักเปิดโปรแกรมและเปิดให้เครื่องอื่นใช้แล้ว และสองเครื่องอยู่ Wi-Fi หรือ VPN เดียวกัน"))
        e.bind("<Return>", go)
        self.btn("เชื่อมต่อ", go, go=True)
        self.btn("เลือกแบบอื่น", self.choose)


# ---------- การทำงาน ----------
def serve():
    """เครื่องหลัก: เปิดระบบ เปิดหน้าล็อกอิน แล้วทำงานเบื้องหลังจนกว่า admin จะกดปิดระบบ"""
    from app.main import app
    cfg, srv = load(), Server()
    ctl = Control(cfg.get("share", False))
    app.state.ctl, app.state.busy = ctl, ""
    waiting("กำลังเปิดระบบ", lambda: srv.start(ctl.share))
    TOKEN.write_text(ctl.token, "utf-8")
    show(f"http://localhost:{PORT}")
    try:
        while True:
            try:
                act, arg = ctl.q.get(timeout=5)
            except queue.Empty:
                if srv.t.is_alive():
                    continue
                act, arg = "share", ctl.share  # เซิร์ฟเวอร์หยุดเอง: เปิดใหม่
            time.sleep(0.7)  # ให้หน้าเว็บได้รับคำตอบก่อน
            srv.stop()
            if act == "quit":
                return
            old, ctl.share = ctl.share, arg
            try:
                srv.start(arg)
            except db.AppError as e:
                ctl.share = old
                srv.start(old)
                tell(str(e))
            save(**{**load(), "share": ctl.share})
    finally:
        srv.stop()
        TOKEN.unlink(missing_ok=True)


def replace_running(h):
    """มีระบบเปิดอยู่แล้ว ; คืน True เมื่อหยุดตัวเก่าเพื่ออัปเดตแล้ว"""
    url = f"http://127.0.0.1:{PORT}"
    if h.get("version", 0) >= VERSION:
        return False
    try:
        body = json.dumps({"token": TOKEN.read_text("utf-8")}).encode()
        urllib.request.urlopen(urllib.request.Request(url + "/api/system/upgrade", body, {"Content-Type": "application/json"}), timeout=5).close()
    except Exception:
        tell("โปรแกรมรุ่นเก่ายังเปิดอยู่\n\nปิดหน้าต่างเล็กที่เขียนว่า \"เครื่องหลัก พร้อมใช้งาน\" ก่อน แล้วเปิดโปรแกรมนี้อีกครั้ง", error=False)
        return None
    for _ in range(60):
        if not alive(url, 1):
            time.sleep(1)
            return True
        time.sleep(0.3)
    tell("ปิดรุ่นเก่าไม่สำเร็จ เปิดเครื่องใหม่แล้วลองอีกครั้ง")
    return None


def client():
    cfg = load()
    if waiting("กำลังต่อกับเครื่องหลัก", lambda: alive(cfg["server"], 6)):
        return show(cfg["server"])
    w = Setup()
    w.pick_client("ต่อกับเครื่องหลักไม่ได้ เช็กว่าเครื่องหลักเปิดอยู่ และเครื่องนี้ต่อเน็ตหรือ VPN แล้ว จากนั้นกดเชื่อมต่ออีกครั้ง")
    w.mainloop()
    if w.result:
        save(**{**load(), **w.result})
        w.result["mode"] == "client" and show(w.result["server"]) or w.result["mode"] == "main" and run()


def run():
    local = f"http://127.0.0.1:{PORT}"
    cfg = load()
    if cfg.get("mode") == "main" and (h := health(local, 1)):
        stopped = replace_running(h)
        if stopped is None:
            return
        if not stopped:
            return show(f"http://localhost:{PORT}")
    if not MUTEX and not only_one():  # อีกตัวกำลังเปิดอยู่
        for _ in range(80):
            if alive(local, 1):
                return show(f"http://localhost:{PORT}")
            time.sleep(0.5)
        return
    if not cfg.get("mode"):
        w = Setup()
        w.mainloop()
        if not w.result:
            return
        save(**w.result, **({"version": cfg["version"]} if "version" in cfg else {}))
    if use_installed():
        return
    client() if load()["mode"] == "client" else serve()


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    try:
        run()
    except Exception as e:
        log(traceback.format_exc())
        tell(str(e) if isinstance(e, db.AppError) else f"เปิดโปรแกรมไม่สำเร็จ\n{e}\n\nรายละเอียดอยู่ใน {db.DATA / 'log.txt'}")


if __name__ == "__main__":
    main()
