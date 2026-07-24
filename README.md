# CAN Chamber Monitor — Dual Chamber Support

**Version:** 2.1.1 (with dual-format CAN ID support)  
**Company:** Dynolt Technologies Pvt. Ltd.  
**Author:** JebinDynolt

---

## Overview

This system monitors EV charger boards during burn-in testing inside two temperature chambers. It reads CAN bus data from up to 48 slots per chamber, logs performance metrics to CSV files, and displays live telemetry via a web dashboard.

---

## What's New in This Version

### Dual CAN ID Format Support

The codebase now supports **two different CAN ID formats simultaneously**:

- **Chamber 1** — Uses original 2-digit base IDs (`0xA1`, `0xC1`, `0xF1`, etc.)
- **Chamber 2** — Uses new 3-digit base IDs with chamber number embedded (`0xA12`, `0xC12`, `0xF12`, etc.)

This allows both chambers to run on the same PC with hardware-upgraded control cards (Chamber 2) and legacy cards (Chamber 1) without code duplication.

---

## Changes Made

### 1. Split `BASE_IDS` into Two Dictionaries

**Chamber 1:**
```python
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
```

**Chamber 2:**
```python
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
```

### 2. Pass Correct IDs to Each Receiver

Two independent `CANReceiver` instances — `rx1` gets `BASE_IDS_CH1`, `rx2` gets `BASE_IDS_CH2`:

```python
rx1 = CANReceiver(bus1, DUT_LIST, BASE_IDS_CH1, BASE_ROOT_1, CHAMBER_LOG_DIR_1)
rx2 = CANReceiver(bus2, DUT_LIST, BASE_IDS_CH2, BASE_ROOT_2, CHAMBER_LOG_DIR_2)
```

### 3. Dynamic ID Resolution

**Before:** All frame type checks were hardcoded (`if base_id == 0xA1:`)

**After:** IDs are resolved dynamically from `self.base_ids` at runtime:

```python
_ids = {name: bid for bid, name in self.base_ids.items()}
ID_STATUS = _ids["STATUS"]
ID_FAULT  = _ids["FAULT"]
...
if base_id == ID_STATUS:
    ...
```

This means the same code handles both old and new formats without duplication.

### 4. Frame Flag Sets Built Dynamically

`_ensure_charger()` now builds the required frame checklist from label names instead of hardcoded hex values:

```python
shared = {bid for bid, name in self.base_ids.items()
          if name not in ("PFC_Fault_cntr1", "LLC_Fault_cntr1",
                          "PFC_Fault_cntr2", "LLC_Fault_cntr2")}

if ch % 2 == 1:
    fault_ids = {bid for bid, name in self.base_ids.items()
                 if name in ("PFC_Fault_cntr1", "LLC_Fault_cntr1")}
else:
    fault_ids = {bid for bid, name in self.base_ids.items()
                 if name in ("PFC_Fault_cntr2", "LLC_Fault_cntr2")}

required = shared | fault_ids
```

### 5. Debug Print Updated

Debug output format changed from `{base_id:02X}` to `{base_id:03X}` to display 3-digit IDs correctly.

---

## System Architecture

### Hardware
- **2 Chambers** with 48 slots each (24 controllers × 2 channels)
- **2 CANalyst-II USB adapters** (device 0 = Chamber 1, device 1 = Chamber 2)
- **CAN bitrate:** 500 kbps

### Data Flow

```
Charger sends CAN frame
  → CANReceiver parses it
    → Frame flags fill up (8 frame types per slot)
      → CSVLogger writes CSV row
        → /api/gui serves live data
          → Web UI displays it
```

### Round-Based Logging

Tests are organized into "rounds." Each round creates a new folder:

```
<variant>/<date>/Round_1/Serial_1001.csv
<variant>/<date>/Round_1/Serial_1002.csv
<variant>/<date>/Round_2/Serial_1001.csv
...
```

**Round advances automatically** when the chamber software saves a new `__Results.xlsx` file (detected by `ChamberWatcher` polling every 15 seconds).

---

## File Structure

```
16th_chamber (1)/
├── main.py                 # Backend (FastAPI + CAN receiver threads)
├── web/
│   ├── index.html          # UI dashboard
│   ├── app.js              # Frontend logic
│   ├── style.css           # Styling
│   ├── favicon.svg         # Browser icon
│   └── dynolt-logo.svg     # Company logo
└── README.md               # This file
```

---

## Configuration

### Chamber Directories

Update these paths in `main.py`:

```python
BASE_ROOT_1  = r"C:\...\CAN_Gateway\Chamber_1"
BASE_ROOT_2  = r"C:\...\CAN_Gateway\Chamber_2"

CHAMBER_LOG_DIR_1 = r"D:\BI Test Data Records\1"
CHAMBER_LOG_DIR_2 = r"D:\BI Test Data Records\2"
```

### Debug Mode

```python
DEBUG_CAN_IDS = True   # Print every CAN frame
DEBUG_DUT_FILTER = {5} # Only print frames from DUT 5 (slots 11,12)
```

---

## Running the Server

### Localhost (testing)
```bash
uvicorn main:app
```
Access at: **http://localhost:8000**

### Network (production)
```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```
Access from other machines using the PC's IP address.

---

## API Endpoints

| Endpoint | Description |
|---|---|
| `GET /` | Web dashboard |
| `GET /api/gui` | Live data JSON for both chambers |
| `GET /api/reload_variant` | Reload variant after changing `active_variant.txt` |
| `GET /api/advance_round?chamber=1` | Manually advance Chamber 1 round |
| `GET /api/advance_round?chamber=2` | Manually advance Chamber 2 round |

---

## Database Files

### Per Variant
- `master_burnin_db.csv` — All sessions ever logged
- `round_burnin_db.csv` — Round start times

### Per Day
- `<date>/daily_burnin_db.csv` — Sessions for that day

### Round State
- `active_round.json` — Persists current round number across restarts

---

## Key Features

✅ **Round-based logging** — Automatic folder creation on chamber test completion  
✅ **Dual CAN ID formats** — Chamber 1 (old) and Chamber 2 (new) run simultaneously  
✅ **Live web UI** — Real-time slot data, round number, running count  
✅ **Session tracking** — CSV per serial number, auto-closes on slot reuse  
✅ **Suppress window** — Prevents phantom sessions from retransmissions after round advance  
✅ **CAN buffer flush** — Discards stale frames when advancing rounds  
✅ **Crash-safe** — State persisted to JSON, survives restarts  

---

## Dependencies

```bash
pip install fastapi uvicorn python-can canalystii
```

---

## Version History

**v2.1.1** — Added debug per DUT, suppress window for old-round serials  
**v2.1.0** — Round-based logging, chamber watcher, 3 DB files  
**v2.0.3** — Fault display, 2-channel data split  
**v2.0.1** — Temperature display, 48 slots, expanded ID range  
**v2.0.0** — Simplified architecture, removed watchdog/locks  

---

## License

Internal use only — Dynolt Technologies Pvt. Ltd.
