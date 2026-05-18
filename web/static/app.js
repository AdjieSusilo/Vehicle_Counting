const tabs = document.querySelectorAll(".tab");
const panels = document.querySelectorAll(".panel");
const uploadForm = document.querySelector("#uploadForm");
const videoInput = document.querySelector("#videoInput");
const fileLabel = document.querySelector("#fileLabel");
const sampleButton = document.querySelector("#sampleButton");
const statusText = document.querySelector("#statusText");
const progressBar = document.querySelector("#progressBar");
const frameText = document.querySelector("#frameText");
const sourceText = document.querySelector("#sourceText");
const playerBadge = document.querySelector("#playerBadge");
const resultVideo = document.querySelector("#resultVideo");
const liveStream = document.querySelector("#liveStream");
const emptyPlayer = document.querySelector("#emptyPlayer");
const incomingCount = document.querySelector("#incomingCount");
const outgoingCount = document.querySelector("#outgoingCount");
const logText = document.querySelector("#logText");
const liveUrl = document.querySelector("#liveUrl");
const snapshotButton = document.querySelector("#snapshotButton");
const incomingLineButton = document.querySelector("#incomingLineButton");
const outgoingLineButton = document.querySelector("#outgoingLineButton");
const clearLinesButton = document.querySelector("#clearLinesButton");
const startLiveButton = document.querySelector("#startLiveButton");
const lineCanvas = document.querySelector("#lineCanvas");
const canvasEmpty = document.querySelector("#canvasEmpty");
const canvasContext = lineCanvas.getContext("2d");

let lastResultUrl = "";
let lineMode = "incoming";
let incomingLine = null;
let outgoingLine = null;
let snapshotImage = null;
let draftStart = null;
let activePlayer = "video";
let videoCounts = null;
let lastCountsUrl = "";

function showTab(name) {
  tabs.forEach((tab) => tab.classList.toggle("active", tab.dataset.tab === name));
  panels.forEach((panel) => panel.classList.toggle("active", panel.id === name));
}

tabs.forEach((tab) => {
  tab.addEventListener("click", () => showTab(tab.dataset.tab));
});

videoInput.addEventListener("change", () => {
  const file = videoInput.files[0];
  fileLabel.textContent = file ? file.name : "Pilih video";
});

async function uploadVideo(event) {
  event.preventDefault();
  const file = videoInput.files[0];
  if (!file) {
    fileLabel.textContent = "Pilih video dulu";
    return;
  }

  const formData = new FormData();
  formData.append("video", file);
  activePlayer = "video";
  setBusy(true);
  const response = await fetch("/api/upload", {
    method: "POST",
    body: formData,
  });
  setBusy(false);

  if (!response.ok) {
    const payload = await response.json();
    statusText.textContent = payload.error || "Upload gagal";
    return;
  }

  await refreshStatus();
  showTab("player");
}

async function startSample() {
  activePlayer = "video";
  setBusy(true);
  const response = await fetch("/api/sample", { method: "POST" });
  setBusy(false);
  if (response.ok) {
    await refreshStatus();
    showTab("player");
  }
}

function setBusy(isBusy) {
  uploadForm.querySelectorAll("button").forEach((button) => {
    button.disabled = isBusy;
  });
}

function setLineMode(mode) {
  lineMode = mode;
  incomingLineButton.classList.toggle("active", mode === "incoming");
  outgoingLineButton.classList.toggle("active", mode === "outgoing");
}

function drawCanvas(draftLine = null) {
  if (!snapshotImage) {
    return;
  }

  canvasContext.clearRect(0, 0, lineCanvas.width, lineCanvas.height);
  canvasContext.drawImage(snapshotImage, 0, 0, lineCanvas.width, lineCanvas.height);
  drawLine(incomingLine, "#2563eb", "Incoming");
  drawLine(outgoingLine, "#dc2626", "Outgoing");
  if (draftLine) {
    drawLine(draftLine, lineMode === "incoming" ? "#2563eb" : "#dc2626", lineMode);
  }
}

function drawLine(line, color, label) {
  if (!line) {
    return;
  }

  canvasContext.save();
  canvasContext.strokeStyle = color;
  canvasContext.lineWidth = 5;
  canvasContext.lineCap = "round";
  canvasContext.beginPath();
  canvasContext.moveTo(line.x1, line.y1);
  canvasContext.lineTo(line.x2, line.y2);
  canvasContext.stroke();
  canvasContext.fillStyle = color;
  canvasContext.font = "700 22px Inter, sans-serif";
  canvasContext.fillText(label, line.x1 + 8, line.y1 - 8);
  canvasContext.restore();
}

function setSuggestedLines() {
  if (!snapshotImage) {
    return;
  }

  const width = lineCanvas.width;
  const height = lineCanvas.height;
  incomingLine = {
    x1: Math.round(width * 0.26),
    y1: Math.round(height * 0.28),
    x2: Math.round(width * 0.56),
    y2: Math.round(height * 0.58),
  };
  outgoingLine = {
    x1: Math.round(width * 0.10),
    y1: Math.round(height * 0.57),
    x2: Math.round(width * 0.67),
    y2: Math.round(height * 0.88),
  };
  setLineMode("incoming");
}

function canvasPoint(event) {
  const rect = lineCanvas.getBoundingClientRect();
  return {
    x: Math.round(((event.clientX - rect.left) / rect.width) * lineCanvas.width),
    y: Math.round(((event.clientY - rect.top) / rect.height) * lineCanvas.height),
  };
}

async function loadSnapshot() {
  const url = liveUrl.value.trim();
  if (!url) {
    statusText.textContent = "URL live belum diisi";
    return;
  }

  statusText.textContent = "Mengambil frame";
  const response = await fetch(`/api/live/snapshot?url=${encodeURIComponent(url)}`, { cache: "no-store" });
  if (!response.ok) {
    const payload = await response.json();
    statusText.textContent = payload.error || "Snapshot gagal";
    return;
  }

  const blob = await response.blob();
  const image = new Image();
  image.onload = () => {
    snapshotImage = image;
    lineCanvas.width = image.naturalWidth;
    lineCanvas.height = image.naturalHeight;
    lineCanvas.classList.add("ready");
    canvasEmpty.classList.add("hidden");
    setSuggestedLines();
    drawCanvas();
    statusText.textContent = "Frame siap, garis bisa disesuaikan";
  };
  image.src = URL.createObjectURL(blob);
}

async function startLiveAnalysis() {
  const url = liveUrl.value.trim();
  if (!url || !incomingLine || !outgoingLine) {
    statusText.textContent = "URL dan dua garis harus siap";
    return;
  }

  statusText.textContent = "Memulai live";
  const response = await fetch("/api/live/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      url,
      incomingLine,
      outgoingLine,
    }),
  });

  if (!response.ok) {
    const payload = await response.json();
    statusText.textContent = payload.error || "Live gagal dimulai";
    return;
  }

  resultVideo.pause();
  resultVideo.removeAttribute("src");
  resultVideo.classList.remove("ready");
  videoCounts = null;
  lastCountsUrl = "";
  activePlayer = "live";
  liveStream.src = `/api/live/stream.mjpg?v=${Date.now()}`;
  liveStream.classList.add("ready");
  emptyPlayer.classList.add("hidden");
  showTab("player");
  refreshLiveStatus();
}

function updateStatus(job) {
  if (activePlayer === "live") {
    return;
  }

  if (!job) {
    statusText.textContent = "Idle";
    progressBar.style.width = "0%";
    frameText.textContent = "0 / 0";
    sourceText.textContent = "-";
    playerBadge.textContent = "Menunggu video";
    return;
  }

  statusText.textContent = job.message || job.status;
  progressBar.style.width = `${job.progress || 0}%`;
  frameText.textContent = `${job.frame || 0} / ${job.total_frames || 0}`;
  sourceText.textContent = job.source_name || "-";
  if (videoCounts) {
    updateVideoCountsFromPlayback();
  } else {
    incomingCount.textContent = job.incoming || 0;
    outgoingCount.textContent = job.outgoing || 0;
  }
  logText.textContent = (job.logs || []).slice(-16).join("\n");

  if (job.status === "processing") {
    playerBadge.textContent = `Analisis ${job.progress || 0}%`;
  } else if (job.status === "done") {
    playerBadge.textContent = "Selesai";
  } else if (job.status === "failed") {
    playerBadge.textContent = "Gagal";
  } else {
    playerBadge.textContent = job.status;
  }

  if (job.result_url && job.result_url !== lastResultUrl) {
    lastResultUrl = job.result_url;
    activePlayer = "video";
    liveStream.removeAttribute("src");
    liveStream.classList.remove("ready");
    resultVideo.src = `${job.result_url}?v=${Date.now()}`;
    resultVideo.classList.add("ready");
    emptyPlayer.classList.add("hidden");
    resultVideo.load();
    loadVideoCounts(job.counts_url);
  }
}

async function loadVideoCounts(countsUrl) {
  videoCounts = null;
  lastCountsUrl = countsUrl || "";
  if (!countsUrl) {
    return;
  }

  try {
    const response = await fetch(`${countsUrl}?v=${Date.now()}`, { cache: "no-store" });
    if (!response.ok) {
      return;
    }
    videoCounts = await response.json();
    updateVideoCountsFromPlayback();
  } catch (error) {
    videoCounts = null;
  }
}

function updateVideoCountsFromPlayback() {
  if (!videoCounts || !Array.isArray(videoCounts.frames) || videoCounts.frames.length === 0) {
    return;
  }

  const fps = videoCounts.fps || 25;
  const frameNumber = Math.max(1, Math.floor((resultVideo.currentTime || 0) * fps) + 1);
  const index = Math.min(videoCounts.frames.length - 1, Math.max(0, frameNumber - 1));
  const frame = videoCounts.frames[index];
  incomingCount.textContent = frame.incoming || 0;
  outgoingCount.textContent = frame.outgoing || 0;
  frameText.textContent = `${frame.frame || frameNumber} / ${videoCounts.total_frames || videoCounts.frames.length}`;
  playerBadge.textContent = resultVideo.paused ? "Playback" : "Playing";
}

function updateLiveStatus(live) {
  if (!live) {
    return;
  }
  if (live.status === "running" || activePlayer === "live") {
    activePlayer = "live";
  }

  statusText.textContent = live.message || live.status;
  progressBar.style.width = live.status === "running" ? "100%" : "0%";
  frameText.textContent = `${live.frame || 0} frame`;
  sourceText.textContent = "Live URL";
  incomingCount.textContent = live.incoming || 0;
  outgoingCount.textContent = live.outgoing || 0;
  logText.textContent = (live.logs || []).slice(-16).join("\n");

  if (live.status === "running") {
    playerBadge.textContent = `Live ${live.fps || 0} FPS`;
    logText.textContent = [
      `Detections: ${live.detections || 0}`,
      `Tracks: ${live.tracks || 0}`,
      ...(live.logs || []).slice(-14),
    ].join("\n");
  } else {
    playerBadge.textContent = live.message || live.status;
  }
}

async function refreshStatus() {
  try {
    const response = await fetch("/api/status", { cache: "no-store" });
    const payload = await response.json();
    updateStatus(payload.job);
  } catch (error) {
    statusText.textContent = "Server tidak merespons";
  }
}

async function refreshLiveStatus() {
  try {
    const response = await fetch("/api/live/status", { cache: "no-store" });
    const payload = await response.json();
    updateLiveStatus(payload.live);
  } catch (error) {
    return;
  }
}

uploadForm.addEventListener("submit", uploadVideo);
sampleButton.addEventListener("click", startSample);
resultVideo.addEventListener("timeupdate", updateVideoCountsFromPlayback);
resultVideo.addEventListener("seeked", updateVideoCountsFromPlayback);
resultVideo.addEventListener("play", updateVideoCountsFromPlayback);
snapshotButton.addEventListener("click", loadSnapshot);
incomingLineButton.addEventListener("click", () => setLineMode("incoming"));
outgoingLineButton.addEventListener("click", () => setLineMode("outgoing"));
clearLinesButton.addEventListener("click", () => {
  incomingLine = null;
  outgoingLine = null;
  drawCanvas();
});
startLiveButton.addEventListener("click", startLiveAnalysis);

lineCanvas.addEventListener("pointerdown", (event) => {
  if (!snapshotImage) {
    return;
  }
  draftStart = canvasPoint(event);
  lineCanvas.setPointerCapture(event.pointerId);
});

lineCanvas.addEventListener("pointermove", (event) => {
  if (!draftStart || !snapshotImage) {
    return;
  }
  const point = canvasPoint(event);
  drawCanvas({ x1: draftStart.x, y1: draftStart.y, x2: point.x, y2: point.y });
});

lineCanvas.addEventListener("pointerup", (event) => {
  if (!draftStart || !snapshotImage) {
    return;
  }
  const point = canvasPoint(event);
  const line = { x1: draftStart.x, y1: draftStart.y, x2: point.x, y2: point.y };
  if (lineMode === "incoming") {
    incomingLine = line;
    setLineMode("outgoing");
  } else {
    outgoingLine = line;
  }
  draftStart = null;
  drawCanvas();
});

setInterval(refreshStatus, 1500);
setInterval(refreshLiveStatus, 1500);
refreshStatus();
refreshLiveStatus();
