"""The capture process of the Windows port: microphone + system audio -> me.m4a / them.m4a.

    recorder.py --mode call|room --dir <call-dir> --state <state-dir> --max-seconds N
    recorder.py --probe --mode call|room          (prints the devices it would use, as JSON)

One process, one monotonic clock t0, both streams -- the Windows counterpart of bin/callrec's
"ONE ffmpeg, TWO outputs". Python captures (ffmpeg has no WASAPI-loopback input); ffmpeg only
encodes, one encoder per track fed through a pipe.

Backends ($CALLREC_AUDIO_BACKEND, default `wasapi` on Windows, `file` elsewhere):
  wasapi  PyAudioWPatch: mic = default WASAPI input; loopback = the default output's loopback,
          or the loopback device whose name contains $CALLREC_LOOPBACK_DEV.
  file    streams $CALLREC_FAKE_MIC / $CALLREC_FAKE_THEM (16-bit wavs) in real time, for tests
          and CI runners that have no sound devices. $CALLREC_FAKE_THEM_GAP=start:secs makes the
          loopback deliver nothing for a while; $CALLREC_FAKE_NO_MIC=1 /
          $CALLREC_FAKE_NO_LOOPBACK=1 make the probe fail; $CALLREC_FAKE_FAIL_AFTER=secs raises
          inside the recorder mid-stream.

Stops when <state>/callrec.stop appears (polled every 100 ms) or after --max-seconds. The
encoders are closed in `finally`, so an error inside the recorder still leaves playable files.
Writes <state>/callrec.stats.json: real (device-delivered) frames per track, and whether the
mic delivered only zeros -- `callrec stop` uses it for the mis-click rule and the warnings.
"""

import argparse
import array
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import traceback
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import winplatform  # noqa: E402

STOP_NAME = "callrec.stop"
STATS_NAME = "callrec.stats.json"
POLL = 0.1
TOLERANCE = 0.1
# How far behind "now" an idle track is grown with silence. Generous on purpose: a chunk that
# arrives late (a stalled thread) must still find its slot unfilled, or it would land late.
TICK_LAG = 1.0


def clock():
    return time.monotonic()


# --------------------------------------------------------------------------- alignment

class Aligner:
    """Keeps one track on the shared wall clock. Pure: give it times, it gives back bytes.

    ponytail: WASAPI loopback delivers NO packets while nothing is playing. A writer that only
    appends what arrives makes `them` shorter than the call, and every later word lands early
    in the merge -- the same garbage-timestamps failure as whisper without VAD. So silence is
    put back as zeros: a chunk that arrives more than TOLERANCE later than the frames written
    so far is preceded by the missing zeros, and the track is padded to the stop time.

    Times are when a chunk's last frame was captured (the arrival time for WASAPI, whose
    callbacks run on a 10 ms audio thread). Small jitter (< TOLERANCE) is ignored while a
    stream is flowing. After an idle stretch (or at the very first chunk) the next chunk is
    placed exactly at its time: an idle stream has no "current position" worth trusting. A
    device clock that runs fast is not trimmed (merge uses start offsets; a slightly long
    track is harmless).
    """

    def __init__(self, rate, channels, t0, tolerance=TOLERANCE, tick_lag=TICK_LAG):
        self.rate = int(rate)
        self.channels = int(channels)
        self.bpf = 2 * self.channels           # s16le
        self.t0 = t0
        self.tol_frames = int(round(tolerance * self.rate))
        self.tolerance = tolerance
        self.tick_lag = tick_lag
        self.written = 0                       # frames handed to the encoder
        self.real_frames = 0
        self.padded_frames = 0
        self.resync = True
        self.last_data = None

    def _frames_at(self, t):
        return int(round((t - self.t0) * self.rate))

    def _zeros(self, frames):
        out = []
        while frames > 0:
            n = min(frames, self.rate)         # at most a second per chunk: bounded memory
            out.append(bytes(n * self.bpf))
            frames -= n
        return out

    def _pad(self, frames):
        if frames <= 0:
            return []
        self.written += frames
        self.padded_frames += frames
        return self._zeros(frames)

    def feed(self, data, t):
        """A chunk captured by the device, which arrived at time t. Returns bytes to encode."""
        n = len(data) // self.bpf
        data = data[:n * self.bpf]
        out = []
        gap = self._frames_at(t) - n - self.written
        if gap > 0 and (self.resync or gap > self.tol_frames):
            out += self._pad(gap)
        self.resync = False
        self.last_data = t
        if n:
            out.append(data)
            self.written += n
            self.real_frames += n
        return out

    def tick(self, t):
        """Called while no data arrives: grow the track with silence, tick_lag behind now, so
        a long silence is on disk even if the recorder is killed before stop."""
        out = self._pad(self._frames_at(t - self.tick_lag) - self.written)
        if out:
            self.resync = True
        return out

    def pad_to(self, t):
        """Pad the track to time t (the stop time), so both tracks end together."""
        return self._pad(self._frames_at(t) - self.written)


class PcmConverter:
    """s16le (rate, channels) -> s16le (rate, channels), pure Python, stateful across chunks.

    Only used when a device is re-opened in a different format than the encoder was started
    with (the user switched headset mid-call). Channels are averaged to mono and spread back
    out; the rate is converted by linear interpolation.
    """

    def __init__(self, src_rate, src_ch, dst_rate, dst_ch):
        self.src_rate, self.src_ch = int(src_rate), int(src_ch)
        self.dst_rate, self.dst_ch = int(dst_rate), int(dst_ch)
        self.pos = 0.0          # fractional read position into (prev + current) mono samples
        self.prev = None        # last mono sample of the previous chunk

    def _mono(self, data):
        a = array.array("h")
        a.frombytes(data[:len(data) - len(data) % (2 * self.src_ch)])
        if sys.byteorder == "big":
            a.byteswap()
        if self.src_ch == 1:
            return list(a)
        c = self.src_ch
        return [sum(a[i:i + c]) // c for i in range(0, len(a), c)]

    def convert(self, data):
        mono = self._mono(data)
        if self.src_rate != self.dst_rate and mono:
            src = ([self.prev] if self.prev is not None else []) + mono
            step = self.src_rate / self.dst_rate
            pos = self.pos
            out = []
            last = len(src) - 1
            while pos < last:
                i = int(pos)
                frac = pos - i
                out.append(int(src[i] + (src[i + 1] - src[i]) * frac))
                pos += step
            # carry the position relative to the last sample, which becomes next chunk's prev
            self.pos = pos - last
            self.prev = src[-1]
            mono = out
        if self.dst_ch == 1:
            res = array.array("h", mono)
        else:
            res = array.array("h", [s for s in mono for _ in range(self.dst_ch)])
        if sys.byteorder == "big":
            res.byteswap()
        return res.tobytes()


# --------------------------------------------------------------------------- encoders

def ffmpeg_cmd():
    cmd = winplatform.find_tool("ffmpeg", "CALLREC_FFMPEG")
    if not cmd:
        raise RuntimeError("ffmpeg not found")
    return cmd


def seconds_arg(x):
    # plain decimal: "{:g}" turns 1000000 into "1e+06", which ffmpeg's -t does not parse
    return ("%.3f" % float(x)).rstrip("0").rstrip(".")


def encoder_argv(ffmpeg, rate, channels, max_seconds, out_path):
    return list(ffmpeg) + [
        "-hide_banner", "-loglevel", "error", "-y",
        "-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0",
        "-ac", "1", "-c:a", "aac", "-b:a", "64k", "-t", seconds_arg(max_seconds), out_path]


class TrackWriter(threading.Thread):
    """One thread per encoder: takes (bytes, time, format) from the capture callback's queue,
    aligns, converts if needed, and writes to ffmpeg's stdin. The capture callback only does
    a queue.put, so a slow encoder can never stall the audio thread."""

    STOP = object()

    def __init__(self, name, path, rate, channels, ffmpeg, max_seconds, log):
        super().__init__(name=f"writer-{name}", daemon=True)
        self.track = name
        self.rate, self.channels = int(rate), int(channels)
        self.aligner = None
        self.q = queue.Queue()
        self.nonzero = False
        self.error = None
        self.converters = {}
        self.stop_time = None
        self.proc = winplatform.popen(
            encoder_argv(ffmpeg, rate, channels, max_seconds, path),
            stdin=subprocess.PIPE, stdout=log, stderr=log)
        self.alive = True

    def begin(self, t0):
        """Start writing, with t0 the shared start of the recording's clock."""
        self.aligner = Aligner(self.rate, self.channels, t0)
        self.start()

    def push(self, data, t, fmt):
        self.q.put((data, t, fmt))

    def stop(self, t_stop):
        self.q.put((TrackWriter.STOP, t_stop, None))

    def _write(self, chunks):
        if not self.alive:
            return
        for c in chunks:
            try:
                self.proc.stdin.write(c)
            except (BrokenPipeError, OSError, ValueError):
                # the encoder is gone (hit its own -t limit, or crashed): keep draining
                self.alive = False
                return

    def _convert(self, data, fmt):
        if fmt is None or tuple(fmt) == (self.rate, self.channels):
            return data
        conv = self.converters.get(tuple(fmt))
        if conv is None:
            conv = self.converters[tuple(fmt)] = PcmConverter(fmt[0], fmt[1],
                                                              self.rate, self.channels)
        return conv.convert(data)

    def run(self):
        try:
            while True:
                try:
                    data, t, fmt = self.q.get(timeout=POLL)
                except queue.Empty:
                    self._write(self.aligner.tick(clock()))
                    continue
                if data is TrackWriter.STOP:
                    self.stop_time = t
                    self._write(self.aligner.pad_to(t))
                    break
                if not self.nonzero and data.strip(b"\x00"):
                    self.nonzero = True
                self._write(self.aligner.feed(self._convert(data, fmt), t))
        except Exception as e:           # noqa: the file must still be closed
            self.error = repr(e)
            traceback.print_exc()
        finally:
            self.close_input()

    def close_input(self):
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass

    def wait_encoder(self, timeout=30):
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            winplatform.terminate(self.proc)
            return None

    def stats(self):
        a = self.aligner or Aligner(self.rate, self.channels, 0)
        return {"real_frames": a.real_frames, "padded_frames": a.padded_frames,
                "written_frames": a.written, "rate": self.rate, "channels": self.channels,
                "nonzero": self.nonzero, "encoder_ok": self.error is None}


# --------------------------------------------------------------------------- backends

class FileBackend:
    """Plays wav files into the recorder at real-time speed, as a device would."""

    CHUNK = 0.02

    def __init__(self, mode, env=None):
        self.env = os.environ if env is None else env
        self.mode = mode
        self.threads = []
        self.stop_event = threading.Event()
        self.started = None
        fail = self.env.get("CALLREC_FAKE_FAIL_AFTER")
        self.fail_after = float(fail) if fail else None

    def _wav_format(self, path):
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2:
                raise RuntimeError(f"{path}: only 16-bit wavs are supported")
            return w.getframerate(), w.getnchannels()

    def probe(self):
        env = self.env
        mic = None
        if env.get("CALLREC_FAKE_MIC") and env.get("CALLREC_FAKE_NO_MIC") != "1":
            mic = "fake microphone (" + os.path.basename(env["CALLREC_FAKE_MIC"]) + ")"
        loop = None
        if env.get("CALLREC_FAKE_NO_LOOPBACK") != "1":
            src = env.get("CALLREC_FAKE_THEM")
            loop = "fake loopback (" + (os.path.basename(src) if src else "silent") + ")"
        return {"mic": mic, "loopback": loop}

    def formats(self):
        fm = {"me": self._wav_format(self.env["CALLREC_FAKE_MIC"])}
        if self.mode == "call":
            src = self.env.get("CALLREC_FAKE_THEM")
            fm["them"] = self._wav_format(src) if src else (48000, 2)
        return fm

    def _gap(self):
        g = self.env.get("CALLREC_FAKE_THEM_GAP")
        if not g:
            return None
        start, _, secs = g.partition(":")
        return float(start), float(start) + float(secs)

    def _play(self, path, push, gap):
        with wave.open(path, "rb") as w:
            rate, ch = w.getframerate(), w.getnchannels()
            n = max(1, int(rate * self.CHUNK))
            k = 0
            while not self.stop_event.is_set():
                data = w.readframes(n)
                if not data:
                    return                       # source exhausted: the device goes quiet
                frames = len(data) // (2 * ch)
                start_s = k / rate
                k += frames
                due = self.started + k / rate
                delay = due - clock()
                if delay > 0 and self.stop_event.wait(delay):
                    return
                if gap and gap[0] <= start_s < gap[1]:
                    continue                     # loopback with nothing playing: no packet
                # stamped with its capture time, as a device timestamps a buffer -- the
                # thread waking late (it does, by 100+ ms on a busy Mac) must not move audio
                push(data, due, (rate, ch))

    def start(self, push_me, push_them):
        self.started = clock()
        jobs = [(self.env["CALLREC_FAKE_MIC"], push_me, None)]
        if self.mode == "call" and self.env.get("CALLREC_FAKE_THEM"):
            jobs.append((self.env["CALLREC_FAKE_THEM"], push_them, self._gap()))
        for path, push, gap in jobs:
            t = threading.Thread(target=self._play, args=(path, push, gap), daemon=True)
            t.start()
            self.threads.append(t)

    def check(self):
        if self.fail_after is not None and clock() - self.started >= self.fail_after:
            raise RuntimeError("injected failure (CALLREC_FAKE_FAIL_AFTER)")

    def close(self):
        self.stop_event.set()
        for t in self.threads:
            t.join(timeout=2)


def stream_active(stream):
    # ponytail: PortAudio raises OSError on a stream whose device was just removed; that is
    # exactly the case to re-open, not a reason to end the recording
    try:
        return bool(stream.is_active())
    except Exception:
        return False


class WasapiBackend:
    """Windows capture via PyAudioWPatch (PortAudio with WASAPI loopback). Callback mode.

    Re-opens a stream when it stops being active (device unplugged) or when the default
    device changes (unless $CALLREC_LOOPBACK_DEV pins the loopback); the Aligner pads the gap
    and TrackWriter converts if the new device has another rate or channel count.
    """

    WATCH_EVERY = 2.0

    def __init__(self, mode, env=None):
        self.env = os.environ if env is None else env
        self.mode = mode
        import pyaudiowpatch as pyaudio      # Windows-only dependency, imported lazily
        self.pa = pyaudio
        self.p = None
        self.streams = {}
        self.devices = {}
        self.push = {}
        self.names = {}
        self.last_watch = 0.0
        self.reopened = 0
        self.unavailable = set()

    # device lookup ---------------------------------------------------------------
    def _mic(self, p):
        info = p.get_host_api_info_by_type(self.pa.paWASAPI)
        idx = info.get("defaultInputDevice", -1)
        if idx is None or idx < 0:
            return None
        dev = p.get_device_info_by_index(idx)
        return dev if dev.get("maxInputChannels", 0) > 0 else None

    def _loopback(self, p):
        hint = (self.env.get("CALLREC_LOOPBACK_DEV") or "").strip().lower()
        loops = list(p.get_loopback_device_info_generator())
        if hint:
            return next((d for d in loops if hint in d["name"].lower()), None)
        info = p.get_host_api_info_by_type(self.pa.paWASAPI)
        idx = info.get("defaultOutputDevice", -1)
        if idx is None or idx < 0:
            return None
        out = p.get_device_info_by_index(idx)
        if out.get("isLoopbackDevice"):
            return out
        return next((d for d in loops if out["name"] in d["name"]), None)

    def _find(self, p):
        devs = {}
        mic = self._mic(p)
        if mic:
            devs["me"] = mic
        if self.mode == "call":
            lb = self._loopback(p)
            if lb:
                devs["them"] = lb
        return devs

    @staticmethod
    def _fmt(dev):
        return int(dev["defaultSampleRate"]), int(max(1, dev["maxInputChannels"]))

    def probe(self):
        p = self.pa.PyAudio()
        try:
            devs = self._find(p)
        finally:
            p.terminate()
        return {"mic": devs["me"]["name"] if "me" in devs else None,
                "loopback": devs["them"]["name"] if "them" in devs else None}

    def formats(self):
        self.p = self.pa.PyAudio()
        self.devices = self._find(self.p)
        need = ["me"] + (["them"] if self.mode == "call" else [])
        missing = [k for k in need if k not in self.devices]
        if missing:
            raise RuntimeError("audio device missing: " + ", ".join(missing))
        return {k: self._fmt(d) for k, d in self.devices.items()}

    # streaming -------------------------------------------------------------------
    def _open(self, track):
        dev = self.devices[track]
        rate, ch = self._fmt(dev)
        push = self.push[track]
        cont = self.pa.paContinue

        def cb(in_data, frame_count, time_info, status):
            push(in_data, clock(), (rate, ch))
            return (None, cont)

        # start=False, then start_stream(): PyAudio starts streams on open by default, and
        # starting an already-running stream is a PortAudio error
        s = self.p.open(format=self.pa.paInt16, channels=ch, rate=rate, input=True,
                        input_device_index=dev["index"], frames_per_buffer=max(1, rate // 50),
                        stream_callback=cb, start=False)
        s.start_stream()
        self.streams[track] = s

    def _close_streams(self):
        for s in self.streams.values():
            try:
                s.stop_stream()
                s.close()
            except Exception:
                pass
        self.streams = {}

    def start(self, push_me, push_them):
        self.push = {"me": push_me, "them": push_them}
        for track in self.devices:
            self._open(track)
        self.names = self._default_names()
        self.last_watch = clock()

    def _default_names(self):
        return {"in": winplatform.default_input_name(), "out": winplatform.default_output_name()}

    def _reopen(self):
        print("recorder: re-opening audio devices", file=sys.stderr, flush=True)
        self.reopened += 1
        self._close_streams()
        try:
            self.p.terminate()
        except Exception:
            pass
        # a fresh PortAudio: the device list is fixed at initialisation, a new default is
        # invisible to the old instance
        self.p = self.pa.PyAudio()
        found = self._find(self.p)
        self.unavailable = set()
        for track in list(self.devices):
            if track not in found:
                print(f"recorder: no device for {track}", file=sys.stderr, flush=True)
                self.unavailable.add(track)
                continue
            self.devices[track] = found[track]
            try:
                self._open(track)
            except Exception as e:
                print(f"recorder: could not open {track}: {e!r}", file=sys.stderr, flush=True)
                self.unavailable.add(track)
        self.names = self._default_names()

    def check(self):
        now = clock()
        if now - self.last_watch < self.WATCH_EVERY:
            return
        self.last_watch = now
        # ponytail: a track that could not be found at the last re-open stays unavailable until
        # the default devices change -- otherwise a missing loopback would close and re-open
        # the working mic every 2 s, punching gaps into it
        dead = [t for t in self.devices if t not in self.unavailable
                and (t not in self.streams or not stream_active(self.streams[t]))]
        names = self._default_names()
        changed = names["in"] != self.names.get("in") or (
            not self.env.get("CALLREC_LOOPBACK_DEV") and names["out"] != self.names.get("out"))
        if dead or changed:
            self._reopen()

    def close(self):
        self._close_streams()
        if self.p is not None:
            try:
                self.p.terminate()
            except Exception:
                pass
            self.p = None


def make_backend(mode, env=None):
    env = os.environ if env is None else env
    name = env.get("CALLREC_AUDIO_BACKEND") or ("wasapi" if winplatform.IS_NT else "file")
    if name == "file":
        return FileBackend(mode, env)
    if name == "wasapi":
        return WasapiBackend(mode, env)
    raise RuntimeError(f"unknown audio backend: {name}")


# --------------------------------------------------------------------------- main

def probe(mode):
    try:
        res = make_backend(mode).probe()
    except Exception as e:                         # missing PyAudioWPatch, PortAudio error
        res = {"mic": None, "loopback": None, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(res, ensure_ascii=False))
    return 0


def write_stats(path, stats):
    winplatform.atomic_write(path, json.dumps(stats, indent=2, ensure_ascii=False) + "\n")


def record(mode, calldir, state, max_seconds):
    stop_file = os.path.join(state, STOP_NAME)
    stats_path = os.path.join(state, STATS_NAME)
    stopping = threading.Event()
    stats = {"dir": calldir, "mode": mode, "tracks": {}, "error": None, "reopened": 0}

    def on_signal(signum, frame):
        stopping.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, on_signal)
        except (ValueError, OSError):
            pass

    # ponytail: the double-click case. `stop` may already have asked us to stop before we
    # got this far; then nothing is opened and no file is made, and `stop` sees "no audio".
    if os.path.exists(stop_file):
        write_stats(stats_path, stats)
        return 0

    tracks = ["room"] if mode == "room" else ["me", "them"]
    backend = make_backend(mode)
    writers = {}
    rc = 0
    t_stop = None
    log = sys.stderr
    try:
        fmts = backend.formats()
        ffmpeg = ffmpeg_cmd()
        for track in tracks:
            src = "me" if track == "room" else track
            rate, ch = fmts[src]
            writers[src] = TrackWriter(track, os.path.join(calldir, track + ".m4a"), rate, ch,
                                       ffmpeg, max_seconds, log)
        # t0 after the encoders are up, right before capture starts: the shared clock
        t0 = clock()
        for w in writers.values():
            w.begin(t0)
        silent = lambda data, t, fmt: None
        backend.start(writers["me"].push,
                      writers["them"].push if "them" in writers else silent)
        while True:
            if stopping.is_set() or os.path.exists(stop_file):
                break
            if clock() - t0 >= max_seconds:
                break
            backend.check()
            time.sleep(POLL)
        t_stop = min(clock(), t0 + max_seconds)
    except BaseException as e:      # noqa: anything at all -- the files are finalised below
        stats["error"] = f"{type(e).__name__}: {e}"
        traceback.print_exc()
        rc = 1
    finally:
        try:
            backend.close()
        except Exception:
            traceback.print_exc()
        if t_stop is None:
            t_stop = clock()
        for w in writers.values():
            if w.aligner is not None:
                w.stop(t_stop)
        for w in writers.values():
            if w.aligner is not None:
                w.join(timeout=60)
            w.close_input()
        for w in writers.values():
            w.wait_encoder()
        for src, w in writers.items():
            stats["tracks"][w.track] = w.stats()
        mic = stats["tracks"].get("room") or stats["tracks"].get("me")
        stats["mic_all_zero"] = bool(mic) and mic["real_frames"] > 0 and not mic["nonzero"]
        stats["reopened"] = getattr(backend, "reopened", 0)
        write_stats(stats_path, stats)
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--mode", choices=("call", "room"), default="call")
    ap.add_argument("--dir")
    ap.add_argument("--state")
    ap.add_argument("--max-seconds", type=float, default=14400)
    a = ap.parse_args(argv)
    if a.probe:
        return probe(a.mode)
    if not a.dir or not a.state:
        ap.error("--dir and --state are required to record")
    return record(a.mode, a.dir, a.state, a.max_seconds)


if __name__ == "__main__":
    sys.exit(main())
