import math
import time
import tkinter as tk
from tkinter import ttk
from collections import deque
from statistics import median

FREQUENCIES = (0.5, 0.8, 1.2, 1.6, 2.5, 4, 8, 16, 25, 50, 100)
SAMPLE_RATE = 1000
SERIAL_BAUD = 500000
ADC_REFERENCE = 5.0
INK = "#18293d"
MUTED = "#516579"
GRID = "#dce5ed"
INPUT_COLOR = "#006bb2"
OUTPUT_COLOR = "#b44916"
PM_COLOR = "#7044a4"
GM_COLOR = "#14775c"
SIMULATION_LOOP_GAIN = {"3次系の模擬（K=4）": 4, "3次系の模擬（K=12）": 12}


def loop_margins(points):
    """Return crossings on the same log-frequency segments used for plotting."""
    phase_margins, gain_margins = [], []
    for left, right in zip(points, points[1:]):
        for axis, level, other, margins in (
            (1, 0, 2, phase_margins),
            (2, -180, 1, gain_margins),
        ):
            a, b = left[axis], right[axis]
            if a == b or not min(a, b) <= level <= max(a, b):
                continue
            fraction = (level - a) / (b - a)
            frequency = left[0] * (right[0] / left[0]) ** fraction
            value = left[other] + fraction * (right[other] - left[other])
            crossing = (frequency, value)
            if not margins or not math.isclose(frequency, margins[-1][0]):
                margins.append(crossing)
    return phase_margins, gain_margins


def frequency_axis(frequencies):
    first = math.log10(min(frequencies))
    last = math.log10(max(frequencies))
    span = max(last - first, 0.3)
    margin = (span - (last - first)) / 2 + 0.05 * span
    ticks = [first]
    for decade in range(math.floor(first), math.floor(last) + 1):
        for multiple in (1, 2, 5):
            position = decade + math.log10(multiple)
            if position - ticks[-1] >= 0.12 * span and last - position >= 0.12 * span:
                ticks.append(position)
    if last > first:
        ticks.append(last)
    return first - margin, last + margin, ticks


def has_sample_coverage(samples, start, end, frequency):
    # Require at least five samples per cycle and check for missing stretches
    # against the observed cadence, since the device may run below its target.
    cycles = round((end - start) * frequency)
    if len(samples) < 5 * cycles:
        return False
    timestamps = [sample[0] for sample in samples]
    intervals = [b - a for a, b in zip(timestamps, timestamps[1:])]
    cadence = median(intervals)
    gaps = [timestamps[0] - start, *intervals, end - timestamps[-1]]
    return (
        len(samples) >= 0.8 * (end - start) / cadence
        and max(gaps) <= min(3 * cadence, 0.35 / frequency)
    )


def estimate_response(samples, frequency, *, measured=True):
    """Fit sin, cos and DC at the excitation frequency for both channels."""
    phase = [math.tau * frequency * t for t, _, _ in samples]
    sine = [math.sin(p) for p in phase]
    cosine = [math.cos(p) for p in phase]
    sine_mean = sum(sine) / len(sine)
    cosine_mean = sum(cosine) / len(cosine)
    sine = [v - sine_mean for v in sine]
    cosine = [v - cosine_mean for v in cosine]
    ss = sum(v * v for v in sine)
    cc = sum(v * v for v in cosine)
    sc = sum(s * c for s, c in zip(sine, cosine))
    determinant = ss * cc - sc * sc
    if determinant <= 1e-9:
        raise ValueError("位相を推定するためのデータが不足しています")

    coefficients = []
    for channel in (1, 2):
        sd = sum(s * row[channel] for s, row in zip(sine, samples))
        cd = sum(c * row[channel] for c, row in zip(cosine, samples))
        coefficient = complex(cc * sd - sc * cd, ss * cd - sc * sd) / determinant
        mean = sum(row[channel] for row in samples) / len(samples)
        residual_power = sum(
            (row[channel] - mean - coefficient.real * s - coefficient.imag * c) ** 2
            for row, s, c in zip(samples, sine, cosine)
        )
        noise_floor = math.sqrt(2 * residual_power) / len(samples)
        minimum_amplitude = (0.015 if channel == 1 else ADC_REFERENCE / 1023) if measured else 1e-12
        if abs(coefficient) < max(minimum_amplitude, 5 * noise_floor):
            raise ValueError(
                "入力または応答の正弦波成分が小さすぎます。A0・A1の配線を確認してください"
            )
        coefficients.append(coefficient)
    excitation, response = coefficients
    transfer = response / excitation
    return 20 * math.log10(abs(transfer)), math.degrees(
        math.atan2(transfer.imag, transfer.real)
    )


class Demo:
    def __init__(self, root):
        self.root = root
        self.serial = None
        self.running = False
        self.paused = False
        self.step_id = 0
        self.buffer = b""
        self.points = []
        self.wave = deque(maxlen=math.ceil(2 * SAMPLE_RATE / min(FREQUENCIES)) + 1)
        self.frequency_axis = frequency_axis(FREQUENCIES)
        self.measurements = []
        self.frequency = None
        self.mode = tk.StringVar(value="Arduino実測")
        self.port = tk.StringVar()
        self.status = tk.StringVar(value="COMポートを選択して測定を開始してください。")
        self.detail = tk.StringVar(value="測定待機中")
        self.show_margins = tk.BooleanVar(value=True)
        self.margin_details = tk.StringVar()

        root.title("正弦波で測るボード線図")
        root.geometry("1120x790")
        root.minsize(740, 620)
        root.configure(bg="#edf2f7")
        root.option_add("*Font", ("Yu Gothic UI", 11))
        root.columnconfigure(0, weight=1)
        root.rowconfigure(3, weight=1)
        root.rowconfigure(4, weight=1)

        tk.Label(
            root,
            text="正弦波で測るボード線図",
            bg="#edf2f7",
            fg=INK,
            font=("Yu Gothic UI", 25, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=22, pady=(13, 3))
        controls = ttk.Frame(root, padding=(10, 7))
        controls.grid(row=1, column=0, sticky="ew", padx=22)
        self.mode_box = ttk.Combobox(
            controls,
            textvariable=self.mode,
            state="readonly",
            values=("Arduino実測", "RC回路の模擬", *SIMULATION_LOOP_GAIN),
            width=21,
        )
        self.mode_box.pack(side="left", padx=(0, 9))
        self.mode_box.bind("<<ComboboxSelected>>", lambda _: self.update_controls())
        ttk.Label(controls, text="COMポート").pack(side="left", padx=(0, 4))
        self.port_box = ttk.Combobox(
            controls, textvariable=self.port, width=9, state="readonly"
        )
        self.port_box.pack(side="left")
        self.refresh_button = ttk.Button(
            controls, text="再検出", command=self.refresh_ports
        )
        self.refresh_button.pack(side="left", padx=(5, 15))
        self.start_button = ttk.Button(controls, text="測定開始", command=self.start)
        self.start_button.pack(side="left")
        self.pause_button = ttk.Button(
            controls, text="一時停止", command=self.toggle_pause
        )
        self.pause_button.pack(side="left", padx=(6, 0))
        self.stop_button = ttk.Button(
            controls, text="停止", command=lambda: self.finish("測定を停止しました。")
        )
        self.stop_button.pack(side="left", padx=6)
        tk.Label(
            root, textvariable=self.status, bg="#edf2f7", fg=MUTED, anchor="w"
        ).grid(row=2, column=0, sticky="ew", padx=24, pady=5)

        self.scope = self.panel(3, "入出力波形", scope=True)
        self.bode = self.panel(4, "ボード線図")
        self.refresh_ports()
        self.update_controls()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(40, self.tick)

    def panel(self, row, title, scope=False):
        frame = tk.Frame(self.root, bg="white")
        frame.grid(row=row, column=0, sticky="nsew", padx=22, pady=(0, 10))
        heading = tk.Frame(frame, bg="white")
        heading.pack(fill="x", padx=16, pady=(8, 0))
        tk.Label(
            heading, text=title, bg="white", fg=INK, font=("Yu Gothic UI", 15, "bold")
        ).pack(side="left")
        if scope:
            tk.Label(heading, text="━━ 入力 A0", bg="white", fg=INPUT_COLOR).pack(
                side="left", padx=(17, 0)
            )
            tk.Label(heading, text="━━ 応答 A1", bg="white", fg=OUTPUT_COLOR).pack(
                side="left", padx=12
            )
            tk.Label(heading, textvariable=self.detail, bg="white", fg=MUTED).pack(
                side="right"
            )
        else:
            ttk.Checkbutton(
                heading, text="安定余裕を表示", variable=self.show_margins, command=self.draw
            ).pack(side="right")
            self.margin_label = tk.Label(
                frame, textvariable=self.margin_details, bg="white", fg=INK,
                justify="left", anchor="w",
            )
            self.margin_label.pack(side="bottom", fill="x", padx=16, pady=(0, 5))
            self.margin_label.bind(
                "<Configure>", lambda event: self.margin_label.configure(wraplength=event.width)
            )
        canvas = tk.Canvas(frame, bg="white", highlightthickness=0)
        canvas.pack(fill="both", expand=True, padx=6, pady=(0, 4))
        canvas.bind("<Configure>", lambda _: self.draw())
        return canvas

    def refresh_ports(self):
        try:
            from serial.tools import list_ports

            ports = sorted(port.device for port in list_ports.comports())
        except ImportError:
            ports = []
        self.port_box["values"] = ports
        if self.port.get() not in ports:
            self.port.set(ports[0] if len(ports) == 1 else "")

    def update_controls(self):
        hardware = self.mode.get() == "Arduino実測"
        change_port = hardware and not self.running
        self.port_box.configure(state="readonly" if change_port else "disabled")
        self.refresh_button.configure(state="normal" if change_port else "disabled")
        self.mode_box.configure(state="disabled" if self.running else "readonly")
        self.start_button.configure(state="disabled" if self.running else "normal")
        self.pause_button.configure(
            state="normal" if self.running else "disabled",
            text="再開" if self.paused else "一時停止",
        )
        self.stop_button.configure(state="normal" if self.running else "disabled")

    def toggle_pause(self):
        if not self.running:
            return
        try:
            if self.paused:
                self.begin_step()
                self.paused = False
            else:
                if self.serial:
                    self.serial.write(b"S\n")
                self.paused = True
                self.status.set(
                    f"一時停止中  ·  再開すると {self.frequency:g} Hz を測り直します。"
                )
        except OSError as error:
            self.finish(f"Arduinoとの通信が中断しました。{error}")
        self.update_controls()

    def start(self):
        self.source = self.mode.get()
        if self.source == "Arduino実測":
            try:
                import serial
            except ImportError:
                self.status.set(
                    "実測には pyserial が必要です。READMEの準備手順を参照してください。"
                )
                return
            if not self.port.get():
                self.status.set(
                    "Arduinoを接続し、再検出してCOMポートを選択してください。"
                )
                return
            try:
                self.serial = serial.Serial(
                    self.port.get(), SERIAL_BAUD, timeout=0, write_timeout=0.15
                )
            except OSError as error:
                self.status.set(f"COMポートを開けませんでした。{error}")
                return
        self.points.clear()
        self.index = 0
        self.running = True
        self.update_controls()
        try:
            self.begin_step(wait_for_board=True)
        except OSError as error:
            self.finish(f"Arduinoとの通信が中断しました。{error}")

    def begin_step(self, wait_for_board=False):
        self.step_id = self.step_id % 65535 + 1
        self.frequency = FREQUENCIES[self.index]
        self.wave.clear()
        self.measurements.clear()
        self.buffer = b""
        self.sim_index = 0
        self.started_at = self.last_sample = time.monotonic()
        self.settling = max(0.6, 1 / self.frequency)
        self.measure_cycles = max(3, math.ceil(0.2 * self.frequency))
        self.measure_until = self.settling + self.measure_cycles / self.frequency
        self.command = f"F,{self.step_id},{round(self.frequency * 1000)}\n".encode(
            "ascii"
        )
        if self.serial:
            self.serial.reset_input_buffer()
            if wait_for_board:
                # Opening the Uno serial port may reset it into the bootloader.
                self.next_command_at = self.started_at + 1.6
            else:
                self.send_frequency()
        self.detail.set(
            f"{self.source}  ·  {self.frequency:g} Hz  ·  {self.index + 1}/{len(FREQUENCIES)}"
        )
        self.status.set("周波数を切り替えました。応答が落ち着くまで待っています。")

    def send_frequency(self):
        self.serial.write(self.command)
        self.next_command_at = time.monotonic() + 0.55

    def read_serial(self, now):
        data = self.buffer + self.serial.read(min(self.serial.in_waiting, 16384))
        *lines, self.buffer = data.split(b"\n")
        if len(self.buffer) > 100:
            self.buffer = b""
        for line in lines:
            try:
                tag, micros, excitation, response = map(int, line.split(b","))
            except ValueError:
                continue
            if (
                tag != self.step_id
                or micros < 0
                or not all(0 <= v <= 1023 for v in (excitation, response))
            ):
                continue
            scale = ADC_REFERENCE / 1023
            if self.accept_sample(micros / 1e6, excitation * scale, response * scale):
                self.last_sample = now
        if not self.wave and now >= self.next_command_at:
            self.send_frequency()
        if now - self.last_sample > (2 if self.wave else 6):
            self.finish(
                "Arduinoから測定データが届きません。COMポートとスケッチを確認してください。"
            )

    def read_simulation(self, now):
        omega = math.tau * self.frequency
        transfer = 1 / (1 + 0.1j * omega)
        if self.source in SIMULATION_LOOP_GAIN:
            transfer = SIMULATION_LOOP_GAIN[self.source] / (1 + 1j * self.frequency / 2) ** 3
        while self.sim_index / SAMPLE_RATE <= min(
            now - self.started_at, self.measure_until + 0.02
        ):
            t = self.sim_index / SAMPLE_RATE
            phase = omega * t
            sine = complex(math.cos(phase), math.sin(phase))
            amplitude = 1.4 / max(1, abs(transfer))
            self.accept_sample(
                t, 2.5 + amplitude * sine.imag, 2.5 + amplitude * (transfer * sine).imag
            )
            self.sim_index += 1

    def accept_sample(self, t, excitation, response):
        if self.wave and t <= self.wave[-1][0]:
            return False
        sample = (t, excitation, response)
        self.wave.append(sample)
        if self.settling <= t < self.measure_until:
            self.measurements.append(sample)
        return True

    def advance(self):
        if not self.running or not self.wave:
            return
        elapsed = self.wave[-1][0]
        if elapsed < self.settling:
            return
        if elapsed < self.measure_until:
            self.status.set(
                f"振幅と位相を測定中  ·  {(elapsed - self.settling) * self.frequency:.1f} / {self.measure_cycles} 周期"
            )
            return
        if not has_sample_coverage(
            self.measurements, self.settling, self.measure_until, self.frequency
        ):
            raise ValueError(
                f"{self.frequency:g} Hzの測定に必要なデータが不足しています"
                f"（受信 {len(self.measurements)} 点）。USB接続を確認してください"
            )
        gain, phase = estimate_response(
            self.measurements, self.frequency, measured=self.source == "Arduino実測"
        )
        self.points.append((self.frequency, gain, phase))
        self.index += 1
        if self.index == len(FREQUENCIES):
            self.finish(f"測定完了  ·  {len(self.points)} 周波数  ·  {self.source}")
        else:
            self.begin_step()

    def finish(self, message):
        if self.serial:
            try:
                self.serial.write(b"S\n")
            except OSError:
                message += " USB通信が切断されています。"
            finally:
                self.serial.close()
                self.serial = None
        self.running = False
        self.paused = False
        self.status.set(message)
        self.update_controls()

    def close(self):
        self.finish("")
        self.root.destroy()

    def tick(self):
        if self.running and not self.paused:
            try:
                now = time.monotonic()
                if self.serial:
                    self.read_serial(now)
                else:
                    self.read_simulation(now)
                self.advance()
            except (OSError, ValueError) as error:
                self.finish(f"測定を中断しました。{error}")
            self.draw()
        self.root.after(40, self.tick)

    def draw(self):
        if not hasattr(self, "bode"):
            return
        canvas = self.scope
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width > 100 and height > 65:
            left, right, top, bottom = 70, width - 21, 20, height - 34
            span = 2 / self.frequency if self.frequency else 2
            latest = self.wave[-1][0] if self.wave else 0
            start = max(0, latest - span)
            x = lambda t: left + (t - start) / span * (right - left)
            y = lambda voltage: bottom - voltage / ADC_REFERENCE * (bottom - top)
            tick_step = span / 4
            decimals = max(2, math.ceil(-math.log10(tick_step)))
            ticks = [
                (x(start + i * tick_step), f"{start + i * tick_step:.{decimals}f}")
                for i in range(5)
            ]
            axes(
                canvas,
                (left, right, top, bottom),
                ticks,
                [(y(v), str(v)) for v in range(6)],
                "時刻 [s]",
                "電圧 [V]",
            )
            for channel, color in ((1, INPUT_COLOR), (2, OUTPUT_COLOR)):
                coords = [
                    coord
                    for row in self.wave
                    if row[0] >= start
                    for coord in (x(row[0]), y(row[channel]))
                ]
                if len(coords) >= 4:
                    canvas.create_line(*coords, fill=color, width=2.4)
        self.draw_bode()

    def draw_bode(self):
        canvas = self.bode
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 200 or height < 65:
            return
        half = width / 2
        low_log, high_log, frequency_ticks = self.frequency_axis
        points = []
        for frequency, gain, phase in sorted(self.points):
            if points:
                previous_phase = points[-1][2]
                phase = previous_phase + (phase - previous_phase + 180) % 360 - 180
            points.append((frequency, gain, phase))
        show_margins = self.show_margins.get()
        phase_crossings, gain_crossings = loop_margins(points) if show_margins else ([], [])
        if show_margins:
            pm = "、".join(f"{180 + p:+.1f}° @ {f:.3g} Hz" for f, p in phase_crossings)
            gm = "、".join(f"{-g:+.1f} dB @ {f:.3g} Hz" for f, g in gain_crossings)
            summary = f"位相余裕（紫） {pm or '0 dB交差なし'}　｜　ゲイン余裕（緑） {gm or '−180°交差なし'}"
            note = "単位負帰還を仮定。表示は測定範囲内の推定値です。"
            if getattr(self, "source", None) in SIMULATION_LOOP_GAIN:
                stable = SIMULATION_LOOP_GAIN[self.source] < 8
                note += f" この模擬系の閉ループは理論上{'安定' if stable else '不安定'}です。"
            else:
                note += " 実測の安定判別には開ループ極と測定範囲の確認が必要です。"
            self.margin_details.set(summary + "\n" + note)
        else:
            self.margin_details.set("")
        limits = (
            (
                10 * math.floor(min([-30] + [p[1] for p in self.points]) / 10),
                10 * math.ceil(max([10] + [p[1] for p in self.points]) / 10),
                10,
            ),
            (
                45 * math.floor(min([-180] + [p[2] for p in points]) / 45),
                45 * math.ceil(max([0] + [p[2] for p in points]) / 45),
                45,
            ),
        )
        for index, (label, color) in enumerate(
            (("ゲイン [dB]", INPUT_COLOR), ("位相差 [°]", OUTPUT_COLOR))
        ):
            left, right = index * half + 70, (index + 1) * half - 25
            top, bottom = 20, height - 34
            low, high, step = limits[index]
            if (high - low) / step > 5:
                step *= 2
            scale = (right - left) / (high_log - low_log)
            x = lambda log_frequency: left + (log_frequency - low_log) * scale
            y = lambda value: bottom - (value - low) / (high - low) * (bottom - top)
            axes(
                canvas,
                (left, right, top, bottom),
                [(x(tick), f"{10 ** tick:g}") for tick in frequency_ticks],
                [(y(v), str(v)) for v in range(low, high + 1, step)],
                "周波数 [Hz]（対数軸）",
                label,
            )
            if self.running:
                cursor = x(math.log10(self.frequency))
                canvas.create_line(cursor, top, cursor, bottom, fill=MUTED, dash=(4, 4))
            if show_margins:
                reference = (0, -180)[index]
                canvas.create_line(left, y(reference), right, y(reference), fill=MUTED, dash=(3, 4))
                for crossings, marker_color, crossing_axis in (
                    (phase_crossings, PM_COLOR, 0), (gain_crossings, GM_COLOR, 1)
                ):
                    for frequency, value in crossings:
                        px = x(math.log10(frequency))
                        canvas.create_line(px, top, px, bottom, fill=marker_color, dash=(4, 4))
                        if index != crossing_axis:
                            canvas.create_line(px, y(reference), px, y(value), fill=marker_color, width=4)
            dots = [(x(math.log10(row[0])), y(row[index + 1])) for row in points]
            if len(dots) >= 2:
                canvas.create_line(
                    *(v for dot in dots for v in dot), fill=color, width=2
                )
            for px, py in dots:
                canvas.create_oval(
                    px - 4, py - 4, px + 4, py + 4, fill=color, outline="white"
                )


def axes(canvas, bounds, x_ticks, y_ticks, x_label, y_label):
    left, right, top, bottom = bounds
    for px, label in x_ticks:
        canvas.create_line(px, top, px, bottom, fill=GRID)
        canvas.create_text(px, bottom + 9, text=label, fill=MUTED)
    for py, label in y_ticks:
        canvas.create_line(left, py, right, py, fill=GRID)
        canvas.create_text(left - 8, py, text=label, fill=MUTED, anchor="e")
    canvas.create_line(left, top, left, bottom, right, bottom, fill=MUTED)
    canvas.create_text((left + right) / 2, bottom + 24, text=x_label, fill=INK)
    canvas.create_text(left, 0, text=y_label, fill=INK, anchor="nw")


if __name__ == "__main__":
    window = tk.Tk()
    Demo(window)
    window.mainloop()
