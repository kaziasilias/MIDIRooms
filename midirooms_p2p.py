# mainappvolume2.py
import sys, asyncio, json, time
from PyQt5 import QtWidgets, QtCore
from PyQt5.QtWidgets import QApplication, QMainWindow, QMessageBox, QWidget
from midiuser_ui import Ui_MainWindow
from midisettings_ui import Ui_Form as Ui_SettingsForm
from roomform_ui import Ui_roomwindow
from roomsettings_ui import Ui_roomSettingsWindow
from midiportmanager_ui import Ui_midiPortManagerDialog
from PyQt5.QtWidgets import QDialog, QComboBox, QSpinBox
import mido
import time
import statistics
import re
from PyQt5.QtWidgets import QPushButton, QHBoxLayout, QWidget
from mido import Message
import websockets
import csv
from datetime import datetime
from qasync import QEventLoop
import uuid, types, threading
import heapq, itertools, ctypes
from collections import OrderedDict, deque
try:
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCIceServer, RTCSessionDescription
    P2P_AVAILABLE = True
except Exception as _p2p_err:          # χωρίς aiortc η εφαρμογή δουλεύει μόνο μέσω server (relay)
    P2P_AVAILABLE = False
    print("⚠️ aiortc not available — P2P disabled, server relay only:", _p2p_err)

try:
    import tcp_punch
except Exception as _tcp_err:
    tcp_punch = None
    print("⚠️ tcp_punch not available — TCP P2P disabled:", _tcp_err)

# ---- P2P ρυθμίσεις ----
P2P_ENABLED = True              # False => μόνο relay μέσω server (όπως το midirooms.py)
P2P_TRANSPORT = "tcp"           # "tcp" = πραγματικό TCP με hole punching (tcp_punch.py, θέλει server με your_endpoint)
                                # "webrtc" = DataChannel (ordered=False, maxRetransmits=0) + RedundantLink
P2P_CONNECT_TIMEOUT_S = 10      # αν δεν ανοίξει το DataChannel μέσα σε τόσο, το ζευγάρι πάει σε relay μέσω server
P2P_RETRY_AT_S = 4              # ένα δεύτερο offer, αν χάθηκε το πρώτο (π.χ. ο άλλος δεν ήταν έτοιμος)
P2P_MAX_ACK_AGE_S = 3.0         # αν ένα event μένει τόσο χωρίς ack, το link θεωρείται χαλασμένο (πριν: 1,5 s)
P2P_HEDGE_S = 0.3               # event χωρίς ack για τόσο => στέλνεται ΚΑΙ μέσω server (ο παραλήπτης κρατά το πρώτο που φτάνει).
                                # None = απενεργοποιημένο
P2P_RECONNECT_DELAYS_S = (5, 10, 20, 40, 60)   # αναμονή πριν από κάθε νέα προσπάθεια P2P μετά από πτώση (μετά: 60 s)
SOCKET_RX_THREAD = True         # True: η λήψη TCP γίνεται από δικό της νήμα με timestamp στο socket (στήλες sock_arrival_s/net_os_ms/app_ms)· False: asyncio streams όπως πριν
P2P_STRICT = True               # True: το MIDI πάει ΜΟΝΟ P2P — ποτέ μέσω server· αν δεν υπάρχει link, περιμένει (ξαναδοκιμάζει συνεχώς)
P2P_RECONNECT_MAX = 12          # μέγιστες προσπάθειες επανασύνδεσης ανά ζευγάρι
P2P_STATS_EVERY_S = 2.0         # διαγνωστικά στο log: στατιστικά του link κάθε τόσα δευτερόλεπτα (όταν υπάρχει κίνηση)
P2P_STALL_LOG_S = 0.4           # ... και άμεσα όταν ένα event μένει χωρίς ack περισσότερο από αυτό


def _p2p_ice_config():
    return RTCConfiguration(iceServers=[
        RTCIceServer(urls=["stun:stun.l.google.com:19302"]),
        RTCIceServer(urls=["stun:stun1.l.google.com:19302"]),
    ])


def _p2p_sdp_candidates(sdp):
    """Από ένα SDP: λίστα 'τύπος ip:port' των ICE candidates (host / srflx / relay)."""
    out = []
    for ln in (sdp or "").splitlines():
        if ln.startswith("a=candidate:"):
            p = ln[2:].split()
            try:
                out.append(f"{p[7]} {p[4]}:{p[5]}")
            except IndexError:
                pass
    return out


def _p2p_selected_pair(pc):
    """Η διαδρομή που διάλεξε το ICE (best effort: οι εσωτερικές δομές του aiortc/aioice αλλάζουν ανά έκδοση)."""
    try:
        conn = pc.sctp.transport.transport._connection
        nom = getattr(conn, "_nominated", None) or {}
        pair = nom.get(1) or next(iter(nom.values()), None)
        if pair is None:
            return None
        lc, rc = pair.local_candidate, pair.remote_candidate
        return f"{lc.type} {lc.host}:{lc.port} <-> {rc.type} {rc.host}:{rc.port}"
    except Exception:
        return None


def _p2p_sctp_info(pc):
    """Εσωτερικά του SCTP (best effort): cwnd / bytes σε πτήση / rto — για να φανεί αν το κανάλι «κολλά»."""
    try:
        sctp = pc.sctp
        parts = []
        for attr, name in (("_cwnd", "cwnd"), ("_flight_size", "flight"), ("_rto", "rto")):
            v = getattr(sctp, attr, None)
            if v is not None:
                parts.append(f"{name}={v:.2f}" if isinstance(v, float) else f"{name}={v}")
        return " ".join(parts)
    except Exception:
        return ""
#from aiortc import RTCPeerConnection, RTCConfiguration, RTCIceServer, RTCSessionDescription
from username_ui import Ui_Form as Ui_UsernameForm
from piano_widget import PianoWidget
from userrow_ui import Ui_UserRow
from createloopback_ui import Ui_CreateLoopbackDialog
from logsettings_ui import Ui_LogSettingsDialog

# WebRTC signaling server
SIGNALING_SERVER = "ws://155.207.200.166:8080/ws"  # change to your VPS


import subprocess, threading, queue, traceback
from urllib.parse import urlparse

import csv as _csv_module
from datetime import datetime as _dt

WATCHDOG_ENABLED = True   # διαγνωστικό StallWatchdog (False = καθόλου timer/νήμα, στήλη loop_lag_ms κενή)


class StallWatchdog:
    """Διαγνωστικό: καταγράφει πότε το κύριο νήμα (GUI + asyncio/δίκτυο + MIDI) μένει μπλοκαρισμένο.

    - Ένας QTimer 5 ms στο κύριο νήμα ενημερώνει κάθε φορά το `last_beat` (σφυγμός).
    - Ένα ξεχωριστό νήμα ξυπνά κάθε 5 ms, μετρά πόσο καθυστέρησε το ίδιο (thread_lag) και ελέγχει
      πόσο παλιός είναι ο σφυγμός του κύριου νήματος. Αν ο σφυγμός καθυστερεί πάνω από STALL_MS,
      γράφεται γραμμή STALL στο αρχείο midirooms_stalls_<user>_<ώρα>.log, και πάνω από DUMP_MS
      αποθηκεύεται η στοίβα (stack) του κύριου νήματος, δηλαδή η γραμμή κώδικα όπου έχει κολλήσει.
    - thread_lag μεγάλο ταυτόχρονα με stall = φταίει το σύστημα (CPU/άλλη διεργασία/GIL).
      thread_lag μικρό + stall μεγάλο = κάτι μέσα στο κύριο νήμα (π.χ. GUI/logging) το μπλοκάρει.
    - lag_ms() δίνει το τρέχον lag, και γράφεται σε κάθε received event ως στήλη loop_lag_ms.
    Δεν αγγίζει το πρωτόκολλο, το UI ή την αποστολή MIDI. Οι ώρες perf_counter είναι ίδιες με του CSV."""
    INTERVAL_MS = 5.0
    STALL_MS = 50.0     # κατώφλι για καταγραφή stall
    DUMP_MS = 50.0      # από πότε αποθηκεύεται η στοίβα του κύριου νήματος (πριν 100: τα stalls των 50-100 ms δεν είχαν στοίβα)
    DUMP_EVERY_MS = 250.0
    MINI_MS = 12.0      # μικρότερες καθυστερήσεις του κύριου νήματος (π.χ. ~20 ms): καταγράφονται με το ενεργό span
    SPAN_LOG_MS = 10.0  # span που κρατά περισσότερο από αυτό γράφεται ως SPAN στο log
    SUMMARY_EVERY_S = 20.0

    def __init__(self):
        self.enabled = False
        self.last_beat = time.perf_counter()
        self._last_stall_ms = 0.0
        self._last_stall_end = 0.0
        self._main_id = None
        self._f = None
        self._timer = None
        self._stop = False
        self.n_stalls = 0
        self.path = None
        self._wlock = threading.Lock()
        self._stack = []          # ενεργά spans του κύριου νήματος (το γράφει μόνο το κύριο νήμα)
        self.span_stats = {}      # label -> [n, total_ms, max_ms, n>5, n>10, n>20]
        self.mini_stats = {}      # label -> [πλήθος mini-stalls, συνολικά ms]
        self.n_mini = 0
        self._next_summary = 0.0
        # CPU time του κύριου νήματος (μόνο Windows): ξεχωρίζει «δούλευε» από «δεν έπαιρνε CPU»
        self._cpu_ok = False
        self._sys_ok = False
        self._cyc_per_ms = 0.0
        self.cpu_acc = {"stall": [0, 0.0, 0.0], "mini": [0, 0.0, 0.0]}   # [πλήθος, ms ρολογιού, ms CPU]
        # garbage collector: [πλήθος, συνολικά ms, μέγιστο ms] ανά γενιά 0/1/2
        self.gc_stats = [[0, 0.0, 0.0], [0, 0.0, 0.0], [0, 0.0, 0.0]]
        self._gc_t0 = 0.0
        self._gc_cb_installed = False

    # ---- CPU time του κύριου νήματος ----
    def _cpu_init(self):
        """Ανοίγει handle στο κύριο νήμα για QueryThreadCycleTime/GetThreadTimes. Να καλείται από το κύριο νήμα."""
        self._cpu_ok = False
        try:
            import os
            if os.name != "nt":
                return
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenThread.restype = wintypes.HANDLE
            k32.QueryThreadCycleTime.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_ulonglong)]
            k32.QueryThreadCycleTime.restype = wintypes.BOOL
            k32.GetThreadTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            k32.GetThreadTimes.restype = wintypes.BOOL
            k32.GetCurrentThread.restype = wintypes.HANDLE
            h = k32.OpenThread(0x0800, False, threading.get_native_id())   # THREAD_QUERY_LIMITED_INFORMATION
            if not h:
                return
            self._k32, self._ct, self._h = k32, ctypes, h
            self._cyc = ctypes.c_ulonglong()
            self._ft = [wintypes.FILETIME() for _ in range(4)]
            try:                                   # φόρτος ΟΛΟΥ του συστήματος (όλοι οι πυρήνες, όλες οι διεργασίες)
                k32.GetSystemTimes.argtypes = [ctypes.POINTER(wintypes.FILETIME)] * 3
                k32.GetSystemTimes.restype = wintypes.BOOL
                self._sft = [wintypes.FILETIME() for _ in range(3)]
                self._sys_ok = True
            except Exception:
                self._sys_ok = False
            self._cpu_ok = True
        except Exception as e:
            print(f"⚠️ StallWatchdog: CPU time μη διαθέσιμο: {e}")
            self._cpu_ok = False

    def _cpu_sample(self):
        """(κύκλοι CPU, ticks 100 ns) του κύριου νήματος, ή None. Καλείται μόνο από το νήμα του watchdog."""
        if not self._cpu_ok:
            return None
        try:
            ct = self._ct
            if not self._k32.QueryThreadCycleTime(self._h, ct.byref(self._cyc)):
                return None
            ticks = 0
            if self._k32.GetThreadTimes(self._h, *[ct.byref(f) for f in self._ft]):
                ticks = sum((f.dwHighDateTime << 32 | f.dwLowDateTime) for f in self._ft[2:])   # kernel + user
            return (self._cyc.value, ticks, self._sys_sample())
        except Exception:
            return None

    def _sys_sample(self):
        """(idle, kernel+user) σε 100 ns για ΟΛΟ το σύστημα, ή None."""
        if not self._sys_ok:
            return None
        try:
            ct = self._ct
            if not self._k32.GetSystemTimes(*[ct.byref(f) for f in self._sft]):
                return None
            v = [(f.dwHighDateTime << 32 | f.dwLowDateTime) for f in self._sft]
            return (v[0], v[1] + v[2])          # το kernel time περιλαμβάνει το idle
        except Exception:
            return None

    @staticmethod
    def _sys_txt(s0, s1):
        """' sys_cpu=NN%': πόσο απασχολημένο ήταν ΟΛΟ το σύστημα ανάμεσα στα δύο δείγματα (ξεχωρίζει GIL από φόρτο/λειτουργικό)."""
        try:
            a, b = s0[3], s1[3]
            if a is None or b is None:
                return ""
            tot = b[1] - a[1]
            if tot <= 0:
                return ""
            return f" sys_cpu={100.0 * (1.0 - (b[0] - a[0]) / tot):.0f}%"
        except Exception:
            return ""

    def _cpu_calibrate(self):
        """Πόσοι κύκλοι CPU αντιστοιχούν σε 1 ms όταν ένα νήμα δουλεύει συνεχώς (μέτρηση στο νήμα του watchdog)."""
        if not self._cpu_ok:
            return
        try:
            ct, k32 = self._ct, self._k32
            cur = k32.GetCurrentThread()
            c = ct.c_ulonglong()
            best = 0.0
            for _ in range(5):                    # 5 × 20 ms· κρατιέται το καλύτερο (ο μέγιστος ρυθμός)
                k32.QueryThreadCycleTime(cur, ct.byref(c))
                c0, t0 = c.value, time.perf_counter()
                while time.perf_counter() - t0 < 0.020:
                    pass
                k32.QueryThreadCycleTime(cur, ct.byref(c))
                t1 = time.perf_counter()
                best = max(best, (c.value - c0) / ((t1 - t0) * 1000.0))
                time.sleep(0.01)
            self._cyc_per_ms = best
            self._write(f"# cpu_calib cycles_per_ms={best:.0f} (~{best / 1e6:.2f} GHz)")
        except Exception:
            self._cpu_ok = False

    @staticmethod
    def _cpu_pick(hist, t_start):
        """Το τελευταίο δείγμα (t, κύκλοι, ticks) με t <= t_start, ή το παλαιότερο διαθέσιμο."""
        pick = None
        for s in hist:
            if s[0] <= t_start:
                pick = s
            else:
                break
        return pick if pick is not None else (hist[0] if hist else None)

    def _cpu_episode(self, kind, s0, s1):
        """CPU του κύριου νήματος ανάμεσα στα δείγματα s0 και s1. Επιστρέφει (ms ρολογιού, ms CPU, ms CPU από ticks) ή None."""
        if not self._cpu_ok or s0 is None or s1 is None or self._cyc_per_ms <= 0:
            return None
        wall = (s1[0] - s0[0]) * 1000.0
        if wall <= 0:
            return None
        cpu = (s1[1] - s0[1]) / self._cyc_per_ms
        cpu_t = (s1[2] - s0[2]) / 1e4
        acc = self.cpu_acc[kind]
        acc[0] += 1
        acc[1] += wall
        acc[2] += cpu
        return wall, cpu, cpu_t

    def span_enter(self, label):
        if not self.enabled or threading.get_ident() != self._main_id:
            return None                      # μόνο το κύριο νήμα μετριέται (αλλιώς χαλά η στοίβα)
        self._stack.append(label)
        return time.perf_counter()

    def span_exit(self, label, t0):
        if t0 is None:
            return
        dt = (time.perf_counter() - t0) * 1000.0
        try:
            self._stack.pop()
        except IndexError:
            pass
        st = self.span_stats.get(label)
        if st is None:
            st = self.span_stats[label] = [0, 0.0, 0.0, 0, 0, 0]
        st[0] += 1
        st[1] += dt
        if dt > st[2]:
            st[2] = dt
        if dt > 5.0:
            st[3] += 1
            if dt > 10.0:
                st[4] += 1
                if dt > 20.0:
                    st[5] += 1
        if dt > self.SPAN_LOG_MS and self.enabled:
            self._write(f"SPAN t={time.perf_counter():.6f} {label} {dt:.1f} ms")

    def span(self, label):
        return _Span(self, label)

    GC_LOG_MS = 3.0     # παύση του garbage collector που γράφεται ως GC στο log

    def _gc_cb(self, phase, info):
        """gc.callbacks: μετρά τη διάρκεια κάθε σάρωσης. Κοστίζει ~1 µs, γράφει στο αρχείο μόνο αν ≥ GC_LOG_MS."""
        try:
            if phase == "start":
                self._gc_t0 = time.perf_counter()
                return
            t1 = time.perf_counter()
            dt = (t1 - self._gc_t0) * 1000.0
            g = info.get("generation", 0)
            st = self.gc_stats[g if 0 <= g <= 2 else 2]
            st[0] += 1
            st[1] += dt
            if dt > st[2]:
                st[2] = dt
            if dt >= self.GC_LOG_MS and self.enabled:
                self._write(f"GC t={t1:.6f} gen={g} {dt:.1f} ms collected={info.get('collected', 0)} "
                            f"thread={'main' if threading.get_ident() == self._main_id else 'other'}")
        except Exception:
            pass

    def summary(self, final=False):
        rows = []
        for lab, (n, tot, mx, n5, n10, n20) in list(self.span_stats.items()):
            rows.append((tot, lab, n, mx, n5, n10, n20))
        rows.sort(reverse=True)
        self._write(f"# SUMMARY{' (final)' if final else ''} t={time.perf_counter():.1f}  "
                    f"spans: label n total_ms mean_ms max_ms  n>5  n>10  n>20")
        for tot, lab, n, mx, n5, n10, n20 in rows:
            self._write(f"#   {lab:<22} n={n:<7} total={tot:9.1f} mean={tot / max(n, 1):7.3f} max={mx:7.1f}  "
                        f">5:{n5}  >10:{n10}  >20:{n20}")
        self._write("#   GC: " + " | ".join(f"gen{i} n={v[0]} total={v[1]:.1f} ms max={v[2]:.1f} ms"
                                         for i, v in enumerate(self.gc_stats)))
        mrows = sorted(((v[1], k, v[0]) for k, v in list(self.mini_stats.items())), reverse=True)
        self._write(f"#   mini-stalls (>{self.MINI_MS:.0f} ms) total={self.n_mini}; ανά ενεργό span:")
        for tot, k, n in mrows:
            self._write(f"#     {k:<30} n={n:<5} total_ms={tot:.1f}")
        if self._cpu_ok:
            parts = []
            for kind in ("stall", "mini"):
                n, wall, cpu = self.cpu_acc[kind]
                parts.append(f"{kind}s n={n} ρολόι={wall:.0f} ms cpu={cpu:.0f} ms ({cpu / wall * 100 if wall else 0:.0f}%)")
            self._write("#   CPU κύριου νήματος μέσα στα stalls: " + " | ".join(parts))

    def start(self, username):
        """Να καλείται από το κύριο νήμα, μετά τη δημιουργία του QApplication."""
        if self.enabled or not WATCHDOG_ENABLED:
            return
        try:
            self._main_id = threading.get_ident()
            self._cpu_init()
            stamp = _dt.now().strftime("%Y%m%d_%H%M%S")
            self.path = f"midirooms_stalls_{username}_{stamp}.log"
            self._f = open(self.path, "w", encoding="utf-8")
            self._write(f"# StallWatchdog start wall={_dt.now().isoformat()} perf_counter={time.perf_counter():.6f} "
                        f"interval={self.INTERVAL_MS} ms stall>{self.STALL_MS} ms dump>{self.DUMP_MS} ms")
            self.last_beat = time.perf_counter()
            self._timer = QtCore.QTimer()
            self._timer.setTimerType(QtCore.Qt.PreciseTimer)
            self._timer.timeout.connect(self._beat)
            self._timer.start(int(self.INTERVAL_MS))
            self._t = threading.Thread(target=self._run, name="midirooms-watchdog", daemon=True)
            self.enabled = True
            if not self._gc_cb_installed:
                import gc
                gc.callbacks.append(self._gc_cb)
                self._gc_cb_installed = True
            self._t.start()
            print(f"🩺 StallWatchdog: {self.path}")
        except Exception as e:
            print(f"⚠️ StallWatchdog δεν ξεκίνησε: {e}")
            self.enabled = False

    def _beat(self):                       # τρέχει στο κύριο νήμα
        self.last_beat = time.perf_counter()

    def lag_ms(self):
        """Πόσο καιρό (ms) το κύριο νήμα δεν είχε τρέξει τον σφυγμό. Αν μόλις τελείωσε ένα stall (< 50 ms πριν),
        επιστρέφεται η διάρκειά του, ώστε να φαίνεται και όταν ο σφυγμός έτρεξε πριν από το event."""
        if not self.enabled:
            return 0.0
        now = time.perf_counter()
        cur = max(0.0, (now - self.last_beat) * 1000.0 - self.INTERVAL_MS)
        if now - self._last_stall_end < 0.050:
            cur = max(cur, self._last_stall_ms)
        return cur

    def _write(self, text):
        try:
            with self._wlock:
                self._f.write(text + "\n")
                self._f.flush()
        except Exception:
            pass

    def note(self, text):
        """Γραμμή πληροφορίας (π.χ. αργή κλήση bridge) από οποιοδήποτε νήμα, με ώρα perf_counter."""
        if self.enabled:
            self._write(f"NOTE t={time.perf_counter():.6f} {text}")

    def _main_stack(self):
        try:
            fr = sys._current_frames().get(self._main_id)
            if fr is None:
                return []
            lines = []
            for entry in traceback.format_stack(fr)[-6:]:
                lines.extend(l for l in entry.rstrip().splitlines())
            return lines
        except Exception:
            return []

    def _run(self):                        # ξεχωριστό νήμα
        iv = self.INTERVAL_MS / 1000.0
        in_stall = False
        stall_start = 0.0
        thr_max = 0.0
        next_dump = self.DUMP_MS
        stacks = []
        in_mini = False
        mini_start = 0.0
        mini_labels = []
        mini_stack = []
        self._cpu_calibrate()
        hist = deque(maxlen=80)              # πρόσφατα δείγματα CPU (t, κύκλοι, ticks) του κύριου νήματος, ~400 ms
        mini_s0 = None
        stall_s0 = None
        expected = time.perf_counter() + iv
        self._next_summary = expected + self.SUMMARY_EVERY_S
        while not self._stop:
            time.sleep(iv)
            now = time.perf_counter()
            smp = self._cpu_sample()
            cur_s = (now, smp[0], smp[1], smp[2]) if smp else None
            if cur_s:
                hist.append(cur_s)
            thr_lag = max(0.0, (now - expected) * 1000.0)       # καθυστέρηση του ίδιου του watchdog νήματος
            expected = now + iv
            age = (now - self.last_beat) * 1000.0 - self.INTERVAL_MS
            if now >= self._next_summary:
                self._next_summary = now + self.SUMMARY_EVERY_S
                try:
                    self.summary()
                except Exception:
                    pass
            # --- μικρές καθυστερήσεις (MINI_MS..STALL_MS): ποιο span ήταν ενεργό
            if age > self.MINI_MS:
                if not in_mini:
                    in_mini = True
                    mini_start = self.last_beat
                    mini_s0 = self._cpu_pick(hist, mini_start)
                    mini_labels = []
                    mini_stack = []
                if age > self.MINI_MS + 8.0 and not mini_stack:    # μία φορά, ~20 ms μέσα στο κόλλημα
                    try:
                        mini_stack = self._main_stack()
                    except Exception:
                        mini_stack = []
                try:
                    cur = ">".join(self._stack[-3:]) or "(event loop/Qt)"
                except Exception:
                    cur = "?"
                if cur not in mini_labels:
                    mini_labels.append(cur)
            elif in_mini:
                in_mini = False
                dur = (self.last_beat - mini_start) * 1000.0
                if dur < self.STALL_MS:           # τα μεγάλα γράφονται ήδη ως STALL
                    self.n_mini += 1
                    key = mini_labels[0] if mini_labels else "?"
                    ms = self.mini_stats.setdefault(key, [0, 0.0])
                    ms[0] += 1
                    ms[1] += dur
                    cpu_txt = ""
                    ep = self._cpu_episode("mini", mini_s0, cur_s)
                    if ep:
                        cpu_txt = f" cpu={ep[1]:.1f}ms({ep[1] / ep[0] * 100:.0f}%)" + self._sys_txt(mini_s0, cur_s)
                    self._write(f"MINI t={mini_start:.6f} {dur:.1f} ms thr_lag={thr_lag:.1f}{cpu_txt} active={' | '.join(mini_labels)}")
                    if dur >= 20.0 and mini_stack:       # η στοίβα Python του κύριου νήματος στη μέση του κολλήματος
                        self._write("    mini stack: " + " | ".join(l.strip().replace("\n", " ") for l in mini_stack[-4:]))
            if age > self.STALL_MS:
                if not in_stall:
                    in_stall = True
                    stall_start = self.last_beat
                    stall_s0 = self._cpu_pick(hist, stall_start)
                    thr_max = 0.0
                    next_dump = self.DUMP_MS
                    stacks = []
                thr_max = max(thr_max, thr_lag)
                if age >= next_dump:
                    stacks.append((age, self._main_stack()))
                    next_dump = age + self.DUMP_EVERY_MS
            elif in_stall:
                in_stall = False
                dur = (self.last_beat - stall_start) * 1000.0
                self._last_stall_ms = dur
                self._last_stall_end = now
                self.n_stalls += 1
                cpu_txt = ""
                ep = self._cpu_episode("stall", stall_s0, cur_s)
                if ep:
                    cpu_txt = f" cpu={ep[1]:.1f} ms ({ep[1] / ep[0] * 100:.0f}%) cpu_ticks={ep[2]:.1f} ms" + self._sys_txt(stall_s0, cur_s)
                self._write(f"[{_dt.now().strftime('%H:%M:%S.%f')[:-3]}] STALL {dur:.1f} ms "
                            f"(perf_counter {stall_start:.6f} -> {self.last_beat:.6f}) "
                            f"watchdog_thread_lag_max={thr_max:.1f} ms{cpu_txt}")
                for a, st in stacks:
                    self._write(f"    stack @ +{a:.0f} ms:")
                    for l in st:
                        self._write("      " + l)


class _Span:
    __slots__ = ("wd", "label", "t0")

    def __init__(self, wd, label):
        self.wd = wd
        self.label = label

    def __enter__(self):
        self.t0 = self.wd.span_enter(self.label)
        return self

    def __exit__(self, *a):
        self.wd.span_exit(self.label, self.t0)
        return False


def _gc_freeze_once():
    """Μία φορά, λίγο μετά το άνοιγμα του δωματίου: καθαρίζει και «παγώνει» (gc.freeze) τα αντικείμενα που
    υπάρχουν ήδη (Qt, widgets, modules), ώστε οι μελλοντικές πλήρεις σαρώσεις του garbage collector να μη τα
    ξανασαρώνουν. Μειώνει τις παύσεις gen2 (15-40 ms) κατά το παίξιμο. Η ίδια η κλήση κρατά λίγα ms, μία φορά."""
    try:
        import gc
        t0 = time.perf_counter()
        gc.collect()
        gc.freeze()
        dt = (time.perf_counter() - t0) * 1000.0
        STALL_WD.note(f"GC_FREEZE took={dt:.1f}ms frozen={gc.get_freeze_count()}")
    except Exception:
        pass


STALL_WD = StallWatchdog()


def spanned(label):
    """Μετρά πόση ώρα κρατά μια συνάρτηση του ΚΥΡΙΟΥ νήματος (όχι async) και την καταγράφει στο StallWatchdog."""
    import functools

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            t0 = STALL_WD.span_enter(label)
            try:
                return fn(*a, **k)
            finally:
                STALL_WD.span_exit(label, t0)
        return wrapper
    return deco


_WIN_TIMER_SET = False


def _win_timer_begin():
    """Windows: ανάλυση timer 1 ms για όλη τη διεργασία (timeBeginPeriod). Το έκανε έμμεσα το Qt PreciseTimer·
    τώρα που η αποστολή και η αναπαραγωγή δεν εξαρτώνται από timers του Qt, το ζητάμε ρητά."""
    global _WIN_TIMER_SET
    if _WIN_TIMER_SET or sys.platform != "win32":
        return
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)
        _WIN_TIMER_SET = True
    except Exception:
        pass


def _win_boost_thread(level=1):
    """Windows: λίγο υψηλότερη προτεραιότητα (THREAD_PRIORITY_ABOVE_NORMAL = 1) για το καλούν νήμα. Τα νήματα
    αποστολής/αναπαραγωγής κοιμούνται τον περισσότερο χρόνο και δουλεύουν μερικά δέκατα του ms ανά νότα."""
    if sys.platform != "win32":
        return
    try:
        k = ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), level)
    except Exception:
        pass


class PlayoutThread:
    """Αναπαραγωγή των νοτών που έρχονται από το δίκτυο, ΕΚΤΟΣ του κύριου νήματος (Qt).
    Κρατά ένα heap με (play_time, αύξων αριθμός, event). Κοιμάται μέχρι το πιο κοντινό play_time (Condition.wait,
    ξυπνά νωρίτερα αν μπει νότα με πιο κοντινή ώρα) και το τελευταίο ~1.5 ms περιμένει με time.sleep(0), για ακρίβεια.
    play_fn(event) καλείται στο νήμα αυτό· drop_fn(event) για νότες με play_time > FAR_FUTURE_S μπροστά
    (δηλητηριασμένες, π.χ. offset που δεν είχε συγχρονιστεί)."""
    FAR_FUTURE_S = 5.0
    SPIN_S = 0.0015

    def __init__(self, play_fn, drop_fn=None, name="midirooms-playout"):
        self._heap = []
        self._n = itertools.count()
        self._cv = threading.Condition()
        self._stop = False
        self._play = play_fn
        self._drop = drop_fn
        self._t = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self):
        self._t.start()
        return self

    def put(self, event):
        with self._cv:
            heapq.heappush(self._heap, (event["play_time"], next(self._n), event))
            self._cv.notify()

    def clear(self):
        with self._cv:
            self._heap.clear()

    def drop_user(self, user, stream=None):
        """Πετά τα προγραμματισμένα events ενός χρήστη (και μόνο ενός stream, αν δοθεί), π.χ. όταν σπάσει το link του
        ή φύγει, ώστε να μη παιχτεί note_on μετά το release των νοτών του. Επιστρέφει πόσα πέταξε."""
        with self._cv:
            keep = [it for it in self._heap
                    if not (it[2].get("user") == user and (stream is None or it[2].get("stream") == stream))]
            n = len(self._heap) - len(keep)
            if n:
                self._heap = keep
                heapq.heapify(self._heap)
            return n

    def stop(self):
        with self._cv:
            self._stop = True
            self._heap.clear()
            self._cv.notify_all()

    def __len__(self):
        return len(self._heap)

    def _run(self):
        _win_timer_begin()
        _win_boost_thread(1)
        pc = time.perf_counter
        while True:
            far = None
            with self._cv:
                if self._stop:
                    return
                if not self._heap:
                    self._cv.wait(0.5)
                    continue
                pt = self._heap[0][0]
                wait = pt - pc()
                if wait > self.FAR_FUTURE_S:
                    far = heapq.heappop(self._heap)[2]
                elif wait > self.SPIN_S + 0.0005:
                    self._cv.wait(wait - self.SPIN_S)       # ξυπνά νωρίτερα αν μπει πιο κοντινή νότα
                    continue
            if far is not None:
                try:
                    if self._drop is not None:
                        self._drop(far)
                except Exception as e:
                    print("⚠️ playout drop error:", e)
                continue
            while pc() < pt:                                 # τελική προσέγγιση, εκτός lock
                time.sleep(0)
            due = []
            with self._cv:
                if self._stop:
                    return
                now = pc()
                while self._heap and self._heap[0][0] <= now:
                    due.append(heapq.heappop(self._heap)[2])
            for ev in due:
                try:
                    self._play(ev)
                except Exception as e:
                    print("⚠️ playout error:", e)



class CatchUpScheduler:
    """Υπολογίζει το play_time των απομακρυσμένων νοτών για την επιλογή "Catch-up" (εναλλακτική του adaptive buffer).

    Για κάθε νότα (ανά παίκτη/stream) παίρνει τον μεγαλύτερο από τρεις χρόνους:
      1) ts + base          : ποτέ πριν τον κανονικό χρόνο (ώρα πατήματος + buffer)
      2) now + margin       : ποτέ στο παρελθόν· η νότα που δεν πρόλαβε παίζεται μόλις φτάσει
      3) p_prev + c·(ts − ts_prev) : όσο η προηγούμενη νότα ήταν καθυστερημένη (lag > 0), τα διαστήματα συμπιέζονται με
         συντελεστή c = max(1/s_max, 1 − lag/τ) ("exp") ή c = 1/s_max ("lin")· αλλιώς μόνο p ≥ p_prev (σειρά)
    Έτσι: χωρίς καθυστέρηση, p = ts + base (όπως το σταθερό buffer)· όταν μια νότα αργεί, παίζεται αμέσως και οι
    επόμενες παίζονται πιο πυκνά ώσπου lag <= eps, οπότε επιστρέφουν στον κανονικό χρόνο.
    lag_i = p_i − (ts_i + base)  και  lag_i = lag_(i−1) − (1 − c)·Δ  όσο ισχύει ο τρίτος όρος.
    Κατάσταση ανά key = (user, stream). Thread-safe (καλείται από το νήμα λήψης και το κύριο νήμα)."""

    def __init__(self, s_max=2.0, tau_s=0.080, eps_s=0.002, mode="exp", margin_s=0.002):
        self.s_max = max(1.0, float(s_max))
        self.tau_s = max(1e-3, float(tau_s))
        self.eps_s = max(0.0, float(eps_s))
        self.mode = "lin" if mode == "lin" else "exp"
        self.margin_s = float(margin_s)
        self._st = {}                     # key -> (p_prev, ts_prev, lag)
        self._lk = threading.Lock()

    def reset(self, user=None, stream=None):
        """Ξεχνά την κατάσταση ενός παίκτη (και stream, αν δοθεί)· user=None: όλων."""
        with self._lk:
            if user is None:
                self._st.clear()
                return
            for k in [k for k in self._st if k[0] == user and (stream is None or k[1] == stream)]:
                del self._st[k]

    def schedule(self, key, ts, base, now):
        """Επιστρέφει (play_time, case, lag_s). case: "late" (ήρθε μετά τη λήξη του buffer της: ts + base < now),
        "catchup" (ήρθε εγκαίρως αλλά παίζεται μετά τον κανονικό χρόνο λόγω προηγούμενης καθυστέρησης), "on_time"."""
        nominal = ts + base
        with self._lk:
            p = max(nominal, now + self.margin_s)
            st = self._st.get(key)
            if st is not None:
                p_prev, ts_prev, lag_prev = st
                if lag_prev > 0.0:
                    d = max(0.0, ts - ts_prev)
                    if self.mode == "lin":
                        c = 1.0 / self.s_max
                    else:
                        c = max(1.0 / self.s_max, 1.0 - lag_prev / self.tau_s)
                    p = max(p, p_prev + c * d)
                else:
                    p = max(p, p_prev)          # τουλάχιστον όχι πριν την προηγούμενη νότα
            lag = p - nominal
            if lag <= self.eps_s:
                lag = 0.0
            self._st[key] = (p, ts, lag)
        if nominal < now:
            case = "late"
        elif lag > 0.0:
            case = "catchup"
        else:
            case = "on_time"
        return p, case, lag


class _BgWriter:
    """Νήμα που κάνει τις αργές δουλειές εξόδου (print στην κονσόλα, εγγραφές και flush σε CSV),
    ώστε να μην τις κάνει το κύριο νήμα (GUI/δίκτυο/αναπαραγωγή). Ό,τι αφορά τα αρχεία περνά από ουρά.
    Τα widgets του Qt ΔΕΝ αγγίζονται ποτέ από εδώ."""
    _inst = None

    @classmethod
    def get(cls):
        if cls._inst is None:
            cls._inst = cls()
        return cls._inst

    def __init__(self):
        self.q = queue.Queue()
        self._dirty = set()
        self._t = threading.Thread(target=self._run, name="midirooms-writer", daemon=True)
        self._t.start()

    def print(self, text):
        self.q.put(("p", text))

    def row(self, f, w, row):
        self.q.put(("r", f, w, row))

    def close_file(self, f, timeout=3.0):
        ev = threading.Event()
        self.q.put(("c", f, ev))
        ev.wait(timeout)

    def _flush(self):
        for f in list(self._dirty):
            try:
                f.flush()
            except Exception:
                pass
        self._dirty.clear()

    def _run(self):
        while True:
            try:
                item = self.q.get(timeout=0.25)
            except queue.Empty:
                self._flush()
                continue
            try:
                k = item[0]
                if k == "p":
                    print(item[1])
                elif k == "r":
                    item[2].writerow(item[3])
                    self._dirty.add(item[1])
                elif k == "c":
                    self._flush()
                    try:
                        item[1].close()
                    except Exception:
                        pass
                    item[2].set()
            except Exception:
                pass
            if self.q.empty():
                self._flush()

class ExperimentRecorder:
    """
    Καταγραφή μετρήσεων ανά νότα, ένα ζευγάρι αρχείων ανά "run" (Start/Stop από το checkbox Record CSV):
      experiment_RECEIVED_<user>_<tag>_<ώρα>.csv : μία γραμμή ανά νότα που ΠΑΙΧΤΗΚΕ στον παραλήπτη
      experiment_SENT_<user>_<tag>_<ώρα>.csv     : μία γραμμή ανά μήνυμα που ΣΤΑΛΘΗΚΕ (για ανίχνευση απώλειας)

    Στήλες RECEIVED:
      seq, user, stream, type, ch, note, vel
      arrival_s        : perf_counter τη στιγμή που ήρθε το μήνυμα στην εφαρμογή
      sender_ts_s      : timestamp αποστολέα μεταφερμένο στο τοπικό ρολόι (με το offset από τον server)
      transit_est_ms   : arrival - sender_ts   (ΠΡΙΝ το buffer, εκτίμηση: εξαρτάται από το clock offset)
      buf_base_ms, buf_extra_ms, delay_ms : buffer που εφαρμόστηκε (delay = base + extra)
      slack_ms         : (buffer ΠΡΙΝ την ανύψωση) - transit_est_ms  (αρνητικό = ήρθε αργά)
      late             : 1 αν η νότα ήρθε αργά (play_time < now + 2 ms), αλλιώς 0
      play_time_s      : προγραμματισμένη στιγμή αναπαραγωγής
      played_s         : πραγματική στιγμή αναπαραγωγής
      lateness_ms      : played - play_time
      send_ms          : διάρκεια της κλήσης προς τη virtual θύρα
      eff_delay_ms     : max(delay, transit + 2) + lateness
      adaptive, server_offset_ms, server_jitter_ms
      catchup          : 1 αν ήταν ενεργή η επιλογή Catch-up (τότε το delay_ms = play_time − sender_ts, η καθυστέρηση που εφαρμόστηκε)
      cu_case          : on_time (ts + buffer) / late (ήρθε μετά τη λήξη του buffer της) / catchup (εγκαίρως, αλλά μετά τον κανονικό χρόνο λόγω προηγούμενης καθυστέρησης)
      cu_lag_ms        : play_time − (sender_ts + buffer), δηλαδή πόσο πίσω από τον κανονικό χρόνο παίχτηκε (0 = στην ώρα της)
      offset_src       : p2p (offset από το link με τον αποστολέα) / server (offset από τον server) / none
      peer_offset_ms   : offset peer − εγώ (ms) που χρησιμοποιήθηκε όταν offset_src = p2p
      peer_rtt_ms      : RTT (ms) του δείγματος συγχρονισμού από το οποίο βγήκε το peer_offset_ms· το σφάλμα του offset
                         φράσσεται περίπου από peer_rtt_ms/2 (κενό αν δεν υπάρχει δείγμα)
      loop_lag_ms      : πόση ώρα (ms) το κύριο νήμα δεν είχε τρέξει τον σφυγμό του StallWatchdog τη στιγμή του event
      sock_arrival_s   : perf_counter τη στιγμή που τα bytes της νότας βγήκαν από το socket (νήμα λήψης, πριν το event loop)
      net_os_ms        : sock_arrival - sender_ts  = δίκτυο + λειτουργικό (+ αποστολή)
      app_ms           : arrival - sock_arrival    = καθυστέρηση μέσα στην εφαρμογή (event loop, parse)·  net_os_ms + app_ms = transit_est_ms
                         ΠΛΕΟΝ ο προγραμματισμός γίνεται στο νήμα λήψης, άρα το app_ms είναι ~0,2 ms και ΔΕΝ περιλαμβάνει τα κολλήματα του Qt

    Στήλες SENT (όλες οι ώρες perf_counter του αποστολέα):
      send_ts_s : πότε χτίστηκε το event (timestamp που πάει στον παραλήπτη)
      input_ts  : πότε το ΝΗΜΑ ΑΠΟΣΤΟΛΗΣ πήρε τη νότα από την ουρά του port (πριν: το κύριο νήμα)
      cb_ts     : πότε έφτασε η νότα από το rtmidi (callback στο νήμα του rtmidi) = "πάτησα το πλήκτρο"
      done_ts   : πότε επέστρεψε η αποστολή (dispatch_midi_event) στο νήμα αποστολής
      => αναμονή για το κύριο νήμα = input_ts - cb_ts · χτίσιμο event = send_ts_s - input_ts ·
         αποστολή = done_ts - send_ts_s · πλήκτρο -> αποστολή = done_ts - cb_ts
    """
    RECV_COLS = ["seq", "user", "stream", "type", "ch", "note", "vel",
                 "arrival_s", "sender_ts_s", "transit_est_ms",
                 "buf_base_ms", "buf_extra_ms", "delay_ms", "slack_ms", "late",
                 "play_time_s", "played_s", "lateness_ms", "send_ms", "eff_delay_ms",
                 "adaptive", "server_offset_ms", "server_jitter_ms", "status", "via",
                 "offset_src", "peer_offset_ms", "loop_lag_ms", "bridge_q",
                 "sock_arrival_s", "net_os_ms", "app_ms", "peer_rtt_ms",
                 "bridge_wait_ms", "bridge_send_ms", "bridge_done_s", "bridge_ok", "eff_delay_bridge_ms",
                 "catchup", "cu_case", "cu_lag_ms"]
    SENT_COLS = ["seq", "stream", "type", "ch", "note", "vel", "send_ts_s", "input_ts", "cb_ts", "done_ts"]

    def __init__(self):
        self.active = False
        self._rf = self._sf = None
        self._rw = self._sw = None
        self.recv_path = self.sent_path = None
        self.n_recv = 0
        self.n_sent = 0

    def start(self, username, tag):
        if self.active:
            return
        stamp = _dt.now().strftime("%Y%m%d_%H%M%S")
        base = f"{username}_{tag}_{stamp}"
        self.recv_path = f"experiment_RECEIVED_{base}.csv"
        self.sent_path = f"experiment_SENT_{base}.csv"
        self._rf = open(self.recv_path, "w", newline="", encoding="utf-8")
        self._sf = open(self.sent_path, "w", newline="", encoding="utf-8")
        self._rw = _csv_module.writer(self._rf)
        self._sw = _csv_module.writer(self._sf)
        self._rw.writerow(self.RECV_COLS)
        self._sw.writerow(self.SENT_COLS)
        self.n_recv = self.n_sent = 0
        self.active = True
        print(f"📝 Experiment CSV: {self.recv_path} + {self.sent_path}")

    def stop(self):
        if not self.active:
            return
        self.active = False
        for f in (self._rf, self._sf):
            try:
                _BgWriter.get().close_file(f)      # γράφονται πρώτα όσες γραμμές περιμένουν στην ουρά
            except Exception:
                pass
        print(f"📝 Experiment CSV closed: {self.n_recv} received, {self.n_sent} sent")
        self._rf = self._sf = self._rw = self._sw = None

    def log_sent(self, seq, stream, msg_type, ch, note, vel, send_ts, input_ts=None, cb_ts=None, done_ts=None):
        if not self.active:
            return
        try:
            _BgWriter.get().row(self._sf, self._sw, [seq, stream, msg_type, ch, note, vel,
                                                     f"{send_ts:.6f}", "" if input_ts is None else input_ts,
                                                     "" if cb_ts is None else f"{cb_ts:.6f}",
                                                     "" if done_ts is None else f"{done_ts:.6f}"])
            self.n_sent += 1
        except Exception:
            pass

    def log_received(self, rec):
        """rec: dict με τα κλειδιά του RECV_COLS (όσα λείπουν γράφονται κενά)."""
        if not self.active:
            return
        try:
            _BgWriter.get().row(self._rf, self._rw, [rec.get(c, "") for c in self.RECV_COLS])
            self.n_recv += 1
        except Exception:
            pass


class LogManager:
    """
    Κεντρικό σύστημα logging με κατηγορίες και 3 προορισμούς:
    cmd (console), room (UI log), file (CSV για ανάλυση).
    Κάθε κατηγορία μπορεί να ενεργοποιηθεί/απενεργοποιηθεί ανά προορισμό.
    """
    # Στατικές κατηγορίες
    CATEGORIES = ["MY_MIDI", "CLOCK", "DEVICE", "ROOM", "SYSTEM", "ERROR"]

    def __init__(self, room_window):
        self.room_window = room_window

        # routing[category][destination] = True/False
        # destinations: "cmd", "room", "file"
        self.routing = {}
        for cat in self.CATEGORIES:
            self.routing[cat] = {"cmd": True, "room": True, "file": True}   # file=True: αποθήκευση σε CSV από προεπιλογή

        # δυναμικές κατηγορίες ανά peer: "PEER:<username>"
        self.peer_routing = {}  # username -> {"cmd":bool,"room":bool,"file":bool}
        self.peer_listener = None  # καλείται όταν προστίθεται/αφαιρείται peer
        # CSV file
        self.csv_file = None
        self.csv_writer = None
        self.file_enabled = False
        self.file_path = None
        # ομαδοποίηση του room log (UI): τα μηνύματα μαζεύονται και γράφονται μία φορά ανά UI_FLUSH_MS
        self._ui_pending = []
        self._ui_flush_scheduled = False

    UI_FLUSH_MS = 100

    UI_FLUSH_MAX_LINES = 20     # γραμμές ανά flush: κρατά κάθε flush σύντομο (πριν: όλο το batch μαζί, έως ~25 ms)
    UI_FLUSH_GAP_MS = 15        # αν περισσεύουν γραμμές, το επόμενο κομμάτι μετά από τόσο
    UI_BACKLOG_MAX = 1000       # πάνω από τόσες γραμμές σε αναμονή: κρατιούνται οι τελευταίες (το log κρατά 2000 έτσι κι αλλιώς)

    @spanned("ui_log_flush")
    def flush_ui(self):
        self._ui_flush_scheduled = False
        pend = self._ui_pending
        if len(pend) > self.UI_BACKLOG_MAX:
            del pend[:len(pend) - self.UI_BACKLOG_MAX]
        batch, self._ui_pending = pend[:self.UI_FLUSH_MAX_LINES], pend[self.UI_FLUSH_MAX_LINES:]
        if self._ui_pending and not self._ui_flush_scheduled:
            self._ui_flush_scheduled = True
            QtCore.QTimer.singleShot(self.UI_FLUSH_GAP_MS, self.flush_ui)
        if not batch:
            return
        try:
            area = self.room_window.ui.logArea
            area.setUpdatesEnabled(False)
            try:
                area.appendPlainText("\n".join(batch))     # μία κλήση για όλο το batch (QPlainTextEdit, όριο 2000 γραμμών)
            finally:
                area.setUpdatesEnabled(True)
        except Exception:
            pass

    def _ui_append(self, message):
        """Μη μπλοκαριστική: βάζει το μήνυμα σε ουρά και προγραμματίζει ένα flush στο κύριο νήμα."""
        try:
            on_main = QtCore.QThread.currentThread() == QtWidgets.QApplication.instance().thread()
        except Exception:
            on_main = True
        if not on_main:
            self.room_window.ui.logArea.appendPlainText(message)   # όπως πριν (σπάνιο)
            return
        self._ui_pending.append(message)
        if not self._ui_flush_scheduled:
            self._ui_flush_scheduled = True
            QtCore.QTimer.singleShot(self.UI_FLUSH_MS, self.flush_ui)

    # ---- διαχείριση peer κατηγοριών ----
    def ensure_peer(self, username):
        if username not in self.peer_routing:
            self.peer_routing[username] = {"cmd": True, "room": True, "file": True}
            if self.peer_listener:
                self.peer_listener()

    def remove_peer(self, username):
        if self.peer_routing.pop(username, None) is not None and self.peer_listener:
            self.peer_listener()

    # ---- CSV file control ----
    def start_file(self, filepath):
        try:
            self.csv_file = open(filepath, "w", newline="", encoding="utf-8")
            self.csv_writer = _csv_module.writer(self.csv_file)
            self.csv_writer.writerow(["timestamp", "category", "message"])
            self.file_path = filepath
            self.file_enabled = True
            self.log("SYSTEM", f"📝 Logging to file: {filepath}")
        except Exception as e:
            print(f"⚠️ Could not open log file: {e}")
            self.file_enabled = False

    def stop_file(self):
        self.file_enabled = False
        try:
            if self.csv_file:
                _BgWriter.get().close_file(self.csv_file)
        except Exception:
            pass
        self.csv_file = None
        self.csv_writer = None
        self.file_path = None

    # ---- κύρια μέθοδος logging ----
    @spanned("log_total")
    def log(self, category, message, peer=None):
        """
        category: μία από τις CATEGORIES, ή None αν είναι peer message
        peer: username αν το μήνυμα αφορά συγκεκριμένο peer (PEER_MIDI)
        """
        if peer is not None:
            self.ensure_peer(peer)
            route = self.peer_routing.get(peer, {"cmd": True, "room": True, "file": True})
            cat_label = f"PEER:{peer}"
        else:
            route = self.routing.get(category, {"cmd": True, "room": True, "file": True})
            cat_label = category

        # 1) console
        if route.get("cmd", False):
            _BgWriter.get().print(f"[{cat_label}] {message}")

        # 2) room log (UI)
        if route.get("room", False):
            try:
                with STALL_WD.span("ui_log_append"):
                    self._ui_append(message)
            except Exception:
                pass

        # 3) file (CSV)
        if route.get("file", False) and self.file_enabled and self.csv_writer:
            try:
                ts = _dt.now().strftime("%H:%M:%S.%f")[:-3]
                _BgWriter.get().row(self.csv_file, self.csv_writer, [ts, cat_label, message])
            except Exception:
                pass
def force_winmm_refresh():
    """
    Αναγκάζει το Windows WinMM να ξανακαταγράψει τις MIDI συσκευές.
    Χρειάζεται μόνο σε Windows — σε άλλα OS δεν κάνει τίποτα.
    """
    try:
        import ctypes
        winmm = ctypes.windll.winmm
        # Στέλνουμε WM_DEVICECHANGE μήνυμα για να αναγκάσουμε re-enumeration
        # Ο πιο αξιόπιστος τρόπος είναι να ανοίξουμε και να κλείσουμε ένα dummy port
        # ώστε το WinMM να ανανεώσει το internal cache
        count = winmm.midiInGetNumDevs()
        print(f"🔄 WinMM refresh: {count} MIDI input(s) detected")
    except Exception as e:
        print(f"⚠️ WinMM refresh failed: {e}")


def base_name(n):
    """Όνομα συσκευής χωρίς τον τελικό αριθμό-index που προσθέτει το RtMidi (π.χ. 'loopMIDI Port 1 4' -> 'loopmidi port 1')."""
    return re.sub(r"\s+\d+$", "", (n or "").strip()).lower()


# Μηνύματα καναλιού (εκτός από νότες) που αναμεταδίδονται: τύπος -> πεδία payload
CHANNEL_MSG_FIELDS = {
    "program_change": ("program",),
    "control_change": ("control", "value"),
    "pitchwheel": ("pitch",),
    "aftertouch": ("value",),
    "polytouch": ("note", "value"),
}

# --- Συγχρονισμός / buffer αναπαραγωγής ---------------------------------------------------
DEBUG_CALC_PRINT = False   # True: τυπώνει μία γραμμή CALC ανά νότα (αργό στην κονσόλα των Windows)
BUFFER_MS = 20             # σταθερό buffer (ms) από τη στιγμή που πατήθηκε η νότα μέχρι να παιχτεί στον παραλήπτη
BUFFER_MIN_MS = 0         # κάτω όριο του slider
BUFFER_MAX_MS = 100         # άνω όριο του slider
PLAYBACK_FROM_PRESS_TS = True   # True: ο παραλήπτης παίζει με βάση την ώρα που πάτησα το πλήκτρο (rtmidi callback), όχι την ώρα που έφτασε η νότα στο κύριο νήμα
ADAPTIVE_BUFFER = True      # leaky max: το buffer ανεβαίνει όταν μια νότα έρθει αργά και χαλαρώνει σιγά-σιγά
RELAX_MS_PER_S = 10         # πόσα ms/δευτερόλεπτο "χαλαρώνει" το επιπλέον buffer (πρέπει να είναι << 1000)
MAX_EXTRA_MS = 40           # ανώτατο επιπλέον buffer πάνω από τη βάση
CATCHUP_BUFFER = False      # True: catch-up αντί για adaptive (αργοπορημένες νότες παίζονται με συμπιεσμένα διαστήματα, μέχρι να καλυφθεί η καθυστέρηση)
CATCHUP_S_MAX = 2.0         # μέγιστη ταχύτητα catch-up (2.0 = x2, δηλαδή τα διαστήματα μειώνονται στο μισό)
CATCHUP_TAU_MS = 80.0       # σταθερά χρόνου της εκθετικής επιστροφής στο κανονικό τέμπο (CATCHUP_MODE = "exp")
CATCHUP_EPS_MS = 2.0        # όταν η εναπομένουσα καθυστέρηση πέσει κάτω από αυτό, θεωρείται καλυμμένη (η εκθετική δεν φτάνει ποτέ ακριβώς στο 0)
CATCHUP_MODE = "exp"        # "exp": ταχύτητα που αποσβένει εκθετικά · "lin": σταθερή ταχύτητα CATCHUP_S_MAX μέχρι να καλυφθεί η καθυστέρηση
SYNC_RECENT = 20           # στατιστικά latency για τα τελευταία 20 sync (~1 λεπτό)
SYNC_WINDOW = 8            # πόσα sync (×3 s) κοιτάμε για το δείγμα με το μικρότερο RTT

PORT_PREFIX = "_MR_"                      # πρόθεμα των εσωτερικών virtual ports της εφαρμογής
METRONOME_PORT_NAME = "_MR_METRONOME"     # όνομα του virtual port του metronome
PORT_BASE_MAX = 25   # 31 (όριο WinMM) - len(" (DAW)")

def display_name(real_name):
    """Όνομα συσκευής όπως το βλέπει ο χρήστης στο GUI: χωρίς τον αύξοντα αριθμό που προσθέτει
    το WinMM/RtMidi στο τέλος (π.χ. 'LoopPort1 2' -> 'LoopPort1'). Το πραγματικό όνομα χρειάζεται
    μόνο για το άνοιγμα της συσκευής."""
    return re.sub(r"\s+\d+$", "", (real_name or "").strip())


# --- Loopback endpoints που δημιουργεί ο χρήστης (MIDI Port Manager) ---------------------------
# Κάθε loopback είναι ζεύγος: "<όνομα> (A)" = εκεί στέλνει MIDI η εξωτερική εφαρμογή/DAW (output),
# "<όνομα> (B)" = από εκεί διαβάζει το MIDIRooms (input). Ό,τι γράφεται στο (A) βγαίνει στο (B).
LB_SEND_SUFFIX = " (A)"
LB_RECV_SUFFIX = " (B)"
LB_NAME_MAX = 31 - max(len(LB_SEND_SUFFIX), len(LB_RECV_SUFFIX))   # 27: το όνομα + κατάληξη χωράει στα 31 του WinMM
USER_LOOPBACKS_FILE = "user_loopbacks.json"


def loopback_role(real_name, loopbacks):
    """('recv'|'send', όνομα_loopback) αν το port ανήκει σε loopback που δημιούργησε ο χρήστης, αλλιώς None."""
    n = re.sub(r"\s+\d+$", "", (real_name or "").strip()).lower()
    for lb in loopbacks:
        l = lb.lower()
        if n == l + LB_RECV_SUFFIX.lower():
            return "recv", lb
        if n == l + LB_SEND_SUFFIX.lower():
            return "send", lb
    return None


def is_internal_port(name):
    """True για τα virtual ports της ίδιας της εφαρμογής (_MR_0001, _MR_METRONOME, ...)."""
    return display_name(name).upper().startswith(PORT_PREFIX)


def device_choices(real_names):
    """Λίστα (όνομα_προς_εμφάνιση, πραγματικό_όνομα). Αν δύο συσκευές έχουν ίδιο όνομα εμφάνισης,
    μόνο στις επόμενες προστίθεται ' (2)', ' (3)' ώστε να ξεχωρίζουν."""
    seen = {}
    out = []
    for real in real_names:
        disp = display_name(real)
        seen[disp] = seen.get(disp, 0) + 1
        out.append((disp if seen[disp] == 1 else f"{disp} ({seen[disp]})", real))
    return out


PARK_INPUTS_ON_LEAVE = False   # False: κανονικό close() στο Leave (διαγνωστικό τεστ). True: parking αντί για close.
VMIDI_POOL_SIZE = 0   # πόσα remote virtual ports (streams άλλων χρηστών) δημιουργούνται στην εκκίνηση.
                      # Προσοχή: ΟΛΑ τα ports του teVirtualMIDI (και loopMIDI) είναι ένα endpoint των
                      # Windows MIDI Services και το όριο είναι πιθανόν 16 συνολικά (UMP groups).
                      # Για 2 instances στο ίδιο laptop βάλε 4.

_zombie_ports = []   # ports που απέτυχαν να κλείσουν — τα κρατάμε ζωντανά


def safe_close_port(port, label=""):
    """
    Στο παλιό RtMidi (WinMM), αν το close() αποτύχει (midiInUnprepareHeader), το αντικείμενο
    μένει "connected" και ο destructor ξανατρέχει closePort() => διπλό delete => σιωπηλό crash.
    Άρα αν αποτύχει, κρατάμε το αντικείμενο ζωντανό ώστε να μη γίνει ποτέ destruct.
    """
    for _k, _v in list(_open_inputs.items()):
        if _v is port:
            _open_inputs.pop(_k, None)
    _input_stamp_q.pop(id(port), None)
    try:
        port.close()
        return True
    except Exception as e:
        print(f"⚠️ close input {label} failed: {e} — keeping port alive to avoid native crash")
        _zombie_ports.append(port)
        return False


_open_inputs = {}   # real_name -> mido input port (μένουν ανοιχτά για όλη τη ζωή της εφαρμογής)
_input_stamp_q = {}  # id(port) -> deque[(cb_ts, msg)]: τα μηνύματα με την ώρα που έφτασαν από το rtmidi
_input_wake = threading.Event()   # το callback του rtmidi ξυπνά το νήμα αποστολής (_midi_send_loop) αμέσως


def _install_stamper(port):
    """Το rtmidi καλεί το callback στο δικό του νήμα τη στιγμή που φτάνει το μήνυμα, άρα η ώρα (perf_counter)
    δεν επηρεάζεται από το κύριο νήμα (Qt). Το κύριο νήμα παίρνει τα μηνύματα από την ουρά στο poll_midi_input."""
    q = deque()
    _input_stamp_q[id(port)] = q

    def _cb(msg, _q=q, _clock=time.perf_counter, _wake=_input_wake):
        _q.append((_clock(), msg))
        _wake.set()
    port.callback = _cb
    return q


def drain_input(port):
    """Επιστρέφει [(cb_ts, msg), ...] από τα νέα μηνύματα του port. cb_ts = ώρα άφιξης από το rtmidi
    (None αν το port δεν έχει stamper και διαβάστηκε με iter_pending)."""
    q = _input_stamp_q.get(id(port))
    if q is None:
        return [(None, m) for m in port.iter_pending()]
    out = []
    try:
        while True:
            out.append(q.popleft())
    except IndexError:
        pass
    if getattr(port, "closed", False):
        raise IOError("MIDI input port closed")
    return out


def acquire_input(real_name):
    """Επιστρέφει ανοιχτό input port. Αν η συσκευή έχει ήδη ανοιχτεί στο παρελθόν (π.χ. πριν το
    προηγούμενο Leave), ξαναχρησιμοποιείται το ίδιο port αντί να ξανανοιχτεί."""
    from mido import open_input
    port = _open_inputs.get(real_name)
    if port is not None:
        try:
            port.callback = None            # τέλος "parking": ξανά polling
            for _ in port.iter_pending():   # πέτα ό,τι μαζεύτηκε όσο ήμασταν εκτός δωματίου
                pass
            _install_stamper(port)         # νέα ουρά: τα μηνύματα φτάνουν με timestamp από το rtmidi
            print(f"♻️ Reusing already-open MIDI input {real_name}")
            return port
        except Exception as e:
            print(f"⚠️ cached input {real_name} unusable ({e}) — reopening")
            _open_inputs.pop(real_name, None)
            _zombie_ports.append(port)
    port = open_input(real_name)
    try:
        _install_stamper(port)
    except Exception as e:
        print(f"⚠️ stamper not installed for {real_name}: {e} — using iter_pending")
    _open_inputs[real_name] = port
    return port


def park_input(port):
    """Αντί για close() στο Leave: το port μένει ανοιχτό, τα μηνύματά του απορρίπτονται."""
    try:
        _input_stamp_q.pop(id(port), None)
        port.callback = lambda msg: None
    except Exception as e:
        print(f"⚠️ park_input failed: {e}")


def resolve_input(dev_name):
    """Βρίσκει το ΤΡΕΧΟΝ πλήρες όνομα της συσκευής, ακόμα κι αν άλλαξε το index στο τέλος."""
    try:
        names = mido.get_input_names()
    except Exception:
        return None
    if dev_name in names:
        return dev_name
    b = base_name(dev_name)
    return next((n for n in names if base_name(n) == b), None)


class _RecJoin:
    """Δύο νήματα συμπληρώνουν την ίδια γραμμή του experiment CSV: το PlayoutThread (played_s, lateness_ms, send_ms…)
    και ο worker του bridge (bridge_*). Η γραμμή γράφεται μία φορά, όταν τελειώσουν και τα δύο."""
    def __init__(self, rec, log_fn):
        self.rec = rec
        self.t_enq = None              # στιγμή εισαγωγής στην ουρά του bridge (το βάζει το send_hex_async)
        self._log = log_fn
        self._n = 2
        self._lock = threading.Lock()

    def part_done(self):
        with self._lock:
            self._n -= 1
            last = (self._n == 0)
        if not last:
            return
        try:
            r = self.rec
            # συνολική καθυστέρηση μέχρι να παραδοθεί η νότα στο exe: eff_delay_ms + (πότε πήρε το exe τη νότα − πότε την έπαιξε το playout)
            if r.get("eff_delay_ms", "") != "" and r.get("bridge_done_s", "") != "" and r.get("played_s", "") != "":
                r["eff_delay_bridge_ms"] = f"{float(r['eff_delay_ms']) + (float(r['bridge_done_s']) - float(r['played_s'])) * 1000.0:.3f}"
        except Exception:
            pass
        try:
            self._log(self.rec)
        except Exception as e:
            print("⚠️ experiment log error:", e)


class VirtualMidiBridge:
    def __init__(self, exe_path: str, extra_args=()):
        self.p = subprocess.Popen(
            [exe_path, *extra_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        self._q = queue.Queue()
        self._t = threading.Thread(target=self._reader, daemon=True)
        self._t.start()
        self._lock = threading.Lock()

        # consume initial READY from helper
        try:
            first = self._q.get(timeout=2)
            print("BRIDGE INIT <-", first)
        except Exception:
            print("⚠️ No READY received from bridge")

        # MIDI outputs opened by Python toward the virtual ports
        self.output_cache = {}

        # Ασύγχρονη ουρά εντολών: το κύριο νήμα (GUI/δίκτυο) δεν περιμένει ποτέ την απάντηση του exe.
        # Ένα νήμα-εργάτης εκτελεί τις εντολές με τη σειρά (FIFO): create → send → close για την ίδια θύρα.
        self._wq = queue.Queue()
        self._failed = set()           # θύρες όπου απέτυχε το CREATE
        self._slow_ms = 50.0
        self._worker_t = threading.Thread(target=self._worker, name="midirooms-bridge", daemon=True)
        self._worker_t.start()

    def _worker(self):
        while True:
            item = self._wq.get()
            if item is None:
                break
            kind, name, arg = item[:3]
            trk = item[3] if len(item) > 3 else None      # _RecJoin της νότας (μόνο για SEND με experiment CSV)
            t0 = time.perf_counter()
            ok = None
            try:
                if kind == "send":
                    if name not in self._failed:
                        ok = self.send_hex(name, arg)
                elif kind == "create":
                    if self.create(name, settle=arg):
                        self._failed.discard(name)
                    else:
                        self._failed.add(name)
                elif kind == "close":
                    self.close(name)
                    self._failed.discard(name)
            except Exception as e:
                print(f"❌ bridge worker ({kind} {name}): {e}")
            t1 = time.perf_counter()
            if trk is not None:
                # χρόνοι μέσα στο bridge: αναμονή στην ουρά, κλήση προς το exe (εγγραφή + απάντηση OK), στιγμή ολοκλήρωσης
                r = trk.rec
                r["bridge_wait_ms"] = "" if trk.t_enq is None else f"{(t0 - trk.t_enq) * 1000.0:.3f}"
                r["bridge_send_ms"] = f"{(t1 - t0) * 1000.0:.3f}"
                r["bridge_done_s"] = f"{t1:.6f}"
                r["bridge_ok"] = "" if ok is None else int(bool(ok))
                trk.part_done()
            dt = (t1 - t0) * 1000.0
            if dt > self._slow_ms:
                msg = f"BRIDGE_SLOW kind={kind} port={name} took={dt:.1f}ms queue={self._wq.qsize()}"
                try:
                    _BgWriter.get().print(msg)
                except Exception:
                    pass
                try:
                    STALL_WD.note(msg)
                except Exception:
                    pass

    def queue_len(self) -> int:
        return self._wq.qsize()

    def port_failed(self, name: str) -> bool:
        return name in self._failed

    def send_hex_async(self, name: str, hex_bytes: str, trk=None):
        """Μπαίνει στην ουρά και επιστρέφει αμέσως (δεν μπλοκάρει το κύριο νήμα).
        trk: προαιρετικό _RecJoin· ο worker συμπληρώνει τα bridge_* πεδία της γραμμής του experiment CSV."""
        if trk is not None:
            trk.t_enq = time.perf_counter()
        self._wq.put(("send", name, hex_bytes, trk))

    def create_async(self, name: str, settle: float = 0.2):
        self._wq.put(("create", name, settle))

    def close_async(self, name: str):
        self._wq.put(("close", name, None))

    def _reader(self):
        for line in self.p.stdout:
            line = line.rstrip("\n")
            self._q.put(line)                                  # πρώτα η απάντηση στο worker (να μη περιμένει την κονσόλα)
            _BgWriter.get().print(f"BRIDGE OUT: {line!r}")      # το print γίνεται από το νήμα εξόδου

    def _cmd(self, line: str, timeout: float = 2.0) -> str:
        with self._lock:
            # καθάρισε τυχόν καθυστερημένες/ορφανές απαντήσεις πριν στείλεις
            while not self._q.empty():
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    break
            self.p.stdin.write(line + "\n")
            self.p.stdin.flush()
            try:
                return self._q.get(timeout=timeout)
            except queue.Empty:
                return "ERR timeout"
    def create(self, name: str, settle: float = 0.5) -> bool:
        resp = self._cmd(f"CREATE|{name}",timeout=6.0)
        print(f"CREATE '{name}' → reply: {resp!r}")
        if not resp.startswith("OK"):
            return False
        time.sleep(settle)
        return True

    def create_pair(self, name: str, suffix_a: str, suffix_b: str, settle: float = 0.5) -> str:
        """Ζεύγος με δικές μας καταλήξεις. Επιστρέφει την απάντηση του helper:
        'OK sfx' = δημιουργήθηκε με τις καταλήξεις μας· 'OK' = παλιός helper (έφτιαξε (MR)/(DAW))."""
        resp = self._cmd(f"CREATE|{name}|{suffix_a}|{suffix_b}", timeout=6.0)
        print(f"CREATE '{name}' [{suffix_a}/{suffix_b}] → reply: {resp!r}")
        if resp.startswith("OK"):
            time.sleep(settle)
        return resp

    def close(self, name: str) -> bool:
        # close Python-side mido output first
        out = self.output_cache.pop(name, None)
        if out:
            try:
                out.close()
            except Exception:
                pass

        resp = self._cmd(f"CLOSE|{name}", timeout=6.0)     # το exe κρατά 1,3–2,4 s για το remove του port (όπως το CREATE)
        return resp.startswith("OK")

    def send_hex(self, name: str, hex_bytes: str) -> bool:
        """
        Send MIDI through midiroomsports.exe.
        This avoids mido.open_output(name), which may not see dynamic ports.
        """
        try:
            resp = self._cmd(f"SEND|{name}|{hex_bytes}")
            return resp.startswith("OK")
        except Exception as e:
            print(f"❌ Failed to send MIDI through bridge to {name}: {e}")
            return False

    def send_hex_nowait(self, name: str, hex_bytes: str):
        """Μη μπλοκαριστική αποστολή: μπαίνει στην ουρά του νήματος-εργάτη (η απάντηση OK διαβάζεται εκεί)."""
        self.send_hex_async(name, hex_bytes)

    def shutdown(self):
        # σταμάτα πρώτα τον εργάτη (να μη τρέχει εντολή ταυτόχρονα με το EXIT)
        try:
            self._wq.put(None)
            self._worker_t.join(timeout=3.0)
        except Exception:
            pass
        for name in list(self.output_cache.keys()):
            try:
                self.output_cache[name].close()
            except Exception:
                pass
        self.output_cache.clear()

        try:
            self._cmd("EXIT")
        except Exception:
            pass

        try:
            self.p.terminate()
        except Exception:
            pass
class UsernameDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.ui = Ui_UsernameForm()
        self.ui.setupUi(self)
        self.username = None

        self.ui.continueButton.clicked.connect(self.on_continue)
        self.ui.usernameLine.returnPressed.connect(self.on_continue)
        self.ui.usernameLine.setFocus()          # the cursor starts in the Username field

    def showEvent(self, event):
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, lambda: (self.activateWindow(), self.ui.usernameLine.setFocus(QtCore.Qt.OtherFocusReason)))

    def on_continue(self):
        text = self.ui.usernameLine.text().strip()

        if not text:
            QtWidgets.QMessageBox.warning(self, "Error", "Please enter a username.")
            return

        self.username = text
        self.accept()


# ==================================================================================================
# Αξιόπιστη μεταφορά πάνω από ΜΗ αξιόπιστο DataChannel (χωρίς απώλεια νοτών, χωρίς το RTO 1 s του SCTP)
# ==================================================================================================
class RedundantLink:
    """
    Αξιόπιστη μεταφορά MIDI events πάνω από ΜΗ αξιόπιστο DataChannel (ordered=False, maxRetransmits=0).
    Στόχος: καμία νότα να μη χάνεται, χωρίς το ελάχιστο RTO ~1 s του SCTP (το οποίο θα καθυστερούσε
    ένα χαμένο note-off κατά ~1 s).

      * Κάθε event παίρνει αύξοντα αριθμό (seq του link).
      * Κάθε datagram φέρνει το νέο event ΚΑΙ τα τελευταία ακόμα-μη-επιβεβαιωμένα (redundancy):
        ένα χαμένο πακέτο ανακτάται από το επόμενο, χωρίς να περιμένει timer.
      * Ο παραλήπτης αποστέλλει ack (cumulative + selective) μέσα σε λίγα ms· ένα κενό στους αριθμούς
        προκαλεί ΑΜΕΣΗ ανακοίνωση (fast retransmit).
      * Timer (RTO προσαρμοσμένο στο μετρημένο RTT) ξαναστέλνει ό,τι δεν επιβεβαιώθηκε (χαμένο τελευταίο event).
      * Ο παραλήπτης αγνοεί διπλότυπα. Η σειρά δεν επιβάλλεται εδώ: η εφαρμογή παίζει κάθε νότα
        με βάση το timestamp του αποστολέα (play_time), άρα αργοπορημένη άφιξη χάνει μόνο ακρίβεια, όχι νότα.
      * Αν δεν έρθει ack για MAX_AGE δευτερόλεπτα, το link θεωρείται χαλασμένο (broken) και τα
        απλήρωτα events παραδίδονται στο on_broken για επανάληψη από άλλη διαδρομή (server).
    """
    PIGGY = 16            # πόσα απλήρωτα events συνοδεύουν κάθε νέο event
    RETX_MAX = 32         # μέγιστα events ανά retransmit
    TICK = 0.005
    MAX_AGE = 1.5
    ACK_DELAY = 0.003

    def __init__(self, send_raw, deliver, on_broken=None, clock=time.perf_counter,
                 max_age=None, hedge_s=None, on_hedge=None):
        self.send_raw = send_raw          # f(str)
        self.deliver = deliver            # f(dict) -> None, καλείται μία φορά ανά event
        self.on_broken = on_broken        # f(list[dict]) -> None
        self.max_age = self.MAX_AGE if max_age is None else max_age
        self.hedge_s = hedge_s            # event χωρίς ack για hedge_s => on_hedge([events]) (αντίγραφο από άλλη διαδρομή)
        self.on_hedge = on_hedge
        self.last_rx = None               # πότε ήρθε τελευταία φορά ΟΤΙΔΗΠΟΤΕ από τον άλλο
        self.last_ack = None              # πότε επιβεβαιώθηκε τελευταία φορά event
        self.break_info = None
        self.now = clock
        self.broken = False
        self.closed = False
        self.next_seq = 1
        self.unacked = OrderedDict()      # seq -> [ev, t_first, t_last, nsent]
        self.rx_cum = 0
        self.rx_extra = set()
        self.srtt = None
        self._ack_due = None
        self._task = None
        # στατιστικά
        self.stats = {"sent": 0, "retx": 0, "dups": 0, "delivered": 0, "acks_tx": 0, "hedged": 0}

    # ---------- αποστολή ----------
    def send(self, ev):
        if self.closed or self.broken:
            return False
        seq = self.next_seq
        self.next_seq += 1
        t = self.now()
        self.unacked[seq] = [ev, t, t, 1, False]   # event, 1η αποστολή, τελευταία αποστολή, #αποστολές, hedged
        self.stats["sent"] += 1
        items = list(self.unacked.items())[-self.PIGGY:]
        self._tx_data([(s, v[0]) for s, v in items])
        return True

    def _tx_data(self, pairs):
        pkt = {"k": "d", "a": self.rx_cum, "e": [[s, e] for s, e in pairs]}
        if self.rx_extra:
            pkt["x"] = sorted(self.rx_extra)[:32]
        self._ack_due = None                  # το ack πηγαίνει μαζί
        try:
            self.send_raw(json.dumps(pkt, separators=(",", ":")))
        except Exception:
            pass

    def _tx_ack(self):
        pkt = {"k": "a", "a": self.rx_cum}
        if self.rx_extra:
            pkt["x"] = sorted(self.rx_extra)[:32]
        self._ack_due = None
        self.stats["acks_tx"] += 1
        try:
            self.send_raw(json.dumps(pkt, separators=(",", ":")))
        except Exception:
            pass

    def rto(self):
        if self.srtt is None:
            return 0.08
        return min(0.25, max(0.03, self.srtt * 1.25 + 0.01))

    # ---------- λήψη ----------
    def on_raw(self, raw):
        try:
            pkt = json.loads(raw)
        except Exception:
            return
        now = self.now()
        self.last_rx = now
        # 1) ack πληροφορία (cumulative + selective)
        a = pkt.get("a", 0)
        if a:
            for s in [s for s in self.unacked if s <= a]:
                self._acked(s, now)
        xs = pkt.get("x") or []
        for s in xs:
            if s in self.unacked:
                self._acked(s, now)
        # fast retransmit: κάτι έφτασε πάνω από ένα απλήρωτο seq => το απλήρωτο χάθηκε
        if xs and self.unacked:
            hi = max(xs)
            lost = [s for s in self.unacked if s < hi]
            self._retransmit(lost, now, min_age=0.002)

        # 2) δεδομένα
        evs = pkt.get("e")
        if evs:
            new = False
            for s, ev in evs:
                if s <= self.rx_cum or s in self.rx_extra:
                    self.stats["dups"] += 1
                    continue
                new = True
                self.rx_extra.add(s)
                self.stats["delivered"] += 1
                try:
                    self.deliver(ev)
                except Exception as e:
                    print("⚠️ P2P deliver error:", e)
            while (self.rx_cum + 1) in self.rx_extra:
                self.rx_cum += 1
                self.rx_extra.discard(self.rx_cum)
            if new:
                if self.rx_extra:
                    self._tx_ack()            # κενό: άμεση ανακοίνωση (λειτουργεί σαν NACK)
                elif self._ack_due is None:
                    self._ack_due = now + self.ACK_DELAY
            elif self._ack_due is None:
                self._ack_due = now + self.ACK_DELAY   # διπλότυπο: ο αποστολέας μάλλον δεν πήρε το ack μας

    def _acked(self, s, now):
        ent = self.unacked.pop(s, None)
        if ent:
            self.last_ack = now
        if ent and ent[3] == 1:            # Karn: μόνο για events που δεν ξαναστάλθηκαν
            rtt = now - ent[1]
            self.srtt = rtt if self.srtt is None else 0.875 * self.srtt + 0.125 * rtt

    def _retransmit(self, seqs, now, min_age):
        pairs = []
        for s in seqs[: self.RETX_MAX]:
            ent = self.unacked.get(s)
            if ent is None or now - ent[2] < min_age:
                continue
            ent[2] = now
            ent[3] += 1
            pairs.append((s, ent[0]))
        if pairs:
            self.stats["retx"] += len(pairs)
            self._tx_data(pairs)

    # ---------- timer ----------
    def tick(self):
        now = self.now()
        if self._ack_due is not None and now >= self._ack_due:
            self._tx_ack()
        if self.unacked:
            first = next(iter(self.unacked.values()))
            if now - first[1] > self.max_age:
                self._break(now)
                return
            if self.on_hedge is not None and self.hedge_s is not None:
                hedge = []
                for v in self.unacked.values():
                    if not v[4] and now - v[1] >= self.hedge_s:
                        v[4] = True
                        hedge.append(v[0])
                if hedge:
                    self.stats["hedged"] += len(hedge)
                    try:
                        self.on_hedge(hedge)
                    except Exception as e:
                        print("⚠️ P2P on_hedge error:", e)
            rto = self.rto()
            due = [s for s, v in self.unacked.items() if now - v[2] >= rto]
            if due:
                self._retransmit(due, now, min_age=0.0)

    def snapshot(self):
        """Στιγμιότυπο για διαγνωστικά: απλήρωτα, ηλικία παλαιότερου, srtt, πόση ώρα έχει να έρθει κάτι."""
        now = self.now()
        oldest = (now - next(iter(self.unacked.values()))[1]) * 1000.0 if self.unacked else 0.0
        return {"unacked": len(self.unacked), "oldest_ms": oldest,
                "srtt_ms": None if self.srtt is None else self.srtt * 1000.0,
                "since_rx_ms": None if self.last_rx is None else (now - self.last_rx) * 1000.0,
                "since_ack_ms": None if self.last_ack is None else (now - self.last_ack) * 1000.0,
                **self.stats}

    def pending_events(self):
        return [v[0] for v in self.unacked.values()]

    def _break(self, now=None):
        now = self.now() if now is None else now
        self.break_info = self.snapshot()
        self.broken = True
        pending = [v[0] for v in self.unacked.values()]
        self.unacked.clear()
        if self.on_broken:
            try:
                self.on_broken(pending)
            except Exception as e:
                print("⚠️ P2P on_broken error:", e)

    async def run(self):
        try:
            while not self.closed and not self.broken:
                self.tick()
                await asyncio.sleep(self.TICK)
        except asyncio.CancelledError:
            pass

    def start(self):
        self._task = asyncio.ensure_future(self.run())

    def close(self):
        self.closed = True
        if self._task:
            self._task.cancel()


class UserRow(QtWidgets.QWidget):
    """Γραμμή χρήστη στο δωμάτιο (όνομα, Assign Leader, Kick, μπάρα velocity). Το layout είναι στο userrow.ui."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.ui = Ui_UserRow()
        self.ui.setupUi(self)


class RoomWindow(QWidget):
    def __init__(self, main_app, room_name="lobby", is_creator=False):
        super().__init__()
        self.local_mute = False
        self._left = False              # γίνεται True μετά το leave_room
        self._vmidi_fail_ts = {}        # port_name -> τελευταία αποτυχία create
        self.main_app = main_app
        self.room_name = room_name
        self.metronome_running = False
        self.metronome_bpm = 120
        self.metronome_start_time = None
        self.metronome_last_beat = -1
        self.is_creator = is_creator
        self.ui = Ui_roomwindow()
        self.ui.setupUi(self)
        QtCore.QTimer.singleShot(2500, _gc_freeze_once)
        self.ui.StartButton.clicked.connect(self.start_recording)
        self.ui.StopButton.clicked.connect(self.stop_recording)
        self.ui.startMetronomeButton.clicked.connect(self.start_metronome_clicked)
        self.ui.stopMetronomeButton.clicked.connect(self.stop_metronome_clicked)
        self.ui.applyBpmButton.clicked.connect(self.apply_bpm_clicked)
        self.ui.bpmSpinBox.setValue(self.metronome_bpm)
        self.piano = PianoWidget(
            self,
            start_note=24,  # C1
            white_keys=49  # 88-key piano
        )
        # Το metronome port δημιουργείται ΜΙΑ φορά στην εκκίνηση (init_vmidi_pool), όχι εδώ:
        # ports που δημιουργούνται ενώ υπάρχει ανοιχτή σύνδεση στο teVirtualMIDI endpoint
        # δεν είναι ορατά (δες πείραμα R2/R3).
        self.metronome_port_name = getattr(self.main_app, "metronome_port_name", None)
        self.metronome_timer = QtCore.QTimer()
        self.metronome_timer.timeout.connect(self.metronome_tick)
        self.metronome_timer.start(10)
        self.recording = False
        self.recorded_events = []
        self.recording_start_time = None
        self.ui.pianoScrollArea.setWidgetResizable(False)
        self.ui.pianoScrollArea.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOn)
        self.ui.pianoScrollArea.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.ui.pianoScrollArea.setWidget(self.piano)
        self.setWindowTitle(f"MIDIRooms Room - {room_name}")
        self.ui.LeaveButton.clicked.connect(self.leave_room)
        self.ui.logArea.clear()
        # η διεύθυνση του server (signaling) εμφανίζεται πάνω από το log του δωματίου
        _srv = urlparse(SIGNALING_SERVER)
        self.ui.loglabel.setText(f"MIDI Log  —  Server: {_srv.hostname}:{_srv.port or ''}".rstrip(":"))
        self.log_manager = LogManager(self)
        self._auto_start_room_log()
        self.user_ui_elements = {}
        self.user_name_labels = {}      # username -> QLabel (για την ένδειξη "(leader)")
        self.user_addrs = {}            # username -> "ip:port" του ενεργού TCP link (για τον ίδιο: η τοπική διεύθυνση)
        self.user_ips = {}              # username -> IP όπως τη βλέπει ο server
        self._logged_ips = set()        # χρήστες των οποίων η IP έχει ήδη γραφτεί στο log
        self.user_velocity_bars = {}
        self.user_latency_labels = {}
        self.velocity_reset_timers = {}  # username -> QTimer
        self.piano_off_timers = {}  # note -> QTimer (optional, prevents singleShot spam)
        self.connected_users = []
        self.midi_seq = 0
        self._send_lock = threading.RLock()     # midi_seq + αποστολή: το νήμα αποστολής και το GUI πιάνο δεν πρέπει να μπλέκονται
        self._sched_lock = threading.RLock()    # κατάσταση του buffer/adaptive: νήμα λήψης + κύριο νήμα
        self.last_noteon_playtime = {}
        self._ui_events = deque()               # νήμα αποστολής -> κύριο νήμα (UI feedback, αποσύνδεση συσκευής)
        self._disc_posted = set()
        self._sender_stop = False
        self._loop_tid = threading.get_ident()
        try:
            self._loop = asyncio.get_event_loop()
        except Exception:
            self._loop = None
        self.p2p_peers = {}                 # χρήστης -> P2PPeer
        self.p2p_sid = uuid.uuid4().hex[:8] # αναγνωριστικό της συνεδρίας μου (ώστε τα seq να μην συγκρούονται μετά από rejoin)
        self._dedup = set()
        self._dedup_q = deque()
        self._held_local = set()            # (stream_id, channel, note): νότες που κρατά ο τοπικός χρήστης και έχουν σταλεί (προστατεύεται από το _send_lock)
        self._sounding = {}                 # (user, stream, vmidi, ch, note) -> True: νότες που ηχούν τώρα στα virtual ports
        self._snd_lock = threading.Lock()
        self.last_seq_from_peer = {}
        self.add_user_ui(self.main_app.username)  # show myself
        self.ui.muteButton.clicked.connect(self.toggle_local_mute)
        self.ui.portManagerButton.clicked.connect(self.open_port_manager)
        self.ui.logSettingsButton.clicked.connect(self.open_log_settings)
        self._init_buffer_controls()
        # WebRTC objects
        self.offer_sent = False
        self.pc = None
        self.channel = None
        # Use preselected ports from settings
        # Use preselected ports from settings
        self.midi_inputs = []  # list of (stream_id, mido_input_port)
        self.stream_devices = {}  # stream_id -> device name
        self.clock_offset_from_peer = {}
        self.remote_playback_delay = 0.005  # 5 ms
        self.peer_jitter = {}
        self.rtt_samples = {}
        # Αναπαραγωγή σε δικό της νήμα (όχι QTimer του κύριου νήματος): οι νότες παίζουν στην ώρα τους ακόμα κι αν το Qt κολλήσει
        self._playout = PlayoutThread(self._play_remote_event, self._drop_far_event).start()
        self.server_clock_offset = 0.0  # διαφορά τοπικού ρολογιού από τον server
        self.server_rtt_samples = []  # για jitter measurement
        # server latency statistics (one-way = RTT/2): since joining the room and over the last SYNC_RECENT syncs
        self.server_lat_all = {"n": 0, "sum": 0.0, "min": None, "max": None}
        self.server_lat_recent = deque(maxlen=SYNC_RECENT)

        from mido import open_input, open_output

        # Get selected inputs (new) or fallback to old single input
        selected_inputs = getattr(self.main_app, "selected_inputs", None)
        if not selected_inputs:
            one = getattr(self.main_app, "selected_input", None)
            selected_inputs = [one] if one else []

        self.failed_inputs = set()
        # (αφαιρέθηκε το blocking time.sleep(3.0) — το init_midi_inputs ήδη τρέχει 3.5s αργότερα)
        if getattr(self.main_app, "midi_service_was_refreshed", False):
            self.main_app.midi_service_was_refreshed = False

        # Poll MIDI input
        self.timer = QtCore.QTimer()
        self.timer.setTimerType(QtCore.Qt.PreciseTimer)
        self.timer.timeout.connect(self.poll_midi_input)     # πλέον μόνο UI feedback/αποσύνδεση (η αποστολή είναι στο νήμα)
        self.timer.start(4)
        self._sender_t = threading.Thread(target=self._midi_send_loop, name="midirooms-sender", daemon=True)
        self._sender_t.start()
        self.ping_timer = QtCore.QTimer()
        self.ping_timer.timeout.connect(lambda: asyncio.ensure_future(self.send_ping()))
        self.ping_timer.start(3000)  # every 3 seconds
        self.hotplug_timer = QtCore.QTimer()
        self.hotplug_timer.timeout.connect(self.scan_new_midi_inputs)
        self.hotplug_timer.start(3000)  # every 3 seconds

        # περιοδικό re-announce streams — ώστε αν χαθεί το πρώτο να ξαναστείλουμε
        self.announce_timer = QtCore.QTimer()
        self.announce_timer.timeout.connect(self.send_streams_announce)
        self.announce_timer.start(10000)  # κάθε 10 δευτερόλεπτα

        QtCore.QTimer.singleShot(3500, self.init_midi_inputs)

    def init_midi_inputs(self):
        import mido

        print("🚀 Initializing MIDI inputs AFTER delay...")

        if self._left:
            return

        # (δεν μηδενίζουμε τις λίστες εδώ: το hotplug μπορεί ήδη να άνοιξε τη συσκευή στα 3s,
        #  και το try_reopen_device ελέγχει ήδη αν είναι ανοιχτή)
        selected_inputs = list(getattr(self.main_app, "selected_inputs", []) or [])

        try:
            print("🎹 Available inputs after delay:", mido.get_input_names())
        except Exception as e:
            print("⚠️ get_input_names failed:", e)

        # try_reopen_device είναι NON-BLOCKING (QTimer retries) και ανοίγει
        # τη συσκευή με σταθερή αντιστοίχιση ονόματος (resolve_input).
        for dev_name in selected_inputs:
            self.try_reopen_device(dev_name)

    # ============================ P2P (WebRTC DataChannel) ============================
    def p2p_active(self):
        if P2P_TRANSPORT == "tcp":
            return bool(P2P_ENABLED and tcp_punch is not None) and not self._left
        return bool(P2P_ENABLED and P2P_AVAILABLE) and not self._left

    def _p2p_new_peer(self, user):
        peer = types.SimpleNamespace(user=user, pc=None, channel=None, link=None, state="new",
                                     t0=time.perf_counter(), attempt=0, initiator=False,
                                     reconn=None, reconn_n=0, stats=None,
                                     punch_stop=None, remote_tcp=None, link_initiator=None, punch_started=False)
        self.p2p_peers[user] = peer
        return peer

    def p2p_sync_peers(self, users):
        """Καλείται όταν αλλάζει η λίστα χρηστών: ξεκινά P2P με τους νέους, κλείνει με όσους έφυγαν."""
        if not self.p2p_active():
            return
        me = self.main_app.username
        others = {u for u in users if u and u != me}
        for u in list(self.p2p_peers):
            if u not in others:
                self.p2p_close_peer(u, "left the room")
        for u in sorted(others):
            if u not in self.p2p_peers:
                peer = self._p2p_new_peer(u)
                if me < u:                       # ντετερμινιστικά: μόνο ο ένας από τους δύο στέλνει offer
                    peer.initiator = True
                    asyncio.ensure_future(self._p2p_start_offer(peer))

    def _p2p_make_pc(self, peer):
        self._p2p_drop_pc(peer)
        pc = RTCPeerConnection(_p2p_ice_config())
        peer.pc = pc

        @pc.on("connectionstatechange")
        async def _on_state():
            st = pc.connectionState
            if peer.pc is pc and st in ("failed", "closed") and peer.state != "closed":
                self._p2p_fail(peer, f"connection {st}")

        @pc.on("datachannel")
        def _on_dc(channel):
            self._p2p_attach_channel(peer, channel)
        return pc

    def _p2p_drop_pc(self, peer, flush=True):
        if peer.punch_stop is not None:        # σταμάτα τα connect() του TCP hole punching
            peer.punch_stop.set()
            peer.punch_stop = None
        peer.punch_started = False
        peer.remote_tcp = None
        peer.link_initiator = None
        if peer.link:
            pend = [] if (peer.link.broken or not flush) else peer.link.pending_events()
            peer.link.close()
            peer.link = None
            if pend and self.main_app.ws and not P2P_STRICT:        # ό,τι δεν επιβεβαιώθηκε ακόμα πάει μέσω server (ο παραλήπτης αγνοεί διπλότυπα)
                for ev in pend:
                    asyncio.ensure_future(self.main_app.ws.send(json.dumps({**ev, "to": peer.user})))
        try:
            if peer.channel:
                peer.channel.close()
        except Exception:
            pass
        peer.channel = None
        if peer.pc is not None:
            old = peer.pc
            peer.pc = None
            asyncio.ensure_future(old.close())

    def _p2p_attach_channel(self, peer, channel):
        peer.channel = channel

        @channel.on("open")
        def _on_open():
            self._p2p_up(peer)

        @channel.on("message")
        def _on_message(m):
            if peer.link is not None:
                peer.link.on_raw(m if isinstance(m, str) else m.decode("utf-8", "ignore"))

        if getattr(channel, "readyState", None) == "open":
            self._p2p_up(peer)

    def _p2p_up(self, peer):
        if peer.link is not None or peer.channel is None or self._left:
            return
        ch = peer.channel

        def send_raw(text):
            if getattr(ch, "readyState", None) == "open":
                ch.send(text)

        peer.link = RedundantLink(
            send_raw,
            deliver=lambda ev: self._p2p_deliver(peer, ev),
            on_broken=lambda pending: self._p2p_broken(peer, pending),
            max_age=P2P_MAX_ACK_AGE_S, hedge_s=P2P_HEDGE_S,
            on_hedge=lambda evs: self._p2p_hedge(peer, evs))
        peer.link.start()
        peer.state = "up"
        peer.reconn_n = 0
        ms = (time.perf_counter() - peer.t0) * 1000
        self.log_manager.log("SYSTEM", f"🔗 P2P link up with {peer.user} ({ms:.0f} ms to connect) — MIDI goes directly")
        try:
            pc = peer.pc
            loc = _p2p_sdp_candidates(pc.localDescription.sdp if pc and pc.localDescription else "")
            rem = _p2p_sdp_candidates(pc.remoteDescription.sdp if pc and pc.remoteDescription else "")
            sel = _p2p_selected_pair(pc) if pc else None
            self.log_manager.log("SYSTEM", f"🧭 P2P path with {peer.user}: selected = {sel or 'unknown'}")
            self.log_manager.log("SYSTEM", f"🧭 local candidates: {'; '.join(loc[:8]) or '-'}")
            self.log_manager.log("SYSTEM", f"🧭 remote candidates: {'; '.join(rem[:8]) or '-'}")
        except Exception as e:
            self.log_manager.log("SYSTEM", f"🧭 P2P path info unavailable: {e}")
        if peer.stats is not None:
            peer.stats.cancel()
        peer.stats = asyncio.ensure_future(self._p2p_stats_loop(peer, peer.link))

    def _p2p_hedge(self, peer, events):
        """Event χωρίς ack για P2P_HEDGE_S: στέλνεται ΚΑΙ μέσω server (dedup στον παραλήπτη)."""
        ws = self.main_app.ws
        if ws and not P2P_STRICT:
            for ev in events:
                asyncio.ensure_future(ws.send(json.dumps({**ev, "to": peer.user})))

    async def _p2p_stats_loop(self, peer, link):
        """Διαγνωστικά: στατιστικά του link στο log, και άμεσα όταν ένα event μένει χωρίς ack."""
        prev = link.snapshot()
        t_log = time.perf_counter()
        t_stall = t_log - 1.0                 # ώστε το πρώτο STALL να γραφτεί αμέσως
        try:
            while peer.link is link and not link.closed and not link.broken:
                await asyncio.sleep(0.1)
                now = time.perf_counter()
                snap = link.snapshot()
                stalled = snap["oldest_ms"] >= P2P_STALL_LOG_S * 1000
                periodic = now - t_log >= P2P_STATS_EVERY_S
                if not ((periodic and (snap["sent"] != prev["sent"] or snap["delivered"] != prev["delivered"]))
                        or (stalled and now - t_stall >= 0.5)):
                    if periodic:
                        t_log, prev = now, snap
                    continue
                d = lambda k: snap[k] - prev[k]
                fmt = lambda v: "-" if v is None else f"{v:.0f}"
                pc = peer.pc
                buf = getattr(peer.channel, "bufferedAmount", None)
                extra = (_p2p_sctp_info(pc) if pc else "") + (f" buf={buf}" if buf is not None else "")
                if snap.get("wbuf") is not None:
                    extra += f" wbuf={snap['wbuf']}"
                if snap.get("clock_rtt_ms") is not None:
                    extra += f" clk_rtt={snap['clock_rtt_ms']:.1f}ms clk_off={snap['clock_off_ms']:.2f}ms"
                self.log_manager.log(
                    "SYSTEM",
                    f"📊 P2P {peer.user}{' STALL' if stalled else ''}: sent+{d('sent')} retx+{d('retx')} "
                    f"hedged+{d('hedged')} rx+{d('delivered')} dup+{d('dups')} | unacked {snap['unacked']} "
                    f"oldest {snap['oldest_ms']:.0f} ms | srtt {fmt(snap['srtt_ms'])} ms | "
                    f"nothing received for {fmt(snap['since_rx_ms'])} ms, last ack {fmt(snap['since_ack_ms'])} ms ago"
                    f"{(' | ' + extra.strip()) if extra.strip() else ''}")
                if stalled:
                    t_stall = now
                else:
                    t_log, prev = now, snap
        except asyncio.CancelledError:
            pass

    def _p2p_clock_log(self, peer, rtt, offset):
        """Σε κάθε sync με έναν peer: ίδιες μετρικές και ίδια μορφή με το «Server sync» (latency = RTT/2)."""
        oneway_ms = rtt * 1000.0 / 2.0
        st = getattr(peer, "clock_stats", None)
        if st is None or st.get("link") is not peer.link:       # νέο link = νέα στατιστικά
            st = peer.clock_stats = {"link": peer.link, "n": 0, "sum": 0.0, "min": None, "max": None, "recent": []}
        st["n"] += 1
        st["sum"] += oneway_ms
        st["min"] = oneway_ms if st["min"] is None else min(st["min"], oneway_ms)
        st["max"] = oneway_ms if st["max"] is None else max(st["max"], oneway_ms)
        st["recent"].append(oneway_ms)
        del st["recent"][:-SYNC_RECENT]
        r = st["recent"]
        recent_label = "last 1 min" if len(r) == SYNC_RECENT else (f"last {len(r)} syncs" if len(r) > 1 else "last 1 sync")
        if hasattr(self, "ui"):
            self.log_manager.log("CLOCK",
                                 f"🕒 {peer.user} sync: latency={oneway_ms:.1f}ms | "
                                 f"overall: avg {st['sum'] / st['n']:.1f} / min {st['min']:.1f} / max {st['max']:.1f} ms | "
                                 f"{recent_label}: avg {sum(r) / len(r):.1f} / min {min(r):.1f} / max {max(r):.1f} ms | "
                                 f"offset={offset * 1000:.1f}ms")

    def _sender_ts_local(self, data, sender_ts_server):
        """Χρόνος αποστολής στο τοπικό ρολόι. Προτιμάται ο offset από το P2P link (ένα σφάλμα, η ίδια διαδρομή
        με τις νότες)· αλλιώς ο offset από τον server· αλλιώς άμεση αναπαραγωγή (δεν υπάρχει συγχρονισμός)."""
        tl, po = data.get("tl"), data.get("_peer_off")
        if tl is not None and po is not None:
            return tl - po, "p2p"
        if self.server_clock_offset == 0.0:
            return time.perf_counter(), "none"
        return sender_ts_server - self.server_clock_offset, "server"

    def _p2p_fast(self, peer, ev):
        """ΝΗΜΑ ΛΗΨΗΣ (tcp-rx): κάθε νέο event από TCP P2P περνά από εδώ αμέσως μόλις διαβαστεί από το socket, πριν το
        event loop του Qt. Προγραμματίζει τη νότα (play_time, buffer, adaptive) και τη δίνει στο PlayoutThread, ώστε ένα
        κόλλημα του κύριου νήματος να μη τη καθυστερεί. Επιστρέφει False αν δεν τη χειρίστηκε (τότε την παίρνει το
        κανονικό μονοπάτι). Το UI (log, πιάνο, recording) γίνεται πάντα στο κύριο νήμα, από το on_midi_message."""
        if self._left or not isinstance(ev, dict):
            return False
        user = ev.get("user")
        if user == self.main_app.username:
            return False
        mt = ev.get("type")
        if mt not in ("note_on", "note_off") and mt not in CHANNEL_MSG_FIELDS:
            return False
        link = peer.link
        if link is None:
            return False
        try:
            off = link.peer_offset
            rtt = link.peer_rtt
        except Exception:
            return False
        ev["_via"] = "p2p"
        if off is not None:
            ev["_peer_off"] = off
            if rtt is not None:
                ev["_peer_rtt"] = rtt
        ev["_from_network"] = True
        seq = ev.get("seq")
        if ev.get("tcp_midi") and seq is not None:
            dk = (user, ev.get("sid"), ev.get("stream"), seq)
            with self._sched_lock:
                if dk in self._dedup:
                    return False
                self._dedup.add(dk)
                self._dedup_q.append(dk)
                if len(self._dedup_q) > 8192:
                    self._dedup.discard(self._dedup_q.popleft())
        try:
            return bool(self._schedule_remote(ev))
        except Exception as e:
            print("⚠️ fast path error:", e)
            return False

    def _p2p_deliver(self, peer, ev):
        ev["_via"] = "p2p"
        # offset του ρολογιού του peer (peer − εγώ) από το ίδιο το link, ώστε το OWD να μη βασίζεται στον server
        off = peer.link.peer_offset if peer.link is not None else None
        if off is not None:
            ev["_peer_off"] = off
            rtt = peer.link.peer_rtt
            if rtt is not None:
                ev["_peer_rtt"] = rtt
        self.on_midi_message(json.dumps(ev))

    def _p2p_broken(self, peer, pending):
        """Το link δεν παίρνει ack: τα απλήρωτα events ξαναστέλνονται μέσω server και το ζευγάρι πάει σε relay."""
        peer.state = "failed"
        self._set_user_addr(peer.user, None)
        if P2P_STRICT:      # τα pending events πετιούνται: ένα note_off τους δεν θα φτάσει, άρα οι νότες του peer σταματούν
            self._playout.drop_user(peer.user)
            self._catchup.reset(peer.user)
            self._release_sounding(peer.user, reason="P2P link lost")
        info = peer.link.break_info if peer.link is not None and peer.link.break_info else {}
        fmt = lambda v: "-" if v is None else f"{v:.0f}"
        self.log_manager.log("SYSTEM", f"⚠️ P2P link with {peer.user} stopped answering — "
                                       + (f"waiting for P2P to come back ({len(pending)} pending events dropped)" if P2P_STRICT else f"using the server relay ({len(pending)} pending events resent)"))
        self.log_manager.log("SYSTEM", f"🔍 P2P break reason: oldest event {fmt(info.get('oldest_ms'))} ms without ack "
                                       f"(limit {P2P_MAX_ACK_AGE_S * 1000:.0f} ms), nothing received for "
                                       f"{fmt(info.get('since_rx_ms'))} ms, last ack {fmt(info.get('since_ack_ms'))} ms ago, "
                                       f"reason {info.get('reason', '-')}, retx {info.get('retx', '-')}, hedged {info.get('hedged', '-')}, "
                                       f"{_p2p_sctp_info(peer.pc) if peer.pc else ''}")
        ws = self.main_app.ws
        if ws and not P2P_STRICT:
            for ev in pending:
                asyncio.ensure_future(ws.send(json.dumps({**ev, "to": peer.user})))
        self._p2p_schedule_reconnect(peer)

    def _p2p_fail(self, peer, reason):
        if peer.state in ("failed", "closed"):
            return
        was_up = (peer.state == "up")
        if peer.state == "up" and peer.link is not None and not peer.link.broken:
            peer.link.close()
        peer.state = "failed"
        self._set_user_addr(peer.user, None)
        if P2P_STRICT and was_up:       # χάθηκε link που δούλευε: οι νότες του peer δεν θα πάρουν ποτέ το note_off τους
            self._playout.drop_user(peer.user)
            self._catchup.reset(peer.user)
            self._release_sounding(peer.user, reason="P2P link lost")
        self.log_manager.log("SYSTEM", f"↪️ P2P with {peer.user} not available ({reason}) — " + ("waiting for P2P (retrying)" if P2P_STRICT else "using the server relay"))
        self._p2p_drop_pc(peer)
        self._p2p_schedule_reconnect(peer)

    def _set_user_addr(self, user, addr):
        """Δείχνει δίπλα στο όνομα το ip:port του ενεργού link (addr=None: σβήνει την ένδειξη)."""
        if addr:
            self.user_addrs[user] = addr
        else:
            self.user_addrs.pop(user, None)
        row = self.user_ui_elements.get(user)
        if row is not None:
            row.ui.addrLabel.setText(f"({addr})" if addr else "")

    def p2p_close_peer(self, user, reason=""):
        peer = self.p2p_peers.pop(user, None)
        if not peer:
            return
        peer.state = "closed"
        self._set_user_addr(user, None)
        for t in (peer.reconn, peer.stats):
            if t is not None:
                t.cancel()
        self._p2p_drop_pc(peer, flush=False)
        if reason:
            self.log_manager.log("SYSTEM", f"🔌 P2P with {user} closed ({reason})")

    def p2p_close_all(self):
        for u in list(self.p2p_peers):
            self.p2p_close_peer(u)
        pu = getattr(self, "_tcp_puncher", None)
        if pu is not None:
            pu.close()
            self._tcp_puncher = None

    def _p2p_schedule_reconnect(self, peer):
        if not self.p2p_active() or peer.state == "closed":
            return
        if peer.reconn is not None and not peer.reconn.done():
            return
        peer.reconn = asyncio.ensure_future(self._p2p_reconnect_loop(peer))

    async def _p2p_reconnect_loop(self, peer):
        """Μετά από πτώση (ή αποτυχία σύνδεσης): νέο offer με αυξανόμενη αναμονή. Όσο δεν ανεβαίνει, ισχύει ο server."""
        try:
            while ((P2P_STRICT or peer.reconn_n < P2P_RECONNECT_MAX) and self.p2p_active()
                   and self.p2p_peers.get(peer.user) is peer and peer.state != "closed"):
                delay = P2P_RECONNECT_DELAYS_S[min(peer.reconn_n, len(P2P_RECONNECT_DELAYS_S) - 1)]
                peer.reconn_n += 1
                await asyncio.sleep(delay)
                if peer.state in ("up", "closed") or not self.p2p_active():
                    return
                if peer.state == "connecting":      # ο άλλος μας έστειλε offer στο μεταξύ
                    await asyncio.sleep(P2P_CONNECT_TIMEOUT_S + 1)
                    if peer.state == "up":
                        return
                    continue
                self.log_manager.log("SYSTEM", f"🔁 P2P with {peer.user}: reconnect attempt {peer.reconn_n}" + ("" if P2P_STRICT else f"/{P2P_RECONNECT_MAX}"))
                peer.state = "new"
                peer.attempt = 0
                peer.t0 = time.perf_counter()
                await self._p2p_start_offer(peer)
                await asyncio.sleep(P2P_CONNECT_TIMEOUT_S + 1)
                if peer.state == "up":
                    return
            if peer.state not in ("up", "closed"):
                self.log_manager.log("SYSTEM", f"⏹️ P2P with {peer.user}: giving up reconnecting — the server relay stays in use")
        except asyncio.CancelledError:
            pass

    async def _p2p_watchdog(self, peer):
        try:
            await asyncio.sleep(P2P_RETRY_AT_S)
            if peer.state == "connecting" and peer.initiator and peer.attempt < 2 and self.p2p_active():
                self.log_manager.log("SYSTEM", f"🔁 P2P with {peer.user}: no answer, sending the offer again")
                await self._p2p_start_offer(peer, watchdog=False)
            await asyncio.sleep(max(0.0, P2P_CONNECT_TIMEOUT_S - P2P_RETRY_AT_S))
            if peer.state == "connecting":
                self._p2p_fail(peer, "could not connect directly (NAT/firewall)")
        except asyncio.CancelledError:
            pass

    async def _p2p_start_offer(self, peer, watchdog=True):
        if not self.p2p_active() or peer.state not in ("new", "connecting") or not self.main_app.ws:
            return
        if P2P_TRANSPORT == "tcp":
            await self._p2p_tcp_start(peer, watchdog)
            return
        try:
            peer.state = "connecting"
            peer.attempt += 1
            pc = self._p2p_make_pc(peer)
            ch = pc.createDataChannel("midi", ordered=False, maxRetransmits=0)
            self._p2p_attach_channel(peer, ch)
            await pc.setLocalDescription(await pc.createOffer())
            await self.main_app.ws.send(json.dumps({
                "type": "offer", "room": self.room_name,
                "from": self.main_app.username, "to": peer.user,
                "sdp": pc.localDescription.sdp, "sdpType": pc.localDescription.type}))
            if watchdog:
                asyncio.ensure_future(self._p2p_watchdog(peer))
        except Exception as e:
            self._p2p_fail(peer, f"offer failed: {e}")

    async def p2p_on_signal(self, data):
        """offer / answer από κάποιον άλλον (μέσω server)."""
        if not self.p2p_active() or data.get("to") != self.main_app.username:
            return
        frm = data.get("from")
        if not frm or frm == self.main_app.username:
            return
        peer = self.p2p_peers.get(frm) or self._p2p_new_peer(frm)
        if data.get("type") == "candidate" and data.get("tcp"):
            if P2P_TRANSPORT == "tcp":
                await self._p2p_tcp_on_candidate(peer, data)
            return
        if P2P_TRANSPORT == "tcp":
            return                                  # offer/answer είναι WebRTC: αγνοούνται σε TCP mode
        try:
            if data["type"] == "offer":
                pc0 = peer.pc
                if (pc0 is not None and pc0.signalingState == "have-local-offer"
                        and self.main_app.username < frm):
                    return                          # και οι δύο στείλαμε offer ταυτόχρονα: κερδίζει το μικρότερο όνομα
                peer.state = "connecting"
                pc = self._p2p_make_pc(peer)
                await pc.setRemoteDescription(RTCSessionDescription(sdp=data["sdp"], type=data.get("sdpType", "offer")))
                await pc.setLocalDescription(await pc.createAnswer())
                await self.main_app.ws.send(json.dumps({
                    "type": "answer", "room": self.room_name,
                    "from": self.main_app.username, "to": frm,
                    "sdp": pc.localDescription.sdp, "sdpType": pc.localDescription.type}))
                asyncio.ensure_future(self._p2p_watchdog(peer))
            elif data["type"] == "answer":
                pc = peer.pc
                if pc is not None and pc.signalingState == "have-local-offer":
                    await pc.setRemoteDescription(RTCSessionDescription(sdp=data["sdp"], type=data.get("sdpType", "answer")))
        except Exception as e:
            self._p2p_fail(peer, f"signaling failed: {e}")

    # ---------------- P2P πάνω από TCP (hole punching, tcp_punch.py) ----------------
    def _p2p_tcp_candidate_msg(self, peer, reply=False):
        mp = self.main_app
        pub = getattr(mp, "tcp_public_ep", None)
        lport = getattr(mp, "tcp_local_port", None)
        if not pub or not lport:
            return None
        return {"type": "candidate", "tcp": True, "room": self.room_name,
                "from": mp.username, "to": peer.user, "att": peer.attempt, "reply": bool(reply),
                "pub": [pub[0], pub[1]], "priv": [getattr(mp, "tcp_local_ip", ""), lport]}

    async def _p2p_tcp_start(self, peer, watchdog=True):
        """Ο initiator στέλνει το TCP candidate του (δημόσιο IP:port όπως το είδε ο server + τοπικό IP:port)."""
        if peer.attempt == 0:
            self._p2p_drop_pc(peer)               # νέα προσπάθεια: καθάρισε ό,τι έμεινε από την προηγούμενη
        peer.state = "connecting"
        peer.attempt += 1
        for _ in range(20):                       # το your_endpoint έρχεται αμέσως μετά τη σύνδεση με τον server
            if getattr(self.main_app, "tcp_public_ep", None):
                break
            await asyncio.sleep(0.1)
        msg = self._p2p_tcp_candidate_msg(peer)
        if msg is None:
            self._p2p_fail(peer, "the server did not report the TCP endpoint — update the server")
            return
        try:
            await self.main_app.ws.send(json.dumps(msg))
        except Exception as e:
            self._p2p_fail(peer, f"signaling failed: {e}")
            return
        if watchdog:
            asyncio.ensure_future(self._p2p_watchdog(peer))

    async def _p2p_tcp_on_candidate(self, peer, data):
        if peer.state in ("up", "closed"):
            return
        first = peer.state != "connecting"
        if first:
            self._p2p_drop_pc(peer)
            peer.state = "connecting"
            peer.t0 = time.perf_counter()
            peer.attempt = 0
        peer.remote_tcp = data
        if not data.get("reply"):                 # απάντηση με το δικό μου candidate (και ξεκινά και ο άλλος το punching)
            msg = self._p2p_tcp_candidate_msg(peer, reply=True)
            if msg is None:
                self._p2p_fail(peer, "the server did not report the TCP endpoint — update the server")
                return
            try:
                await self.main_app.ws.send(json.dumps(msg))
            except Exception as e:
                self._p2p_fail(peer, f"signaling failed: {e}")
                return
            if first:
                asyncio.ensure_future(self._p2p_watchdog(peer))
        self._p2p_tcp_punch(peer)

    def _p2p_tcp_get_puncher(self):
        mp = self.main_app
        lport = getattr(mp, "tcp_local_port", None)
        pu = getattr(self, "_tcp_puncher", None)
        if pu is not None and pu.local_port != lport:
            pu.close()
            pu = None
        if pu is None and lport:
            pu = tcp_punch.TcpPuncher(
                lport, asyncio.get_event_loop(),
                lambda sock, addr: asyncio.ensure_future(self._p2p_tcp_adopt(None, sock, True)),
                log=lambda m: self.log_manager.log("SYSTEM", m))
        self._tcp_puncher = pu
        return pu

    def _p2p_tcp_punch(self, peer):
        rt = peer.remote_tcp
        if not rt or peer.punch_started:
            return
        pu = self._p2p_tcp_get_puncher()
        if pu is None:
            self._p2p_fail(peer, "no local TCP port to punch from")
            return
        mp = self.main_app
        pub, priv = tuple(rt["pub"]), tuple(rt["priv"])
        my_pub = getattr(mp, "tcp_public_ep", None)
        targets = [pub]
        if my_pub and my_pub[0] == pub[0] and priv[0] and tuple(priv) != pub:   # ίδιο δημόσιο IP => ίδιο LAN: πρώτα η τοπική διεύθυνση
            targets = [tuple(priv), pub]
        peer.punch_started = True
        peer.punch_stop = threading.Event()
        user = peer.user
        self.log_manager.log("SYSTEM", f"🕳️ TCP punch with {user}: local port {pu.local_port} -> "
                                       f"{', '.join(f'{ip}:{pt}' for ip, pt in targets)}")
        pu.connect(targets,
                   lambda sock, tgt, user=user: asyncio.ensure_future(self._p2p_tcp_adopt(user, sock, False)),
                   peer.punch_stop, P2P_CONNECT_TIMEOUT_S)

    async def _p2p_tcp_adopt(self, expected_user, sock, inbound):
        """Μια TCP σύνδεση στήθηκε (εισερχόμενη ή εξερχόμενη): hello, έλεγχος ταυτότητας, tie-break, link."""
        me = self.main_app.username
        try:
            reader, writer = await tcp_punch.open_streams(sock, threaded=SOCKET_RX_THREAD)
            hello = await tcp_punch.handshake(reader, writer, me, self.p2p_sid)
        except Exception:
            hello = None
            writer = None
        if not hello:
            try:
                sock.close()
            except OSError:
                pass
            return
        user = hello[0]
        peer = self.p2p_peers.get(user)
        if (expected_user and user != expected_user) or peer is None or self._left or peer.state == "closed":
            writer.close()
            return
        initiator = user if inbound else me
        if peer.link is not None and not peer.link.broken:
            if peer.state == "up" and tcp_punch.prefer_new(me, user, peer.link_initiator, initiator):
                pend = peer.link.pending_events()       # αντικατάσταση της παλιάς σύνδεσης (και οι δύο διαλέγουν την ίδια)
                peer.link.close()
                peer.link = None
                if pend and self.main_app.ws and not P2P_STRICT:
                    for ev in pend:
                        asyncio.ensure_future(self.main_app.ws.send(json.dumps({**ev, "to": user})))
            else:
                writer.close()
                return
        if peer.punch_stop is not None:
            peer.punch_stop.set()
        peer.link_initiator = initiator
        self._p2p_up_tcp(peer, reader, writer, inbound, sock)

    def _p2p_up_tcp(self, peer, reader, writer, inbound, sock):
        link = tcp_punch.TcpLink(reader, writer,
                                 deliver=lambda ev: self._p2p_deliver(peer, ev),
                                 on_broken=lambda pending: self._p2p_broken(peer, pending),
                                 max_age=P2P_MAX_ACK_AGE_S,
                                 on_clock=lambda rtt, off: self._p2p_clock_log(peer, rtt, off),
                                 fast_deliver=lambda ev: self._p2p_fast(peer, ev))
        peer.link = link
        link.start()
        peer.state = "up"
        peer.reconn_n = 0
        ms = (time.perf_counter() - peer.t0) * 1000
        try:
            la, ra = sock.getsockname(), sock.getpeername()
            path = f"{la[0]}:{la[1]} <-> {ra[0]}:{ra[1]} ({'inbound' if inbound else 'outbound'})"
            self._set_user_addr(peer.user, f"{ra[0]}:{ra[1]}")
            self._set_user_addr(self.main_app.username, f"{la[0]}:{la[1]}")
        except OSError:
            path = "unknown"
        self.log_manager.log("SYSTEM", f"🔗 P2P (TCP) link up with {peer.user} ({ms:.0f} ms to connect) — MIDI goes directly")
        self.log_manager.log("SYSTEM", f"🧭 TCP path with {peer.user}: {path}")
        if peer.stats is not None:
            peer.stats.cancel()
        peer.stats = asyncio.ensure_future(self._p2p_stats_loop(peer, link))

    @spanned("dispatch_event")
    def dispatch_midi_event(self, ev):
        """Στέλνει ένα MIDI event: απευθείας (P2P) σε όσους έχουν ενεργό link, μέσω server στους υπόλοιπους."""
        me = self.main_app.username
        ev.setdefault("sid", self.p2p_sid)
        if "timestamp" in ev:                           # ρολόι αποστολέα (perf_counter) για P2P συγχρονισμό
            ev.setdefault("tl", ev["timestamp"] - self.server_clock_offset)
        users = self.connected_users or []
        up = []
        if self.p2p_active():
            for u, p in list(self.p2p_peers.items()):          # snapshot: καλείται και από το νήμα αποστολής
                if p.state == "up" and p.link is not None and not p.link.broken and (not users or u in users):
                    p.link.send(ev)
                    up.append(u)
        if P2P_STRICT and self.p2p_active():
            return                  # αυστηρό P2P: όσοι δεν έχουν ενεργό link δεν παίρνουν το event (δεν πέφτουμε στον server)
        rest = [u for u in users if u != me and u not in up]
        if (not users or rest) and self.main_app.ws:
            payload = ev if not up else {**ev, "exclude": up}
            self._ws_send_threadsafe(payload)

    def _ws_send_threadsafe(self, payload):
        """Στέλνει στον server μέσω WebSocket από οποιοδήποτε νήμα (το websocket ανήκει στο event loop)."""
        ws = self.main_app.ws
        if not ws:
            return
        text = json.dumps(payload)
        if threading.get_ident() == self._loop_tid or self._loop is None:
            asyncio.ensure_future(ws.send(text))
        else:
            self._loop.call_soon_threadsafe(lambda: asyncio.ensure_future(ws.send(text)))

    def send_to_room(self, payload: dict):
        """Στέλνει message σε όλους στο δωμάτιο μέσω WebSocket (TCP)."""
        if not self.main_app.ws:
            return
        msg = {**payload, "room": self.room_name, "tcp_relay": True}
        try:
            asyncio.get_event_loop().create_task(
                self.main_app.ws.send(json.dumps(msg))
            )
        except Exception as e:
            self.log_manager.log("ERROR", f"⚠️ send_to_room failed: {e}")
    def open_midi_input_with_retry(self, dev_name, retries=1, delay_ms=0):
        """Μία μόνο προσπάθεια, ΧΩΡΙΣ sleep (δεν μπλοκάρει Qt/asyncio). Τα retries γίνονται από try_reopen_device."""
        from mido import open_input

        real_name = resolve_input(dev_name)
        if not real_name:
            print(f"⚠️ {dev_name} not visible yet")
            return None
        try:
            print(f"🎹 Opening MIDI input {real_name}")
            return acquire_input(real_name)
        except Exception as e:
            print(f"⚠️ Failed opening {dev_name} ({real_name}): {e}")
            return None


    def _peer_device_name(self, dev_name):
        """Όνομα συσκευής όπως το βλέπουν οι άλλοι (για loopback του χρήστη με την πλευρά, π.χ. 'Jam Pad (B)')."""
        return display_name(dev_name)

    @spanned("streams_announce")
    def send_streams_announce(self):
        if not self.main_app.ws:
            return
        streams = []

        if getattr(self, "stream_devices", None):
            for stream_id, dev_name in self.stream_devices.items():
                streams.append({"stream": stream_id, "device": self._peer_device_name(dev_name)})
        else:
            selected_inputs = getattr(self.main_app, "selected_inputs", []) or []
            for idx, dev_name in enumerate(selected_inputs, start=1):
                stream_id = self.main_app.make_stream_id(dev_name, idx)
                streams.append({"stream": stream_id, "device": self._peer_device_name(dev_name)})

        self.send_to_room({
            "type": "streams_announce",
            "user": self.main_app.username,
            "streams": streams
        })
        self.log_manager.log("SYSTEM", "📣 Sent streams_announce via TCP")

    def bump_velocity_bar(self, username: str, velocity: int):
        """Peak-hold + ομαλή πτώση. Ανεβαίνει αμέσως στην υψηλότερη velocity που ήρθε και πέφτει
        σταδιακά, ώστε γρήγορες νότες/συγχορδίες να φαίνονται (πριν, κάθε μήνυμα αντικαθιστούσε το
        προηγούμενο και πολλά δεν προλάβαιναν να ζωγραφιστούν)."""
        bar = self.user_velocity_bars.get(username)
        if not bar:
            return
        v = int(velocity or 0)
        if v <= 0:
            return          # το note_off / velocity 0 δεν ρίχνει τη μπάρα (αφήνουμε τη φυσική πτώση)

        if not hasattr(self, "_vel_levels"):
            self._vel_levels = {}
        level = max(self._vel_levels.get(username, 0.0), float(v))
        self._vel_levels[username] = level      # η μπάρα ζωγραφίζεται από το timer (≈33 Hz), όχι ανά νότα

        t = getattr(self, "_vel_decay_timer", None)
        if t is None:
            t = QtCore.QTimer(self)
            t.timeout.connect(self._decay_velocity_bars)
            self._vel_decay_timer = t
        if not t.isActive():
            t.start(30)

    def _decay_velocity_bars(self):
        levels = getattr(self, "_vel_levels", {})
        alive = False
        for user in list(levels.keys()):
            bar = self.user_velocity_bars.get(user)
            cur = levels[user]
            if bar:
                bar.setValue(int(cur))          # πρώτα εμφανίζεται η τρέχουσα τιμή, μετά πέφτει
            new = cur * 0.82 - 0.5
            if new <= 0 or not bar:
                levels.pop(user, None)
                if bar:
                    bar.setValue(0)
                continue
            levels[user] = new
            alive = True
        if not alive:
            self._vel_decay_timer.stop()

    def preferred_remote_port(self, user: str, stream: str) -> str | None:
        meta = getattr(self.main_app, "stream_meta", {}).get((user, stream), {})
        room = meta.get("room", self.room_name)
        device = meta.get("device", "UnknownDevice")

        pool = getattr(self.main_app, "remote_port_pool", [])
        if not pool:
            return None

        key_str = f"{room}|{user}|{device}|{stream}"
        idx = abs(hash(key_str)) % len(pool)
        return pool[idx]

    def open_port_manager(self):
        dlg = MidiPortManager(self.main_app)
        self.main_app.port_manager_dialog = dlg
        dlg.exec_()
        self.main_app.port_manager_dialog = None

    @spanned("hotplug_scan")
    def scan_new_midi_inputs(self):
        import mido
        from mido import open_input

        if self._left:
            return

        selected_inputs = list(getattr(self.main_app, "selected_inputs", []) or [])
        if not selected_inputs:
            return  # ✅ don't auto-open devices unless user selected them in settings

        # Σύγκριση με base_name (χωρίς το index του WinMM που αλλάζει)
        opened_bases = {base_name(n) for n in self.stream_devices.values() if n}
        failed = getattr(self, "failed_inputs", set())

        new_devices = [
            d for d in selected_inputs
            if base_name(d) not in opened_bases
            and d.lower() not in failed
            and resolve_input(d)          # μόνο όσες φαίνονται τώρα στο σύστημα
        ]

        if not new_devices:
            return

        for dev_name in new_devices:
            try:
                def make_stream_id(dev_name: str, idx: int) -> str:
                    base = "".join(c if c.isalnum() else "_" for c in (display_name(dev_name) or "device")).strip("_")
                    base = "_".join(base.split("_"))
                    base = base[:24] if base else f"dev{idx}"
                    return f"{base}_{idx}"

                stream_id = make_stream_id(dev_name, len(self.midi_inputs) + 1)

                inport = self.open_midi_input_with_retry(dev_name, retries=1, delay_ms=100)
                if not inport:
                    print(f"⚠️ Hotplug: {dev_name} is not available yet, will retry")
                    continue  # ΔΕΝ βάζουμε στο failed_inputs — ο επόμενος κύκλος θα ξαναδοκιμάσει
                self.midi_inputs.append((stream_id, inport))
                self.stream_devices[stream_id] = dev_name
                print(f"➕ Hotplug: opened {stream_id} = {dev_name}")

                # ειδοποίηση επανασύνδεσης στο UI log
                self.log_manager.log("DEVICE", f"✅ MIDI device reconnected: {dev_name} — ready to use")
                # ενημέρωσε τον πίνακα αν είναι ανοιχτός
                if getattr(self.main_app, "port_manager_dialog", None):
                    self.main_app.port_manager_dialog.refresh_table()

                # announce updated stream list to peers
                self.send_streams_announce()

            except Exception as e:
                print(f"⚠️ Hotplug: failed to open {dev_name}: {e}")

    def try_reopen_device(self, dev_name: str, attempt: int = 1):
        """
        Ασύγχρονη επαναφορά συσκευής — δεν μπλοκάρει το Qt thread.
        Χρησιμοποιεί singleShot για να επαναλαμβάνεται χωρίς blocking.
        """
        MAX_ATTEMPTS = 20  # δοκίμασε έως 20 φορές (60 δευτερόλεπτα συνολικά)

        # αν έχουμε φύγει από το δωμάτιο, μην ξανανοίξεις τίποτα
        if self._left:
            return

        # αν έχει ήδη ξανανοιχτεί, σταμάτα (σύγκριση χωρίς το index του WinMM)
        already_open = any(
            base_name(self.stream_devices.get(sid, "")) == base_name(dev_name)
            for sid, _ in self.midi_inputs
        )
        if already_open:
            return

        # αν δεν είναι επιλεγμένη, σταμάτα
        selected = set(getattr(self.main_app, "selected_inputs", []) or [])
        if dev_name not in selected:
            return

        if attempt > MAX_ATTEMPTS:
            self.log_manager.log("DEVICE", f"❌ Could not reconnect {dev_name} after {MAX_ATTEMPTS} attempts.")
            print(f"❌ Giving up on {dev_name}")
            return

        # Force WinMM να ξαναδεί τις συσκευές
        force_winmm_refresh()

        # exact match, αλλιώς match με base_name (το index στο τέλος αλλάζει)
        real_name = resolve_input(dev_name)

        if not real_name:
            # δεν φαίνεται ακόμα — ξαναδοκίμασε σε 3 δευτερόλεπτα
            print(f"⏳ [{attempt}/{MAX_ATTEMPTS}] {dev_name} not visible yet, retrying...")
            QtCore.QTimer.singleShot(
                3000, lambda: self.try_reopen_device(dev_name, attempt + 1)
            )
            return

        # φαίνεται — προσπάθησε να την ανοίξεις
        try:
            from mido import open_input
            inport = acquire_input(real_name)

            stream_id = self.main_app.make_stream_id(dev_name, len(self.midi_inputs) + 1)
            self.midi_inputs.append((stream_id, inport))
            self.stream_devices[stream_id] = dev_name
            self.failed_inputs.discard(dev_name.lower())

            self.log_manager.log("DEVICE", f"✅ MIDI device reconnected: {dev_name} — ready to use")
            print(f"✅ Reopened {dev_name} as {stream_id}")

            if getattr(self.main_app, "port_manager_dialog", None):
                self.main_app.port_manager_dialog.refresh_table()

            self.send_streams_announce()

        except Exception as e:
            # η συσκευή φαίνεται αλλά δεν ανοίγει ακόμα — ξαναδοκίμασε
            print(f"⏳ [{attempt}/{MAX_ATTEMPTS}] {dev_name} visible but not openable yet: {e}")
            QtCore.QTimer.singleShot(
                3000, lambda: self.try_reopen_device(dev_name, attempt + 1)
            )

    async def send_ping(self):
        """Συγχρονισμός με το ρολόι του server (server = master clock)."""
        if not self.main_app.ws:
            return
        try:
            # στέλνει απευθείας στον server (όχι relay), με τον τοπικό χρόνο t0
            await self.main_app.ws.send(json.dumps({
                "type": "clock_sync",
                "t0": time.perf_counter(),
            }))
        except Exception as e:
            print("⚠️ Failed to send clock_sync:", e)

    @spanned("clock_sync")
    def handle_clock_sync(self, data):
        """Υπολογίζει το offset από το ρολόι του server (NTP-style)."""
        t2 = time.perf_counter()
        t0 = data.get("t0")
        server_time = data.get("server_time")
        if t0 is None or server_time is None:
            return

        rtt = t2 - t0
        # εκτίμηση: όταν ο server κατέγραψε server_time, ο τοπικός μας χρόνος ήταν t0 + rtt/2
        estimated_local_at_server = t0 + rtt / 2.0
        offset = server_time - estimated_local_at_server

        # Offset από το δείγμα με το ΜΙΚΡΟΤΕΡΟ RTT των τελευταίων SYNC_WINDOW μετρήσεων:
        # μικρότερο RTT = μικρότερη ασυμμετρία διαδρομής = ακριβέστερη εκτίμηση ρολογιού.
        samples = getattr(self, "_sync_samples", [])
        samples.append((rtt, offset))
        self._sync_samples = samples[-SYNC_WINDOW:]
        self.server_clock_offset = min(self._sync_samples, key=lambda x: x[0])[1]
        offset = self.server_clock_offset      # για το log παρακάτω


        # jitter tracking
        rtt_ms = rtt * 1000
        self.server_rtt_samples.append(rtt_ms)
        self.server_rtt_samples = self.server_rtt_samples[-20:]
        if len(self.server_rtt_samples) > 2:
            jitter_ms = statistics.stdev(self.server_rtt_samples)
            self.peer_jitter["_server"] = jitter_ms / 1000.0
        else:
            jitter_ms = 0.0

        oneway_ms = rtt_ms / 2.0
        a = self.server_lat_all
        a["n"] += 1
        a["sum"] += oneway_ms
        a["min"] = oneway_ms if a["min"] is None else min(a["min"], oneway_ms)
        a["max"] = oneway_ms if a["max"] is None else max(a["max"], oneway_ms)
        self.server_lat_recent.append(oneway_ms)
        r = self.server_lat_recent
        recent_label = "last 1 min" if len(r) == SYNC_RECENT else (f"last {len(r)} syncs" if len(r) > 1 else "last 1 sync")
        # ενημέρωσε το UI (δείχνει latency προς server)
        if hasattr(self, "ui"):
            self.log_manager.log("CLOCK",
                                 f"🕒 Server sync: latency={oneway_ms:.1f}ms | "
                                 f"overall: avg {a['sum'] / a['n']:.1f} / min {a['min']:.1f} / max {a['max']:.1f} ms | "
                                 f"{recent_label}: avg {sum(r) / len(r):.1f} / min {min(r):.1f} / max {max(r):.1f} ms | "
                                 f"offset={offset * 1000:.1f}ms"
                                 )
    @spanned("pong")
    def handle_pong(self, data):
        return

    def on_datachannel(self, channel):
        return
        self.channel = channel
        print(f"📥 DataChannel received by {self.main_app.username}")

        @channel.on("open")
        def on_open():
            print("✅ DataChannel opened (receiver)")
            self.send_streams_announce()

        channel.on("message", self.on_midi_message)

        # ✅ IMPORTANT: sometimes channel is already open before handlers attach
        if getattr(channel, "readyState", None) == "open":
            print("✅ DataChannel already open (receiver) — announcing streams now")
            self.send_streams_announce()
        else:
            # also send once after a tiny delay as a safety net
            QtCore.QTimer.singleShot(200, self.send_streams_announce)

    def closeEvent(self, event):
        """Το Χ του παραθύρου του δωματίου = Leave Room. Χωρίς αυτό το παράθυρο έκλεινε αλλά το δωμάτιο
        έμενε ενεργό (timers, websocket, ports) και η εφαρμογή συνέχιζε να τρέχει χωρίς παράθυρο."""
        if not self._left:
            try:
                self.leave_room()        # κάνει cleanup και ξαναδείχνει το κύριο παράθυρο
            except Exception as e:
                print(f"⚠️ leave_room from closeEvent failed: {e}")
                try:
                    self.main_app.show()
                except Exception:
                    pass
        event.accept()

    def _auto_start_room_log(self):
        """Προεπιλογή: το log του δωματίου αποθηκεύεται ως .log στον φάκελο όπου τρέχει η εφαρμογή.
        Απενεργοποιείται από Log Settings -> Stop Saving."""
        import os, re as _re
        try:
            safe = lambda x: _re.sub(r"[^A-Za-z0-9_-]+", "_", str(x))
            fname = f"midirooms_log_{safe(self.main_app.username)}_{safe(self.room_name)}_{_dt.now().strftime('%Y%m%d_%H%M%S')}.log"
            self.log_manager.start_file(os.path.join(os.getcwd(), fname))
        except Exception as e:
            print(f"⚠️ Could not auto-start room log: {e}")

    def leave_room(self):
        if self._left:
            return          # ήδη έχουμε φύγει (π.χ. kicked + leave)
        self._left = True
        try:
            self.exp.stop()            # κλείσιμο των experiment CSV
        except Exception:
            pass
        try:
            self.log_manager.stop_file()   # κλείσιμο του log του δωματίου
        except Exception:
            pass
        if hasattr(self, "piano"):
            self.piano.clear_all()

        # σταμάτα ΟΛΑ τα timers πρώτα (προηγουμένως έμεναν ενεργά το
        # remote_playback_timer και το metronome_timer)
        for _t in ("timer", "ping_timer", "hotplug_timer", "announce_timer",
                   "remote_playback_timer", "metronome_timer"):
            try:
                getattr(self, _t).stop()
            except Exception:
                pass
        try:
            self._sender_stop = True
            _input_wake.set()
            self._playout.stop()
            self._catchup.reset()
            self._release_sounding(reason="leave")      # όσες νότες άλλων ηχούν ακόμα στα virtual ports
        except Exception:
            pass

        if self.main_app.ws:
            asyncio.get_event_loop().create_task(
                self.main_app.ws.send(json.dumps({
                    "type": "leave",
                    "room": self.room_name,
                    "user": self.main_app.username
                }))
            )

        self.p2p_close_all()

        # κλείσε channel και pc πριν τα μηδενίσεις
        try:
            if self.channel:
                self.channel.close()
        except Exception:
            pass
        try:
            if self.pc:
                asyncio.ensure_future(self.pc.close())
        except Exception:
            pass

        self.pc = None
        self.channel = None
        self.offer_sent = False
        # Stop timers first
        try:
            self.timer.stop()
            self.ping_timer.stop()
        except Exception:
            pass
        try:
            self.hotplug_timer.stop()
        except Exception:
            pass
        try:
            self.announce_timer.stop()
        except Exception:
            pass
        # Τα virtual ports ΔΕΝ κλείνουν στο Leave: ανήκουν στο pool της εφαρμογής και
        # μένουν ανοιχτά μέχρι να κλείσει η εφαρμογή (routing_config.clear() παρακάτω
        # Close all MIDI inputs — πρώτα αποσύνδεσέ τα από τη λίστα, μετά κλείσε
        _ports = list(self.midi_inputs)
        self.midi_inputs = []
        self.stream_devices = {}
        # κλείσιμο με μικρή καθυστέρηση (300ms): δίνει χρόνο στον driver να επιστρέψει τα buffers
        # και αποφεύγει το σφάλμα midiInUnprepareHeader όταν ο player στέλνει ακόμα δεδομένα
        # Τα MIDI inputs ΔΕΝ κλείνουν στο Leave (το close() στο WinMM/WMS αποτυγχάνει με
        # midiInUnprepareHeader). Μένουν ανοιχτά "parked" και ξαναχρησιμοποιούνται στο επόμενο join.
        if PARK_INPUTS_ON_LEAVE:
            for _sid, _p in _ports:
                print(f"🅿️ Parking MIDI input {_sid} (kept open)")
                park_input(_p)
        else:
            def _close_all(ports=_ports):
                for _sid, _p in ports:
                    print(f"🔌 Closing MIDI input {_sid}")
                    ok = safe_close_port(_p, _sid)
                    print(f"   → close {'OK' if ok else 'FAILED'} for {_sid}")
            QtCore.QTimer.singleShot(300, _close_all)
        # κλείσε τα ports όλων των απομακρυσμένων streams πριν καθαριστεί το routing
        try:
            for key in list(self.main_app.routing_config):
                self._drop_remote_stream(key)
        except Exception as e:
            print("⚠️ closing remote ports on leave failed:", e)
        try:
            self.main_app.routing_config.clear()
            self.main_app.locked_routes.clear()
            self.main_app.seen_streams.clear()
            self.main_app.stream_meta.clear()
            self.main_app.stream_pretty.clear()
            self.main_app.stream_portname.clear()
            self.main_app.room_leader = None
        except Exception:
            pass
        self.main_app.show()
        # (το metronome port μένει ανοιχτό: ανήκει στην εφαρμογή, όχι στο δωμάτιο)
        try:
            for out in getattr(self, "local_output_cache", {}).values():
                try:
                    out.close()
                except Exception:
                    pass
            self.local_output_cache.clear()
        except Exception:
            pass
        # το main_app να μην κρατά αναφορά στο κλειστό παράθυρο
        # (αλλιώς το listen_for_rooms συνεχίζει να του δίνει μηνύματα)
        if getattr(self.main_app, "room_window", None) is self:
            self.main_app.room_window = None
        self.close()

    async def start_webrtc(self):
        # Το όνομα διατηρείται για συμβατότητα — πλέον στέλνει μόνο το join.
        # Όλη η επικοινωνία γίνεται μέσω WebSocket (TCP), όχι WebRTC.
        if not self.main_app.ws:
            print("No signaling connection")
            return

        await self.main_app.ws.send(json.dumps({
            "type": "join",
            "room": self.room_name,
            "user": self.main_app.username
        }))
        print(f"🟢 {self.main_app.username} joined room '{self.room_name}' (TCP mode)")

    @spanned("poll_local_midi")
    def _midi_send_loop(self):
        """ΝΗΜΑ ΑΠΟΣΤΟΛΗΣ: ξυπνά αμέσως όταν ο rtmidi δώσει μήνυμα (_input_wake), παίρνει τις νότες από τα ports, χτίζει τα
        events και τα στέλνει, χωρίς να περιμένει το κύριο νήμα (Qt). Το UI (log, πιάνο, μπάρα) και η αποσύνδεση
        συσκευής περνούν στο κύριο νήμα μέσω self._ui_events."""
        _win_timer_begin()
        _win_boost_thread(1)
        while not self._sender_stop:
            _input_wake.wait(0.05)          # το timeout είναι δίχτυ ασφαλείας (π.χ. port χωρίς stamper)
            _input_wake.clear()
            if self._sender_stop:
                return
            try:
                self._send_pending_midi()
            except Exception as e:
                print(f"⚠️ midi sender error: {e}")

    def _send_pending_midi(self):
        if not self.midi_inputs:
            return
        batch = []          # (stream_id, cb_ts, input_ts, msg)
        for stream_id, inport in list(self.midi_inputs):
            try:
                pending = drain_input(inport)
                input_ts = time.perf_counter()
            except Exception as e:
                if id(inport) not in self._disc_posted:        # μία φορά ανά port, μέχρι να το χειριστεί το κύριο νήμα
                    self._disc_posted.add(id(inport))
                    self._ui_events.append(("disconnect", stream_id, inport, e))
                continue
            for cb_ts, msg in pending:
                batch.append((stream_id, cb_ts, input_ts, msg))
        if not batch:
            return
        me = self.main_app.username
        for stream_id, cb_ts, input_ts, msg in batch:           # πρώτα η αποστολή
            self._send_local_midi(me, stream_id, cb_ts, input_ts, msg)
        for stream_id, cb_ts, input_ts, msg in batch:           # μετά, στο κύριο νήμα, ό,τι είναι τοπικό
            self._ui_events.append(("feedback", stream_id, msg))

    def poll_midi_input(self):
        """ΚΥΡΙΟ ΝΗΜΑ (QTimer): παίρνει από το νήμα αποστολής ό,τι αφορά το UI: απεικόνιση των νοτών και αποσύνδεση συσκευής."""
        q = self._ui_events
        n = 0
        me = self.main_app.username
        while q and n < 200:
            item = q.popleft()
            n += 1
            if item[0] == "feedback":
                with STALL_WD.span("mi_feedback"):
                    self._local_midi_feedback(me, item[1], item[2])
            elif item[0] == "disconnect":
                self._handle_input_disconnect(item[1], item[2], item[3])

    def _handle_input_disconnect(self, stream_id, inport, e):
        print(f"⚠️ MIDI input disconnected: {stream_id}: {e}")
        self._release_held_local(stream_id)         # νότες που κρατούσε η συσκευή: note_off στους άλλους

        safe_close_port(inport, stream_id)

        lost_dev = self.stream_devices.get(stream_id)

        self.midi_inputs = [
            (sid, port) for sid, port in self.midi_inputs if sid != stream_id
        ]

        self.stream_devices.pop(stream_id, None)

        # αφαίρεσε από failed_inputs ώστε το hotplug να μπορεί να την ξανανοίξει
        if lost_dev:
            self.failed_inputs.discard(lost_dev.lower())
            print(f"🔌 Device disconnected: {lost_dev} — waiting for it to reconnect")
            self.log_manager.log("DEVICE",f"⚠️ MIDI device disconnected: {lost_dev} — waiting for reconnect...")
            if getattr(self.main_app, "port_manager_dialog", None):
                self.main_app.port_manager_dialog.refresh_table()
            # ξεκίνα αυτόματη ασύγχρονη επαναφορά
            QtCore.QTimer.singleShot(
                3000, lambda d=lost_dev: self.try_reopen_device(d)
            )

        self._disc_posted.discard(id(inport))

    def _send_local_midi(self, me, stream_id, cb_ts, input_ts, msg):
        """Στέλνει μια τοπική νότα/μήνυμα καναλιού στους άλλους. Καμία δουλειά GUI εδώ."""
        if msg.type in ("note_on", "note_off"):
            if getattr(msg, "_from_network", False):
                return              # δεν ξαναστέλνουμε ό,τι ήρθε από το δίκτυο
            note = getattr(msg, "note", None)
            velocity = getattr(msg, "velocity", None)
            channel = getattr(msg, "channel", 0)
            is_off = (msg.type == "note_off") or (velocity == 0)
            hkey = (stream_id, channel, note)
            with self._send_lock:
                if self.local_mute:
                    # muted: οι νέες νότες κόβονται, αλλά το note_off μιας νότας που ήδη στάλθηκε περνά,
                    # αλλιώς ο άλλος θα την άκουγε για πάντα
                    if not (is_off and hkey in self._held_local):
                        return
                if is_off:
                    self._held_local.discard(hkey)
                else:
                    self._held_local.add(hkey)
            if not self.main_app.ws:
                print("⏳ WebSocket not connected, skipping send")
                return
            with self._send_lock:
                self.midi_seq += 1
                seq = self.midi_seq
            t_build = time.perf_counter()
            stamp = cb_ts if (PLAYBACK_FROM_PRESS_TS and cb_ts is not None) else t_build
            midi_event = {
                "user": me,
                "stream": stream_id,
                "seq": seq,
                "timestamp": stamp + self.server_clock_offset,
                "input_ts": input_ts,
                "note": note,
                "velocity": velocity,
                "type": msg.type,
                "channel": channel,  # 0..15
                "room": self.room_name,
                "tcp_midi": True,  # flag για τον server να το κάνει relay
            }
            self.dispatch_midi_event(midi_event)
            self.exp.log_sent(seq, stream_id, msg.type, channel, note, velocity,
                              t_build, input_ts, cb_ts, time.perf_counter())
        elif msg.type in CHANNEL_MSG_FIELDS:
            # program change / CC / pitch bend / aftertouch: κρατούν το κανάλι και το όργανο
            if getattr(msg, "_from_network", False) or self.local_mute:
                return
            params = {f: getattr(msg, f) for f in CHANNEL_MSG_FIELDS[msg.type]}
            self.record_midi_event(
                user=me, stream=stream_id, msg_type=msg.type,
                channel=getattr(msg, "channel", 0), extra=params)
            if self.main_app.ws:
                with self._send_lock:
                    self.midi_seq += 1
                    seq = self.midi_seq
                ev = {
                    "user": me,
                    "stream": stream_id,
                    "seq": seq,
                    "timestamp": time.perf_counter() + self.server_clock_offset,
                    "type": msg.type,
                    "channel": getattr(msg, "channel", 0),
                    "params": params,
                    "room": self.room_name,
                    "tcp_midi": True,
                }
                self.dispatch_midi_event(ev)

    def _local_midi_feedback(self, me, stream_id, msg):
        """Ό,τι δεν επηρεάζει την αποστολή: καταγραφή .mid, log, πιάνο, μπάρα velocity."""
        if msg.type in ("note_on", "note_off"):
            note = getattr(msg, "note", None)
            velocity = getattr(msg, "velocity", None)
            with STALL_WD.span("mi_record"):
                self.record_midi_event(
                    user=me,
                    stream=stream_id,
                    msg_type=msg.type,
                    note=note,
                    velocity=velocity,
                    channel=getattr(msg, "channel", 0)
                )
            with STALL_WD.span("mi_log"):
                self.log_manager.log("MY_MIDI", f"{me}/{stream_id}: {msg.type} note={note} vel={velocity}")
            if hasattr(self, "piano"):
                # ΜΟΝΟ το note_on με velocity>0 ανάβει. Το note_off μπορεί να έχει velocity>0
                # (release velocity) και πρέπει να σβήνει το πλήκτρο.
                with STALL_WD.span("mi_piano"):
                    self.piano.note_event(getattr(msg, "channel", 0), note,
                                          msg.type == "note_on" and (velocity or 0) > 0)
            if not self.local_mute and msg.type == "note_on":
                with STALL_WD.span("mi_bar"):
                    self.bump_velocity_bar(me, velocity)
        elif msg.type in CHANNEL_MSG_FIELDS:
            if msg.type == "control_change" and getattr(msg, "control", None) in (120, 123) \
                    and hasattr(self, "piano"):
                self.piano.clear_channel(getattr(msg, "channel", 0))

    def assign_leader(self, target_user: str):
        # only current leader can assign
        if getattr(self.main_app, "room_leader", None) != self.main_app.username:
            return
        if not self.main_app.ws:
            return

        asyncio.get_event_loop().create_task(
            self.main_app.ws.send(json.dumps({
                "type": "assign_leader",
                "room": self.room_name,
                "target": target_user
            }))
        )

    def update_leader_ui(self, leader: str | None):
        # store on main_app so add_user_ui() can read it
        self.main_app.room_leader = leader

        is_leader = (leader == self.main_app.username)

        # ένδειξη "(leader)" δίπλα στο όνομα του leader
        for user, lbl in self.user_name_labels.items():
            lbl.setText(f"{user} (leader)" if (leader and user == leader) else user)

        for user, container in self.user_ui_elements.items():
            # κουμπιά Assign Leader / Kick της γραμμής του χρήστη
            for b in (container.ui.assignLeaderButton, container.ui.kickButton):
                b.setVisible(is_leader and user != self.main_app.username)
        leader_controls_enabled = is_leader
        self.ui.bpmSpinBox.setEnabled(leader_controls_enabled)
        self.ui.applyBpmButton.setEnabled(leader_controls_enabled)
        self.ui.startMetronomeButton.setEnabled(leader_controls_enabled)
        self.ui.stopMetronomeButton.setEnabled(leader_controls_enabled)

    def open_log_settings(self):
        dlg = LogSettingsDialog(self)
        dlg.exec_()

    @spanned("rx_msg")
    def on_midi_message(self, message):
        if self._left:
            return
        port_name = None
        try:
            data = json.loads(message)

            if data.get("type") == "metronome_start":
                self.start_local_metronome(
                    data.get("bpm", 120),
                    data.get("start_time")
                )
                print("▶️ Received metronome_start:", data)
                return

            if data.get("type") == "metronome_stop":
                self.stop_local_metronome()
                print("⏹️ Received metronome_stop")
                return

            if data.get("type") == "metronome_bpm_update":
                bpm = data.get("bpm", 120)
                self.metronome_bpm = bpm
                self.ui.bpmSpinBox.setValue(bpm)
                print("🎚️ Received BPM update:", bpm)
                return
            # --- Handle streams announcement (auto-routing) ---
            if data.get("type") == "streams_announce":
                sender = data.get("user")
                room = data.get("room", self.room_name)
                streams = data.get("streams", [])

                if not sender or sender == self.main_app.username:
                    return

                app = self.main_app
                announced = {s.get("stream", "kbd1"): s.get("device", "Unknown Device") for s in streams}

                # 1) streams που αφαιρέθηκαν ή άλλαξαν συσκευή → κλείνει το ζεύγος
                for key in [k for k in list(app.routing_config) if k[0] == sender]:
                    old_dev = app.stream_meta.get(key, {}).get("device")
                    if key[1] not in announced or announced[key[1]] != old_dev:
                        self._drop_remote_stream(key)

                # 2) νέα streams → ανοίγει ζεύγος
                for stream, device in announced.items():
                    key = (sender, stream)
                    app.seen_streams.add(key)
                    app.stream_meta[key] = {"device": device, "room": room}
                    app.stream_pretty[key] = f"{sender} — {display_name(device)}"

                    _ex = app.routing_config.get(key, {}).get("vmidi")
                    if _ex and getattr(app, "vmidi", None) and app.vmidi.port_failed(_ex):
                        # το ασύγχρονο CREATE απέτυχε: καθάρισε και ξαναδοκίμασε
                        print(f"⚠️ Port {_ex} δεν δημιουργήθηκε, νέα προσπάθεια")
                        app.close_remote_port(_ex)
                        app.routing_config.pop(key, None)
                        _ex = None
                    if _ex:
                        continue  # υπάρχει ήδη port

                    name = app.open_remote_port(key, device)
                    if not name:
                        print(f"❌ Could not create virtual port for {key}")
                        continue
                    app.routing_config[key] = {"vmidi": name, "channel": None}
                    app.locked_routes.add(key)
                    app.stream_portname[key] = name
                    print(f"🔒 Opened port for {key}: {name}")

                if getattr(app, "port_manager_dialog", None):
                    app.port_manager_dialog.refresh_table()
                return

            # --- Handle ping/pong control ---
            if data.get("type") == "sync_ping" and data.get("to") == self.main_app.username:

                reply = {
                    "type": "sync_pong",
                    "from": self.main_app.username,
                    "to": data["from"],
                    "t0": data["t0"],
                    "t1": time.perf_counter(),
                }

                self.send_to_room(reply)

                return

            if data.get("type") == "sync_pong" and data.get("to") == self.main_app.username:
                t2 = time.perf_counter()
                t0 = data.get("t0")
                t1 = data.get("t1")
                sender = data.get("from")
                rtt = t2 - t0
                offset = t1 - ((t0 + t2) / 2)
                self.clock_offset_from_peer[sender] = offset
                rtt_ms = rtt * 1000
                oneway_ms = rtt_ms / 2
                self.rtt_samples.setdefault(sender, []).append(oneway_ms)
                self.rtt_samples[sender] = self.rtt_samples[sender][-20:]
                if len(self.rtt_samples[sender]) > 2:
                    jitter_ms = statistics.stdev(self.rtt_samples[sender])
                    self.peer_jitter[sender] = jitter_ms / 1000.0  # store in seconds
                else:
                    jitter_ms = 0.0

                if sender in self.user_latency_labels:
                    self.user_latency_labels[sender].setText(
                        f"Latency: {oneway_ms:.1f} ms  |  Jitter: {jitter_ms:.1f} ms"
                    )
                print(f"🕒 Sync {sender} | RTT={rtt_ms:.1f} ms | one-way={oneway_ms:.1f} ms | offset={offset * 1000:.1f} ms | jitter={jitter_ms:.1f} ms")

                return

            # --- Skip my own loopback ---
            if data.get("user") == self.main_app.username:
                return

            # Διπλότυπα: το ίδιο event μπορεί να φτάσει και P2P και από τον server (π.χ. στο fallback)
            if data.get("tcp_midi") and data.get("seq") is not None and not data.get("_fast"):
                dk = (data.get("user"), data.get("sid"), data.get("stream"), data.get("seq"))
                if dk in self._dedup:
                    return
                self._dedup.add(dk)
                self._dedup_q.append(dk)
                if len(self._dedup_q) > 8192:
                    self._dedup.discard(self._dedup_q.popleft())

            # Mark this message as coming from the network
            data["_from_network"] = True
            user = data.get("user", "Unknown")
            stream = data.get("stream", "kbd1")  # default for older senders
            seq = data.get("seq")
            if seq is not None:
                key = (user, stream)
                last = self.last_seq_from_peer.get(key)

                if last is not None and seq != last + 1:
                    missing = seq - last - 1
                    if missing > 0:
                        print(f"⚠️ Missing {missing} MIDI packets from {user}/{stream}: expected {last + 1}, got {seq}")

                self.last_seq_from_peer[key] = seq
            note = data.get("note")
            velocity = data.get("velocity")
            msg_type = data.get("type")
            ch = data.get("channel", 0)
            try:
                ch = max(0, min(15, int(ch)))
            except (TypeError, ValueError):
                ch = 0

            if msg_type in CHANNEL_MSG_FIELDS:
                params = data.get("params") or {}
                self.record_midi_event(user=user, stream=stream, msg_type=msg_type,
                                       channel=ch, extra=params)
                if not data.get("_fast"):          # αλλιώς το έχει ήδη προγραμματίσει το νήμα λήψης
                    self._schedule_remote(data)
                return

            self.record_midi_event(
                user=user,
                stream=stream,
                msg_type=msg_type,
                note=note,
                velocity=velocity,
                channel=ch
            )

            # Update velocity bar
            if note is not None:
                effective_velocity = velocity if velocity is not None else 0

                if velocity is not None and msg_type == "note_on":
                    self.bump_velocity_bar(user, velocity)

                if not data.get("_fast"):          # αλλιώς το έχει ήδη προγραμματίσει το νήμα λήψης
                    self._schedule_remote(data)
            # --- GUI Piano highlight ---
            self.log_manager.log(None, f"{user}/{stream}: {msg_type} note={note} vel={velocity}", peer=user)
            if hasattr(self, "piano"):
                if msg_type == "note_on" and velocity is not None and velocity > 0:
                    self.piano._highlight(note, True)
                    QtCore.QTimer.singleShot(200, lambda n=note: self.piano._highlight(n, False))

        except Exception as e:
            print("❌ Failed to parse MIDI message:", e)

    def _init_buffer_controls(self):
        """Slider για τη βάση του buffer + checkbox για το adaptive (leaky max)."""
        self.buffer_base_s = BUFFER_MS / 1000.0
        self.buffer_extra_s = 0.0
        self.catchup_buffer = CATCHUP_BUFFER
        self.adaptive_buffer = ADAPTIVE_BUFFER and not CATCHUP_BUFFER      # catch-up και adaptive είναι αμοιβαία αποκλειόμενα
        self._extra_last_ts = time.perf_counter()
        self._catchup = CatchUpScheduler(CATCHUP_S_MAX, CATCHUP_TAU_MS / 1000.0, CATCHUP_EPS_MS / 1000.0, CATCHUP_MODE)
        self._cu_used = False
        self._cu_case = ""
        self._cu_lag_s = 0.0
        self._last_applied_delay_s = self.buffer_base_s

        # τα widgets (label, slider, checkboxes) ορίζονται στο roomform.ui· εδώ μπαίνουν μόνο οι τιμές από τις σταθερές
        self.ui.bufferLabel.setText(f"Buffer: {BUFFER_MS} ms")
        self.ui.bufferSlider.setRange(BUFFER_MIN_MS, BUFFER_MAX_MS)
        self.ui.bufferSlider.setValue(BUFFER_MS)
        self.ui.adaptiveCheck.setChecked(self.adaptive_buffer)
        # νέο checkbox "Catch-up", δίπλα στο Adaptive (φτιάχνεται εδώ, δεν χρειάζεται αλλαγή στο roomform.ui)
        self.ui.catchupCheck = QtWidgets.QCheckBox("Catch-up", self)
        self.ui.catchupCheck.setToolTip("Όταν μια νότα αργεί, παίζεται μόλις φτάσει και οι επόμενες που καθυστέρησαν παίζονται με "
                                        "συμπιεσμένα διαστήματα (x2 στην αρχή, ομαλά πιο αργά) ώσπου να επιστρέψουν στον κανονικό χρόνο· "
                                        "δεν συνδυάζεται με το Adaptive")
        self.ui.catchupCheck.setChecked(self.catchup_buffer)
        try:
            _lay = self.ui.horizontalLayout
            _lay.insertWidget(_lay.indexOf(self.ui.adaptiveCheck) + 1, self.ui.catchupCheck)
        except Exception as e:
            print("⚠️ catchupCheck layout error:", e)
            self.ui.catchupCheck.hide()

        # Καταγραφή μετρήσεων: ένα ζευγάρι CSV (RECEIVED + SENT) ανά Start/Stop
        self.exp = ExperimentRecorder()
        self._last_arrival = time.perf_counter()
        self._last_pre_delay_s = self.buffer_base_s
        self._last_late = False
        self.ui.recordCsvCheck.toggled.connect(self._on_record_csv_toggled)

        self.ui.bufferSlider.valueChanged.connect(self._on_buffer_slider)
        self.ui.adaptiveCheck.toggled.connect(self._on_adaptive_toggled)
        self.ui.catchupCheck.toggled.connect(self._on_catchup_toggled)

        self.buffer_label_timer = QtCore.QTimer(self)
        self.buffer_label_timer.timeout.connect(self._refresh_buffer_label)
        self.buffer_label_timer.start(500)

    def _on_record_csv_toggled(self, checked):
        if checked:
            if self.catchup_buffer:
                tag = f"catchup{CATCHUP_MODE}{int(round(self.buffer_base_s * 1000))}"
            elif self.adaptive_buffer:
                tag = f"adaptive{int(round(self.buffer_base_s * 1000))}"
            else:
                tag = f"fixed{int(round(self.buffer_base_s * 1000))}"
            self.exp.start(self.main_app.username, tag)
            self.ui.recordCsvCheck.setText("Recording...")
        else:
            self.exp.stop()
            self.ui.recordCsvCheck.setText("Record CSV")

    def _on_buffer_slider(self, value):
        self.buffer_base_s = value / 1000.0
        self._refresh_buffer_label()

    def _on_adaptive_toggled(self, checked):
        self.adaptive_buffer = bool(checked)
        if not checked:
            self.buffer_extra_s = 0.0
        if checked and self.catchup_buffer:
            self.ui.catchupCheck.setChecked(False)          # αμοιβαία αποκλειόμενα
        self._refresh_buffer_label()

    def _on_catchup_toggled(self, checked):
        with self._sched_lock:
            self.catchup_buffer = bool(checked)
            self._catchup.reset()
            if checked:
                self.adaptive_buffer = False
                self.buffer_extra_s = 0.0
        if checked and self.ui.adaptiveCheck.isChecked():
            self.ui.adaptiveCheck.setChecked(False)         # αμοιβαία αποκλειόμενα
        self._refresh_buffer_label()

    @spanned("buffer_label")
    def _refresh_buffer_label(self):
        base = int(round(self.buffer_base_s * 1000))
        extra = int(round(self.buffer_extra_s * 1000))
        self.ui.bufferLabel.setText(f"Buffer: {base} ms" + (f" (+{extra})" if extra > 0 else ""))

    def _compute_play_time(self, sender_ts_local, key=None):
        """Υπολογίζει το play_time: βάση + επιπλέον buffer (leaky max).
        Αν η νότα έρθει αργά, το επιπλέον buffer ανεβαίνει όσο χρειάζεται ώστε οι επόμενες
        να προλαβαίνουν· όταν δεν υπάρχουν αργές νότες, χαλαρώνει με RELAX_MS_PER_S ms/s."""
        now = time.perf_counter()
        self._last_arrival = now            # για το experiment CSV (στιγμή άφιξης του μηνύματος)
        dt = max(0.0, now - self._extra_last_ts)
        self._extra_last_ts = now

        self._cu_used = False
        if self.catchup_buffer and key is not None and self.server_clock_offset != 0.0:
            play_time, self._cu_case, self._cu_lag_s = self._catchup.schedule(key, sender_ts_local, self.buffer_base_s, now)
            self._cu_used = True
            self._last_pre_delay_s = self.buffer_base_s
            self._last_late = (sender_ts_local + self.buffer_base_s) < (now + 0.002)
            self._last_applied_delay_s = play_time - sender_ts_local
            return play_time

        if not self.adaptive_buffer or self.server_clock_offset == 0.0:
            # χωρίς adaptive (ή χωρίς ολοκληρωμένο clock sync): μόνο η βάση
            self._last_pre_delay_s = self.buffer_base_s
            self._last_late = (sender_ts_local + self.buffer_base_s) < (now + 0.002)
            return max(sender_ts_local + self.buffer_base_s, now + 0.002)

        self.buffer_extra_s = max(0.0, self.buffer_extra_s - (RELAX_MS_PER_S / 1000.0) * dt)
        play_time = sender_ts_local + self.buffer_base_s + self.buffer_extra_s
        # buffer ΠΡΙΝ την ενδεχόμενη ανύψωση (για το slack_ms στο experiment CSV)
        self._last_pre_delay_s = self.buffer_base_s + self.buffer_extra_s
        self._last_late = play_time < now + 0.002

        if play_time < now + 0.002:                       # ήρθε αργά
            needed = (now + 0.002) - (sender_ts_local + self.buffer_base_s)
            self.buffer_extra_s = min(MAX_EXTRA_MS / 1000.0, max(self.buffer_extra_s, needed))
            play_time = max(sender_ts_local + self.buffer_base_s + self.buffer_extra_s, now + 0.002)
        return play_time

    def _schedule_remote(self, data):
        """Προγραμματίζει μια απομακρυσμένη νότα / μήνυμα καναλιού: play_time (βάση + adaptive buffer), εγγραφή για το
        experiment CSV, και παράδοση στο PlayoutThread. ΔΕΝ αγγίζει το UI: τρέχει στο νήμα λήψης (fast path) ή στο
        κύριο νήμα (relay από server). Επιστρέφει True αν προγραμματίστηκε."""
        user = data.get("user", "Unknown")
        stream = data.get("stream", "kbd1")
        seq = data.get("seq")
        msg_type = data.get("type")
        ch = data.get("channel", 0)
        try:
            ch = max(0, min(15, int(ch)))
        except (TypeError, ValueError):
            ch = 0

        if msg_type in CHANNEL_MSG_FIELDS:
            params = data.get("params") or {}
            with self._sched_lock:
                sender_ts_server = data.get("timestamp", time.perf_counter())
                sender_ts_local, off_src = self._sender_ts_local(data, sender_ts_server)
                play_time = self._compute_play_time(sender_ts_local, (user, stream))
            self._playout.put({
                "play_time": play_time, "user": user, "stream": stream,
                "type": msg_type, "channel": ch, "params": params,
            })
            return True

        note = data.get("note")
        if note is None:
            return False
        velocity = data.get("velocity")
        effective_velocity = velocity if velocity is not None else 0
        with self._sched_lock:
            sender_ts_server = data.get("timestamp", time.perf_counter())
            sender_ts_local, off_src = self._sender_ts_local(data, sender_ts_server)
            play_time = self._compute_play_time(sender_ts_local, (user, stream))
            exp_rec = None
            if self.exp.active:
                arrival = self._last_arrival
                transit_ms = (arrival - sender_ts_local) * 1000.0
                delay_ms = (self._last_applied_delay_s if self._cu_used else
                            (self.buffer_base_s + self.buffer_extra_s)) * 1000.0     # buffer που εφαρμόστηκε (μετά την ανύψωση / catch-up)
                pre_delay_ms = self._last_pre_delay_s * 1000.0                    # buffer πριν την ανύψωση
                exp_rec = {
                    "late": int(pre_delay_ms - transit_ms < 0),     # ορισμός της εργασίας: late όταν slack_ms < 0 (το περιθώριο 2 ms του play_time δεν μετρά)
                    "seq": seq, "user": user, "stream": stream, "type": msg_type,
                    "ch": ch, "note": note, "vel": effective_velocity,
                    "arrival_s": f"{arrival:.6f}", "sender_ts_s": f"{sender_ts_local:.6f}",
                    "transit_est_ms": f"{transit_ms:.3f}",
                    "buf_base_ms": f"{self.buffer_base_s * 1000.0:.1f}",
                    "buf_extra_ms": f"{self.buffer_extra_s * 1000.0:.1f}",
                    "delay_ms": f"{delay_ms:.1f}",
                    "slack_ms": f"{pre_delay_ms - transit_ms:.3f}",
                    "play_time_s": f"{play_time:.6f}",
                    "adaptive": int(self.adaptive_buffer),
                    "catchup": int(self._cu_used),
                    "cu_case": self._cu_case if self._cu_used else "",
                    "cu_lag_ms": f"{self._cu_lag_s * 1000.0:.1f}" if self._cu_used else "",
                    "server_offset_ms": f"{self.server_clock_offset * 1000.0:.2f}",
                    "server_jitter_ms": f"{self.peer_jitter.get('_server', 0.0) * 1000.0:.2f}",
                    "status": "nosync" if off_src == "none" else "ok",
                    "offset_src": off_src,
                    "peer_offset_ms": "" if data.get("_peer_off") is None else f"{data['_peer_off'] * 1000.0:.2f}",
                    "via": data.get("_via", "relay"),
                    "loop_lag_ms": f"{STALL_WD.lag_ms():.1f}",   # πόση ώρα το κύριο νήμα δεν είχε τρέξει (StallWatchdog)
                }
                if data.get("_peer_rtt") is not None:
                    exp_rec["peer_rtt_ms"] = f"{data['_peer_rtt'] * 1000.0:.3f}"
                sock_ts = data.get("_sock_ts")
                if sock_ts is not None:
                    exp_rec["sock_arrival_s"] = f"{sock_ts:.6f}"
                    exp_rec["net_os_ms"] = f"{(sock_ts - sender_ts_local) * 1000.0:.3f}"
                    exp_rec["app_ms"] = f"{(arrival - sock_ts) * 1000.0:.3f}"
            is_noteoff = (msg_type == "note_off" or
                          (msg_type == "note_on" and effective_velocity == 0))
            key_note = (user, stream, ch, note)
            if is_noteoff:
                # εγγύηση: note_off ΠΟΤΕ πριν το note_on του ίδιου note
                last_on = self.last_noteon_playtime.get(key_note, 0.0)
                if play_time <= last_on:
                    play_time = last_on + 0.001  # 1ms μετά το note_on
            else:
                self.last_noteon_playtime[key_note] = play_time
        self._playout.put({
            "play_time": play_time,
            "user": user,
            "stream": stream,
            "type": msg_type,
            "note": note,
            "velocity": effective_velocity,
            "channel": ch,
            "_rec": exp_rec,
        })
        return True

    def _drop_far_event(self, dropped):
        """PlayoutThread: νότα με play_time πολύ μακριά στο μέλλον (offset χωρίς συγχρονισμό): πετιέται."""
        if dropped.get("_rec"):
            dropped["_rec"]["status"] = "dropped_far_future"
            self.exp.log_received(dropped["_rec"])

    def _play_remote_event(self, event):
        """PlayoutThread: παίζει μία νότα τη στιγμή του play_time (στέλνει στη virtual θύρα του bridge)."""
        actual_play_ts = time.perf_counter()
        user = event["user"]
        stream = event["stream"]
        msg_type = event["type"]
        send_ms_val = None
        bridge_q_val = ""
        trk = None              # _RecJoin: το bridge συμπληρώνει τα bridge_* και γράφεται η γραμμή του CSV όταν τελειώσουν και τα δύο
        enqueued = False
        try:
            if "params" in event:
                msg = Message(msg_type, **event["params"])
            else:
                msg = Message(msg_type, note=event["note"], velocity=event["velocity"])

            route = self.main_app.routing_config.get((user, stream))
            vmidi_name = None
            forced = None          # None = κράτα το αρχικό κανάλι του αποστολέα
            if route:
                vmidi_name = route.get("vmidi")
                forced = route.get("channel")
            msg.channel = (int(forced) - 1) if forced else event.get("channel", 0)

            if vmidi_name and getattr(self.main_app, "vmidi", None):
                b = msg.bytes()
                hex_bytes = " ".join(f"{x:02X}" for x in b)
                _t_send0 = time.perf_counter()
                bridge_q_val = self.main_app.vmidi.queue_len()
                if msg_type in ("note_on", "note_off"):
                    # ποιες νότες ηχούν τώρα σε κάθε virtual port (για το _release_sounding)
                    _k = (user, stream, vmidi_name, msg.channel, msg.note)
                    with self._snd_lock:
                        if msg.type == "note_on" and msg.velocity > 0:
                            self._sounding[_k] = True
                        else:
                            self._sounding.pop(_k, None)
                if event.get("_rec") is not None:
                    trk = _RecJoin(event["_rec"], self.exp.log_received)
                self.main_app.vmidi.send_hex_async(vmidi_name, hex_bytes, trk)   # δεν περιμένει το exe
                enqueued = True
                send_ms_val = (time.perf_counter() - _t_send0) * 1000.0     # πλέον = χρόνος εισαγωγής στην ουρά
                _BgWriter.get().print(f"SEND→BRIDGE port={vmidi_name} hex={hex_bytes} q={bridge_q_val}")
            else:
                print(
                    f"NO SEND: vmidi_name={vmidi_name} vmidi_obj={getattr(self.main_app, 'vmidi', None) is not None}")

        except Exception as e:
            print("⚠️ Scheduled MIDI playback error:", e)

        rec = event.get("_rec")
        if rec is not None:
            try:
                lateness_ms = (actual_play_ts - event["play_time"]) * 1000.0
                delay_ms = float(rec["delay_ms"])
                transit_ms = float(rec["transit_est_ms"])
                rec["played_s"] = f"{actual_play_ts:.6f}"
                rec["lateness_ms"] = f"{lateness_ms:.3f}"
                rec["send_ms"] = "" if send_ms_val is None else f"{send_ms_val:.3f}"
                rec["bridge_q"] = bridge_q_val
                rec["eff_delay_ms"] = f"{max(delay_ms, transit_ms + 2.0) + lateness_ms:.3f}"
            except Exception as e:
                print("⚠️ experiment log error:", e)
            if trk is not None and enqueued:
                trk.part_done()                 # η γραμμή γράφεται όταν τελειώσει και ο worker του bridge
            else:
                try:
                    self.exp.log_received(rec)  # δεν πήγε στο bridge (χωρίς route ή σφάλμα): όπως πριν
                except Exception as e:
                    print("⚠️ experiment log error:", e)

    @spanned("send_midi_gui")
    def send_midi(self, note, velocity):
        if not self.main_app.ws:
            return
        with self._send_lock:
            self.midi_seq += 1
            seq = self.midi_seq
        midi_event = {
            "user": self.main_app.username,
            "stream": "gui",
            "seq": seq,
            "timestamp": time.perf_counter() + self.server_clock_offset,
            "note": note,
            "velocity": velocity,
            "type": "note_on" if velocity > 0 else "note_off",
            "room": self.room_name,
            "tcp_midi": True,
        }
        msg_type = "note_on" if velocity > 0 else "note_off"
        self.exp.log_sent(seq, "gui", msg_type, 0, note, velocity,
                          midi_event["timestamp"] - self.server_clock_offset)
        self.log_manager.log("MY_MIDI", f"{self.main_app.username}/gui: {msg_type} note={note} vel={velocity}")
        self.dispatch_midi_event(midi_event)
    def _release_sounding(self, user=None, stream=None, reason=""):
        """Στέλνει note_off στα virtual ports για τις νότες που ηχούν αυτή τη στιγμή από έναν χρήστη (και stream, αν δοθεί)·
        user=None: όλες. Χρειάζεται όταν χάνεται το link, φεύγει/διώχνεται ο χρήστης ή κλείνει το port, γιατί το
        note_off που θα έρχονταν δεν θα φτάσει ποτέ και η νότα θα έμενε ανοιχτή στο VST."""
        with self._snd_lock:
            keys = [k for k in self._sounding
                    if (user is None or k[0] == user) and (stream is None or k[1] == stream)]
            for k in keys:
                del self._sounding[k]
        vm = getattr(self.main_app, "vmidi", None)
        if not keys or vm is None:
            return
        for (_u, _s, vname, ch, note) in keys:
            try:
                vm.send_hex_async(vname, f"{0x80 | (ch & 0x0F):02X} {note & 0x7F:02X} 00")
            except Exception as e:
                print("⚠️ release note error:", e)
        self.log_manager.log("SYSTEM", f"🔕 released {len(keys)} sounding note(s)" + (f" ({reason})" if reason else ""))

    def _drop_remote_stream(self, key):
        app = self.main_app
        self._catchup.reset(key[0], key[1])
        self._playout.drop_user(key[0], key[1])             # προγραμματισμένες νότες του stream που δεν πρέπει να παιχτούν πια
        self._release_sounding(key[0], key[1], "stream closed")   # πριν κλείσει το port (η ουρά του bridge είναι FIFO)
        route = app.routing_config.pop(key, None)
        if route:
            app.close_remote_port(route.get("vmidi"))
        app.seen_streams.discard(key)
        app.locked_routes.discard(key)
        app.stream_pretty.pop(key, None)
        app.stream_meta.pop(key, None)
        app.stream_portname.pop(key, None)
    def update_user_list(self, users, ips=None):
        """Synchronize UI with the current list of connected users."""
        self.connected_users = users
        if self.main_app.ws:
            self.send_streams_announce()
        self.p2p_sync_peers(users)

        # IP κάθε χρήστη: γράφεται στο log μία φορά, τη στιγμή που εμφανίζεται στο δωμάτιο
        if ips:
            self.user_ips.update(ips)
            for username in users:
                ip = ips.get(username)
                if ip and username not in self._logged_ips:
                    self._logged_ips.add(username)
                    self.log_manager.log("ROOM", f"🌐 {username} connected from IP {ip}")
                    lbl = self.user_name_labels.get(username)
                    if lbl is not None:
                        lbl.setToolTip(f"IP: {ip}")
        for username in list(self._logged_ips):
            if username not in users:
                self._logged_ips.discard(username)
                self.user_ips.pop(username, None)

        # 1️⃣ Add any new users not yet in the UI
        for username in users:
            if username not in self.user_ui_elements:
                self.add_user_ui(username)
                QtCore.QTimer.singleShot(500, self.send_streams_announce)

        # 2️⃣ Remove any users who have left
        for username in list(self.user_ui_elements.keys()):
            if username not in users:
                container = self.user_ui_elements.pop(username)
                self.user_name_labels.pop(username, None)
                container.setParent(None)
                container.deleteLater()
                if hasattr(self, "log_manager"):
                    self.log_manager.remove_peer(username)
                # Also clean up velocity + latency bars
                self.user_velocity_bars.pop(username, None)
                getattr(self, "_vel_levels", {}).pop(username, None)
                self.user_latency_labels.pop(username, None)
                # κλείσε όλα τα ports που ανήκαν σε αυτόν τον χρήστη
                for key in [k for k in list(self.main_app.routing_config) if k[0] == username]:
                    self._drop_remote_stream(key)
                # streams που είχε ανακοινώσει αλλά δεν είχαν ακόμα route
                for key in [k for k in list(self.main_app.seen_streams) if k[0] == username]:
                    self._drop_remote_stream(key)

                if getattr(self.main_app, "port_manager_dialog", None):
                    self.main_app.port_manager_dialog.refresh_table()

        # 🧠 If only the room creator remains, reset WebRTC to accept new joiners
        if self.is_creator and len(users) <= 1:
            print("🔄 All peers left — resetting WebRTC state for future connections.")
            if self.pc:
                asyncio.ensure_future(self.pc.close())
            self.pc = None
            self.channel = None
            self.offer_sent = False

        self.log_manager.log("ROOM", f"👥 Updated user list: {users}")

    def kick_user(self, target_user: str):
        # only leader can kick
        if getattr(self.main_app, "room_leader", None) != self.main_app.username:
            return
        if not self.main_app.ws:
            return

        # confirmation dialog
        reply = QMessageBox.question(
            self,
            "Kick user",
            f"Kick {target_user} from the room?",
            QMessageBox.Yes | QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return

        asyncio.get_event_loop().create_task(
            self.main_app.ws.send(json.dumps({
                "type": "kick",
                "room": self.room_name,
                "target": target_user
            }))
        )

    def add_user_ui(self, username):
        if username in self.user_ui_elements:
            return
        if hasattr(self, "log_manager") and username != self.main_app.username:
            self.log_manager.ensure_peer(username)
            self.log_manager.log("ROOM", f"➕ User joined: {username}")
        container = UserRow()
        row = container.ui
        row.nameLabel.setText(username)
        self.user_name_labels[username] = row.nameLabel
        if self.user_addrs.get(username):
            row.addrLabel.setText(f"({self.user_addrs[username]})")
        if self.user_ips.get(username):
            row.nameLabel.setToolTip(f"IP: {self.user_ips[username]}")
        # τα κουμπιά Assign Leader / Kick εμφανίζονται από το update_leader_ui()
        row.assignLeaderButton.clicked.connect(lambda _, u=username: self.assign_leader(u))
        row.kickButton.clicked.connect(lambda _, u=username: self.kick_user(u))
        bar = row.velocityBar

        # ο χρήστης μπαίνει πριν από το spacer, ώστε οι χρήστες να μένουν αριστερά ο ένας δίπλα στον άλλον
        users_layout = self.ui.uservelocityLayout
        users_layout.insertWidget(max(users_layout.count() - 1, 0), container)

        # Store
        self.user_ui_elements[username] = container
        self.user_velocity_bars[username] = bar

        # Apply visibility rule now (in case leader already known)
        self.update_leader_ui(getattr(self.main_app, "room_leader", None))

    async def start_offer(self):
        # WebRTC απενεργοποιημένο — όλα πάνε μέσω TCP.
        return

        # Ensure PeerConnection exists
        if not self.pc:
            print("🔧 Creating new RTCPeerConnection before sending offer.")
            self.pc = RTCPeerConnection()

        # Create DataChannel safely
        if not self.channel:
            self.channel = self.pc.createDataChannel(
                "midi",
                ordered=False,
                maxRetransmits=0
            )

            @self.channel.on("open")
            def on_open():
                print(f"✅ DataChannel opened for {self.main_app.username}")
                self.send_streams_announce()
            self.channel.on("message", self.on_midi_message)

        # Create SDP offer
        print(f"🟢 {self.main_app.username} creating OFFER now (peer present)")
        offer = await self.pc.createOffer()
        await self.pc.setLocalDescription(offer)

        # Send offer to the signaling server
        await self.main_app.ws.send(json.dumps({
            "type": "offer",
            "room": self.room_name,
            "sdp": self.pc.localDescription.sdp,
            "sdpType": self.pc.localDescription.type
        }))

        self.offer_sent = True

    def _release_held_local(self, stream_id=None):
        """Στέλνει note_off στους άλλους για τις νότες που κρατά ο τοπικός χρήστης (Mute, αποσύνδεση συσκευής),
        αλλιώς θα ηχούσαν για πάντα στον παραλήπτη. stream_id=None: όλες οι συσκευές."""
        with self._send_lock:
            held = [k for k in self._held_local if stream_id is None or k[0] == stream_id]
            for k in held:
                self._held_local.discard(k)
        if not held or not self.main_app.ws:
            return
        me = self.main_app.username
        for sid, ch, note in held:
            with self._send_lock:
                self.midi_seq += 1
                seq = self.midi_seq
            self.dispatch_midi_event({
                "user": me, "stream": sid, "seq": seq,
                "timestamp": time.perf_counter() + self.server_clock_offset,
                "note": note, "velocity": 0, "type": "note_off", "channel": ch,
                "room": self.room_name, "tcp_midi": True,
            })
        self.log_manager.log("SYSTEM", f"🔕 sent note_off for {len(held)} held note(s)")

    def toggle_local_mute(self):
        self.local_mute = not self.local_mute
        if self.local_mute:
            self._release_held_local()          # ό,τι κρατιέται τη στιγμή του mute σταματά και στους άλλους
        if self.local_mute and hasattr(self, "piano"):
            self.piano.clear_all()
        state = "🔇 Muted" if self.local_mute else "🔊 Active"
        self.ui.muteButton.setText(f"Mute Local ({state})")
        print(f"[RoomWindow] Local mute set to {self.local_mute}")

    def is_room_leader(self):
        return getattr(self.main_app, "room_leader", None) == self.main_app.username

    def start_metronome_clicked(self):
        if not self.is_room_leader():
            print("⚠️ Only room leader can start metronome")
            return

        bpm = self.ui.bpmSpinBox.value()
        # start_time σε SERVER TIME reference (ίδιο με τα MIDI notes)
        start_time = time.perf_counter() + self.server_clock_offset + 3.0

        payload = {
            "type": "metronome_start",
            "bpm": bpm,
            "start_time": start_time,
            "leader": self.main_app.username
        }

        self.start_local_metronome(bpm, start_time)

        self.send_to_room(payload)

        print("▶️ Metronome start sent:", payload)

    def stop_metronome_clicked(self):
        if not self.is_room_leader():
            print("⚠️ Only room leader can stop metronome")
            return

        self.stop_local_metronome()

        payload = {
            "type": "metronome_stop",
            "leader": self.main_app.username
        }

        self.send_to_room(payload)

        print("⏹️ Metronome stop sent")

    def apply_bpm_clicked(self):
        if not self.is_room_leader():
            print("⚠️ Only room leader can change BPM")
            return

        bpm = self.ui.bpmSpinBox.value()
        self.metronome_bpm = bpm

        payload = {
            "type": "metronome_bpm_update",
            "bpm": bpm,
            "leader": self.main_app.username
        }

        self.send_to_room(payload)

        print("🎚️ BPM update sent:", bpm)

    def start_local_metronome(self, bpm, start_time):
        self.metronome_bpm = bpm
        self.metronome_start_time = start_time
        self.metronome_last_beat = -1
        self.metronome_running = True

    def stop_local_metronome(self):
        self.metronome_running = False
        self.metronome_start_time = None
        self.metronome_last_beat = -1

    def metronome_tick(self):
        if not self.metronome_running or self.metronome_start_time is None:
            return

        # now σε SERVER TIME reference — ίδιο με το start_time
        now = time.perf_counter() + self.server_clock_offset

        if now < self.metronome_start_time:
            return

        beat_interval = 60.0 / self.metronome_bpm
        elapsed = now - self.metronome_start_time
        beat = int(elapsed / beat_interval)

        if beat != self.metronome_last_beat:
            self.metronome_last_beat = beat

            beat_in_bar = beat % 4

            if beat_in_bar == 0:
                note = 76
                velocity = 110
                print("🔔 METRONOME strong beat")
            else:
                note = 72
                velocity = 80
                print("tick")

            if getattr(self.main_app, "vmidi", None) and getattr(self, "metronome_port_name", None):
                msg_on = Message("note_on", note=note, velocity=velocity, channel=9)
                msg_off = Message("note_off", note=note, velocity=0, channel=9)

                hex_on = " ".join(f"{x:02X}" for x in msg_on.bytes())
                hex_off = " ".join(f"{x:02X}" for x in msg_off.bytes())

                self.main_app.vmidi.send_hex_nowait(self.metronome_port_name, hex_on)

                QtCore.QTimer.singleShot(
                    60,
                    lambda port=self.metronome_port_name, h=hex_off:
                    self.main_app.vmidi.send_hex_nowait(port, h)
                )

    def start_recording(self):
        self.recording = True
        self.recorded_events = []
        self.recording_start_time = time.time()

        self.ui.StartButton.setEnabled(False)
        self.ui.StopButton.setEnabled(True)

        print("🔴 Recording started")

    def stop_recording(self):
        if not self.recording:
            return

        self.recording = False
        self.ui.StartButton.setEnabled(True)
        self.ui.StopButton.setEnabled(False)

        if not self.recorded_events:
            print("⚠️ No MIDI events recorded")
            return

        filename = f"midirooms_recording_{self.room_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mid"

        mid = mido.MidiFile()
        track = mido.MidiTrack()
        mid.tracks.append(track)

        ticks_per_beat = mid.ticks_per_beat
        tempo = mido.bpm2tempo(getattr(self, "metronome_bpm", 120))

        track.append(mido.MetaMessage("set_tempo", tempo=tempo, time=0))

        last_time = 0.0

        for event in self.recorded_events:
            delta_seconds = event["time"] - last_time
            last_time = event["time"]

            delta_ticks = int(mido.second2tick(delta_seconds, ticks_per_beat, tempo))

            if event.get("extra") is not None:
                msg = Message(event["type"], channel=event.get("channel", 0),
                              time=max(0, delta_ticks), **event["extra"])
            else:
                msg = Message(
                    event["type"],
                    note=event["note"],
                    velocity=event["velocity"],
                    channel=event.get("channel", 0),
                    time=max(0, delta_ticks)
                )

            track.append(msg)

        mid.save(filename)

        print(f"💾 Recording saved: {filename}")
        QtWidgets.QMessageBox.information(
            self,
            "Recording Saved",
            f"Recording saved locally as:\n{filename}"
        )

    def record_midi_event(self, user, stream, msg_type, note=None, velocity=None, channel=0, extra=None):
        if not getattr(self, "recording", False):
            return

        # Do not record metronome notes
        if stream == "metronome" or user == "metronome":
            return

        if extra is None and (note is None or velocity is None):
            return

        now = time.time()
        relative_time = now - self.recording_start_time

        self.recorded_events.append({
            "time": relative_time,
            "user": user,
            "stream": stream,
            "type": msg_type,
            "note": note,
            "velocity": velocity,
            "channel": channel,
            "extra": extra
        })

class MidiPortManager(QDialog):
    def __init__(self, main_app):
        super().__init__()
        self.main_app = main_app
        self.room_window = getattr(main_app, "room_window", None)
        self.ui = Ui_midiPortManagerDialog()
        self.ui.setupUi(self)
        self.pending = set(getattr(main_app, "selected_inputs", []) or [])  # αλλαγές σε αναμονή

        # ── Table (headers, μεγέθη γραμμών, επιλογή: στο midiportmanager.ui) ──
        table = self.ui.portTable
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)  # Type
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)  # User/Device (όνομα πόρτας)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)  # Stream/Port
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)  # Active

        self._sel_syncing = False
        table.itemSelectionChanged.connect(self._on_selection_changed)

        self.ui.createLbButton.clicked.connect(self.create_loopback)
        self.ui.deleteLbButton.clicked.connect(self.delete_loopback)

        self.ui.okButton.clicked.connect(self.apply_changes)
        self.ui.refreshButton.clicked.connect(self.on_refresh)
        self.ui.cancelButton.clicked.connect(self.reject)

        self.refresh_table()

    def get_midi_outputs(self):
        """Detect available MIDI output ports."""
        try:
            return mido.get_output_names()
        except Exception as e:
            print("⚠️ Could not get MIDI outputs:", e)
            return []

    def refresh_table(self):
        self.room_window = getattr(self.main_app, "room_window", None)
        table = self.ui.portTable
        table.setRowCount(0)  # καθάρισε πρώτα

        me = self.main_app.username

        # ── ΤΜΗΜΑ Α: Δικές μου συσκευές ──────────────────────────────
        try:
            all_inputs = mido.get_input_names()
        except Exception:
            all_inputs = []

        vmidi_ports_lower = {v.lower() for v in getattr(self.main_app, "created_vmidi_ports", set())}
        metronome_name = (getattr(
            getattr(self.main_app, "room_window", None), "metronome_port_name", ""
        ) or "").lower()

        def is_vmidi_or_metronome(name: str) -> bool:
            if is_internal_port(name):
                return True
            n = name.lower()
            # exact match με created ports
            if n in vmidi_ports_lower:
                return True
            # partial match — το Windows προσθέτει " 0" ή παρόμοιο suffix
            for vp in vmidi_ports_lower:
                if n.startswith(vp) or vp.startswith(n):
                    return True
            # metronome με οποιοδήποτε suffix
            if metronome_name and (n.startswith(metronome_name) or metronome_name.startswith(n)):
                return True
            return False

        physical_inputs = [n for n in all_inputs if not is_vmidi_or_metronome(n)]

        selected = set(self.pending)
        selected_bases = {base_name(x) for x in selected}

        loopbacks = list(getattr(self.main_app, "user_loopbacks", []))

        for disp_name, dev_name in device_choices(physical_inputs):
            role = loopback_role(dev_name, loopbacks)      # και οι δύο πλευρές (A)/(B) εμφανίζονται ξεχωριστά
            lb_name = role[1] if role else None

            row = table.rowCount()
            table.insertRow(row)

            # Col 0: Type
            item_type = QtWidgets.QTableWidgetItem("🔁 Loopback" if lb_name else "🎹 Local")
            item_type.setFlags(item_type.flags() & ~QtCore.Qt.ItemIsEditable)
            table.setItem(row, 0, item_type)

            # Col 1: Device name
            item_dev = QtWidgets.QTableWidgetItem(disp_name)
            item_dev.setData(QtCore.Qt.UserRole, dev_name)
            item_dev.setData(QtCore.Qt.UserRole + 1, lb_name)     # μη-κενό μόνο για loopback του χρήστη
            if lb_name:
                other = lb_name + (LB_RECV_SUFFIX if role[0] == "send" else LB_SEND_SUFFIX)
                item_dev.setToolTip(f"Endpoint pair '{lb_name}'. If MIDIRooms reads this side, "
                                    f"send MIDI from your DAW/app to the OUTPUT port '{other}'.")
            item_dev.setFlags(item_dev.flags() & ~QtCore.Qt.ItemIsEditable)
            table.setItem(row, 1, item_dev)

            # Col 2: Stream / Port — ίδια λογική με τους remote ("User — Device")
            stream_id = ""
            if self.room_window:
                for sid, dname in self.room_window.stream_devices.items():
                    if dname == dev_name:
                        stream_id = sid
                        break
            item_stream = QtWidgets.QTableWidgetItem(f"{me} — {disp_name}")
            item_stream.setFlags(item_stream.flags() & ~QtCore.Qt.ItemIsEditable)
            if stream_id:
                item_stream.setToolTip(f"stream id: {stream_id}")
            table.setItem(row, 2, item_stream)

            # Col 3: Active checkbox
            chk = QtWidgets.QCheckBox()
            chk.blockSignals(True)  # μην πυροδοτείς signal κατά το setChecked
            chk.setChecked(dev_name in selected or base_name(dev_name) in selected_bases)
            chk.blockSignals(False)  # ξαναενεργοποίησε τα signals
            chk.stateChanged.connect(lambda state, d=dev_name: self.toggle_local_device(d, state))
            cell_widget = QtWidgets.QWidget()
            layout = QtWidgets.QHBoxLayout(cell_widget)
            layout.addWidget(chk)
            layout.setAlignment(QtCore.Qt.AlignCenter)
            layout.setContentsMargins(0, 0, 0, 0)
            table.setCellWidget(row, 3, cell_widget)

        # ── ΤΜΗΜΑ Β: Remote peers ──────────────────────────────────────
        seen = set(getattr(self.main_app, "seen_streams", set()))
        announced = set(getattr(self.main_app, "stream_pretty", {}).keys())
        routed = set(getattr(self.main_app, "routing_config", {}).keys())
        remote_streams = sorted((seen | announced | routed))
        remote_streams = [(u, s) for (u, s) in remote_streams if u != me]

        locked = getattr(self.main_app, "locked_routes", set())
        routing = getattr(self.main_app, "routing_config", {})
        pretty_map = getattr(self.main_app, "stream_pretty", {})

        for (user, stream) in remote_streams:
            key = (user, stream)
            row = table.rowCount()
            table.insertRow(row)

            # Col 0: Type
            item_type = QtWidgets.QTableWidgetItem("🌐 Remote")
            item_type.setFlags(item_type.flags() & ~QtCore.Qt.ItemIsEditable)
            table.setItem(row, 0, item_type)

            # Col 1: User / Device — το όνομα της πόρτας στην οποία λαμβάνω, όπως φαίνεται στο σύστημά μου
            route = routing.get(key, {})
            assigned = route.get("vmidi", "")
            port_text = assigned if assigned else "(allocating...)"
            item_user = QtWidgets.QTableWidgetItem(port_text)
            item_user.setFlags(item_user.flags() & ~QtCore.Qt.ItemIsEditable)
            item_user.setToolTip(f"Remote user: {user}")
            table.setItem(row, 1, item_user)

            # Col 2: Stream pretty name
            pretty = pretty_map.get(key, stream)
            item_stream = QtWidgets.QTableWidgetItem(pretty)
            item_stream.setFlags(item_stream.flags() & ~QtCore.Qt.ItemIsEditable)
            item_stream.setData(QtCore.Qt.UserRole, stream)
            if key in locked:
                item_stream.setToolTip("🔒 Auto-allocated")
            table.setItem(row, 2, item_stream)

            # Col 3: Active — πάντα ✓ για remote (δεν μπορείς να τα κλείσεις χειροκίνητα)
            item_active = QtWidgets.QTableWidgetItem("✓")
            item_active.setFlags(item_active.flags() & ~QtCore.Qt.ItemIsEditable)
            item_active.setTextAlignment(QtCore.Qt.AlignCenter)
            table.setItem(row, 3, item_active)

        self._update_delete_button()

    def _selected_loopback(self):
        """Το όνομα του επιλεγμένου loopback του χρήστη, ή None."""
        table = self.ui.portTable
        for idx in table.selectionModel().selectedRows():
            item = table.item(idx.row(), 1)
            lb = item.data(QtCore.Qt.UserRole + 1) if item else None
            if lb:
                return lb
        return None

    def _on_selection_changed(self):
        """Όταν επιλέγεται η μία πλευρά ενός ζεύγους, επιλέγεται και η άλλη (ώστε το Delete να τα διαγράφει μαζί)."""
        if self._sel_syncing:
            return
        table = self.ui.portTable
        sm = table.selectionModel()
        selected = {i.row() for i in sm.selectedRows()}
        names = set()
        for r in selected:
            it = table.item(r, 1)
            lb = it.data(QtCore.Qt.UserRole + 1) if it else None
            if lb:
                names.add(lb)
        if names:
            self._sel_syncing = True
            try:
                for r in range(table.rowCount()):
                    it = table.item(r, 1)
                    if it and it.data(QtCore.Qt.UserRole + 1) in names and r not in selected:
                        sm.select(table.model().index(r, 0),
                                  QtCore.QItemSelectionModel.Select | QtCore.QItemSelectionModel.Rows)
            finally:
                self._sel_syncing = False
        self._update_delete_button()

    def _update_delete_button(self):
        self.ui.deleteLbButton.setEnabled(bool(self._selected_loopback()))

    def create_loopback(self):
        dlg = CreateLoopbackDialog(self.main_app, self)
        if dlg.exec_() != QDialog.Accepted:
            return
        name = dlg.created_name
        self.refresh_table()
        QtCore.QTimer.singleShot(800, self.refresh_table)      # το WinMM χρειάζεται λίγο να το δει

    def delete_loopback(self):
        name = self._selected_loopback()
        if not name:
            return
        if QMessageBox.question(
                self, "Delete Endpoint Pair",
                f"Delete the endpoint pair '{name}'?\nIt is removed from the room and from Windows.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return

        mine = [name]
        used = [d for d in list(self.pending) + list(getattr(self.main_app, "selected_inputs", []) or [])
                if loopback_role(d, mine)]
        self.pending = {x for x in self.pending if not loopback_role(x, mine)}
        self.main_app.selected_inputs = [x for x in (getattr(self.main_app, "selected_inputs", []) or [])
                                         if not loopback_role(x, mine)]
        room_win = getattr(self.main_app, "room_window", None)
        if room_win:
            for d in used:
                self._close_device(room_win, d)
            room_win.send_streams_announce()
        for k in [k for k in list(_open_inputs) if loopback_role(k, mine)]:
            safe_close_port(_open_inputs.get(k), k)       # κλείνει και το cache αν έμεινε ανοιχτό

        self.main_app.delete_user_loopback(name)
        QtCore.QTimer.singleShot(300, self.refresh_table)
        self.refresh_table()

    def toggle_local_device(self, dev_name: str, state: int):
        """Καταγράφει μόνο την επιλογή. Εφαρμόζεται όταν πατηθεί OK."""
        self.pending = {x for x in self.pending if base_name(x) != base_name(dev_name)}
        if state == QtCore.Qt.Checked:
            self.pending.add(dev_name)

    def _close_device(self, room_win, dev_name):
        to_remove = []
        for sid, port in list(room_win.midi_inputs):
            if base_name(room_win.stream_devices.get(sid, "")) == base_name(dev_name):
                safe_close_port(port, sid)
                to_remove.append(sid)
        room_win.midi_inputs = [(s, p) for s, p in room_win.midi_inputs if s not in to_remove]
        for sid in to_remove:
            room_win.stream_devices.pop(sid, None)
            room_win.failed_inputs.discard(dev_name.lower())
        print(f"🔌 Closed MIDI input: {dev_name}")

    def apply_changes(self):
        old = list(getattr(self.main_app, "selected_inputs", []) or [])
        new = list(self.pending)
        old_bases = {base_name(x) for x in old}
        new_bases = {base_name(x) for x in new}

        enabled = [d for d in new if base_name(d) not in old_bases]
        disabled = [d for d in old if base_name(d) not in new_bases]

        self.main_app.selected_inputs = new  # πρώτα η λίστα, γιατί το try_reopen_device την ελέγχει
        room_win = getattr(self.main_app, "room_window", None)

        if room_win:
            for d in disabled:
                self._close_device(room_win, d)
            if disabled:
                room_win.send_streams_announce()
            for d in enabled:
                QtCore.QTimer.singleShot(500, lambda d=d: room_win.try_reopen_device(d))

        self.accept()

    def on_refresh(self):
        force_winmm_refresh()  # ώστε το WinMM να ξαναδεί τις συσκευές
        self.main_app.refresh_midi_state()
        self.refresh_table()


class CreateLoopbackDialog(QtWidgets.QDialog):
    """Ζητά όνομα και δημιουργεί loopback endpoint (OK / Cancel)."""
    def __init__(self, main_app, parent=None):
        super().__init__(parent)
        self.main_app = main_app
        self.created_name = None
        self.ui = Ui_CreateLoopbackDialog()
        self.ui.setupUi(self)
        self.ui.nameEdit.setMaxLength(LB_NAME_MAX)
        self.ui.hintLabel.setText(f"English letters, digits, space, _ and - (max {LB_NAME_MAX} characters)")
        self.ui.buttonBox.accepted.connect(self._on_ok)
        self.ui.buttonBox.rejected.connect(self.reject)
        self.ui.nameEdit.setFocus()

    def _on_ok(self):
        ok, result = self.main_app.create_user_loopback(self.ui.nameEdit.text())
        if not ok:
            QMessageBox.warning(self, "Create Endpoint Pair", result)
            return                       # μένει ανοιχτό για διόρθωση
        self.created_name = result
        self.accept()


class LogSettingsDialog(QtWidgets.QDialog):
    """Παράθυρο με τικ για έλεγχο του τι εμφανίζεται πού."""
    peers_changed = QtCore.pyqtSignal()
    def __init__(self, room_window):
        super().__init__()
        self.room_window = room_window
        self.lm = room_window.log_manager
        self.ui = Ui_LogSettingsDialog()
        self.ui.setupUi(self)

        # αντίγραφο των ρυθμίσεων: γράφεται στο LogManager μόνο με Apply / OK
        self.pending = {}
        for cat in self.lm.CATEGORIES:
            self.pending[("cat", cat)] = dict(self.lm.routing[cat])
        for peer, route in self.lm.peer_routing.items():
            self.pending[("peer", peer)] = dict(route)

        # Πίνακας: γραμμές = κατηγορίες, στήλες = cmd/room/file (headers στο logsettings.ui)
        self.ui.logTable.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)

        # File controls
        import os as _os
        self.ui.fileButton.setText("Stop Saving" if self.lm.file_enabled else "Start Saving to File...")
        self.ui.fileButton.clicked.connect(self.toggle_file)
        self.ui.fileLabel.setText(_os.path.basename(self.lm.file_path) if (self.lm.file_enabled and self.lm.file_path) else "(no file)")

        # Κουμπιά κάτω δεξιά
        self.ui.okButton.clicked.connect(self.accept_changes)
        self.ui.applyButton.clicked.connect(self.apply_changes)
        self.ui.cancelButton.clicked.connect(self.reject)
        # δυναμική ενημέρωση όταν μπαίνουν/φεύγουν χρήστες
        self.peers_changed.connect(self.sync_peers)
        self.lm.peer_listener = self.peers_changed.emit
        self.finished.connect(self._detach_listener)
        self.refresh_table()

    def refresh_table(self):
        self.ui.logTable.setRowCount(0)

        for (kind, name), route in self.pending.items():
            label = name if kind == "cat" else f"PEER: {name}"

            row = self.ui.logTable.rowCount()
            self.ui.logTable.insertRow(row)

            item = QtWidgets.QTableWidgetItem(label)
            item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
            self.ui.logTable.setItem(row, 0, item)

            for col, dest in enumerate(["cmd", "room", "file"], start=1):
                chk = QtWidgets.QCheckBox()
                chk.setChecked(route.get(dest, False))
                chk.stateChanged.connect(
                    lambda state, r=route, d=dest: r.update({d: state == QtCore.Qt.Checked})
                )
                cell = QtWidgets.QWidget()
                l = QtWidgets.QHBoxLayout(cell)
                l.addWidget(chk)
                l.setAlignment(QtCore.Qt.AlignCenter)
                l.setContentsMargins(0, 0, 0, 0)
                self.ui.logTable.setCellWidget(row, col, cell)

    def apply_changes(self):
        """Γράφει τις ρυθμίσεις στο LogManager και μένει στο παράθυρο."""
        for (kind, name), route in self.pending.items():
            target = self.lm.routing.get(name) if kind == "cat" else self.lm.peer_routing.get(name)
            if target is not None:
                target.update(route)

    def accept_changes(self):
        self.apply_changes()
        self.accept()

    def toggle_file(self):
        import os
        if self.lm.file_enabled:
            self.lm.stop_file()
            self.ui.fileButton.setText("Start Saving to File...")
            self.ui.fileLabel.setText("(no file)")
        else:
            fname, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save log as .log file",
                f"midirooms_log_{_dt.now().strftime('%Y%m%d_%H%M%S')}.log",
                "Log Files (*.log)"
            )
            if fname:
                if not os.path.splitext(fname)[1]:
                    fname += ".log"           # no extension typed -> .log
                self.lm.start_file(fname)
                self.ui.fileButton.setText("Stop Saving")
                self.ui.fileLabel.setText(fname.split("/")[-1])

    def sync_peers(self):
        """Προσθέτει/αφαιρεί γραμμές peers χωρίς να χαθούν οι μη εφαρμοσμένες αλλαγές."""
        for peer, route in self.lm.peer_routing.items():
            if ("peer", peer) not in self.pending:
                self.pending[("peer", peer)] = dict(route)
        for key in [k for k in self.pending if k[0] == "peer" and k[1] not in self.lm.peer_routing]:
            del self.pending[key]
        self.refresh_table()

    def _detach_listener(self, *_):
        self.lm.peer_listener = None

class RoomSettingsWindow(QMainWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.ui = Ui_roomSettingsWindow()
        self.ui.setupUi(self)
        self.setWindowTitle("MIDIRooms Create Room")

        self.ui.cancelButton.clicked.connect(self.close)
        self.ui.createRoomButton.clicked.connect(self.accept_settings)
        self.ui.roomNameLineEdit.returnPressed.connect(self.accept_settings)   # Enter = Create Room
        self.ui.roomNameLineEdit.setFocus()                                   # the cursor starts in the name field

    def showEvent(self, event):
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, lambda: (self.activateWindow(), self.ui.roomNameLineEdit.setFocus(QtCore.Qt.OtherFocusReason)))


    def accept_settings(self):
        room_name = self.ui.roomNameLineEdit.text().strip()
        max_participants = self.ui.maxParticipantsSpinBox.value()
        recording_enabled = self.ui.recordingCheckBox.isChecked()

        if not room_name:
            QMessageBox.warning(self, "Error", "Please enter a room name")
            return
        if not self.parent().username:
            QMessageBox.warning(self, "No Username", "Username not initialized.")
            return

        if self.parent():
            self.parent().ensure_vmidi_bridge()
            self.parent().selected_room = room_name
            self.parent().max_participants = max_participants
            self.parent().recording_enabled = recording_enabled
            self.parent().hide()
            self.parent().room_window = RoomWindow(self.parent(), room_name=room_name, is_creator=True)
            self.parent().room_window.show()
            self.parent().room_window.add_user_ui(self.parent().username)
            asyncio.get_event_loop().create_task(self.parent().room_window.start_webrtc())

        self.close()

class MidiUserApp(QMainWindow):
    def __init__(self):
        super().__init__()
        import os
        import re
        self.ui = Ui_MainWindow()
        self.ui.setupUi(self)
        self.username = ""
        self.selected_room = "lobby"
        self.selected_inputs = []
        self.ui.joinRoomButton.clicked.connect(lambda: asyncio.create_task(self.connect_to_room()))
        self.ui.serverListWidget.itemDoubleClicked.connect(lambda item: asyncio.create_task(self.connect_to_room()))
        self.ui.createRoomButton.clicked.connect(self.open_room_settings)
        self.ui.actionMIDIsettings.triggered.connect(self.open_settings_window)
        asyncio.get_event_loop().create_task(self.listen_for_rooms())
        self.ws = None
        self.room_window = None
        self.room_leader = None
        # ---- MIDIrooms auto-routing state ----
        self.remote_port_pool = [f"MIDIrooms_Remote_{i}" for i in range(1, 65)]
        # ---- virtualMIDI bridge ----
        self.vmidi = None
        self.created_vmidi_ports = set()  # all ports created via bridge (local + remote)
        self.user_loopbacks = []          # loopback endpoints που δημιούργησε ο χρήστης (μόνο τα ονόματα)
        self.vmidi_pool = []              # τα remote slots (ports) που δημιουργήθηκαν στην εκκίνηση
        self.metronome_port_name = None
        self.pid = os.getpid()
        self.routing_config = getattr(self, "routing_config", {})
        self.locked_routes = getattr(self, "locked_routes", set())
        self.seen_streams = getattr(self, "seen_streams", set())
        self.stream_meta = getattr(self, "stream_meta", {})
        self.stream_pretty = getattr(self, "stream_pretty", {})
        self.stream_portname = getattr(self, "stream_portname", {})
        self.sticky_slots = {}            # (χρήστης, stream) -> όνομα slot που πήρε την τελευταία φορά
        self.ensure_vmidi_bridge()
        self.instance_suffix = f"{os.getpid() % 100:02d}"

    def debug_dump_midi_ports(self, label=""):
        try:
            ins = mido.get_input_names()
        except Exception as e:
            ins = [f"<error reading inputs: {e}>"]

        try:
            outs = mido.get_output_names()
        except Exception as e:
            outs = [f"<error reading outputs: {e}>"]

        print(f"\n===== MIDI PORT SNAPSHOT {label} =====")
        print("CREATED BY APP:")
        for x in sorted(getattr(self, "created_vmidi_ports", set())):
            print("  APP:", x)

        print("INPUTS:")
        for x in ins:
            print("  IN :", x)

        print("OUTPUTS:")
        for x in outs:
            print("  OUT:", x)

        print("=====================================\n")

    def _create_port_fallback(self, name: str, settle: float = 0.3):
        """Δημιουργεί port· αν το όνομα υπάρχει ήδη στο σύστημα (π.χ. ανενεργό port από προηγούμενο run
        που το κρατά ακόμα ένα DAW), δοκιμάζει ένα εναλλακτικό όνομα. Επιστρέφει το όνομα ή None."""
        suf = self._suffix()
        for cand in (name, f"{name[:27]}_{suf}"[:31], f"{name[:25]}_{suf}x"[:31]):
            if self.vmidi.create(cand, settle=settle):
                return cand
        return None

    def init_vmidi_pool(self):
        """
        Δημιουργεί ΟΛΑ τα virtual ports ΜΙΑ φορά, στην εκκίνηση της εφαρμογής, ΠΡΙΝ ανοίξει
        οποιαδήποτε MIDI είσοδος και πριν ανοίξει DAW.
        Λόγος: στα Windows MIDI Services, ports του teVirtualMIDI που δημιουργούνται ενώ υπάρχει ήδη
        ανοιχτή σύνδεση στο endpoint (π.χ. μια loopMIDI είσοδος ή ένα DAW) ΔΕΝ είναι ορατά σε αυτές
        τις συνδέσεις και δεν παραδίδουν MIDI.
        """
        if getattr(self, "_pool_ready", False):
            return
        self.ensure_vmidi_bridge()
        if not getattr(self, "vmidi", None):
            print("❌ vmidi bridge not running; cannot create the port pool.")
            return

        print("🔧 Creating virtual MIDI ports (once, at startup)...")
        met = self._create_port_fallback(METRONOME_PORT_NAME)
        if met:
            self.metronome_port_name = met
            self.created_vmidi_ports.add(met)
            print(f"✅ Metronome port: {met}")
        else:
            print("❌ Could not create the metronome port")

        for i in range(1, VMIDI_POOL_SIZE + 1):
            name = self._create_port_fallback(f"{PORT_PREFIX}{i:04d}")
            if name:
                self.vmidi_pool.append(name)
                self.created_vmidi_ports.add(name)
            else:
                print(f"❌ Could not create pool port #{i}")

        for lb in self._load_user_loopbacks():
            if lb not in self.user_loopbacks and "sfx" in self.vmidi.create_pair(lb, LB_SEND_SUFFIX, LB_RECV_SUFFIX, settle=0.2):
                self.user_loopbacks.append(lb)
                print(f"✅ User loopback restored: {lb}")
            else:
                print(f"❌ Could not restore user loopback: {lb}")

        self._pool_ready = True
        self._load_sticky()
        print(f"✅ vmidi pool ready: {self.vmidi_pool}")

    # ---- Loopback endpoints του χρήστη ------------------------------------------------------
    def _user_loopbacks_path(self):
        import os
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), USER_LOOPBACKS_FILE)

    def _load_user_loopbacks(self):
        try:
            with open(self._user_loopbacks_path(), "r", encoding="utf-8") as f:
                names = json.load(f)
            return [n for n in names if isinstance(n, str) and n]
        except FileNotFoundError:
            return []
        except Exception as e:
            print("⚠️ user loopbacks load failed:", e)
            return []

    def _save_user_loopbacks(self):
        try:
            with open(self._user_loopbacks_path(), "w", encoding="utf-8") as f:
                json.dump(self.user_loopbacks, f, ensure_ascii=False)
        except Exception as e:
            print("⚠️ user loopbacks save failed:", e)

    def validate_loopback_name(self, raw):
        """Επιστρέφει (καθαρό_όνομα, None) ή (None, μήνυμα_σφάλματος)."""
        name = re.sub(r"\s+", " ", (raw or "").strip())
        if not name:
            return None, "Please enter a name."
        if len(name) > LB_NAME_MAX:
            return None, f"The name is too long (max {LB_NAME_MAX} characters)."
        if not re.fullmatch(r"[A-Za-z0-9 _\-]+", name):
            return None, "Use only English letters, digits, spaces, '_' and '-'."
        if name.upper().startswith(PORT_PREFIX):
            return None, f"Names starting with {PORT_PREFIX} are reserved."
        low = name.lower()
        taken = {x.lower() for x in self.user_loopbacks} | {x.lower() for x in self.created_vmidi_ports}
        try:
            taken |= {display_name(n).lower() for n in mido.get_input_names()}
        except Exception:
            pass
        if low in taken:
            return None, "This name is already in use."
        return name, None

    def create_user_loopback(self, raw):
        """Δημιουργεί loopback endpoint. Επιστρέφει (True, όνομα) ή (False, μήνυμα)."""
        name, err = self.validate_loopback_name(raw)
        if err:
            return False, err
        self.ensure_vmidi_bridge()
        if not getattr(self, "vmidi", None):
            return False, "The MIDI helper is not running."
        resp = self.vmidi.create_pair(name, LB_SEND_SUFFIX, LB_RECV_SUFFIX, settle=0.5)
        if not resp.startswith("OK"):
            return False, "Windows MIDI Services could not create the endpoint pair (see the log of the helper)."
        if resp.startswith("OK exists"):
            return False, "This name is already in use."
        if "sfx" not in resp:
            self.vmidi.close(name)          # ο παλιός helper έφτιαξε ζεύγος (MR)/(DAW): το αφαιρούμε
            return False, "The wms helper is outdated. Rebuild it (dotnet publish) and copy it to the wms folder."
        self.user_loopbacks.append(name)
        self._save_user_loopbacks()
        print(f"✅ User loopback created: {name}")
        return True, name

    def delete_user_loopback(self, name):
        if name not in self.user_loopbacks:
            return False
        ok = True
        if getattr(self, "vmidi", None):
            ok = self.vmidi.close(name)
        self.user_loopbacks.remove(name)
        self._save_user_loopbacks()
        print(f"♻️ User loopback deleted: {name} (helper ok={ok})")
        return ok

    STICKY_FILE = "sticky_ports.json"

    def _sticky_path(self):
        import os
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), self.STICKY_FILE)

    def _load_sticky(self):
        """Φορτώνει τις προηγούμενες αντιστοιχίσεις (χρήστης, stream) -> slot, αν υπάρχουν."""
        try:
            with open(self._sticky_path(), "r", encoding="utf-8") as f:
                rows = json.load(f)
            self.sticky_slots = {(u, st): slot for u, st, slot in rows if slot in self.vmidi_pool}
            if self.sticky_slots:
                print(f"📌 Sticky ports loaded: {self.sticky_slots}")
        except FileNotFoundError:
            self.sticky_slots = {}
        except Exception as e:
            print("⚠️ sticky ports load failed:", e)
            self.sticky_slots = {}

    def _save_sticky(self):
        try:
            rows = [[u, st, slot] for (u, st), slot in self.sticky_slots.items()]
            with open(self._sticky_path(), "w", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False)
        except Exception as e:
            print("⚠️ sticky ports save failed:", e)

    def allocate_vmidi_slot(self, key=None):
        """Επιστρέφει ένα ελεύθερο port του pool (ή None).
        Με key=(χρήστης, stream): αν αυτή η συσκευή είχε πάρει ξανά slot και είναι ελεύθερο, παίρνει το ίδιο.
        Αλλιώς προτιμάται slot που δεν είναι δεσμευμένο για κάποιον άλλον (ώστε να μη χαθεί η θύρα
        ενός χρήστη που λείπει προσωρινά)."""
        used = {r.get("vmidi") for r in self.routing_config.values()}
        sticky = getattr(self, "sticky_slots", {})

        if key is not None:
            preferred = sticky.get(key)
            if preferred in self.vmidi_pool and preferred not in used:
                return preferred

        reserved = {slot for k, slot in sticky.items() if k != key}
        free = [n for n in self.vmidi_pool if n not in used]
        choice = next((n for n in free if n not in reserved), None) or (free[0] if free else None)

        if choice and key is not None:
            for k in [k for k, v in sticky.items() if v == choice and k != key]:
                sticky.pop(k)          # το slot ξαναχρησιμοποιείται: η παλιά δέσμευση ακυρώνεται
            sticky[key] = choice
            self._save_sticky()
        return choice

    def ensure_vmidi_bridge(self):
        if getattr(self, "vmidi", None):
            return
        try:
            import os
            base_dir = os.path.dirname(os.path.abspath(__file__))
            wms_exe = os.path.join(base_dir, "wms", "midiroomsports_wms.exe")
            exe_path = wms_exe if os.path.exists(wms_exe) else os.path.join(base_dir, "midiroomsports.exe")
            print("DEBUG helper exe path:", exe_path)
            extra = ["--nosweep"] if os.environ.get("MIDIROOMS_NOSWEEP") else []
            self.vmidi = VirtualMidiBridge(exe_path, extra)
            print("✅ vmidi bridge started")
        except Exception as e:
            self.vmidi = None
            print("❌ Could not start midiroomsports.exe:", e)

    def refresh_username_label(self):
        self.ui.usernameDisplay.setText(f"User: {self.username or '-'}")

    def sanitize_vmidi_name(self, s: str, max_len: int = 31) -> str:
        s = (s or "").strip()
        s = re.sub(r"[^A-Za-z0-9_]+", "_", s)
        s = re.sub(r"_+", "_", s).strip("_")
        return (s[:max_len] or "midiport")

    def _tag(self, s: str, n: int) -> str:
        s = re.sub(r"[^A-Za-z0-9]+", "", (s or "").strip()).lower()
        return (s[:n] or "x")

    def _dev_tag(self, dev_name: str, n: int = 4) -> str:
        dn = (dev_name or "").lower()
        if "mpk" in dn: return "mpk"
        if "akai" in dn: return "akai"
        if "launchkey" in dn: return "lk"
        if "novation" in dn: return "nov"
        if "keyboard" in dn or "key" in dn: return "key"
        if "pad" in dn: return "pad"
        if "drum" in dn: return "drm"
        return self._tag(dev_name, n)

    def _stream_idx(self, stream_id: str, fallback: int = 1) -> int:
        m = re.search(r"_(\d+)$", stream_id or "")
        return int(m.group(1)) if m else fallback

    def _short_user(self, username: str, n: int = 8) -> str:
        return self._tag(username or "user", n)

    def _short_dev(self, dev_name: str, n: int = 4) -> str:
        return self._dev_tag(dev_name, n)

    def _suffix(self) -> str:
        s = getattr(self, "instance_suffix", "X")
        s = re.sub(r"[^A-Za-z0-9]+", "", str(s))[:2]
        return s or "X"

    def make_local_port_name_default(self) -> str:
        user = self._short_user(getattr(self, "username", "") or "user", 8)
        suf = self._suffix()
        return f"{user}_main_{suf}"[:31]

    def make_remote_port_name(self, sender: str, device: str, stream_id: str) -> str:
        user = re.sub(r"[^A-Za-z0-9]+", "", sender or "user")[:10] or "user"
        dev = re.sub(r"[^A-Za-z0-9]+", "_", display_name(device)).strip("_") or "midi"
        return f"{user}_{dev}"[:PORT_BASE_MAX]

    def open_remote_port(self, key, device):
        """Δημιουργεί loopback ζεύγος για (χρήστης, stream). Επιστρέφει το όνομα ή None."""
        self.ensure_vmidi_bridge()
        if not getattr(self, "vmidi", None):
            return None
        sender, stream = key
        base = self.make_remote_port_name(sender, device, stream)
        name, n = base, 2
        while name in self.created_vmidi_ports:
            suffix = f"_{n}"
            name = base[:PORT_BASE_MAX - len(suffix)] + suffix
            n += 1
        # ασύγχρονα: το όνομα δεσμεύεται αμέσως, το CREATE εκτελείται από το νήμα του bridge (FIFO πριν από τα SEND)
        self.created_vmidi_ports.add(name)
        self.vmidi.create_async(name, settle=0.2)
        return name

    def close_remote_port(self, name):
        if not name or name == getattr(self, "metronome_port_name", None):
            return
        if getattr(self, "vmidi", None) and name in self.created_vmidi_ports:
            self.vmidi.close_async(name)
            self.created_vmidi_ports.discard(name)
            print(f"♻️ Closed port {name}")

    def make_stream_id(self, dev_name: str, idx: int) -> str:
        base = "".join(c if c.isalnum() else "_" for c in (display_name(dev_name) or "device")).strip("_")
        base = "_".join(base.split("_"))
        base = base[:24] if base else f"dev{idx}"
        return f"{base}_{idx}"

    async def handle_offer(self, data):
        return

        print("📩 handle_offer called for", self.username)

        # ensure pc exists
        if not self.room_window.pc:
            print("⚠️ handle_offer called before PC initialized!")
        else:
            print("📩 handle_offer using existing PC:", self.room_window.pc)

        desc = RTCSessionDescription(sdp=data["sdp"], type="offer")
        await self.room_window.pc.setRemoteDescription(desc)
        print("📡 Remote description set (offer)")

        answer = await self.room_window.pc.createAnswer()
        await self.room_window.pc.setLocalDescription(answer)
        print("📡 Local answer created")

        await self.ws.send(json.dumps({
            "type": "answer",
            "room": data["room"],
            "sdp": self.room_window.pc.localDescription.sdp,
            "sdpType": self.room_window.pc.localDescription.type
        }))
        print("📤 Sent ANSWER to server")

    async def handle_answer(self, data):
        return

        print("📩 handle_answer called for", self.username)
        desc = RTCSessionDescription(sdp=data["sdp"], type=data.get("sdpType", "answer"))
        await self.room_window.pc.setRemoteDescription(desc)
        print("📡 Remote description set (answer)")

    async def handle_candidate(self, data):
        return

        print("📩 handle_candidate called for", self.username)
        from aiortc import RTCIceCandidate
        c = data.get("candidate")
        if c and self.room_window.pc:
            ice = RTCIceCandidate(
                sdpMid=c.get("sdpMid"),
                sdpMLineIndex=c.get("sdpMLineIndex"),
                candidate=c.get("candidate")
            )
            await self.room_window.pc.addIceCandidate(ice)
            print("🧊 Added remote ICE candidate")

    async def listen_for_rooms(self):
        while True:
            try:
                _kw = {}
                if tcp_punch is not None:
                    _rs = await asyncio.get_event_loop().run_in_executor(None, tcp_punch.connect_reusable, SIGNALING_SERVER)
                    if _rs is not None:
                        _kw["sock"] = _rs      # socket με SO_REUSEADDR από την αρχή (απαραίτητο στα Windows για το TCP punch)
                async with websockets.connect(SIGNALING_SERVER, ping_interval=20, ping_timeout=60, compression=None, **_kw) as ws:
                    self.ws = ws
                    self.tcp_public_ep = None          # το στέλνει ο server (your_endpoint)
                    try:
                        la = ws.local_address
                        self.tcp_local_ip, self.tcp_local_port = la[0], la[1]
                        if tcp_punch is not None:
                            tcp_punch.prepare_existing_socket(ws.transport.get_extra_info("socket"))
                    except Exception as e:
                        self.tcp_local_port = None
                        print("⚠️ could not read the local port of the server connection:", e)
                    await ws.send(json.dumps({
                        "type": "hello",
                        "user": self.username or "Unknown"
                    }))

                    # Αν είμαστε ήδη μέσα σε δωμάτιο (reconnect), ο server μας έχει ξεχάσει
                    # (το αφαιρεί στο finally). Ξαναμπαίνουμε και ξαναστέλνουμε τα streams.
                    rw = self.room_window
                    if rw and not getattr(rw, "_left", False):
                        print(f"🔁 Reconnected — re-joining room '{rw.room_name}'")
                        await ws.send(json.dumps({
                            "type": "join",
                            "room": rw.room_name,
                            "user": self.username
                        }))
                        QtCore.QTimer.singleShot(500, rw.send_streams_announce)

                    async for message in ws:
                        data = json.loads(message)
                        if data.get("type") == "clock_sync_reply":
                            if self.room_window:
                                self.room_window.handle_clock_sync(data)
                            continue
                        if data.get("tcp_midi") or data.get("tcp_relay"):
                            if self.room_window:
                                self.room_window.on_midi_message(json.dumps(data))
                            continue
                        if data.get("type") == "room_list":
                            rooms = data.get("rooms", [])
                            QtCore.QMetaObject.invokeMethod(
                                self,
                                "_update_room_list",
                                QtCore.Qt.QueuedConnection,
                                QtCore.Q_ARG(list, rooms)
                            )
                        elif data.get("type") == "user_list":
                            users = data.get("users", [])
                            if self.room_window:
                                # Update current connected users
                                self.room_window.update_user_list(users, data.get("ips"))

                        elif data["type"] == "leader":
                            leader = data.get("leader")
                            if self.room_window and data.get("room") == self.room_window.room_name:
                                self.room_leader = leader
                                self.room_window.update_leader_ui(leader)

                        elif data["type"] == "kicked":
                            if self.room_window and data.get("room") == self.room_window.room_name:
                                by = data.get("by", "leader")
                                QMessageBox.warning(self.room_window, "Kicked", f"You were kicked by {by}.")
                                self.room_window.leave_room()
                        elif data["type"] == "your_endpoint":
                            self.tcp_public_ep = (data.get("ip"), data.get("port"))
                        elif data["type"] in ("offer", "answer") or (data["type"] == "candidate" and data.get("tcp")):
                            if self.room_window:
                                asyncio.ensure_future(self.room_window.p2p_on_signal(data))


            except Exception as e:
                print("listen_for_rooms error:", e)
            await asyncio.sleep(2)  # retry

    @QtCore.pyqtSlot(list)
    def _update_room_list(self, rooms):
        self.ui.serverListWidget.clear()
        self.ui.serverListWidget.addItems(rooms)

    async def connect_to_room(self):
        if not self.username:
            QMessageBox.warning(self, "No Username", "Username not initialized.")
            return

        selected = self.ui.serverListWidget.selectedItems()
        if not selected:
            QMessageBox.warning(self, "No Room", "Please select a room first.")
            return

        self.selected_room = selected[0].text()
        self.ensure_vmidi_bridge()

        self.hide()
        self.room_window = RoomWindow(self, room_name=self.selected_room, is_creator=False)
        self.room_window.show()
        self.room_window.add_user_ui(self.username)

        loop = asyncio.get_event_loop()
        loop.create_task(self.room_window.start_webrtc())
        await asyncio.sleep(0.2)

    def refresh_midi_state(self):
        print("🔄 Refreshing MIDI state...")

        # Close cached Python-side mido outputs to virtual ports.
        # This does NOT close/destroy the virtual ports themselves.
        try:
            if getattr(self, "vmidi", None):
                for name, out in list(self.vmidi.output_cache.items()):
                    try:
                        out.close()
                    except Exception:
                        pass
                self.vmidi.output_cache.clear()
        except Exception as e:
            print("⚠️ refresh_midi_state output cache cleanup error:", e)

        try:
            print("INPUTS after refresh:", mido.get_input_names())
            print("OUTPUTS after refresh:", mido.get_output_names())
        except Exception as e:
            print("⚠️ refresh_midi_state mido query error:", e)

        print("✅ MIDI state refresh done")
    def open_settings_window(self):
        self.settings_window = SettingsWindow(self)
        self.settings_window.show()

    def open_room_settings(self):
        dlg = RoomSettingsWindow(self)
        dlg.show()

    def closeEvent(self, event):
        # Close ALL vmidi ports we created (local + remote)
        try:
            if getattr(self, "vmidi", None):
                for name in list(self.created_vmidi_ports):
                    try:
                        self.vmidi.close(name)
                    except Exception:
                        pass
                self.created_vmidi_ports.clear()

                try:
                    self.vmidi.shutdown()
                except Exception:
                    pass
        except Exception:
            pass

        event.accept()
        QtWidgets.QApplication.quit()


class SettingsWindow(QWidget):
    def __init__(self, main_app=None):
        super().__init__()
        self.ui = Ui_SettingsForm()
        self.ui.setupUi(self)
        self.setWindowTitle("MIDIRooms MIDI Settings")
        self.main_app = main_app
        self.ui.okButton.clicked.connect(self.apply_settings)
        self.ui.cancelButton.clicked.connect(self.close)
        self.ui.refreshButton.clicked.connect(self.refresh_devices)
        self.load_midi_devices()

    def load_midi_devices(self, checked=None):
        import mido
        from PyQt5 import QtCore, QtWidgets

        self.ui.inputsList.clear()

        created = getattr(self.main_app, "created_vmidi_ports", set()) if self.main_app else set()

        # Only show REAL inputs (exclude our created ports)
        input_names = [
            n for n in mido.get_input_names()
            if n not in created
            and not is_internal_port(n)
            and not n.lower().startswith("midirooms.")
        ]

        if checked is not None:
            selected_inputs = checked
        else:
            selected_inputs = getattr(self.main_app, "selected_inputs", []) or []
        selected_bases = {base_name(x) for x in selected_inputs}

        for disp_name, name in device_choices(input_names):
            item = QtWidgets.QListWidgetItem(disp_name)
            item.setData(QtCore.Qt.UserRole, name)     # πραγματικό όνομα (για το άνοιγμα της συσκευής)
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            checked = name in selected_inputs or base_name(name) in selected_bases
            item.setCheckState(QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked)
            self.ui.inputsList.addItem(item)

    def showEvent(self, event):
        super().showEvent(event)
        if self.main_app:
            self.main_app.refresh_midi_state()
        self.load_midi_devices()

    def _get_checked_inputs_from_ui(self) -> list[str]:
        selected = []
        for i in range(self.ui.inputsList.count()):
            item = self.ui.inputsList.item(i)
            if item.checkState() == QtCore.Qt.Checked:
                selected.append(item.data(QtCore.Qt.UserRole) or item.text())
        return selected

    def refresh_devices(self):
        keep = self._get_checked_inputs_from_ui()  # κρατάμε ό,τι έχετε τσεκάρει αυτή τη στιγμή
        if self.main_app:
            self.main_app.refresh_midi_state()
        self.load_midi_devices(checked=keep)

    def apply_settings(self):
        selected_inputs = self._get_checked_inputs_from_ui()
        if self.main_app:
            self.main_app.selected_inputs = selected_inputs
            self.main_app.midi_service_was_refreshed = True
            self.main_app.midi_refresh_time = time.time()
        self.close()


def _opt_out_of_timer_throttling():
    """Windows 10 (2004+) / 11: το timeBeginPeriod ισχύει ανά διεργασία και αγνοείται όταν το παράθυρο δεν είναι
    μπροστά (ελαχιστοποιημένο/καλυμμένο), οπότε οι timers πέφτουν στα ~15,6 ms (στις δοκιμές 1/12: lateness ~11 ms
    αντί για ~1 ms). Εδώ η διεργασία δηλώνει ότι ΔΕΝ θέλει ούτε αυτό το throttling ούτε EcoQoS στο παρασκήνιο."""
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

        EXEC_SPEED, IGNORE_TIMER_RES = 0x1, 0x4
        st = PROCESS_POWER_THROTTLING_STATE(1, EXEC_SPEED | IGNORE_TIMER_RES, 0)    # StateMask 0 = opt-out
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        ok = k32.SetProcessInformation(k32.GetCurrentProcess(), 4, ctypes.byref(st), ctypes.sizeof(st))   # 4 = ProcessPowerThrottling
        print("⏱️ timer-resolution/EcoQoS throttling opt-out:", "OK" if ok else f"failed (WinError {ctypes.GetLastError()})")
    except Exception as e:
        print("⚠️ timer throttling opt-out δεν εφαρμόστηκε:", e)


if __name__ == "__main__":
    # ---- crash logging ----
    # Το PyQt5 τερματίζει ΟΛΗ την εφαρμογή (qFatal) αν ένα slot πετάξει exception.
    # Με custom excepthook το exception τυπώνεται/γράφεται και η εφαρμογή συνεχίζει.
    # Το faulthandler γράφει στο αρχείο και τα native crashes (π.χ. μέσα στο rtmidi).
    import faulthandler, traceback, os as _os
    _log_dir = _os.path.dirname(_os.path.abspath(__file__))
    _crash_log = open(_os.path.join(_log_dir, "midirooms_crash.log"), "a")
    faulthandler.enable(_crash_log)

    def _excepthook(t, v, tb):
        traceback.print_exception(t, v, tb)
        try:
            with open(_os.path.join(_log_dir, "midirooms_error.log"), "a") as f:
                f.write(f"\n--- {datetime.now()} ---\n")
                traceback.print_exception(t, v, tb, file=f)
        except Exception:
            pass
    sys.excepthook = _excepthook

    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    import ctypes
    ctypes.windll.winmm.timeBeginPeriod(1)   # set timer resolution to 1 ms
    _opt_out_of_timer_throttling()
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)

    dlg = UsernameDialog()
    if dlg.exec_() != QtWidgets.QDialog.Accepted:
        sys.exit(0)

    window = MidiUserApp()
    window.username = dlg.username
    window.refresh_username_label()
    window.init_vmidi_pool()      # δημιουργία ΟΛΩΝ των virtual ports πριν ανοίξει οποιαδήποτε είσοδος
    window.show()
    STALL_WD.start(window.username)   # διαγνωστικό: καταγραφή stalls του κύριου νήματος

    with loop:
        loop.run_forever()
    ctypes.windll.winmm.timeEndPeriod(1)

    # Τερματισμός χωρίς destructors: αν κάποιο MIDI input δεν έκλεισε σωστά (_zombie_ports),
    # ο destructor του RtMidi θα έκανε διπλό delete και θα κρασάριζε τη διεργασία.
    try:
        sys.stdout.flush()
    except Exception:
        pass
    _os._exit(0)