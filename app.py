import json
import os
import re
import shutil
import subprocess
import sys
import threading
import numpy as np
import sounddevice as sd
from scipy.signal import butter, sosfilt, sosfilt_zi
import webview


def resource_path(relative: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


def _pick_best_devices(in_dev="", out_dev=""):
    """Automatically pick compatible input/output devices from the same host API."""
    try:
        devs = list(sd.query_devices())
        apis = list(sd.query_hostapis())
    except Exception:
        return str(in_dev or ""), str(out_dev or "")

    def api_rank(api_name: str) -> int:
        n = api_name.lower()
        if "wasapi" in n:
            return 0
        if "directsound" in n:
            return 1
        if "mme" in n:
            return 2
        if "wdm-ks" in n:
            return 4
        return 3

    def is_valid(idx_str, kind):
        if not str(idx_str).isdigit():
            return False
        i = int(idx_str)
        if i < 0 or i >= len(devs):
            return False
        key = "max_input_channels" if kind == "in" else "max_output_channels"
        return devs[i].get(key, 0) > 0

    if is_valid(in_dev, "in") and is_valid(out_dev, "out"):
        i_in, i_out = int(in_dev), int(out_dev)
        if devs[i_in].get("hostapi") == devs[i_out].get("hostapi"):
            return str(i_in), str(i_out)

    # Group valid devices by host API priority (WASAPI -> DirectSound -> MME)
    by_api = {}
    for idx, d in enumerate(devs):
        api_idx = d.get("hostapi", -1)
        api_name = apis[api_idx]["name"] if 0 <= api_idx < len(apis) else ""
        if "wdm-ks" in api_name.lower():
            continue
        by_api.setdefault(api_idx, {"rank": api_rank(api_name), "ins": [], "outs": []})
        if d.get("max_input_channels", 0) > 0:
            by_api[api_idx]["ins"].append((idx, d.get("name", "")))
        if d.get("max_output_channels", 0) > 0:
            by_api[api_idx]["outs"].append((idx, d.get("name", "")))

    skip_in = ("sound mapper", "переназнач", "первичный", "primary", "cable output", "voicemod", "virtual", "stereo mix", "стерео микшер")

    for _api_idx, bucket in sorted(by_api.items(), key=lambda kv: kv[1]["rank"]):
        ins = bucket["ins"]
        outs = bucket["outs"]
        if not ins or not outs:
            continue

        # Pick real physical mic first
        chosen_in = None
        for idx, name in ins:
            nl = name.lower()
            if not any(k in nl for k in skip_in):
                chosen_in = idx
                break
        if chosen_in is None:
            for idx, name in ins:
                if "cable output" not in name.lower():
                    chosen_in = idx
                    break
        if chosen_in is None:
            chosen_in = ins[0][0]

        # Pick virtual cable (prefer CABLE Input non-16ch) -> Voicemod -> default output
        chosen_out = None
        for idx, name in outs:
            nl = name.lower()
            if "cable input" in nl and "16ch" not in nl:
                chosen_out = idx
                break
        if chosen_out is None:
            for idx, name in outs:
                nl = name.lower()
                if "voicemod" in nl or ("cable in" in nl and "16ch" not in nl):
                    chosen_out = idx
                    break
        if chosen_out is None:
            for idx, name in outs:
                nl = name.lower()
                if not any(k in nl for k in ("sound mapper", "переназнач", "первичный", "primary")):
                    chosen_out = idx
                    break
        if chosen_out is None:
            chosen_out = outs[0][0]

        return str(chosen_in), str(chosen_out)

    return str(in_dev or ""), str(out_dev or "")


def get_config_dir() -> str:
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(appdata, "EvaVoiceChanger")
    os.makedirs(path, exist_ok=True)
    return path


DEFAULT_SETTINGS = {
    "masterVolume": 100,
    "inputGain": 100,
    "pitch": 0,
    "tune": 0,
    "indexRate": 50,
    "protect": 33,
    "selfMonitor": False,
    "noiseGateEnabled": True,
    "noiseGateLevel": 20,
    "radioEnabled": False,
    "radioMix": 70,
    "highpassEnabled": True,
    "sampleRate": 48000,
    "f0Method": "rmvpe",
    "quality": "custom",
    "chunkLength": 170,
    "contextLength": 550,
    "monitorGain": 100,
    "pthPath": "",
    "indexPath": "",
    "inputDevice": "",
    "outputDevice": "",
    "bufferSize": 512,
    "toggleHotkey": "F9",
    "muteHotkey": "F10",
    "accentColor": "#FFFFFF",
    "textColor": "#F4F4F4",
    "bgColor": "#080808",
    "bgImage": "",
    "bgBlur": 2,
    "bgBrightness": 68,
    "panelOpacity": 76,
    "animationsEnabled": True,
}


class AudioEngine:
    def __init__(self):
        self.lock = threading.Lock()
        self.settings = dict(DEFAULT_SETTINGS)
        self.stream = None
        self.running = False
        self.meter = 0.0
        self.eq_bands = [0.0, 0.0, 0.0, 0.0, 0.0]
        self._hp_sos = None
        self._hp_zi = None
        self._bp_sos = None
        self._bp_zi = None
        self._sr = 48000
        self._pitch_buf = np.zeros(8192, dtype=np.float32)
        self._pitch_write = 0
        self._pitch_phase = 0.0

    def _pitch_shift_realtime(self, x: np.ndarray, semitones: float) -> np.ndarray:
        if abs(semitones) < 0.01:
            return x
        ratio = float(2.0 ** (semitones / 12.0))
        buf = self._pitch_buf
        buf_len = len(buf)
        win = 1024.0
        n = len(x)
        # Write incoming block into circular buffer
        w = self._pitch_write
        idx = (w + np.arange(n)) % buf_len
        buf[idx] = x
        self._pitch_write = (w + n) % buf_len

        # Dual-tap Hann-windowed fractional delay line (classic real-time shifter)
        delta = (1.0 - ratio) / win
        phases = (self._pitch_phase + delta * np.arange(n, dtype=np.float64)) % 1.0
        self._pitch_phase = float((self._pitch_phase + delta * n) % 1.0)
        p1 = phases
        p2 = (phases + 0.5) % 1.0

        d1 = 16.0 + p1 * win
        d2 = 16.0 + p2 * win
        w1 = 0.5 - 0.5 * np.cos(2.0 * np.pi * p1)
        w2 = 0.5 - 0.5 * np.cos(2.0 * np.pi * p2)

        base = w + np.arange(n, dtype=np.float64)
        pos1 = (base - d1) % buf_len
        pos2 = (base - d2) % buf_len

        i1 = pos1.astype(np.int32)
        f1 = (pos1 - i1).astype(np.float32)
        s1 = buf[i1] * (1.0 - f1) + buf[(i1 + 1) % buf_len] * f1

        i2 = pos2.astype(np.int32)
        f2 = (pos2 - i2).astype(np.float32)
        s2 = buf[i2] * (1.0 - f2) + buf[(i2 + 1) % buf_len] * f2

        return (s1 * w1.astype(np.float32) + s2 * w2.astype(np.float32)).astype(np.float32)

    def _compute_eq(self, x: np.ndarray):
        if len(x) < 64:
            return
        spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
        n = len(spec)
        if n < 10:
            return
        splits = np.array_split(spec[1:], 5)
        bands = []
        for seg in splits:
            val = float(np.sqrt(np.mean(seg * seg) + 1e-12))
            bands.append(min(1.0, val * 0.65))
        self.eq_bands = bands

    def _build_filters(self, sr: int):
        self._sr = sr
        self._hp_sos = butter(2, 80, btype="highpass", fs=sr, output="sos")
        self._hp_zi = sosfilt_zi(self._hp_sos) * 0.0
        low = max(250, min(500, sr * 0.1))
        high = max(2400, min(3200, sr * 0.4))
        self._bp_sos = butter(4, [low, high], btype="bandpass", fs=sr, output="sos")
        self._bp_zi = sosfilt_zi(self._bp_sos) * 0.0

    def update_settings(self, new_settings: dict):
        with self.lock:
            self.settings.update(new_settings or {})

    def _callback(self, indata, outdata, frames, time_info, status):
        with self.lock:
            s = dict(self.settings)

        x = indata[:, 0].astype(np.float32, copy=True)
        in_gain = float(s.get("inputGain", 100)) / 100.0
        out_gain = float(s.get("masterVolume", 100)) / 100.0
        x *= in_gain

        rms = float(np.sqrt(np.mean(x * x) + 1e-12))
        self.meter = min(1.0, rms * 3.5)
        self._compute_eq(x)

        pitch_st = float(s.get("pitch", 0)) + float(s.get("tune", 0)) / 100.0
        if abs(pitch_st) >= 0.01:
            x = self._pitch_shift_realtime(x, pitch_st)

        if s.get("noiseGateEnabled", True):
            threshold = (float(s.get("noiseGateLevel", 20)) / 100.0) * 0.08
            if rms < threshold:
                x *= 0.08

        if s.get("highpassEnabled", True) and self._hp_sos is not None:
            x, self._hp_zi = sosfilt(self._hp_sos, x, zi=self._hp_zi)

        if s.get("radioEnabled", False) and self._bp_sos is not None:
            mix = float(s.get("radioMix", 70)) / 100.0
            filtered, self._bp_zi = sosfilt(self._bp_sos, x, zi=self._bp_zi)
            filtered = np.tanh(filtered * 2.2) * 0.65
            noise = np.random.normal(0.0, 0.004 * mix, size=filtered.shape).astype(np.float32)
            x = x * (1.0 - mix) + (filtered + noise) * mix

        y = np.clip(x * out_gain, -0.98, 0.98)
        outdata[:, 0] = y

    def start(self, settings: dict):
        self.stop()
        self.update_settings(settings)
        sr = int(self.settings.get("sampleRate", 48000))
        block = int(self.settings.get("bufferSize", 512))
        in_dev, out_dev = _pick_best_devices(
            self.settings.get("inputDevice"),
            self.settings.get("outputDevice"),
        )
        in_idx = int(in_dev) if str(in_dev).isdigit() else None
        out_idx = int(out_dev) if str(out_dev).isdigit() else None

        self._build_filters(sr)
        self.stream = sd.Stream(
            samplerate=sr,
            blocksize=block,
            device=(in_idx, out_idx),
            channels=1,
            dtype="float32",
            callback=self._callback,
        )
        self.stream.start()
        self.running = True

    def stop(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        self.running = False
        self.meter = 0.0
        self.eq_bands = [0.0, 0.0, 0.0, 0.0, 0.0]


class Api:
    def __init__(self, window_ref):
        self._window_ref = window_ref
        self.engine = AudioEngine()
        self.settings_path = os.path.join(get_config_dir(), "settings.json")
        self.presets_path = os.path.join(get_config_dir(), "presets.json")
        self.settings = self._load_json(self.settings_path, dict(DEFAULT_SETTINGS))
        auto_in, auto_out = _pick_best_devices(
            self.settings.get("inputDevice", ""),
            self.settings.get("outputDevice", ""),
        )
        if auto_in != self.settings.get("inputDevice", "") or auto_out != self.settings.get("outputDevice", ""):
            self.settings["inputDevice"] = auto_in
            self.settings["outputDevice"] = auto_out
            self._save_json(self.settings_path, self.settings)
        self.presets = self._load_json(self.presets_path, [])
        self.engine.update_settings(self.settings)
        self._rvc_proc = None
        self._rvc_running = False
        self._rvc_ready = False
        self._rvc_meter = 0.0
        self._rvc_eq = [0.0, 0.0, 0.0, 0.0, 0.0]
        self._rvc_error = ""
        self._train_proc = None
        self._train_lock = threading.Lock()
        self._train_state = {
            "running": False,
            "stage": "ОЖИДАНИЕ",
            "epoch": 0,
            "totalEpochs": 0,
            "loss": "",
            "log": "",
            "pthPath": "",
            "indexPath": "",
            "error": "",
        }

    def _load_json(self, path: str, fallback):
        try:
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass
        return fallback

    def _save_json(self, path: str, data):
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def get_initial_state(self):
        return {
            "settings": self.settings,
            "presets": self.presets,
            "running": self.engine.running,
        }

    def update_settings(self, new_settings: dict):
        if isinstance(new_settings, dict):
            self.settings.update(new_settings)
            self.engine.update_settings(self.settings)
            self._save_json(self.settings_path, self.settings)
            if self._rvc_proc is not None and self._rvc_running:
                try:
                    msg = json.dumps({"type": "update", "settings": self.settings}, ensure_ascii=False) + "\n"
                    self._rvc_proc.stdin.write(msg)
                    self._rvc_proc.stdin.flush()
                except Exception:
                    pass
        return True

    def list_devices(self):
        inputs = []
        outputs = []
        try:
            apis = list(sd.query_hostapis())
            for idx, dev in enumerate(sd.query_devices()):
                api_idx = dev.get("hostapi", -1)
                api_name = apis[api_idx]["name"] if 0 <= api_idx < len(apis) else ""
                short_api = (
                    "WASAPI" if "wasapi" in api_name.lower()
                    else "DS" if "directsound" in api_name.lower()
                    else "WDM-KS" if "wdm-ks" in api_name.lower()
                    else "MME"
                )
                label = f"{dev.get('name', f'Device {idx}')} [{short_api}]"
                if dev.get("max_input_channels", 0) > 0:
                    inputs.append({"index": idx, "name": label})
                if dev.get("max_output_channels", 0) > 0:
                    outputs.append({"index": idx, "name": label})
        except Exception:
            pass
        return {"inputs": inputs, "outputs": outputs}

    def _stop_rvc(self):
        proc = self._rvc_proc
        self._rvc_proc = None
        self._rvc_running = False
        self._rvc_ready = False
        self._rvc_meter = 0.0
        self._rvc_eq = [0.0, 0.0, 0.0, 0.0, 0.0]
        if proc is not None:
            try:
                proc.stdin.write('{"type":"stop"}\n')
                proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass

    def start_audio(self, settings: dict):
        self.stop_audio()
        self.update_settings(settings)
        pth = str(self.settings.get("pthPath", "") or "").strip()
        applio_dir = r"D:\rvc_train\Applio"
        py_exe = os.path.join(applio_dir, ".venv", "Scripts", "python.exe")
        worker_py = os.path.join(r"D:\rvc_train\srs_voice_changer", "rvc_worker.py")
        if pth and os.path.isfile(pth) and os.path.isfile(py_exe) and os.path.isfile(worker_py):
            try:
                env = os.environ.copy()
                env["APPLIO_DIR"] = applio_dir
                env["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
                flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                cfg_json = json.dumps(self.settings, ensure_ascii=False)
                proc = subprocess.Popen(
                    [py_exe, "-u", worker_py, cfg_json],
                    cwd=applio_dir,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=flags,
                )
                self._rvc_proc = proc
                self._rvc_running = True
                self._rvc_ready = False
                self._rvc_error = ""

                def _reader():
                    for raw in proc.stdout:
                        line = raw.strip()
                        if not line:
                            continue
                        try:
                            evt = json.loads(line)
                        except Exception:
                            continue
                        t = evt.get("type")
                        if t == "ready":
                            self._rvc_ready = True
                        elif t == "meter":
                            m = float(evt.get("meter", 0.0))
                            self._rvc_meter = m
                            self._rvc_eq = [
                                round(m * 0.72, 3),
                                round(m * 0.95, 3),
                                round(min(1.0, m * 1.05), 3),
                                round(m * 0.85, 3),
                                round(m * 0.58, 3),
                            ]
                        elif t == "error":
                            self._rvc_error = str(evt.get("message", "Ошибка RVC"))
                    self._rvc_running = False
                    self._rvc_ready = False

                threading.Thread(target=_reader, daemon=True).start()
                return {"running": True, "message": "RVC v2 запускается на RTX 3050..."}
            except Exception as exc:
                self._stop_rvc()
                return {"running": False, "message": f"Ошибка запуска RVC v2: {exc}"}

        try:
            self.engine.start(settings)
            return {"running": True, "message": "Запущен режим без RVC-модели (питч/эффекты)"}
        except Exception as exc:
            return {"running": False, "message": f"Ошибка аудио: {exc}"}

    def stop_audio(self, _settings=None):
        self._stop_rvc()
        self.engine.stop()
        return {"running": False, "message": "Остановлено"}

    def get_meter(self):
        if self._rvc_running:
            return {"meter": float(self._rvc_meter), "eq": list(self._rvc_eq)}
        return {"meter": float(self.engine.meter), "eq": list(self.engine.eq_bands)}

    def pick_file(self, kind: str):
        win = self._window_ref()
        if win is None:
            return ""
        if kind == "pth":
            file_types = ("RVC Model (*.pth)",)
        elif kind == "image":
            file_types = ("Images (*.jpg;*.jpeg;*.png;*.webp)",)
        elif kind == "audio":
            file_types = ("Audio (*.mp3;*.wav;*.flac;*.ogg;*.m4a)",)
        else:
            file_types = ("FAISS Index (*.index)",)
        result = win.create_file_dialog(webview.FileDialog.OPEN, file_types=file_types)
        if result and len(result) > 0:
            path = str(result[0])
            if kind == "image":
                import base64, mimetypes
                mime = mimetypes.guess_type(path)[0] or "image/jpeg"
                with open(path, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
                return f"data:{mime};base64,{b64}"
            return path
        return ""

    def save_preset(self, name: str, settings: dict):
        clean = str(name).strip()[:32]
        if not clean:
            return self.presets
        self.presets = [p for p in self.presets if p.get("name") != clean]
        self.presets.append({"name": clean, "settings": settings or self.settings})
        self._save_json(self.presets_path, self.presets)
        return self.presets

    def delete_preset(self, name: str):
        self.presets = [p for p in self.presets if p.get("name") != name]
        self._save_json(self.presets_path, self.presets)
        return self.presets

    def list_models(self):
        seen = set()
        models = []
        search_dirs = [
            r"D:\rvc_train\srs_voice_changer\models",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "models"),
        ]
        if os.path.isdir(r"D:\rvc_train"):
            try:
                for entry in os.listdir(r"D:\rvc_train"):
                    full = os.path.join(r"D:\rvc_train", entry)
                    if os.path.isdir(full) and entry.startswith("output_"):
                        search_dirs.append(full)
            except Exception:
                pass
        cur_pth = str(self.settings.get("pthPath", "") or "").strip()
        if cur_pth and os.path.isfile(cur_pth):
            search_dirs.append(os.path.dirname(cur_pth))

        for folder in search_dirs:
            if not folder or not os.path.isdir(folder):
                continue
            try:
                files = os.listdir(folder)
            except Exception:
                continue
            idx_files = [f for f in files if f.lower().endswith(".index")]
            for f in sorted(files):
                if not f.lower().endswith(".pth"):
                    continue
                if f.startswith("G_") or f.startswith("D_"):
                    continue
                pth_full = os.path.normpath(os.path.join(folder, f))
                if pth_full.lower() in seen:
                    continue
                seen.add(pth_full.lower())
                stem = os.path.splitext(f)[0]
                matched_idx = ""
                for ix in idx_files:
                    if os.path.splitext(ix)[0].lower() == stem.lower():
                        matched_idx = os.path.normpath(os.path.join(folder, ix))
                        break
                if not matched_idx and idx_files:
                    matched_idx = os.path.normpath(os.path.join(folder, idx_files[0]))
                models.append({"name": stem, "pth": pth_full, "index": matched_idx})
        return models

    def get_training_status(self):
        with self._train_lock:
            return dict(self._train_state)

    def stop_training(self):
        with self._train_lock:
            proc = self._train_proc
            self._train_proc = None
            if proc is not None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            self._train_state["running"] = False
            self._train_state["stage"] = "ОСТАНОВЛЕНО"
            return dict(self._train_state)

    def start_training(self, audio_path: str, model_name: str, epochs: int = 150, batch_size: int = 8, sample_rate: int = 48000, applio_dir: str = r"D:\rvc_train\Applio"):
        audio_path = str(audio_path or "").strip()
        if not audio_path or not os.path.isfile(audio_path):
            return {"ok": False, "message": "Сначала выбери аудиофайл (.mp3/.wav)"}
        clean_name = re.sub(r"[^a-zA-Z0-9_]+", "_", str(model_name or "").strip()).strip("_").lower()
        if not clean_name:
            clean_name = re.sub(r"[^a-zA-Z0-9_]+", "_", os.path.splitext(os.path.basename(audio_path))[0]).strip("_").lower() or "voice_model"
        py_exe = os.path.join(applio_dir, ".venv", "Scripts", "python.exe")
        ffmpeg_exe = os.path.join(applio_dir, "ffmpeg.exe")
        if not os.path.isfile(py_exe):
            return {"ok": False, "message": f"Не найден Applio Python: {py_exe}"}
        if not os.path.isfile(ffmpeg_exe):
            ffmpeg_exe = shutil.which("ffmpeg") or ""
        if not ffmpeg_exe:
            return {"ok": False, "message": "Не найден ffmpeg.exe"}

        with self._train_lock:
            if self._train_state.get("running"):
                return {"ok": False, "message": "Обучение уже запущено"}
            self._train_state = {
                "running": True,
                "stage": "ПОДГОТОВКА АУДИО",
                "epoch": 0,
                "totalEpochs": int(epochs),
                "loss": "",
                "log": f"Запуск обучения: {clean_name}",
                "pthPath": "",
                "indexPath": "",
                "error": "",
            }

        def _worker():
            try:
                base_out = os.path.dirname(os.path.abspath(applio_dir))
                dataset_dir = os.path.join(base_out, f"dataset_{clean_name}")
                out_dir = os.path.join(base_out, f"output_{clean_name}")
                os.makedirs(dataset_dir, exist_ok=True)
                os.makedirs(out_dir, exist_ok=True)
                clean_wav = os.path.join(dataset_dir, f"{clean_name}_clean.wav")

                ff_cmd = [
                    ffmpeg_exe, "-y", "-i", audio_path,
                    "-ac", "1", "-ar", str(int(sample_rate)),
                    "-af", "highpass=f=40,loudnorm=I=-16:TP=-1.5:LRA=11,silenceremove=stop_periods=-1:stop_duration=0.6:stop_threshold=-42dB",
                    "-c:a", "pcm_s16le", clean_wav,
                ]
                flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                ff_res = subprocess.run(ff_cmd, capture_output=True, text=True, creationflags=flags)
                if ff_res.returncode != 0 or not os.path.isfile(clean_wav):
                    raise RuntimeError(f"Ошибка ffmpeg: {ff_res.stderr[-220:]}")

                py_code = (
                    "import core; "
                    f"print('STAGE:PREPROCESS', flush=True); "
                    f"core.run_preprocess_script({clean_name!r}, {dataset_dir!r}, {int(sample_rate)}, 4, 'Automatic', False, 3.7, 0.3, 'none'); "
                    f"print('STAGE:EXTRACT', flush=True); "
                    f"core.run_extract_script({clean_name!r}, 'rmvpe', 4, 0, {int(sample_rate)}, 'contentvec', None, 2); "
                    f"print('STAGE:TRAIN', flush=True); "
                    f"core.run_train_script({clean_name!r}, 50, False, True, {int(epochs)}, {int(sample_rate)}, {int(batch_size)}, 0, True, False, 'Auto', False, False, None, None, 'HiFi-GAN', False, False, 'RVC'); "
                    f"print('STAGE:INDEX', flush=True); "
                    f"core.run_index_script({clean_name!r}, 'Auto'); "
                    f"print('STAGE:DONE', flush=True)"
                )
                env = os.environ.copy()
                env["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
                proc = subprocess.Popen(
                    [py_exe, "-u", "-c", py_code],
                    cwd=applio_dir,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=flags,
                )
                with self._train_lock:
                    self._train_proc = proc

                for raw in proc.stdout:
                    line = raw.strip()
                    if not line:
                        continue
                    with self._train_lock:
                        if "STAGE:PREPROCESS" in line:
                            self._train_state["stage"] = "НАРЕЗКА ДАТАСЕТА"
                        elif "STAGE:EXTRACT" in line:
                            self._train_state["stage"] = "ИЗВЛЕЧЕНИЕ F0 / CONTENTVEC"
                        elif "STAGE:TRAIN" in line:
                            self._train_state["stage"] = "ОБУЧЕНИЕ RVC V2"
                        elif "STAGE:INDEX" in line:
                            self._train_state["stage"] = "СОЗДАНИЕ ИНДЕКСА"
                        m_ep = re.search(r"epoch=(\d+)", line)
                        if m_ep:
                            self._train_state["epoch"] = int(m_ep.group(1))
                        m_loss = re.search(r"lowest_value=([0-9.]+)", line)
                        if m_loss:
                            self._train_state["loss"] = m_loss.group(1)
                        self._train_state["log"] = line[:140]

                proc.wait()
                if proc.returncode != 0:
                    raise RuntimeError(f"Процесс завершился с кодом {proc.returncode}")

                logs_dir = os.path.join(applio_dir, "logs", clean_name)
                pths = [
                    os.path.join(logs_dir, f) for f in os.listdir(logs_dir)
                    if f.endswith(".pth") and f.startswith(clean_name)
                ]
                pths.sort(key=os.path.getmtime, reverse=True)
                idx_src = os.path.join(logs_dir, f"{clean_name}.index")
                pth_dst = ""
                idx_dst = ""
                if pths:
                    pth_dst = os.path.join(out_dir, f"{clean_name}.pth")
                    shutil.copy2(pths[0], pth_dst)
                if os.path.isfile(idx_src):
                    idx_dst = os.path.join(out_dir, f"{clean_name}.index")
                    shutil.copy2(idx_src, idx_dst)
                with self._train_lock:
                    self._train_proc = None
                    self._train_state["running"] = False
                    self._train_state["stage"] = "ГОТОВО"
                    self._train_state["pthPath"] = pth_dst
                    self._train_state["indexPath"] = idx_dst
                    self._train_state["log"] = f"Готово: {pth_dst}"
            except Exception as exc:
                with self._train_lock:
                    self._train_proc = None
                    self._train_state["running"] = False
                    self._train_state["stage"] = "ОШИБКА"
                    self._train_state["error"] = str(exc)
                    self._train_state["log"] = str(exc)[:140]

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "message": f"Обучение «{clean_name}» запущено", "modelName": clean_name}


def main():
    window_holder = {"win": None}
    api = Api(lambda: window_holder["win"])
    index_html = resource_path(os.path.join("ui", "index.html"))
    window = webview.create_window(
        "EvaVoiceChanger",
        url=index_html,
        js_api=api,
        width=1060,
        height=710,
        min_size=(780, 540),
        background_color="#080808",
    )
    window_holder["win"] = window
    window.events.closed += lambda: api.stop_audio()
    webview.start(debug=False)


if __name__ == "__main__":
    main()
