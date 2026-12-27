#!/usr/bin/env python3
"""Glass-to-display latency measurement for BLIND Sensor Bridge.

Three modes:

  auto      Flash the laptop screen, watch for the flash to come back through
            the camera stream, and report the distribution. Fully automatic, so
            it can gather the hundreds of samples a p99 actually needs.

  compare   Show a live millisecond counter beside the most recent received
            frame. Photograph the screen: the counter inside the frame is what
            the phone saw, the counter beside it is now, and the difference is
            the true glass-to-display latency. This is the ground truth the
            automatic mode is checked against.

  counter   The millisecond counter alone, fullscreen, for pointing the phone at
            a second display.

    adb forward tcp:9000 tcp:9000
    python tools/latency.py auto --samples 200
    python tools/latency.py compare
    python tools/latency.py counter

Median, p95 and p99 are reported separately and deliberately. For a system that
has to warn someone about an obstacle, the tail is the number that matters — an
average hides exactly the frames that would have been late.

Requires tkinter (stdlib) and Pillow, the latter only for decoding JPEG frames.
"""

from __future__ import annotations

import argparse
import math
import os
import queue
import statistics
import sys
import threading
import time
try:
    import tkinter as tk
except ImportError:  # headless / CI environments without Tk
    tk = None
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from receiver import Receiver, SocketSource  # noqa: E402

try:
    from PIL import Image, ImageTk
except ImportError:  # pragma: no cover - reported at runtime
    Image = None
    ImageTk = None


# --- brightness extraction --------------------------------------------------


def frame_brightness(payload: bytes, metadata: dict | None) -> float | None:
    """Mean brightness of the centre of a frame, 0-255.

    Raw I420 needs no decoding at all — the luma plane is the first `w*h` bytes,
    which is the whole point of sampling brightness rather than colour. JPEG has
    to go through a decoder.
    """
    fmt = (metadata or {}).get("format")
    width = (metadata or {}).get("width")
    height = (metadata or {}).get("height")

    if fmt == "I420" and width and height:
        luma = payload[: width * height]
        # Centre half of the frame, subsampled for speed.
        x0, x1 = width // 4, 3 * width // 4
        y0, y1 = height // 4, 3 * height // 4
        total = 0
        count = 0
        for y in range(y0, y1, 4):
            row = y * width
            chunk = luma[row + x0 : row + x1 : 4]
            total += sum(chunk)
            count += len(chunk)
        return total / count if count else None

    if Image is None:
        return None
    try:
        import io

        image = Image.open(io.BytesIO(payload)).convert("L")
    except Exception:
        return None
    w, h = image.size
    centre = image.crop((w // 4, h // 4, 3 * w // 4, 3 * h // 4)).resize((32, 32))
    pixels = centre.tobytes()
    return sum(pixels) / len(pixels)


# --- shared stream reader ---------------------------------------------------


@dataclass
class StreamState:
    """Latest frame and brightness, shared between the reader and the UI."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    payload: bytes | None = None
    metadata: dict | None = None
    brightness: float | None = None
    arrival: float = 0.0
    frames: int = 0
    connected: bool = False
    error: str | None = None


class StreamReader(threading.Thread):
    def __init__(self, state: StreamState, host: str, port: int, on_frame=None, wireless_secret: str | None = None):
        super().__init__(daemon=True, name="latency-stream")
        self.state = state
        self.host = host
        self.port = port
        self.on_frame = on_frame
        self.wireless_secret = wireless_secret
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        receiver = Receiver()

        def handle(payload: bytes, timestamp_ns: int, metadata: dict | None) -> None:
            arrival = time.perf_counter()
            brightness = frame_brightness(payload, metadata)
            with self.state.lock:
                self.state.payload = payload
                self.state.metadata = metadata
                self.state.brightness = brightness
                self.state.arrival = arrival
                self.state.frames += 1
            if self.on_frame is not None and brightness is not None:
                self.on_frame(brightness, arrival)

        receiver.on_frame = handle

        try:
            with SocketSource(self.host, self.port, shared_secret=self.wireless_secret) as source:
                self.state.connected = True
                for packet in source.packets():
                    if self._stop.is_set():
                        return
                    receiver.stats.packets += 1
                    try:
                        receiver._dispatch(packet)
                    except Exception as exc:
                        self.state.error = f"packet dispatch error: {exc}"
        except ConnectionRefusedError:
            self.state.error = (
                f"connection refused on {self.host}:{self.port} — is capture running, "
                f"and did you run `adb forward tcp:{self.port} tcp:9000`?"
            )
        except Exception as exc:  # pragma: no cover
            self.state.error = str(exc)
        finally:
            self.state.connected = False


# --- automatic flash measurement --------------------------------------------


class EdgeDetector:
    """Detects black/white transitions in a brightness series.

    Thresholds adapt to whatever contrast the scene actually delivers: the phone
    may be seeing the screen through glare, at an angle, or badly exposed, and a
    fixed threshold would either never trigger or trigger constantly.
    """

    def __init__(self, margin: float = 0.25):
        self.margin = margin
        self.low: float | None = None
        self.high: float | None = None
        self.state: bool | None = None

    def observe(self, brightness: float) -> bool | None:
        """Returns the new state on a transition, else None."""
        self.low = brightness if self.low is None else min(self.low, brightness)
        self.high = brightness if self.high is None else max(self.high, brightness)

        span = self.high - self.low
        if span < 20:  # not enough contrast to call anything yet
            return None

        on_threshold = self.low + span * (0.5 + self.margin)
        off_threshold = self.low + span * (0.5 - self.margin)

        if brightness >= on_threshold and self.state is not True:
            self.state = True
            return True
        if brightness <= off_threshold and self.state is not False:
            self.state = False
            return False
        return None


class AutoLatency:
    def __init__(self, args):
        self.args = args
        self.state = StreamState()
        self.samples: list[float] = []
        self.detector = EdgeDetector()
        self.events: queue.Queue = queue.Queue()

        # Pending flash: (target_state, time it was displayed)
        self.pending: tuple[bool, float] | None = None
        self.lock = threading.Lock()
        self.frame_arrivals: list[float] = []

        self.root = tk.Tk()
        self.root.title("BLIND latency — flash target")
        self.root.attributes("-fullscreen", True)
        self.root.configure(bg="black")
        self.root.bind("<Escape>", lambda _: self.finish())
        self.root.bind("q", lambda _: self.finish())

        self.canvas = tk.Canvas(self.root, bg="black", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.label = self.canvas.create_text(
            0, 0, text="", fill="#808080", font=("Consolas", 20), anchor="nw"
        )
        self.flash_on = False
        self.finished = False

        self.reader = StreamReader(
            self.state,
            args.host,
            args.port,
            on_frame=self.on_brightness,
            wireless_secret=getattr(args, "wireless_secret", None),
        )

    def on_brightness(self, brightness: float, arrival: float) -> None:
        # Frame cadence is measured, not assumed: the sampling bias below depends
        # on the rate actually delivered, not the rate requested.
        if len(self.frame_arrivals) < 2000:
            self.frame_arrivals.append(arrival)
        edge = self.detector.observe(brightness)
        if edge is None:
            return
        with self.lock:
            pending = self.pending
            if pending is None or pending[0] != edge:
                return
            self.pending = None
        self.events.put(arrival - pending[1])

    def flip(self) -> None:
        if self.finished:
            return
        self.flash_on = not self.flash_on
        colour = "white" if self.flash_on else "black"
        self.canvas.configure(bg=colour)
        self.canvas.itemconfigure(self.label, fill="#808080" if self.flash_on else "#404040")
        # Force the change to the framebuffer before timestamping it, so the
        # sample does not include tkinter's own event-loop delay.
        self.root.update_idletasks()
        with self.lock:
            self.pending = (self.flash_on, time.perf_counter())

        # Randomised interval: a fixed one can beat against the 30 fps frame
        # cadence and bias every sample the same way.
        import random

        delay = random.randint(self.args.min_interval_ms, self.args.max_interval_ms)
        self.root.after(delay, self.flip)

    def poll(self) -> None:
        if self.finished:
            return
        while True:
            try:
                self.samples.append(self.events.get_nowait() * 1000.0)
            except queue.Empty:
                break

        if self.state.error:
            print(f"\n{self.state.error}", file=sys.stderr)
            self.finish()
            return

        got = len(self.samples)
        status = (
            f"BLIND latency — flash target\n"
            f"samples {got}/{self.args.samples}   frames {self.state.frames}\n"
        )
        if got >= 3:
            status += f"median {statistics.median(self.samples):.1f} ms\n"
        status += "Esc or q to stop early"
        self.canvas.itemconfigure(self.label, text=status)
        self.canvas.coords(self.label, 40, 40)

        if got >= self.args.samples:
            self.finish()
            return
        self.root.after(100, self.poll)

    def finish(self) -> None:
        if self.finished:
            return
        self.finished = True
        self.reader.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> int:
        print(
            "Point the phone's camera at this screen so it fills the centre of frame,\n"
            "then leave it still. Measuring...\n"
        )
        self.reader.start()
        self.root.after(500, self.flip)
        self.root.after(600, self.poll)
        try:
            self.root.mainloop()
        except KeyboardInterrupt:
            self.finish()
        return report(self.samples, self.state, self.measured_frame_interval_ms())

    def measured_frame_interval_ms(self) -> float | None:
        if len(self.frame_arrivals) < 10:
            return None
        gaps = [
            (b - a) * 1000.0
            for a, b in zip(self.frame_arrivals, self.frame_arrivals[1:])
        ]
        return statistics.median(gaps)


# --- visual comparison ------------------------------------------------------


class CounterDisplay:
    """Millisecond counter, optionally beside the latest received frame."""

    def __init__(self, args, with_frame: bool):
        self.args = args
        self.with_frame = with_frame
        self.state = StreamState()
        self.reader = StreamReader(self.state, args.host, args.port) if with_frame else None
        self.photo = None

        self.root = tk.Tk()
        self.root.title("BLIND latency — counter")
        self.root.configure(bg="black")
        if args.fullscreen:
            self.root.attributes("-fullscreen", True)
        else:
            self.root.geometry("1280x600")
        self.root.bind("<Escape>", lambda _: self.root.destroy())
        self.root.bind("q", lambda _: self.root.destroy())

        container = tk.Frame(self.root, bg="black")
        container.pack(fill="both", expand=True)

        self.counter = tk.Label(
            container,
            text="0000.0",
            fg="white",
            bg="black",
            font=("Consolas", args.font_size, "bold"),
        )
        self.counter.pack(side="left", expand=True, fill="both")

        if with_frame:
            self.image_label = tk.Label(container, bg="#101010", fg="#808080",
                                        text="waiting for frames...", font=("Consolas", 16))
            self.image_label.pack(side="right", expand=True, fill="both")

        self.start = time.perf_counter()

    def tick(self) -> None:
        elapsed_ms = (time.perf_counter() - self.start) * 1000.0
        # Wraps every 100 s: long enough to be unambiguous in a photograph,
        # short enough to stay readable at a large font size.
        self.counter.configure(text=f"{elapsed_ms % 100000:07.1f}")

        if self.with_frame:
            self.render_frame()

        self.root.after(self.args.refresh_ms, self.tick)

    def render_frame(self) -> None:
        if self.state.error:
            self.image_label.configure(text=self.state.error, image="")
            return
        with self.state.lock:
            payload = self.state.payload
            metadata = self.state.metadata
            frames = self.state.frames

        if payload is None or Image is None:
            return

        try:
            image = decode_frame(payload, metadata)
        except Exception as exc:
            self.image_label.configure(text=f"decode failed: {exc}", image="")
            return
        if image is None:
            return

        self.photo = ImageTk.PhotoImage(image)
        self.image_label.configure(image=self.photo, text="")
        self.root.title(f"BLIND latency — {frames} frames")

    def run(self) -> int:
        if self.reader is not None:
            self.reader.start()
        print(
            "Photograph this screen with a second camera, with the phone pointed at the\n"
            "counter. The number inside the received frame is what the phone saw; the\n"
            "number beside it is now. The difference is glass-to-display latency.\n"
        )
        self.root.after(0, self.tick)
        try:
            self.root.mainloop()
        except KeyboardInterrupt:
            pass
        if self.reader is not None:
            self.reader.stop()
        return 0


def decode_frame(payload: bytes, metadata: dict | None):
    """JPEG or raw I420 to a PIL image."""
    if Image is None:
        return None
    fmt = (metadata or {}).get("format")
    if fmt == "I420":
        width = metadata["width"]
        height = metadata["height"]
        luma = payload[: width * height]
        return Image.frombytes("L", (width, height), luma)
    import io

    return Image.open(io.BytesIO(payload))


# --- reporting --------------------------------------------------------------


def percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile: the smallest value at or above `fraction` of the data.

    Deliberately not interpolated and deliberately rounded up. Rounding to the
    nearest index can round *down*, which understates the tail — the wrong
    direction to be wrong in for a latency figure that exists to expose late
    frames.
    """
    if not values:
        return float("nan")
    ordered = sorted(values)
    rank = math.ceil(fraction * len(ordered))
    index = min(len(ordered) - 1, max(0, rank - 1))
    return ordered[index]


def report(samples: list[float], state: StreamState, frame_interval_ms: float | None = None) -> int:
    print()
    if len(samples) < 3:
        print(f"Not enough samples ({len(samples)}). Frames received: {state.frames}.")
        if state.frames == 0:
            print("No frames arrived at all — check that capture is running and forwarded.")
        else:
            print(
                "Frames arrived but no flash was detected. Make sure the phone is pointed\n"
                "at this screen, fills the centre of frame, and that exposure is not\n"
                "saturating — try locking exposure in the app."
            )
        return 1

    print("=" * 60)
    print("GLASS-TO-DISPLAY LATENCY")
    print("=" * 60)
    print(f"  samples      {len(samples)}")
    print(f"  min          {min(samples):7.1f} ms")
    print(f"  median       {statistics.median(samples):7.1f} ms")
    print(f"  p95          {percentile(samples, 0.95):7.1f} ms")
    print(f"  p99          {percentile(samples, 0.99):7.1f} ms")
    print(f"  max          {max(samples):7.1f} ms")
    if len(samples) > 1:
        print(f"  stdev        {statistics.stdev(samples):7.1f} ms")
    print()
    if frame_interval_ms:
        bias = frame_interval_ms / 2.0
        print(f"  frame interval {frame_interval_ms:5.1f} ms  "
              f"(~{1000.0 / frame_interval_ms:.1f} fps)")
        print()
        print(f"  These figures include a sampling bias of about {bias:.1f} ms — half a")
        print("  frame interval. A flash can occur anywhere within a frame period, so on")
        print("  average it waits half a period before any frame captures it. The bias is")
        print("  real latency for a one-off event, but it is not pipeline latency:")
        print(f"    bias-corrected median  {statistics.median(samples) - bias:7.1f} ms")
        print(f"    bias-corrected p99     {percentile(samples, 0.99) - bias:7.1f} ms")
        print("  Use `compare` mode for a ground truth that does not need this correction.")
    print()
    print("  The tail is the number that matters: a p99 of 200 ms means one warning")
    print("  in a hundred arrives a fifth of a second late, whatever the median says.")
    if len(samples) < 100:
        print()
        print(f"  NOTE: {len(samples)} samples is too few to place a p99. With fewer than")
        print("  100 it is just the maximum wearing a different label. Re-run with")
        print("  --samples 200 or more before quoting the tail.")
    print()

    lo, hi = min(samples), max(samples)
    if hi > lo:
        buckets = 12
        width = (hi - lo) / buckets
        counts = [0] * buckets
        for value in samples:
            counts[min(buckets - 1, int((value - lo) / width))] += 1
        peak = max(counts) or 1
        for i, count in enumerate(counts):
            edge = lo + i * width
            bar = "#" * int(38 * count / peak)
            print(f"  {edge:6.1f} ms {count:5}  {bar}")
    print("=" * 60)
    return 0


# --- entry point ------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BLIND Sensor Bridge latency harness")
    parser.add_argument("mode", choices=["auto", "compare", "counter"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--wireless-secret", default=os.environ.get("WIRELESS_SHARED_SECRET"))
    parser.add_argument("--samples", type=int, default=150,
                        help="auto mode: how many flashes to measure")
    parser.add_argument("--min-interval-ms", type=int, default=350)
    parser.add_argument("--max-interval-ms", type=int, default=700)
    parser.add_argument("--font-size", type=int, default=140)
    parser.add_argument("--refresh-ms", type=int, default=16)
    parser.add_argument("--fullscreen", action="store_true")
    args = parser.parse_args(argv)

    if args.mode != "auto" and Image is None:
        print("Pillow is required for compare/counter frame display: pip install pillow",
              file=sys.stderr)
        return 1

    if tk is None:
        print("tkinter is required for GUI latency modes (install python3-tk).", file=sys.stderr)
        return 1

    if args.mode == "auto":
        return AutoLatency(args).run()
    return CounterDisplay(args, with_frame=args.mode == "compare").run()


if __name__ == "__main__":
    sys.exit(main())
