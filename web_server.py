import cgi
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from live_analysis import LiveAnalyzer, grab_snapshot


ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
STATIC = WEB / "static"
UPLOADS = WEB / "uploads"
OUTPUTS = WEB / "outputs"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
TORCH_HOME = ROOT / ".cache" / "torch"
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".webm"}

JOB_LOCK = threading.Lock()
CURRENT_JOB = None
JOBS = {}
LIVE_LOCK = threading.Lock()
LIVE_SESSION = None


def safe_name(filename):
    stem = Path(filename or "video.mp4").name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._")
    return stem or "video.mp4"


def json_response(handler, payload, status=HTTPStatus.OK):
    data = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def read_json(handler):
    length = int(handler.headers.get("Content-Length", 0))
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    return json.loads(raw.decode("utf-8"))


def validate_live_url(source):
    if not source or not source.startswith(("http://", "https://", "rtsp://")):
        raise ValueError("URL live stream harus diawali http://, https://, atau rtsp://")
    if "…" in source or "..." in source:
        raise ValueError("URL masih terpotong. Paste URL CCTV lengkap tanpa karakter elipsis.")
    return source


def get_live_session():
    with LIVE_LOCK:
        return LIVE_SESSION


def set_live_session(session):
    global LIVE_SESSION
    with LIVE_LOCK:
        if LIVE_SESSION is not None:
            LIVE_SESSION.stop()
        LIVE_SESSION = session


def set_job(job_id, **updates):
    with JOB_LOCK:
        job = JOBS[job_id]
        job.update(updates)
        if job.get("status") in {"done", "failed"}:
            persist_job(job)
        return dict(job)


def get_current_job():
    with JOB_LOCK:
        if CURRENT_JOB and CURRENT_JOB in JOBS:
            return dict(JOBS[CURRENT_JOB])
        if JOBS:
            latest = max(JOBS.values(), key=lambda item: item["created_at"])
            return dict(latest)
    return load_latest_job()


def persist_job(job):
    output_dir = OUTPUTS / job["id"]
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {key: value for key, value in job.items() if key not in {"pid"}}
    (output_dir / "job.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_latest_job():
    job_files = sorted(OUTPUTS.glob("*/job.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    for job_file in job_files:
        try:
            return json.loads(job_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue

    output_files = sorted(OUTPUTS.glob("*/*.mp4"), key=lambda path: path.stat().st_mtime, reverse=True)
    if output_files:
        output = output_files[0]
        job_id = output.parent.name
        return {
            "id": job_id,
            "created_at": output.stat().st_mtime,
            "status": "done",
            "message": "Analisis selesai",
            "source_name": output.name,
            "progress": 100,
            "frame": 0,
            "total_frames": 0,
            "incoming": 0,
            "outgoing": 0,
            "logs": [],
            "result_url": f"/media/{job_id}/{output.name}",
            "result_name": output.name,
            "counts_url": f"/media/{job_id}/{output.with_suffix('.counts.json').name}" if output.with_suffix(".counts.json").exists() else None,
        }
    return None


def append_log(job_id, line):
    with JOB_LOCK:
        job = JOBS[job_id]
        logs = job.setdefault("logs", [])
        logs.append(line)
        del logs[:-80]


def parse_tracker_line(job_id, line):
    frame_match = re.search(r"\((\d+)/(\d+)\)", line)
    if frame_match:
        current = int(frame_match.group(1))
        total = int(frame_match.group(2))
        percent = round((current / total) * 100, 1) if total else 0
        set_job(job_id, frame=current, total_frames=total, progress=percent)

    direction_match = re.search(r"ID:\s*\d+,\s*H:\s*\d+\s+(North|South)", line)
    if direction_match:
        with JOB_LOCK:
            job = JOBS[job_id]
            if direction_match.group(1) == "North":
                job["outgoing"] += 1
            else:
                job["incoming"] += 1


def run_tracker(job_id):
    job = set_job(job_id, status="processing", message="Analisis berjalan")
    output_dir = OUTPUTS / job_id
    output_dir.mkdir(parents=True, exist_ok=True)

    command = [
        str(PYTHON),
        "tracker.py",
        "--device",
        "cpu",
        "--save-vid",
        "--save-counts",
        "--source",
        job["source_path"],
        "--imgsz",
        "320",
        "--classes",
        "2",
        "3",
        "5",
        "7",
        "--project",
        str(OUTPUTS),
        "--name",
        job_id,
        "--exist-ok",
    ]
    env = os.environ.copy()
    env["TORCH_HOME"] = str(TORCH_HOME)

    try:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        set_job(job_id, pid=process.pid)
        for raw_line in process.stdout or []:
            line = raw_line.strip()
            if not line:
                continue
            append_log(job_id, line)
            parse_tracker_line(job_id, line)

        code = process.wait()
        if code != 0:
            set_job(job_id, status="failed", message=f"Analisis gagal dengan kode {code}")
            return

        output_files = sorted(output_dir.glob("*.mp4"), key=lambda path: path.stat().st_mtime, reverse=True)
        if not output_files:
            set_job(job_id, status="failed", message="Output video tidak ditemukan")
            return

        output = output_files[0]
        counts_file = output.with_suffix(".counts.json")
        set_job(
            job_id,
            status="done",
            message="Analisis selesai",
            progress=100,
            result_url=f"/media/{job_id}/{output.name}",
            result_name=output.name,
            counts_url=f"/media/{job_id}/{counts_file.name}" if counts_file.exists() else None,
        )
    except Exception as exc:
        append_log(job_id, str(exc))
        set_job(job_id, status="failed", message=str(exc))


def start_job(source_path, original_name):
    global CURRENT_JOB

    job_id = time.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]
    with JOB_LOCK:
        CURRENT_JOB = job_id
        JOBS[job_id] = {
            "id": job_id,
            "created_at": time.time(),
            "status": "queued",
            "message": "Menunggu analisis",
            "source_path": str(source_path),
            "source_name": original_name,
            "progress": 0,
            "frame": 0,
            "total_frames": 0,
            "incoming": 0,
            "outgoing": 0,
            "logs": [],
            "result_url": None,
            "result_name": None,
            "counts_url": None,
            "pid": None,
        }

    thread = threading.Thread(target=run_tracker, args=(job_id,), daemon=True)
    thread.start()
    return dict(JOBS[job_id])


class VehicleCountingHandler(BaseHTTPRequestHandler):
    server_version = "VehicleCountingYOLO/1.0"

    def log_message(self, format, *args):
        return

    def do_GET(self):
        return self.route_get(send_body=True)

    def do_HEAD(self):
        return self.route_get(send_body=False)

    def route_get(self, send_body=True):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path == "/":
            return self.serve_file(STATIC / "index.html", "text/html; charset=utf-8", send_body)
        if path == "/api/status":
            return json_response(self, {"job": get_current_job()})
        if path == "/api/live/status":
            session = get_live_session()
            return json_response(self, {"live": session.snapshot() if session else None})
        if path == "/api/live/snapshot":
            return self.handle_live_snapshot(parsed)
        if path == "/api/live/stream.mjpg":
            return self.handle_live_stream()
        if path.startswith("/static/"):
            target = STATIC / path[len("/static/"):]
            return self.serve_file(target, send_body=send_body)
        if path.startswith("/media/"):
            parts = path.strip("/").split("/")
            if len(parts) != 3:
                return self.send_error(HTTPStatus.NOT_FOUND)
            target = OUTPUTS / parts[1] / parts[2]
            return self.serve_file(target, send_body=send_body)
        return self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/upload":
            return self.handle_upload()
        if parsed.path == "/api/sample":
            sample = ROOT / "input_preview.mp4"
            if not sample.exists():
                sample = ROOT / "input.mp4"
            job = start_job(sample, sample.name)
            return json_response(self, {"job": job})
        if parsed.path == "/api/live/start":
            return self.handle_live_start()
        if parsed.path == "/api/live/stop":
            session = get_live_session()
            if session:
                session.stop()
            return json_response(self, {"live": session.snapshot() if session else None})
        return self.send_error(HTTPStatus.NOT_FOUND)

    def handle_live_snapshot(self, parsed):
        try:
            query = parse_qs(parsed.query)
            source = validate_live_url(query.get("url", [""])[0])
            snapshot = grab_snapshot(source)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(snapshot)))
            self.end_headers()
            self.wfile.write(snapshot)
        except Exception as exc:
            return json_response(self, {"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def handle_live_start(self):
        try:
            payload = read_json(self)
            source = validate_live_url(payload.get("url", ""))
            incoming_line = payload.get("incomingLine")
            outgoing_line = payload.get("outgoingLine")
            if not incoming_line or not outgoing_line:
                return json_response(self, {"error": "Garis incoming dan outgoing harus digambar dulu"}, HTTPStatus.BAD_REQUEST)

            session = LiveAnalyzer(source, incoming_line, outgoing_line)
            set_live_session(session)
            session.start()
            return json_response(self, {"live": session.snapshot()})
        except Exception as exc:
            return json_response(self, {"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def handle_live_stream(self):
        session = get_live_session()
        if not session:
            return self.send_error(HTTPStatus.NOT_FOUND)

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        last_frame = None
        try:
            while True:
                frame = session.latest_frame()
                if frame is None:
                    time.sleep(0.1)
                    continue
                if frame == last_frame:
                    time.sleep(0.04)
                last_frame = frame
                self.wfile.write(b"--frame\r\n")
                self.wfile.write(b"Content-Type: image/jpeg\r\n")
                self.wfile.write(f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii"))
                self.wfile.write(frame)
                self.wfile.write(b"\r\n")
        except (BrokenPipeError, ConnectionResetError):
            return

    def handle_upload(self):
        ctype, pdict = cgi.parse_header(self.headers.get("Content-Type", ""))
        if ctype != "multipart/form-data":
            return json_response(self, {"error": "Form upload tidak valid"}, HTTPStatus.BAD_REQUEST)

        pdict["boundary"] = bytes(pdict["boundary"], "utf-8")
        pdict["CONTENT-LENGTH"] = int(self.headers.get("Content-Length", 0))
        form = cgi.FieldStorage(fp=self.rfile, headers=self.headers, environ={
            "REQUEST_METHOD": "POST",
            "CONTENT_TYPE": self.headers.get("Content-Type"),
        })
        field = form["video"] if "video" in form else None
        if field is None or not getattr(field, "filename", None):
            return json_response(self, {"error": "Video belum dipilih"}, HTTPStatus.BAD_REQUEST)

        filename = safe_name(field.filename)
        if Path(filename).suffix.lower() not in VIDEO_EXTENSIONS:
            return json_response(self, {"error": "Format video belum didukung"}, HTTPStatus.BAD_REQUEST)

        UPLOADS.mkdir(parents=True, exist_ok=True)
        stored_name = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}_{filename}"
        target = UPLOADS / stored_name
        with target.open("wb") as output:
            shutil.copyfileobj(field.file, output)

        job = start_job(target, filename)
        return json_response(self, {"job": job}, HTTPStatus.CREATED)

    def serve_file(self, target, content_type=None, send_body=True):
        try:
            target = target.resolve()
            allowed_roots = [STATIC.resolve(), OUTPUTS.resolve()]
            if not any(target == root or root in target.parents for root in allowed_roots):
                return self.send_error(HTTPStatus.FORBIDDEN)
            if not target.exists() or not target.is_file():
                return self.send_error(HTTPStatus.NOT_FOUND)

            file_size = target.stat().st_size
            content_type = content_type or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            start = 0
            end = file_size - 1
            status = HTTPStatus.OK
            range_header = self.headers.get("Range")

            if range_header:
                match = re.match(r"bytes=(\d+)-(\d*)", range_header)
                if match:
                    start = int(match.group(1))
                    if match.group(2):
                        end = min(int(match.group(2)), end)
                    status = HTTPStatus.PARTIAL_CONTENT

            if start > end or start >= file_size:
                self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                return

            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()

            if not send_body:
                return

            with target.open("rb") as file:
                file.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = file.read(min(1024 * 512, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except BrokenPipeError:
            return


def main():
    STATIC.mkdir(parents=True, exist_ok=True)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    OUTPUTS.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("PORT", "8000"))
    address = ("127.0.0.1", port)
    httpd = ThreadingHTTPServer(address, VehicleCountingHandler)
    print(f"Vehicle Counting YOLO web app: http://{address[0]}:{address[1]}")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
