# ================================================================
#  CAN Chamber Monitor — main.py
#  Dynolt Technologies Pvt. Ltd.
# ================================================================

"""
Created on Wed Jan 21 12:56:46 2026
@author: JebinDynolt

=================================================
ver 2.1.1 (minor)
    -added debug per dut
    -Suppress old-round serial sessions after round advance
      _old_round_serials captures active serials before round closes
      Suppress window starts on first CAN frame after advance
      Old serials blocked for 10s — prevents control card
      retransmissions from creating phantom 1KB sessions
      New serials (not in previous round) unaffected — log immediately



ver 2.1.0 (major)
    Round-based logging
    - Per-day round folders: <date>/Round_N/Serial_XXXX.csv
    - ChamberWatcher polls chamber folder every 15s for new
      __Results files; each new file advances the round
    - RoundManager persists state in active_round.json —
      CAN restarts never lose or advance the round
    - 3 DB files: master_burnin_db.csv, daily_burnin_db.csv,
      round_burnin_db.csv
    - Round number exposed in UI via /api/gui

    Bugs:
    -Fixed duplicate serials per round
    -Stale data getting created (old round serials with 1kb) --fixed v2.1.1

    UI
    -Running , connected count
    -Round number
    -Last can update for each slot

ver 2.0.3(minor)
    added fault display
    data input divided it into 2 channels

ver 2.0.1(minor)
    ui: added temperature display
    increased no: of slots to 48
    increased id size (more accommodation of duts 16->256)

ver 2.0.0(major)
    Simplified — watchdog, threading locks, and reconnect logic removed.
    Session closes automatically when a new charger is detected on the same slot.
    UI look improved
    Fixes over v1.0.1:
        Frame flags split per channel — ch1 uses F1/F2, ch2 uses F3/F4.
        board_no = 0 rejected correctly.
        handle_message wrapped in try/except — CAN thread never dies silently.
        bus.recv exception continues the loop instead of breaking the thread.

ver 1.3.2
    Bug Fix — CAN thread silent death (UI freeze)
    Bug Fix — Watchdog / CAN thread race condition
    Bug Fix — Guard logic (or -> and, per channel)
    Bug Fix — Stale charger data on slot reuse

ver 1.2.2
    Bug Fix — Stale charger data on slot reuse

ver 1.1.2
    Threading Bug — added lock for variant switcher

ver 1.0.2
    Logging — inactivity watchdog, threading lock, serial 0 rejected,
              frame flags fixed, CAN reconnect
    UI — watchdog tile reset, variant switch tile clear, teal colours
    Stability — crash-safe close, correct gui_data reference

ver 1.0.1
    UI — CAN status bar, active variant
    Logging — file handling for variants, timestamp added to database

====================command prompt===============

run web server
    uvicorn main:app --host 0.0.0.0 --port 8000   (network)
    uvicorn main:app                                (localhost)

cloudflared tunnel run burnin-chamber (path @ administrator)

disable firewall for private networks
make network type: private

obtain IP address (ipconfig)
enter the same IP in host, then access from other machine

note:
    1. Log interval based on chamber (currently 500 ms)
    2. Chamber should send all IDs — reflected on both channels

=================================================
"""

# cd C:\Users\Administrator\Downloads\pro_1\pro_1
# cloudflared.exe tunnel --url http://192.168.1.10:8000

import can
import can.interfaces.canalystii
import threading
import json
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import time
import os
import csv
from datetime import datetime


# ================= USER CONFIG ================= #

DUT_LIST = list(range(24))  # 24 controllers → 48 channels (ch1/ch2 per controller)

BASE_IDS_CH1 = {
    0xA1:  "STATUS",
    0xA2:  "FAULT",
    0xC1:  "Mains_Param",
    0xC2:  "DC_link_&_Temp",
    0xC3:  "Board_No",
    0xC4:  "Batt_Param",
    0xF1:  "PFC_Fault_cntr1",
    0xF2:  "LLC_Fault_cntr1",
    0xF3:  "PFC_Fault_cntr2",
    0xF4:  "LLC_Fault_cntr2",
}

BASE_IDS_CH2 = {
    0xA12: "STATUS",
    0xA22: "FAULT",
    0xC12: "Mains_Param",
    0xC22: "DC_link_&_Temp",
    0xC32: "Board_No",
    0xC42: "Batt_Param",
    0xF12: "PFC_Fault_cntr1",
    0xF22: "LLC_Fault_cntr1",
    0xF32: "PFC_Fault_cntr2",
    0xF42: "LLC_Fault_cntr2",
}

BITRATE = 500000

CSV_HEADER = [
    "TimeStamp",
    "Vbat", "Ibat", "Temp",
    "MainVol", "MainCur",
    "DC_link",
    "Status", "Fault",
    "DC_link_OV_cntr", "DC_link_UV_cntr",
    "Mains_OC_HW_cntr", "Mains_OC_WCOP_cntr",
    "Mains_OV_cntr", "Mains_UV_cntr",
    "PFC_didt_cntr", "Batt_didt_cntr",
    "Batt_OC_HW_cntr", "Batt_OC_WCOP_cntr",
    "Batt_OV_cntr", "Batt_UV_cntr",
    "Rev_Pol_cntr", "Temp2_Fault_cntr",
]

DEBUG_CAN_IDS = False
# DUTs to print when DEBUG_CAN_IDS = True. Empty set = print all.
# Formula: dut = (slot - 1) // 2  e.g. slot 11,12 → dut 5 or, (slot = dut*2 + 1 , slot + 1 )
DEBUG_DUT_FILTER = set()

# Chamber folder — parent that contains yyyy-m/m-d/ subfolders
CHAMBER_LOG_DIR_1 = r"D:\BI Test Data Records\1"
CHAMBER_LOG_DIR_2 = r"D:\BI Test Data Records\2"

# How often the watcher polls the chamber folder (seconds)
WATCHER_INTERVAL = 15

# How long to suppress old-round serials after round advance (seconds)
SUPPRESS_WINDOW = 10

# =============================================== #

def build_can_id(base_id: int, dut: int) -> int:
    return (base_id << 8) | dut

BASE_ROOT_1  = r"C:\Users\Administrator\OneDrive - Dynolt Technologies Pvt Ltd\Documents\CAN_Gateway\Chamber_1"
BASE_ROOT_2  = r"C:\Users\Administrator\OneDrive - Dynolt Technologies Pvt Ltd\Documents\CAN_Gateway\Chamber_2"

def get_active_variant(base_root):
    variant_file = os.path.join(base_root, "active_variant.txt")
    try:
        with open(variant_file, "r") as f:
            variant = f.read().strip()
            if not variant:
                raise ValueError("empty")
            return variant
    except Exception:
        return "DEFAULT/DEFAULT"


# ================================================================
#  RoundManager
# ================================================================

class RoundManager:

    def __init__(self, variant_root, variant, chamber_log_dir):
        self.variant_root     = variant_root
        self.variant          = variant
        self.chamber_log_dir  = chamber_log_dir
        self.state_file       = os.path.join(variant_root, "active_round.json")
        self.is_fresh         = False
        self.round            = 1
        self.date             = datetime.now().strftime("%d-%m-%Y")
        self.triggered_by     = ""
        self.seen_files       = set()
        self.round_opened_at  = ""
        self.round_started    = False
        # Only load/save state if the folder actually exists
        if os.path.isdir(variant_root):
            self._load()

    def _load(self):
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file) as f:
                    s = json.load(f)
                self.round           = s["round"]
                self.date            = s["date"]
                self.triggered_by    = s.get("triggered_by", "")
                self.seen_files      = set(s.get("seen_files", []))
                self.round_opened_at = s.get("round_opened_at", "")
                self.round_started   = s.get("round_started", False)
                print(f"[ROUND] Loaded  → Round {self.round}  ({self.date})  "
                      f"[{len(self.seen_files)} chamber files seen]")
                return
            except Exception as e:
                print(f"[ROUND] State file corrupt ({e}) — resetting to Round 1")
        self._init_fresh()

    def _init_fresh(self):
        """Called only when no valid state file exists."""
        self.round        = 1
        self.date         = datetime.now().strftime("%d-%m-%Y")
        self.triggered_by = ""
        self.round_opened_at = ""
        self.round_started   = False
        # Mark all currently existing __Results files as already seen
        # so they don't trigger spurious round advances on first start
        self.seen_files   = self._scan_chamber()
        self.is_fresh     = True
        self._save()
        print(f"[ROUND] Fresh start → Round 1  ({self.date})  "
              f"[{len(self.seen_files)} existing chamber files marked as seen]")

    def _scan_chamber(self):
        found = set()
        try:
            folders = set()

            # Always scan round start date folder
            d             = datetime.strptime(self.date, "%d-%m-%Y")
            start_folder  = os.path.join(self.chamber_log_dir,
                                f"{d.year}-{d.month}", f"{d.month}-{d.day}")
            if os.path.isdir(start_folder):
                folders.add(start_folder)

            # Also scan today's folder if date has changed
            now           = datetime.now()
            today_folder  = os.path.join(self.chamber_log_dir,
                                f"{now.year}-{now.month}", f"{now.month}-{now.day}")
            if os.path.isdir(today_folder):
                folders.add(today_folder)

            if not folders:
                folders.add(self.chamber_log_dir)

            for target in folders:
                for root, _, files in os.walk(target):
                    for fname in files:
                        if ("__Results" in fname
                                and fname.endswith(".xlsx")
                                and not fname.startswith("~$")):
                            found.add(fname)
        except Exception as e:
            print(f"[ROUND] Warning: chamber folder scan failed — {e}")
        return found

    def _save(self):
        try:
            with open(self.state_file, "w") as f:
                json.dump({
                    "variant":          self.variant,
                    "date":             self.date,
                    "round":            self.round,
                    "round_started":    self.round_started,
                    "round_opened_at":  self.round_opened_at,
                    "triggered_by":     self.triggered_by,
                    "seen_files":       sorted(self.seen_files),
                }, f, indent=2)
        except Exception as e:
            print(f"[ROUND] Warning: could not save state — {e}")

    def check_and_advance(self, force=False):
        """
        Scan chamber folder for new __Results files not yet seen.
        Advances round once per new file.
        If force=True, advances immediately without scanning (manual trigger).
        Returns list of new filenames that triggered advances (empty = no change).
        Called from ChamberWatcher thread — only updates state and saves json.
        Actual logger reset is done by CAN thread via _round_advance_pending flag.
        """
        if force:
            today = datetime.now().strftime("%d-%m-%Y")
            if today != self.date:
                self.round = 1
                self.date  = today
            else:
                self.round += 1
            self.triggered_by    = "manual"
            self.round_opened_at = ""
            self.round_started   = False
            self._save()
            print(f"[ROUND] Manual advance → Round {self.round}  ({self.date})")
            return ["manual"]

        current   = self._scan_chamber()
        new_files = sorted(current - self.seen_files)

        if not new_files:
            return []

        for fname in new_files:
            today = datetime.now().strftime("%d-%m-%Y")
            if today != self.date:
                # New calendar date — round counter resets
                self.round = 1
                self.date  = today
            else:
                self.round += 1

            self.triggered_by    = fname
            self.round_opened_at = ""
            self.round_started   = False
            self.seen_files.add(fname)
            print(f"[ROUND] Chamber file detected : {fname}")
            print(f"[ROUND] Advanced → Round {self.round}  ({self.date})")

        self._save()
        return new_files

    @property
    def round_dir(self):
        return os.path.join(self.variant_root, self.date, f"Round_{self.round}")

    def mark_started(self):
        """Called when first charger connects in this round.
        Starts the round timer from this moment.
        Subsequent calls are no-ops.
        """
        if not self.round_started:
            self.round_opened_at = datetime.now().isoformat()
            self.round_started   = True
            self._save()
            print(f"[ROUND] First charger connected — round timer started")


# ================================================================
#  CSVLogger
#
#  No locks — single CAN thread is the only writer.
#  Session folder (round + date) is locked at session open time.
#  Session closes when a new serial is detected on the same slot,
#  or when the round advances (via close() + re-init in CANReceiver).
# ================================================================

class CSVLogger:

    def __init__(self, gui_data, round_manager):
        self.gui_data = gui_data
        self.rm       = round_manager
        self.variant  = round_manager.variant

        variant_root = round_manager.variant_root
        if os.path.isdir(variant_root) is False and not variant_root.startswith(r"C:\mock"):
            raise FileNotFoundError(
                f"Log directory does not exist: {variant_root}")

        self.db             = SerialDB(variant_root) if os.path.isdir(variant_root) else None
        self.files          = {}
        self.writers        = {}
        self.session_folder = {}
        self.slot_to_serial = {}

    def log(self, board_no, row, slot_number):
        if not board_no:
            return

        prev_serial = self.slot_to_serial.get(slot_number)
        if prev_serial and prev_serial != board_no:
            self._close_serial(prev_serial)

        self.slot_to_serial[slot_number] = board_no

        if board_no not in self.files:
            self.rm.mark_started()

            folder = self.rm.round_dir
            os.makedirs(folder, exist_ok=True)
            self.session_folder[board_no] = folder

            path = os.path.join(folder, f"Serial_{board_no}.csv")
            f    = open(path, "a", newline="")
            w    = csv.writer(f)

            if f.tell() == 0:
                w.writerow(CSV_HEADER)

            self.files[board_no]   = f
            self.writers[board_no] = w

            self.db.log_session(
                board_no, slot_number,
                self.rm.round, self.rm.date,
                self.rm.triggered_by
            ) if self.db else None
            print(f"[LOGGER] New session → {path}")

        self.writers[board_no].writerow(row)
        self.files[board_no].flush()

    def _close_serial(self, board_no):
        f = self.files.pop(board_no, None)
        self.writers.pop(board_no, None)
        self.session_folder.pop(board_no, None)

        for slot, serial in list(self.slot_to_serial.items()):
            if serial == board_no:
                del self.slot_to_serial[slot]
                if slot in self.gui_data:
                    self.gui_data[slot] = {
                        "board_no": "--", "Vbat": "--",
                        "Ibat": "--", "Temp": "--", "fault": "--",
                        "slot_last_update": "--"
                    }

        if f:
            try:
                f.close()
            except Exception as e:
                print(f"[LOGGER] Warning: error closing SN:{board_no} — {e}")

        print(f"[LOGGER] Session closed → SN:{board_no}")

    def close(self):
        for board_no, f in list(self.files.items()):
            try:
                f.close()
            except Exception as e:
                print(f"[LOGGER] Warning: error closing SN:{board_no} — {e}")
        self.files.clear()
        self.writers.clear()
        self.session_folder.clear()
        self.slot_to_serial.clear()


def _extract_project(filename):
    if filename and "__" in filename:
        return filename.split("__")[0]
    return ""


# ================================================================
#  SerialDB
# ================================================================

class SerialDB:

    def __init__(self, root_dir):
        self.root_dir    = root_dir
        self.master_path = os.path.join(root_dir, "master_burnin_db.csv")
        self.round_path  = os.path.join(root_dir, "round_burnin_db.csv")

        if not os.path.exists(self.master_path):
            with open(self.master_path, "w", newline="") as f:
                csv.writer(f).writerow(
                    ["Serial", "Slot", "Round", "Date", "Time", "PrevTestProject"])

        if not os.path.exists(self.round_path):
            with open(self.round_path, "w", newline="") as f:
                csv.writer(f).writerow(
                    ["Round", "Date", "OpenedAt", "PrevTestProject"])

        self.seen_sessions = self._load_seen_sessions()

    def _load_seen_sessions(self):
        seen = set()
        try:
            with open(self.master_path, "r", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    seen.add((int(row["Serial"]), int(row["Round"])))
        except Exception:
            pass
        return seen

    def log_session(self, serial, slot_number, round_num, session_date, chamber_file=""):
        key = (serial, round_num)
        if key in self.seen_sessions:
            print(f"[DB] SN:{serial} Round:{round_num} already logged — skipping duplicate")
            return
        self.seen_sessions.add(key)

        start_time = datetime.now().strftime("%H:%M:%S")

        try:
            with open(self.master_path, "a", newline="") as f:
                csv.writer(f).writerow(
                    [serial, slot_number, round_num, session_date, start_time,
                     _extract_project(chamber_file)])
        except PermissionError:
            print("[DB] master_burnin_db.csv is open elsewhere, skipping entry")

        daily_folder = os.path.join(self.root_dir, session_date)
        os.makedirs(daily_folder, exist_ok=True)
        daily_path = os.path.join(daily_folder, "daily_burnin_db.csv")
        new_file   = not os.path.exists(daily_path)

        try:
            with open(daily_path, "a", newline="") as f:
                w = csv.writer(f)
                if new_file:
                    w.writerow(["Serial", "Slot", "Round", "Start"])
                w.writerow([serial, slot_number, round_num, start_time])
        except PermissionError:
            print("[DB] daily_burnin_db.csv is open elsewhere, skipping entry")

    def log_round(self, round_num, date, trigger_file=""):
        opened_at = datetime.now().strftime("%H:%M:%S")
        try:
            with open(self.round_path, "a", newline="") as f:
                csv.writer(f).writerow(
                    [round_num, date, opened_at, _extract_project(trigger_file)])
        except PermissionError:
            print("[DB] round_burnin_db.csv is open elsewhere, skipping entry")


# ================================================================
#  CANReceiver
# ================================================================

class CANReceiver(threading.Thread):

    def __init__(self, bus, dut_list, base_ids, base_root, chamber_log_dir):
        super().__init__(daemon=True)
        self.bus             = bus
        self.base_root       = base_root
        self.chamber_log_dir = chamber_log_dir
        self.running         = True
        self.gui_data        = {}
        self.base_ids        = base_ids   # stored for dynamic ID lookups

        self.accepted_ids = {
            build_can_id(base_id, dut)
            for dut in dut_list
            for base_id in base_ids
        }

        variant      = get_active_variant(base_root)
        variant_root = os.path.join(base_root, variant)

        self.round_manager = RoundManager(variant_root, variant, chamber_log_dir)
        self.logger        = CSVLogger(self.gui_data, self.round_manager)

        if self.round_manager.is_fresh and self.logger.db:
            self.logger.db.log_round(
                self.round_manager.round,
                self.round_manager.date,
                self.round_manager.triggered_by
            )

        self.charger_data  = {}
        self.frame_flags   = {}
        self.last_update   = None
        self.can_status    = "DISCONNECTED"
        self.last_msg_time = None

        self._round_advance_pending = False

        # Suppress old-round serials after round advance.
        # Window starts on first frame received after advance — not at advance time.
        # Only serials from the previous round are affected; new serials log immediately.
        self._old_round_serials = set()   # serials active at round close
        self._suppress_active   = False   # True after first frame post-advance
        self._advance_time      = 0.0     # timestamp when first frame arrived

        # Blocks _try_log during the round advance delay window
        self._advancing         = False

    # --------------------------------------------
    def stop(self):
        self.running = False
        self.logger.close()

    # --------------------------------------------
    def run(self):
        print("CAN reception thread started...")
        while self.running:

            if self._round_advance_pending:
                self._round_advance_pending = False
                self._apply_round_advance()

            try:
                msg = self.bus.recv(timeout=1.0)
            except Exception:
                self.can_status = "DISCONNECTED"
                continue

            if msg and msg.arbitration_id in self.accepted_ids:
                try:
                    self.handle_message(msg)
                except Exception as e:
                    print(f"[CAN] handle_message error (thread kept alive): {e}")
            else:
                if self.last_msg_time and time.time() - self.last_msg_time > 3:
                    self.can_status = "CONNECTED"

    # --------------------------------------------
    def _apply_round_advance(self):
        """
        Apply a round advance entirely within the CAN thread.
        Captures active serials before closing — used by suppress window.
        Flushes USB-CAN buffer to discard frames already queued.
        Suppress window then blocks old serials for SUPPRESS_WINDOW seconds
        after the first new frame arrives, preventing control card
        retransmissions from creating phantom sessions in the new round.
        """
        print(f"[CAN] Applying round advance → "
              f"Round {self.round_manager.round}  ({self.round_manager.date})")

        # Capture serials before closing — suppress window uses this set
        self._old_round_serials = set(self.logger.files.keys())
        self._suppress_active   = False
        self._advance_time      = 0.0

        self.logger.close()
        self.gui_data.clear()
        self.charger_data.clear()
        self.frame_flags.clear()

        # Flush USB-CAN receive buffer — discard frames already queued
        flushed = 0
        try:
            while self.bus.recv(timeout=0.0) is not None:
                flushed += 1
        except Exception:
            pass
        if flushed:
            print(f"[CAN] Flushed {flushed} stale frames from buffer")

        # 3 second delay — any frames arriving during this window are dropped
        # by _advancing flag in _try_log. Prevents frames that arrived in the
        # ~1s gap between __Results file appearing and round advancing from
        # being logged into the new round before the logger is ready.
        print(f"[CAN] Holding 3s before opening new round...")
        self._advancing = True
        time.sleep(3)
        self._advancing = False

        if self._old_round_serials:
            print(f"[CAN] Suppress window armed — "
                  f"{len(self._old_round_serials)} old serials blocked for "
                  f"{SUPPRESS_WINDOW}s after first frame")

        self.logger = CSVLogger(self.gui_data, self.round_manager)
        if self.logger.db:
            self.logger.db.log_round(
                self.round_manager.round,
                self.round_manager.date,
                self.round_manager.triggered_by
            )

    # --------------------------------------------
    def _ensure_charger(self, ch):
        if ch not in self.charger_data:
            self.charger_data[ch] = {}

            # Shared IDs (both channels need these)
            shared = {bid for bid, name in self.base_ids.items()
                      if name not in ("PFC_Fault_cntr1", "LLC_Fault_cntr1",
                                      "PFC_Fault_cntr2", "LLC_Fault_cntr2")}

            if ch % 2 == 1:   # odd channels use PFC/LLC cntr1
                fault_ids = {bid for bid, name in self.base_ids.items()
                             if name in ("PFC_Fault_cntr1", "LLC_Fault_cntr1")}
            else:              # even channels use PFC/LLC cntr2
                fault_ids = {bid for bid, name in self.base_ids.items()
                             if name in ("PFC_Fault_cntr2", "LLC_Fault_cntr2")}

            required = shared | fault_ids

            self.frame_flags[ch] = {bid: False for bid in required}
            self.gui_data[ch]    = {
                "board_no": "--", "Vbat": "--",
                "Ibat": "--", "Temp": "--", "fault": "--",
                "slot_last_update": "--"
            }

        return self.charger_data[ch]

    # --------------------------------------------
    def _is_complete(self, ch):
        return all(self.frame_flags[ch].values())

    # --------------------------------------------
    def _try_log(self, ch):
        c = self.charger_data[ch]

        if not c.get("board_no"):
            return

        # Drop all frames during round advance delay window
        if self._advancing:
            return

        # Suppress old-round serials during window period.
        # Window starts when first frame arrives after round advance.
        # New serials (not in _old_round_serials) are never suppressed.
        if (self._suppress_active
                and c.get("board_no") in self._old_round_serials
                and time.time() - self._advance_time < SUPPRESS_WINDOW):
            return

        if not self._is_complete(ch):
            return

        row = [
            time.strftime("%H:%M:%S"),
            c.get("Vbat"),  c.get("Ibat"),  c.get("Temp"),
            c.get("MainVol"), c.get("MainCur"),
            c.get("DC_link"),
            c.get("status"), c.get("fault"),
            c.get("DC_link_OV_cntr"),  c.get("DC_link_UV_cntr"),
            c.get("Mains_OC_HW_cntr"), c.get("Mains_OC_WCOP_cntr"),
            c.get("Mains_OV_cntr"),    c.get("Mains_UV_cntr"),
            c.get("PFC_didt_cntr"),
            c.get("Batt_didt_cntr"),   c.get("Batt_OC_HW_cntr"),
            c.get("Batt_OC_WCOP_cntr"), c.get("Batt_OV_cntr"),
            c.get("Batt_UV_cntr"),     c.get("Rev_Pol_cntr"),
            c.get("Temp2_Fault_cntr"),
        ]

        self.logger.log(c["board_no"], row, ch)

        # reset flags for next cycle
        for k in self.frame_flags[ch]:
            self.frame_flags[ch][k] = False

    # --------------------------------------------
    def handle_message(self, msg):
        self.last_msg_time = time.time()
        self.can_status    = "RUNNING"
        self.last_update   = datetime.now().strftime("%H:%M:%S")

        arb_id  = msg.arbitration_id
        dut     = arb_id & 0xFF
        base_id = arb_id >> 8
        d       = list(msg.data)

        ch1 = dut * 2 + 1
        ch2 = dut * 2 + 2

        # Resolve frame-type IDs from whichever BASE_IDS this receiver uses
        _ids = {name: bid for bid, name in self.base_ids.items()}
        ID_STATUS    = _ids["STATUS"]
        ID_FAULT     = _ids["FAULT"]
        ID_MAINS     = _ids["Mains_Param"]
        ID_DC_TEMP   = _ids["DC_link_&_Temp"]
        ID_BOARD_NO  = _ids["Board_No"]
        ID_BATT      = _ids["Batt_Param"]
        ID_PFC1      = _ids["PFC_Fault_cntr1"]
        ID_LLC1      = _ids["LLC_Fault_cntr1"]
        ID_PFC2      = _ids["PFC_Fault_cntr2"]
        ID_LLC2      = _ids["LLC_Fault_cntr2"]

        if DEBUG_CAN_IDS:
            if not DEBUG_DUT_FILTER or dut in DEBUG_DUT_FILTER:
                print(f"[CAN RX] arb=0x{arb_id:05X} base=0x{base_id:03X} "
                      f"dut={dut} ch=({ch1},{ch2}) data={d}")

        # Start suppress window on first frame after round advance
        if self._old_round_serials and not self._suppress_active:
            self._suppress_active = True
            self._advance_time    = time.time()
            print(f"[CAN] Suppress window started — old serials blocked for "
                  f"{SUPPRESS_WINDOW}s")

        c1 = self._ensure_charger(ch1)
        c2 = self._ensure_charger(ch2)

        # Stamp the slot with this message's arrival time
        if base_id in {ID_PFC1, ID_LLC1}:
            self.gui_data[ch1]["slot_last_update"] = self.last_update
        elif base_id in {ID_PFC2, ID_LLC2}:
            self.gui_data[ch2]["slot_last_update"] = self.last_update
        else:
            self.gui_data[ch1]["slot_last_update"] = self.last_update
            self.gui_data[ch2]["slot_last_update"] = self.last_update

        if base_id == ID_BOARD_NO:
            c1["board_no"] = d[0] | d[1] << 8 | d[2] << 16 | d[3] << 24
            c2["board_no"] = d[4] | d[5] << 8 | d[6] << 16 | d[7] << 24
            self.gui_data[ch1]["board_no"] = c1["board_no"]
            self.gui_data[ch2]["board_no"] = c2["board_no"]

        elif base_id == ID_STATUS:
            c1["status"] = d[0] | d[1] << 8
            c2["status"] = d[2] | d[3] << 8

        elif base_id == ID_FAULT:
            c1["fault"] = d[0] | d[1] << 8 | d[2] << 16 | d[3] << 24
            c2["fault"] = d[4] | d[5] << 8 | d[6] << 16 | d[7] << 24
            self.gui_data[ch1]["fault"] = c1["fault"]
            self.gui_data[ch2]["fault"] = c2["fault"]

        elif base_id == ID_MAINS:
            c1["MainVol"] = (d[1] << 8 | d[0]) / 100
            c1["MainCur"] = (d[3] << 8 | d[2]) / 100
            c2["MainVol"] = (d[5] << 8 | d[4]) / 100
            c2["MainCur"] = (d[7] << 8 | d[6]) / 100

        elif base_id == ID_DC_TEMP:
            c1["DC_link"] = (d[1] << 8 | d[0]) / 10
            c1["Temp"]    = d[3] << 8 | d[2]
            c2["DC_link"] = (d[5] << 8 | d[4]) / 10
            c2["Temp"]    = d[7] << 8 | d[6]
            self.gui_data[ch1]["Temp"] = c1["Temp"]
            self.gui_data[ch2]["Temp"] = c2["Temp"]

        elif base_id == ID_BATT:
            c1["Vbat"] = (d[1] << 8 | d[0]) / 1000
            c1["Ibat"] = (d[3] << 8 | d[2]) / 1000
            c2["Vbat"] = (d[5] << 8 | d[4]) / 1000
            c2["Ibat"] = (d[7] << 8 | d[6]) / 1000
            self.gui_data[ch1]["Vbat"] = c1["Vbat"]
            self.gui_data[ch1]["Ibat"] = c1["Ibat"]
            self.gui_data[ch2]["Vbat"] = c2["Vbat"]
            self.gui_data[ch2]["Ibat"] = c2["Ibat"]

        elif base_id == ID_PFC1:
            c1.update({
                "DC_link_OV_cntr":   d[0], "DC_link_UV_cntr":    d[1],
                "Mains_OC_HW_cntr":  d[2], "Mains_OC_WCOP_cntr": d[3],
                "Mains_OV_cntr":     d[4], "Mains_UV_cntr":      d[5],
                "PFC_didt_cntr":     d[6],
            })

        elif base_id == ID_LLC1:
            c1.update({
                "Batt_didt_cntr":    d[0], "Batt_OC_HW_cntr":    d[1],
                "Batt_OC_WCOP_cntr": d[2], "Batt_OV_cntr":       d[3],
                "Batt_UV_cntr":      d[4], "Rev_Pol_cntr":        d[5],
                "Temp2_Fault_cntr":  d[7],
            })

        elif base_id == ID_PFC2:
            c2.update({
                "DC_link_OV_cntr":   d[0], "DC_link_UV_cntr":    d[1],
                "Mains_OC_HW_cntr":  d[2], "Mains_OC_WCOP_cntr": d[3],
                "Mains_OV_cntr":     d[4], "Mains_UV_cntr":      d[5],
                "PFC_didt_cntr":     d[6],
            })

        elif base_id == ID_LLC2:
            c2.update({
                "Batt_didt_cntr":    d[0], "Batt_OC_HW_cntr":    d[1],
                "Batt_OC_WCOP_cntr": d[2], "Batt_OV_cntr":       d[3],
                "Batt_UV_cntr":      d[4], "Rev_Pol_cntr":        d[5],
                "Temp2_Fault_cntr":  d[7],
            })

        # set flags only for the channel each frame type belongs to
        if base_id in {ID_PFC1, ID_LLC1}:
            self.frame_flags[ch1][base_id] = True
        elif base_id in {ID_PFC2, ID_LLC2}:
            self.frame_flags[ch2][base_id] = True
        else:
            self.frame_flags[ch1][base_id] = True
            self.frame_flags[ch2][base_id] = True

        self._try_log(ch1)
        self._try_log(ch2)


# ================================================================
#  ChamberWatcher
#       
#  Daemon thread. Polls CHAMBER_LOG_DIR every WATCHER_INTERVAL
#  seconds for new __Results files.
#  Never touches gui_data, charger_data, or frame_flags directly.
#  Signals the CAN thread via a single boolean flag.
# ================================================================

class ChamberWatcher(threading.Thread):

    def __init__(self, can_receiver):
        super().__init__(daemon=True)
        self.rx = can_receiver

    def run(self):
        print(f"[WATCHER] Started — polling every {WATCHER_INTERVAL}s")
        while True:
            try:
                new_files = self.rx.round_manager.check_and_advance()
                if new_files:
                    # Signal CAN thread; it will apply the advance safely
                    self.rx._round_advance_pending = True
            except Exception as e:
                print(f"[WATCHER] Error: {e}")
            time.sleep(WATCHER_INTERVAL)


# ================================================================
#  FastAPI
# ================================================================

app = FastAPI()
rx1 = None
rx2 = None

@app.on_event("startup")
def startup():
    global rx1, rx2

    # ── Set MOCK_UI = True to preview the UI without CAN hardware ──
    MOCK_UI = False

    if MOCK_UI:
        # Dummy bus that does nothing — UI preview only
        class DummyBus:
            def recv(self, timeout=1.0): 
                time.sleep(timeout)
                return None
            def shutdown(self): pass

        rx1 = CANReceiver(DummyBus(), DUT_LIST, BASE_IDS_CH1,
                          r"C:\mock\Chamber_1", r"C:\mock\records\1")
        rx1.can_status = "RUNNING"
        # Inject fake slot data for chamber 1
        for i in range(1, 49):
            rx1.gui_data[i] = {
                "board_no": 1000 + i,
                "Vbat": round(54.2 + i * 0.01, 2),
                "Ibat": round(3.5 + i * 0.05, 2),
                "Temp": 42 + (i % 10),
                "fault": 0,
                "slot_last_update": time.strftime("%H:%M:%S"),
            }
        rx1.start()

        rx2 = CANReceiver(DummyBus(), DUT_LIST, BASE_IDS_CH2,
                          r"C:\mock\Chamber_2", r"C:\mock\records\2")
        rx2.can_status = "CONNECTED"
        # Inject fake slot data for chamber 2
        for i in range(1, 49):
            rx2.gui_data[i] = {
                "board_no": 2000 + i,
                "Vbat": round(48.1 + i * 0.01, 2),
                "Ibat": 0,
                "Temp": 38 + (i % 8),
                "fault": 0,
                "slot_last_update": "--",
            }
        rx2.start()
        return

    # Chamber 1 — CAN device index 0
    try:
        bus1 = can.interface.Bus(interface="canalystii", channel=0, bitrate=BITRATE)
        rx1  = CANReceiver(bus1, DUT_LIST, BASE_IDS_CH1, BASE_ROOT_1, CHAMBER_LOG_DIR_1)
        rx1.can_status = "CONNECTED"
        rx1.start()
        ChamberWatcher(rx1).start()
        print("[STARTUP] Chamber 1 CAN started successfully")
    except Exception as e:
        print(f"[STARTUP] Chamber 1 not available — {e}")
        class _DummyRX1:
            gui_data      = {}
            last_update   = None
            can_status    = "DISCONNECTED"
            class logger:
                variant   = "N/A"
            class round_manager:
                round         = 0
                date          = "--"
                round_started = False
                round_opened_at = ""
        rx1 = _DummyRX1()

    # Chamber 2 — CAN device index 1
    try:
        bus2 = can.interface.Bus(interface="canalystii", channel=0, bitrate=BITRATE,
                                 device=1)
        rx2  = CANReceiver(bus2, DUT_LIST, BASE_IDS_CH2, BASE_ROOT_2, CHAMBER_LOG_DIR_2)
        rx2.can_status = "CONNECTED"
        rx2.start()
        ChamberWatcher(rx2).start()
        print("[STARTUP] Chamber 2 CAN started successfully")
    except Exception as e:
        print(f"[STARTUP] Chamber 2 not available — {e}")
        class _DummyRX2:
            gui_data      = {}
            last_update   = None
            can_status    = "DISCONNECTED"
            class logger:
                variant   = "N/A"
            class round_manager:
                round         = 0
                date          = "--"
                round_started = False
                round_opened_at = ""
        rx2 = _DummyRX2()

@app.on_event("shutdown")
def shutdown():
    for rx in (rx1, rx2):
        if rx and isinstance(rx, CANReceiver):
            rx.stop()
            rx.join(timeout=5)
            try:
                rx.bus.shutdown()
            except Exception:
                pass

def _build_chamber_payload(rx):
    running_count = sum(
        1 for d in rx.gui_data.values()
        if d.get("board_no") not in (None, "--", 0)
        and isinstance(d.get("Ibat"), (int, float))
        and d["Ibat"] > 0.1
    )
    connected_count = sum(
        1 for d in rx.gui_data.values()
        if d.get("board_no") not in (None, "--", 0)
    )
    try:
        if rx.round_manager.round_started:
            opened  = datetime.fromisoformat(rx.round_manager.round_opened_at)
            elapsed = datetime.now() - opened
            h, rem  = divmod(int(elapsed.total_seconds()), 3600)
            m, s    = divmod(rem, 60)
            runtime = f"{h:02d}:{m:02d}:{s:02d}"
        else:
            runtime = "--:--:--"
    except Exception:
        runtime = "--:--:--"

    return {
        "chargers":        rx.gui_data,
        "last_update":     rx.last_update,
        "can_status":      rx.can_status,
        "active_variant":  rx.logger.variant,
        "active_round":    rx.round_manager.round,
        "round_date":      rx.round_manager.date,
        "running_count":   running_count,
        "connected_count": connected_count,
        "round_runtime":   runtime,
    }

# -------- API --------
@app.get("/api/gui")
def get_gui_data():
    return JSONResponse({
        "chamber1": _build_chamber_payload(rx1),
        "chamber2": _build_chamber_payload(rx2),
    })

@app.get("/api/reload_variant")
def reload_variant():
    try:
        rx1._round_advance_pending = False
        rx1.logger.close()
        rx1.gui_data.clear()
        rx1.charger_data.clear()
        rx1.frame_flags.clear()

        variant      = get_active_variant(rx1.base_root)
        variant_root = os.path.join(rx1.base_root, variant)
        if not os.path.isdir(variant_root):
            return {"error": f"Variant directory does not exist: {variant_root}"}

        rx1.round_manager = RoundManager(variant_root, variant, rx1.chamber_log_dir)
        rx1.logger        = CSVLogger(rx1.gui_data, rx1.round_manager)

        if rx1.round_manager.is_fresh and rx1.logger.db:
            rx1.logger.db.log_round(
                rx1.round_manager.round,
                rx1.round_manager.date,
                rx1.round_manager.triggered_by
            )

        return {"status": "variant reloaded"}
    except Exception as e:
        return {"error": str(e)}

@app.get("/api/advance_round")
def advance_round(chamber: int = 1):
    """
    Manually advance to the next round.
    Use ?chamber=1 for Chamber 1 (default) or ?chamber=2 for Chamber 2.
    """
    try:
        rx = rx1 if chamber != 2 else rx2
        rx.round_manager.check_and_advance(force=True)
        rx._round_advance_pending = True
        return {
            "status":   "round advanced",
            "chamber":  chamber,
            "round":    rx.round_manager.round,
            "date":     rx.round_manager.date,
        }
    except Exception as e:
        return {"error": str(e)}

# -------- Web UI --------
app.mount("/static", StaticFiles(directory="web"), name="static")

@app.get("/")
def index():
    return FileResponse("web/index.html")
