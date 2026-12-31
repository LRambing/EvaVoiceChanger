import json
import os
import sys
import threading
import time
from queue import Empty, Full, Queue

import numpy as np
import sounddevice as sd

APPLIO_DIR = os.environ.get("APPLIO_DIR", r"D:\rvc_train\Applio")
os.chdir(APPLIO_DIR)
if APPLIO_DIR not in sys.path:
    sys.path.insert(0, APPLIO_DIR)

from backend.realtime.core import AUDIO_SAMPLE_RATE, VoiceChanger


def emit(obj: dict):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def queue_latest(q: Queue, item):
    try:
        q.put_nowait(item)
    except Full:
        try:
            q.get_nowait()
        except Empty:
            pass
        try:
            q.put_nowait(item)
        except Full:
            pass


def main():
    cfg_raw = sys.argv[1] if len(sys.argv) > 1 else "{}"
    cfg = json.loads(cfg_raw)

    model_path = cfg.get("pthPath", "")
    index_path = cfg.get("indexPath", "") or None
    f0_method = str(cfg.get("f0Method", "rmvpe") or "rmvpe").lower()
    if f0_method not in ("rmvpe", "fcpe", "swift", "crepe", "crepe-tiny"):
        f0_method = "rmvpe"

    if not model_path or not os.path.isfile(model_path):
        emit({"type": "error", "message": f"Модель не найдена: {model_path}"})
        sys.exit(1)

    state_lock = threading.Lock()
    params = {
        "pitch": float(cfg.get("pitch", 0)) + float(cfg.get("tune", 0)) / 100.0,
        "index_rate": float(cfg.get("indexRate", 50)) / 100.0,
        "protect": float(cfg.get("protect", 33)) / 100.0,
        "in_gain": float(cfg.get("inputGain", 100)) / 100.0,
        "out_gain": float(cfg.get("masterVolume", 100)) / 100.0,
    }

    sr = int(cfg.get("sampleRate", AUDIO_SAMPLE_RATE) or AUDIO_SAMPLE_RATE)
    chunk_ms = max(80, min(500, int(cfg.get("chunkLength", 170) or 170)))
    extra_ms = max(150, min(1200, int(cfg.get("contextLength", 550) or 550)))
    block_frame = max(2400, int((sr * chunk_ms / 1000.0) // 480) * 480)
    extra_sec = round(extra_ms / 1000.0, 2)

    in_dev = cfg.get("inputDevice")
    out_dev = cfg.get("outputDevice")
    in_id = int(in_dev) if str(in_dev).isdigit() else None
    out_id = int(out_dev) if str(out_dev).isdigit() else None

    in_info = sd.query_devices(in_id, "input")
    out_info = sd.query_devices(out_id, "output")
    in_ch = max(1, min(2, int(in_info["max_input_channels"])))
    out_ch = max(1, min(2, int(out_info["max_output_channels"])))

    emit({"type": "status", "message": "Загрузка RVC v2 модели на GPU..."})

    vc = VoiceChanger(
        block_frame=block_frame,
        cross_fade_overlap_size=0.08,
        extra_convert_size=extra_sec,
        model_path=model_path,
        index_path=index_path if (index_path and os.path.isfile(index_path)) else None,
        f0_method=f0_method,
        embedder_model="contentvec",
        silent_threshold=-65 if cfg.get("noiseGateEnabled", False) else -90,
        vad_enabled=False,
        audio_sample_rate=sr,
        index_rate=params["index_rate"],
    )
    vc.warmup(index_rate=params["index_rate"])

    stop_event = threading.Event()
    in_q: Queue = Queue(maxsize=6)
    out_q: Queue = Queue(maxsize=6)
    live_meter = {"val": 0.0}
    last_out = {"blk": np.zeros(block_frame, dtype=np.float32), "empty_streak": 0}

    def in_cb(indata, frames, time_info, status):
        mono = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
        with state_lock:
            in_g = params["in_gain"]
        mono *= in_g
        rms = float(np.sqrt(np.mean(mono * mono) + 1e-12))
        live_meter["val"] = min(1.0, rms * 4.5)
        queue_latest(in_q, mono.astype(np.float32, copy=False))

    def out_cb(outdata, frames, time_info, status):
        try:
            blk = out_q.get_nowait()
            last_out["empty_streak"] = 0
        except Empty:
            last_out["empty_streak"] += 1
            if last_out["empty_streak"] <= 2:
                # Smooth short fade of previous tail instead of hard silence click/dropout
                blk = last_out["blk"] * (0.45 if last_out["empty_streak"] == 1 else 0.15)
            else:
                outdata.fill(0)
                return
        with state_lock:
            out_g = params["out_gain"]
        blk = np.clip(blk * out_g, -0.98, 0.98)
        n = min(len(blk), frames)
        if last_out["empty_streak"] == 0:
            last_out["blk"] = blk[:frames].copy() if len(blk) >= frames else np.pad(blk, (0, frames - len(blk)))
        if n < frames:
            outdata[n:].fill(0)
        if out_ch == 1:
            outdata[:n, 0] = blk[:n]
        else:
            outdata[:n, 0] = blk[:n]
            outdata[:n, 1] = blk[:n]

    def process_loop():
        while not stop_event.is_set():
            try:
                mono = in_q.get(timeout=0.05)
            except Empty:
                continue
            with state_lock:
                p = dict(params)
            try:
                converted, vol = vc.process_audio(
                    mono,
                    f0_up_key=int(round(p["pitch"])),
                    index_rate=p["index_rate"],
                    protect=p["protect"],
                    volume_envelope=1.0,
                )
                out_arr = np.asarray(converted, dtype=np.float32).reshape(-1)
                queue_latest(out_q, out_arr)
                if vol > 0:
                    live_meter["val"] = max(live_meter["val"], min(1.0, float(vol) * 4.0))
            except Exception as exc:
                emit({"type": "error", "message": f"Ошибка инференса: {exc}"})

    def stdin_reader():
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
            except Exception:
                continue
            if cmd.get("type") == "stop":
                stop_event.set()
                break
            if cmd.get("type") == "update":
                s = cmd.get("settings") or {}
                with state_lock:
                    if "pitch" in s or "tune" in s:
                        params["pitch"] = float(s.get("pitch", 0)) + float(s.get("tune", 0)) / 100.0
                    if "indexRate" in s:
                        params["index_rate"] = float(s["indexRate"]) / 100.0
                    if "protect" in s:
                        params["protect"] = float(s["protect"]) / 100.0
                    if "inputGain" in s:
                        params["in_gain"] = float(s["inputGain"]) / 100.0
                    if "masterVolume" in s:
                        params["out_gain"] = float(s["masterVolume"]) / 100.0

    worker_t = threading.Thread(target=process_loop, daemon=True)
    stdin_t = threading.Thread(target=stdin_reader, daemon=True)

    in_stream = sd.InputStream(
        device=in_id,
        samplerate=sr,
        blocksize=block_frame,
        channels=in_ch,
        dtype="float32",
        callback=in_cb,
    )
    out_stream = sd.OutputStream(
        device=out_id,
        samplerate=sr,
        blocksize=block_frame,
        channels=out_ch,
        dtype="float32",
        callback=out_cb,
    )

    worker_t.start()
    stdin_t.start()
    in_stream.start()
    out_stream.start()
    emit({"type": "ready", "message": "RVC v2 активен (GPU)", "blockFrame": block_frame})

    try:
        while not stop_event.is_set():
            emit({"type": "meter", "meter": round(float(live_meter["val"]), 4)})
            time.sleep(0.085)
    finally:
        stop_event.set()
        for s in (in_stream, out_stream):
            try:
                s.stop()
                s.close()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        emit({"type": "error", "message": str(exc)})
        sys.exit(1)
