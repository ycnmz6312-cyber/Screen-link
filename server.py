"""ScreenLink - serveur PC (Windows). Capture ecran + audio -> telephone (USB adb / Wi-Fi)."""
import ctypes, json, os, queue, random, socket, struct, subprocess, sys, threading, time

PORT = 5000
BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def _bin(sub, name, fb):
    p = os.path.join(BASE, sub, name)
    return p if os.path.exists(p) else fb


FFMPEG = _bin("bin", "ffmpeg.exe", "ffmpeg")
ADB = _bin("adb", "adb.exe", "adb")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOGQ = queue.Queue()
ENCODERS = ["libx264"]
ENC_READY = threading.Event()
CURRENT = None


def log(*a):
    LOGQ.put(time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a))


def load_pin():
    p = os.path.join(os.path.expanduser("~"), ".screenlink_pin")
    try:
        return open(p).read().strip()
    except Exception:
        pin = f"{random.randint(0, 9999):04d}"
        try:
            open(p, "w").write(pin)
        except Exception:
            pass
        return pin


PIN = load_pin()

# ---------------------------------------------------------------- souris / ecran
if os.name == "nt":
    user32 = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        user32.SetProcessDPIAware()


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


MOVE, LDOWN, LUP, RDOWN, RUP, WHEEL, ABS = 0x1, 0x2, 0x4, 0x8, 0x10, 0x800, 0x8000


def mouse(flags, x=0, y=0, data=0):
    i = INPUT(0, _U(MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, 0)))
    user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT))


def screen_size():
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


# ---------------------------------------------------------------- encodeurs
def init_encoders():
    global ENCODERS
    ok = []
    for n in ["hevc_nvenc", "h264_nvenc", "hevc_qsv", "h264_qsv", "hevc_amf", "h264_amf"]:
        pix = "nv12" if "qsv" in n else "yuv420p"
        try:
            r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30:d=0.3",
                                "-pix_fmt", pix, "-c:v", n, "-f", "null", "-"],
                               capture_output=True, timeout=12, creationflags=NOWIN)
            if r.returncode == 0:
                ok.append(n)
        except Exception:
            pass
    ENCODERS = ok + ["libx264"]
    log("Encodeurs disponibles :", ", ".join(ENCODERS))
    ENC_READY.set()


def pick_encoder(pref, client_hevc):
    order = []
    if pref in ("auto", "hevc") and client_hevc:
        order += [e for e in ENCODERS if e.startswith("hevc")]
    if pref in ("auto", "h264") or not order:
        order += [e for e in ENCODERS if e.startswith("h264") or e == "libx264"]
    return order[0]


def auto_bitrate(w, h, fps, q, hevc, usb):
    bpp = 0.03 + 0.17 * q / 100.0
    if hevc:
        bpp *= 0.65
    mbps = w * h * fps * bpp / 1e6
    return max(1.0, min(mbps, 100.0 if usb else 40.0))


def enc_args(enc, mbps, fps, q):
    k = int(mbps * 1000)
    common = ["-b:v", f"{k}k", "-maxrate", f"{int(k * 1.3)}k", "-bufsize", f"{max(200, int(k / fps * 2))}k",
              "-g", str(fps * 2), "-bf", "0"]
    if "nvenc" in enc:
        a = ["-c:v", enc, "-preset", "p4" if q > 50 else "p2", "-tune", "ll", "-rc", "cbr", "-zerolatency", "1"]
    elif "qsv" in enc:
        a = ["-c:v", enc, "-preset", "veryfast"]
    elif "amf" in enc:
        a = ["-c:v", enc, "-usage", "ultralowlatency", "-quality", "balanced" if q > 60 else "speed", "-rc", "cbr"]
    else:
        a = ["-c:v", "libx264", "-preset", "ultrafast" if q < 40 else "superfast" if q < 75 else "veryfast",
             "-tune", "zerolatency"]
    return a + common


def build_cmd(enc, grab, W, H, fps, mbps, q):
    hevc = enc.startswith("hevc")
    pix = "nv12" if "qsv" in enc else "yuv420p"
    if grab == "ddagrab":
        src = ["-f", "lavfi", "-i", f"ddagrab=0:framerate={fps}:draw_mouse=1"]
        vf = f"hwdownload,format=bgra,scale={W}:{H}:flags=fast_bilinear,format={pix}"
    else:
        src = ["-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", "1", "-i", "desktop"]
        vf = f"scale={W}:{H}:flags=fast_bilinear,format={pix}"
    codec = "hevc" if hevc else "h264"
    return ([FFMPEG, "-hide_banner", "-loglevel", "warning"] + src + ["-vf", vf] + enc_args(enc, mbps, fps, q) +
            ["-an", "-flags", "low_delay", "-bsf:v", f"dump_extra=freq=keyframe,{codec}_metadata=aud=insert",
             "-flush_packets", "1", "-f", codec, "pipe:1"])


class AuSplitter:
    """Decoupe le flux Annex-B en access units (delimites par les AUD)."""

    def __init__(self, hevc):
        self.hevc, self.buf, self.scan = hevc, bytearray(), 0

    def feed(self, d):
        self.buf += d
        out = []
        while True:
            i = self.buf.find(b"\x00\x00\x01", self.scan)
            if i < 0 or i + 3 >= len(self.buf):
                self.scan = max(0, len(self.buf) - 3)
                break
            t = self.buf[i + 3]
            aud = ((t >> 1) & 0x3F) == 35 if self.hevc else (t & 0x1F) == 9
            self.scan = i + 3
            if aud:
                s = i - 1 if i > 0 and self.buf[i - 1] == 0 else i
                if s > 0:
                    out.append(bytes(self.buf[:s]))
                    del self.buf[:s]
                    self.scan = i - s + 3
        return out


def recv_exact(c, n):
    b = bytearray()
    while len(b) < n:
        x = c.recv(n - len(b))
        if not x:
            raise ConnectionError("closed")
        b += x
    return bytes(b)


# ---------------------------------------------------------------- session
class Session:
    def __init__(self, conn, addr):
        self.conn, self.addr = conn, addr
        self.alive, self.lock = True, threading.Lock()
        self.proc = self.pa = self.astream = None
        self.touch = self.down = False

    def send(self, t, payload):
        with self.lock:
            self.conn.sendall(struct.pack(">BI", t, len(payload)) + payload)

    def close(self):
        self.alive = False
        try:
            if self.proc:
                self.proc.kill()
        except Exception:
            pass
        self.proc = None
        try:
            self.conn.close()
        except Exception:
            pass
        try:
            if self.astream:
                self.astream.stop_stream(); self.astream.close()
            if self.pa:
                self.pa.terminate()
        except Exception:
            pass
        self.astream = self.pa = None
        if self.down:
            mouse(LUP)
            self.down = False

    def start_video(self, enc, W, H, fps, mbps, q):
        for grab in ("ddagrab", "gdigrab"):
            p = subprocess.Popen(build_cmd(enc, grab, W, H, fps, mbps, q), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, creationflags=NOWIN)
            threading.Thread(target=self._err, args=(p,), daemon=True).start()
            time.sleep(1.2)
            if p.poll() is None:
                log("Capture :", grab)
                return p
            log("Echec", grab, "-> essai suivant")
        raise RuntimeError("ffmpeg ne demarre pas")

    @staticmethod
    def _err(p):
        for line in p.stderr:
            log("ffmpeg:", line.decode(errors="ignore").strip())

    def open_audio(self):
        import pyaudiowpatch as pa
        self.pa = pa.PyAudio()
        wasapi = self.pa.get_host_api_info_by_type(pa.paWASAPI)
        spk = self.pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        if not spk.get("isLoopbackDevice"):
            for lb in self.pa.get_loopback_device_info_generator():
                if spk["name"] in lb["name"]:
                    spk = lb
                    break
        self.arate, self.ach = int(spk["defaultSampleRate"]), int(spk["maxInputChannels"])
        self.astream = self.pa.open(format=pa.paInt16, channels=self.ach, rate=self.arate, input=True,
                                    input_device_index=spk["index"], frames_per_buffer=self.arate // 50)

    def audio_loop(self):
        import numpy as np
        n = self.arate // 50
        try:
            while self.alive:
                d = self.astream.read(n, exception_on_overflow=False)
                if self.ach != 2:
                    a = np.frombuffer(d, dtype="<i2").reshape(-1, self.ach)
                    a = np.repeat(a, 2, axis=1) if self.ach == 1 else a[:, :2]
                    d = a.astype("<i2").tobytes()
                self.send(2, d)
        except Exception:
            pass

    def video_loop(self):
        sp = AuSplitter(self.hevc)
        try:
            while self.alive:
                d = self.proc.stdout.read1(1 << 16)
                if not d:
                    break
                for au in sp.feed(d):
                    self.send(1, au)
        except Exception:
            pass
        self.close()

    def touch_event(self, m):
        t = m.get("t")
        x, y = int(max(0, min(1, m.get("x", 0))) * 65535), int(max(0, min(1, m.get("y", 0))) * 65535)
        if t in ("m", "d", "u", "r"):
            mouse(MOVE | ABS, x, y)
        if t == "d":
            mouse(LDOWN); self.down = True
        elif t == "u":
            mouse(LUP); self.down = False
        elif t == "r":
            mouse(RDOWN); mouse(RUP)
        elif t == "s":
            mouse(WHEEL, data=int(m.get("dy", 0) * 3))

    def run(self):
        try:
            self.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.conn.settimeout(10)
            _, n = struct.unpack(">BI", recv_exact(self.conn, 5))
            h = json.loads(recv_exact(self.conn, n))
            self.conn.settimeout(None)
            if self.addr[0] not in ("127.0.0.1", "::1") and str(h.get("pin")) != PIN:
                self.send(3, json.dumps({"cmd": "error", "msg": "PIN incorrect"}).encode())
                return
            ENC_READY.wait(30)
            pcw, pch = screen_size()
            H = max(240, min(int(h.get("res_h", pch)), pch)) & ~1
            W = int(round(H * pcw / pch)) & ~1
            fps = max(5, min(120, int(h.get("fps", 0)) or int(h.get("hz", 60))))
            q = max(0, min(100, int(h.get("quality", 80))))
            enc = pick_encoder(h.get("codec", "auto"), bool(h.get("hevc")))
            self.hevc = enc.startswith("hevc")
            mbps = (max(1, min(150, int(h.get("bitrate", 20)))) if not h.get("auto_bitrate", True)
                    else auto_bitrate(W, H, fps, q, self.hevc, bool(h.get("usb"))))
            self.touch = bool(h.get("touch"))
            ready = {"cmd": "ready", "codec": "hevc" if self.hevc else "h264", "w": W, "h": H, "fps": fps,
                     "bitrate": round(mbps, 1), "encoder": enc, "touch": self.touch}
            if h.get("audio"):
                try:
                    self.open_audio()
                    ready["audio_rate"] = self.arate
                except Exception as e:
                    log("Audio indisponible :", e)
            self.proc = self.start_video(enc, W, H, fps, mbps, q)
            log(f"Client {self.addr[0]} : {W}x{H}@{fps} {enc} {mbps:.1f} Mbps touch={self.touch}")
            self.send(3, json.dumps(ready).encode())
            threading.Thread(target=self.video_loop, daemon=True).start()
            if "audio_rate" in ready:
                threading.Thread(target=self.audio_loop, daemon=True).start()
            while self.alive:
                t, n = struct.unpack(">BI", recv_exact(self.conn, 5))
                p = recv_exact(self.conn, n)
                if t == 3 and self.touch:
                    self.touch_event(json.loads(p))
        except Exception as e:
            if self.alive:
                log("Session terminee :", e)
        finally:
            self.close()


# ---------------------------------------------------------------- reseau
def serve():
    global CURRENT
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", PORT))
    srv.listen(2)
    while True:
        c, a = srv.accept()
        if CURRENT:
            CURRENT.close()
        CURRENT = Session(c, a)
        threading.Thread(target=CURRENT.run, daemon=True).start()


def discovery():
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    u.bind(("0.0.0.0", PORT))
    while True:
        d, a = u.recvfrom(256)
        if d.startswith(b"SCREENLINK?"):
            u.sendto(b"SCREENLINK!" + json.dumps({"name": socket.gethostname(), "port": PORT}).encode(), a)


APK = _bin("apk", "ScreenLink.apk", "")


def adb(*args, t=15):
    return subprocess.run([ADB, *args], capture_output=True, text=True, timeout=t, creationflags=NOWIN)


def on_phone_plugged():
    """Telephone branche : installe l'app si besoin, reveille l'ecran et lance l'app en auto-connexion."""
    try:
        if "package:" not in adb("shell", "pm", "path", "com.screenlink").stdout and APK and os.path.exists(APK):
            log("Installation de l'app sur le telephone...")
            r = adb("install", "-r", APK, t=120)
            log("Installation :", (r.stdout or r.stderr).strip()[-80:])
        adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        adb("shell", "am", "start", "-n", "com.screenlink/.MainActivity", "--ez", "autoconnect", "true")
        log("Affichage lance automatiquement sur le telephone")
    except Exception as e:
        log("Lancement auto impossible :", e)


def adb_loop():
    last = None
    while True:
        try:
            st = adb("reverse", f"tcp:{PORT}", f"tcp:{PORT}").returncode == 0
        except Exception:
            st = False
        if st != last:
            log("USB : telephone connecte" if st else "USB : aucun telephone (debogage USB ?)")
            if st:
                threading.Thread(target=on_phone_plugged, daemon=True).start()
            last = st
        time.sleep(2)


def local_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80)); ips.add(s.getsockname()[0]); s.close()
    except Exception:
        pass
    try:
        ips.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except Exception:
        pass
    return sorted(ips) or ["?"]


def run_gui():
    import tkinter as tk
    from tkinter.scrolledtext import ScrolledText
    r = tk.Tk()
    r.title("ScreenLink - serveur")
    r.geometry("540x400")
    tk.Label(r, text=f"PIN Wi-Fi : {PIN}", font=("Segoe UI", 22, "bold")).pack(pady=6)
    tk.Label(r, text="IP du PC : " + ", ".join(local_ips()) + f"   (port {PORT})").pack()
    tk.Label(r, text="USB : activez le debogage USB et branchez le telephone (automatique).").pack()
    box = ScrolledText(r, height=14)
    box.pack(fill="both", expand=True, padx=8, pady=8)

    def poll():
        while not LOGQ.empty():
            box.insert("end", LOGQ.get() + "\n")
            box.see("end")
        r.after(300, poll)

    poll()
    r.mainloop()


if __name__ == "__main__":
    for f in (init_encoders, serve, discovery, adb_loop):
        threading.Thread(target=f, daemon=True).start()
    run_gui()
