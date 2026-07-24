// ── Chamber switcher ─────────────────────────────────────────
function showChamber(n) {
  document.getElementById("panel1").style.display = n === 1 ? "" : "none";
  document.getElementById("panel2").style.display = n === 2 ? "" : "none";
  document.getElementById("btn1").classList.toggle("active", n === 1);
  document.getElementById("btn2").classList.toggle("active", n === 2);
}

// ── Helpers ──────────────────────────────────────────────────
function isOlderThan(timeStr, seconds) {
  if (!timeStr || timeStr === "--") return false;
  const now  = new Date();
  const then = new Date();
  const [h, m, s] = timeStr.split(":").map(Number);
  then.setHours(h, m, s, 0);
  return (now - then) / 1000 > seconds;
}

function setDot(dotEl, canStatus) {
  dotEl.classList.remove("running", "connected", "disconnected");
  if (canStatus === "RUNNING")         dotEl.classList.add("running");
  else if (canStatus === "CONNECTED")  dotEl.classList.add("connected");
  else                                 dotEl.classList.add("disconnected");
}

// ── Update one chamber ────────────────────────────────────────
// prefix  : "c1" | "c2"
// payload : chamber1 or chamber2 object from /api/gui
// dotId   : sidebar dot element id
function updateChamber(prefix, payload, dotId) {
  const canStatus  = payload.can_status;
  const data       = payload.chargers;
  const lastUpdate = payload.last_update;
  const variant    = payload.active_variant;
  const round      = payload.active_round    ?? "--";
  const running    = payload.running_count    ?? 0;
  const connected  = payload.connected_count  ?? 0;
  const runtime    = payload.round_runtime    ?? "--:--:--";

  // CAN indicator in chamber header
  const num       = prefix.slice(1);          // "1" or "2"
  const indicator = document.getElementById(`canStatus${num}`);
  const canText   = document.getElementById(`canText${num}`);
  if (indicator && canText) {
    indicator.classList.remove("can-running", "can-connected", "can-disconnected");
    if (canStatus === "RUNNING") {
      indicator.classList.add("can-running");
      canText.textContent = "CAN: RUNNING";
    } else if (canStatus === "CONNECTED") {
      indicator.classList.add("can-connected");
      canText.textContent = "CAN: CONNECTED";
    } else {
      indicator.classList.add("can-disconnected");
      canText.textContent = "CAN: DISCONNECTED";
    }
  }

  // Sidebar dot
  const sideDot = document.getElementById(dotId);
  if (sideDot) setDot(sideDot, canStatus);

  // Variant / round / runtime / counts
  const variantEl   = document.getElementById(`${prefix}VariantInfo`);
  const runningEl   = document.getElementById(`${prefix}RunningCount`);
  const connectedEl = document.getElementById(`${prefix}ConnectedCount`);

  if (variantEl && variant) {
    const parts = variant.split("/");
    variantEl.innerHTML =
      `Active Variant: ${parts[0]}  |  <span class="power">${parts[1]}</span>` +
      `  &nbsp;·&nbsp;  Round ${round}  &nbsp;·&nbsp;  ${runtime}`;
  }
  if (runningEl)   runningEl.innerHTML   = `▶&nbsp;<strong>${running}</strong>&nbsp;Running`;
  if (connectedEl) connectedEl.innerHTML = `◉&nbsp;<strong>${connected}</strong>&nbsp;Connected`;

  // Tile updates
  for (let ch = 1; ch <= 48; ch++) {
    const tile  = document.getElementById(`${prefix}ch${ch}`);
    const d     = data[ch];
    if (!tile || !d) continue;

    const board  = d.board_no;
    const vbat   = d.Vbat;
    const ibat   = d.Ibat;
    const temp   = d.Temp;
    const fault  = d.fault;
    const lastUp = d.slot_last_update;

    tile.querySelector(".sn").textContent  = board !== "--" ? `SN: ${board}` : "SN: --";
    tile.querySelector(".vb").textContent  = `Vbat: ${vbat} V`;
    tile.querySelector(".ib").textContent  = `Ibat: ${ibat} A`;
    tile.querySelector(".tmp").textContent = `Temp: ${temp !== "--" ? temp + " °C" : "--"}`;
    tile.querySelector(".fl").textContent  = `Fault: ${fault}`;
    tile.querySelector(".lu").textContent  =
      lastUp !== "--" ? (isOlderThan(lastUp, 10) ? `Last update: ${lastUp}` : "Live") : "";

    tile.classList.remove("running", "idle", "offline");
    if (!board || board === "--" || board === 0) {
      tile.classList.add("offline");
    } else if (isOlderThan(lastUp, 10)) {
      tile.classList.add("idle");
    } else if (ibat && ibat > 0.1) {
      tile.classList.add("running");
    } else {
      tile.classList.add("idle");
    }
  }

  return lastUpdate;
}

// ── Main poll ─────────────────────────────────────────────────
async function updateGUI() {
  try {
    const res      = await fetch("/api/gui");
    const response = await res.json();

    const lu1 = updateChamber("c1", response.chamber1, "sideDot1");
    const lu2 = updateChamber("c2", response.chamber2, "sideDot2");

    const lastUpdate = lu1 || lu2;
    if (lastUpdate) {
      document.getElementById("lastUpdate").textContent = "Last Runtime: " + lastUpdate;
    }
  } catch (e) {
    console.error("GUI update failed", e);
  }
}

updateGUI();
setInterval(updateGUI, 1000);
