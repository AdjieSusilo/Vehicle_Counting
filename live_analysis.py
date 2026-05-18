import os
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import cv2
import numpy as np
import torch
import yt_dlp


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "yolov5"))

from yolov5.models.common import DetectMultiBackend
from yolov5.utils.augmentations import letterbox
from yolov5.utils.general import check_img_size, non_max_suppression, scale_boxes, xyxy2xywh
from yolov5.utils.plots import Annotator, colors
from yolov5.utils.torch_utils import select_device
from deep_sort.deep_sort import DeepSort
from deep_sort.utils.parser import get_config


VEHICLE_CLASSES = [2, 3, 5, 7]
LINE_TOLERANCE_PX = 85
YOUTUBE_DOMAINS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}


def is_youtube_url(source):
    host = urlparse(source).netloc.lower()
    return host in YOUTUBE_DOMAINS or host.endswith(".youtube.com")


def resolve_video_source(source):
    if not is_youtube_url(source):
        return source

    options = {
        "quiet": True,
        "no_warnings": True,
        "format": "best[height<=720][ext=mp4]/best[height<=720]/best",
        "noplaylist": True,
    }
    with yt_dlp.YoutubeDL(options) as downloader:
        info = downloader.extract_info(source, download=False)
        return info["url"]


def open_capture(source):
    capture = cv2.VideoCapture(resolve_video_source(source))
    capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    capture.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 8000)
    capture.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 8000)
    return capture


def grab_snapshot(source):
    capture = open_capture(source)
    try:
        if not capture.isOpened():
            raise RuntimeError("Stream tidak bisa dibuka. Pastikan URL CCTV lengkap dan bisa diakses.")

        ok, frame = capture.read()
        if not ok or frame is None:
            raise RuntimeError("Frame pertama tidak terbaca dari stream.")

        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not ok:
            raise RuntimeError("Snapshot gagal dibuat.")
        return encoded.tobytes()
    finally:
        capture.release()


def ccw(a, b, c):
    return (c[1] - a[1]) * (b[0] - a[0]) > (b[1] - a[1]) * (c[0] - a[0])


def intersects(a, b, c, d):
    return ccw(a, c, d) != ccw(b, c, d) and ccw(a, b, c) != ccw(a, b, d)


def line_side(point, line):
    (x1, y1), (x2, y2) = line
    return (x2 - x1) * (point[1] - y1) - (y2 - y1) * (point[0] - x1)


def point_segment_distance(point, line):
    (x1, y1), (x2, y2) = line
    px, py = point
    dx = x2 - x1
    dy = y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return float(np.hypot(px - x1, py - y1))

    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length_sq))
    projection = (x1 + t * dx, y1 + t * dy)
    return float(np.hypot(px - projection[0], py - projection[1]))


def crossed_line(previous, current, line, tolerance=LINE_TOLERANCE_PX):
    previous_side = line_side(previous, line)
    current_side = line_side(current, line)
    changed_side = (previous_side <= 0 <= current_side) or (current_side <= 0 <= previous_side)
    close_to_line = min(point_segment_distance(previous, line), point_segment_distance(current, line)) <= tolerance
    return intersects(previous, current, line[0], line[1]) or (changed_side and close_to_line)


def normalize_line(line):
    return (
        (int(line["x1"]), int(line["y1"])),
        (int(line["x2"]), int(line["y2"])),
    )


class LiveAnalyzer:
    def __init__(self, source, incoming_line, outgoing_line, imgsz=320):
        self.source = source
        self.incoming_line = normalize_line(incoming_line)
        self.outgoing_line = normalize_line(outgoing_line)
        self.imgsz = imgsz
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.frame = None
        self.status = "idle"
        self.message = "Belum berjalan"
        self.incoming = 0
        self.outgoing = 0
        self.frame_index = 0
        self.fps = 0
        self.logs = []
        self.last_centers = {}
        self.counted = set()
        self.last_detections = 0
        self.last_tracks = 0

    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2)
        with self.lock:
            self.status = "stopped"
            self.message = "Live analysis dihentikan"

    def snapshot(self):
        with self.lock:
            return {
                "status": self.status,
                "message": self.message,
                "incoming": self.incoming,
                "outgoing": self.outgoing,
                "frame": self.frame_index,
                "fps": self.fps,
                "detections": self.last_detections,
                "tracks": self.last_tracks,
                "logs": list(self.logs[-20:]),
            }

    def latest_frame(self):
        with self.lock:
            return self.frame

    def append_log(self, line):
        with self.lock:
            self.logs.append(line)
            del self.logs[:-60]

    def set_state(self, status=None, message=None, frame=None):
        with self.lock:
            if status is not None:
                self.status = status
            if message is not None:
                self.message = message
            if frame is not None:
                self.frame = frame

    def run(self):
        self.set_state("loading", "Memuat YOLO dan DeepSORT")
        try:
            device = select_device("0" if torch.cuda.is_available() else "cpu")
            model = DetectMultiBackend(str(ROOT / "yolov5s.pt"), device=device, dnn=False)
            stride, names, pt = model.stride, model.names, model.pt
            imgsz = check_img_size([self.imgsz, self.imgsz], s=stride)
            half = pt and device.type != "cpu"
            if pt:
                model.model.half() if half else model.model.float()

            cfg = get_config()
            cfg.merge_from_file(str(ROOT / "deep_sort" / "configs" / "deep_sort.yaml"))
            deepsort = DeepSort(
                "osnet_x0_25",
                max_dist=cfg.DEEPSORT.MAX_DIST,
                max_iou_distance=cfg.DEEPSORT.MAX_IOU_DISTANCE,
                max_age=cfg.DEEPSORT.MAX_AGE,
                n_init=cfg.DEEPSORT.N_INIT,
                nn_budget=cfg.DEEPSORT.NN_BUDGET,
                use_cuda=device.type != "cpu",
            )

            capture = open_capture(self.source)
            if not capture.isOpened():
                self.set_state("failed", "Stream tidak bisa dibuka")
                return

            self.set_state("running", "Live analysis berjalan")
            last_tick = time.time()

            while not self.stop_event.is_set():
                ok, frame = capture.read()
                if not ok or frame is None:
                    self.append_log("Frame tidak terbaca, mencoba lanjut")
                    time.sleep(0.4)
                    continue

                self.frame_index += 1
                output = self.process_frame(frame, model, names, device, pt, imgsz, deepsort, half)
                now = time.time()
                elapsed = max(now - last_tick, 1e-6)
                last_tick = now
                with self.lock:
                    self.fps = round(1 / elapsed, 1)

                ok, encoded = cv2.imencode(".jpg", output, [cv2.IMWRITE_JPEG_QUALITY, 78])
                if ok:
                    self.set_state(frame=encoded.tobytes())

            capture.release()
        except Exception as exc:
            self.append_log(str(exc))
            self.set_state("failed", str(exc))

    def process_frame(self, frame, model, names, device, pt, imgsz, deepsort, half):
        img = letterbox(frame, imgsz, stride=model.stride, auto=pt)[0]
        img = img.transpose((2, 0, 1))[::-1]
        img = np.ascontiguousarray(img)
        img = torch.from_numpy(img).to(device)
        img = img.half() if half else img.float()
        img /= 255.0
        if img.ndimension() == 3:
            img = img.unsqueeze(0)

        with torch.no_grad():
            pred = model(img, augment=False, visualize=False)
        pred = non_max_suppression(pred, 0.25, 0.5, VEHICLE_CLASSES, False, max_det=100)

        annotator = Annotator(frame.copy(), line_width=2, pil=False)
        detections_count = 0
        tracks_count = 0
        for det in pred:
            if det is not None and len(det):
                detections_count += len(det)
                det[:, :4] = scale_boxes(img.shape[2:], det[:, :4], frame.shape).round()
                xywhs = xyxy2xywh(det[:, 0:4])
                confs = det[:, 4]
                clss = det[:, 5]
                outputs = deepsort.update(xywhs.cpu(), confs.cpu(), clss.cpu(), frame)
                if len(outputs) > 0:
                    tracks_count += len(outputs)
                    for output, conf in zip(outputs, confs):
                        bbox = output[0:4]
                        track_id = int(output[4])
                        cls = int(output[5])
                        self.count_crossings(track_id, bbox)
                        label = f"{track_id} {names[cls]} {float(conf):.2f}"
                        annotator.box_label(bbox, label, color=colors(cls, True))
            else:
                deepsort.increment_ages()

        with self.lock:
            self.last_detections = detections_count
            self.last_tracks = tracks_count
        if self.frame_index % 20 == 0:
            self.append_log(f"Frame {self.frame_index}: detections={detections_count}, tracks={tracks_count}")

        output = annotator.result()
        self.draw_overlay(output)
        return output

    def count_crossings(self, track_id, bbox):
        x1, y1, x2, y2 = [int(value) for value in bbox]
        center = (int((x1 + x2) / 2), int(y2))
        previous = self.last_centers.get(track_id)
        self.last_centers[track_id] = center
        if previous is None:
            return

        for name, line in (("incoming", self.incoming_line), ("outgoing", self.outgoing_line)):
            key = (name, track_id)
            if key in self.counted:
                continue
            if crossed_line(previous, center, line):
                self.counted.add(key)
                with self.lock:
                    if name == "incoming":
                        self.incoming += 1
                    else:
                        self.outgoing += 1
                self.append_log(f"ID {track_id} crossing {name}")

    def draw_overlay(self, frame):
        cv2.line(frame, self.incoming_line[0], self.incoming_line[1], (255, 0, 0), 3)
        cv2.line(frame, self.outgoing_line[0], self.outgoing_line[1], (0, 0, 255), 3)
        cv2.putText(frame, f"Incoming: {self.incoming}", (32, 52), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 0, 0), 3)
        cv2.putText(frame, f"Outgoing: {self.outgoing}", (32, 96), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 255), 3)
        cv2.putText(frame, f"FPS: {self.fps}", (32, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 160, 0), 2)
