"""เปิดโปรแกรม:  python run.py            (ใช้ได้เฉพาะเครื่องนี้)
              python run.py --share    (ให้เครื่องอื่นในเครือข่าย/VPN เข้าใช้ได้)"""
import socket, sys, threading, webbrowser
import uvicorn

PORT = 8000
if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    share = "--share" in sys.argv
    print(f"\n  Frank Lunettes POS\n  เครื่องนี้:     http://localhost:{PORT}")
    if share:
        for ip in sorted({a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}):
            print(f"  เครื่องอื่น:    http://{ip}:{PORT}")
    print("  ปิดโปรแกรม: กด Ctrl+C หรือปิดหน้าต่างนี้\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(2, webbrowser.open, [f"http://localhost:{PORT}"]).start()
    uvicorn.run("app.main:app", host="0.0.0.0" if share else "127.0.0.1", port=PORT, log_level="warning")
