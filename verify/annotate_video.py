"""Render a silent 1080p review copy from the night detector's original track data."""

from collections import defaultdict, deque
from fractions import Fraction
from functools import lru_cache
import math
from pathlib import Path
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 1920, 1080
INK = (8, 18, 33)
WHITE = (245, 249, 255)
MUTED = (177, 196, 216)
ACCENT = (111, 204, 255)
COLORS = {"high": (68, 243, 177), "medium": (255, 198, 76), "low": (255, 114, 122)}


@lru_cache
def font(size):
    for name in ("DejaVuSans-Bold.ttf", "segoeuib.ttf", "Arial Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def frame_rate(ffmpeg, video, count):
    """Use the video presentation span for playback, never the host clock jitter."""
    cmd = [ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(video),
           "-map", "0:v:0", "-c:v", "copy", "-f", "framecrc", "-"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "FFmpeg could not read video timing")
    base, pts = None, []
    for line in result.stdout.splitlines():
        if line.startswith("#tb 0:"):
            base = Fraction(line.split(":")[1].strip())
        elif line.startswith("0,"):
            pts.append(int(line.split(",")[2]))
    if not base or len(pts) != count or max(pts) <= min(pts):
        raise ValueError("expected one timed video packet per timestamp")
    return (Fraction(count - 1) / (base * (max(pts) - min(pts)))).limit_denominator(100000)


def index_frames(stamps, tracks, detections):
    """Join by exact UTC before rounding for display. Retain the original sighting mask."""
    lookup = {stamp: i for i, stamp in enumerate(stamps)}
    observed = {f"T{k}": {p[0] for p in t} for k, t in enumerate(tracks, 1)}
    frames = [{} for _ in stamps]
    for stamp, u, v, name in detections:
        i = lookup[stamp]
        # Invert the detector's pixel-center scaling.
        x, y = round((u - 0.5) / 2), round((v - 0.5) / 2)
        frames[i][name] = (x, y, i in observed[name])
    return frames


def ring(draw, x, y, color, observed, radius=16):
    box = x-radius, y-radius, x+radius, y+radius
    for start in ([0] if observed else range(0, 360, 45)):
        end = 360 if observed else start + 28
        draw.arc(box, start, end, INK, width=5)
        draw.arc((box[0]+1, box[1]+1, box[2]-1, box[3]-1), start, end, color, width=3)


def label_box(x, y, occupied):
    """Try nearby label positions without obscuring another light or the time bar."""
    choices = []
    for dx, dy in ((24, -54), (-174, -54), (24, 16), (-174, 16), (-75, -76), (-75, 36)):
        a, b = max(8, min(WIDTH-158, x+dx)), max(76, min(HEIGHT-130, y+dy))
        box = (a, b, a+150, b+38)
        overlap = sum(max(0, min(a+150, r)-max(a, l)) * max(0, min(b+38, bottom)-max(b, top))
                      for l, top, r, bottom in occupied)
        if not overlap:
            return box
        choices.append((overlap, box))
    return min(choices)[1]


def inset(image, x, y):
    """Three-times enlargement with edge padding. Always sample unannotated pixels."""
    return image.crop((x-44, y-25, x+44, y+25)).resize((264, 150), Image.Resampling.BICUBIC)


class Overlay:
    def __init__(self, quality, fps, count):
        self.info = {row["track_id"]: row for row in quality}
        self.count = count
        self.trails = defaultdict(lambda: deque(maxlen=max(2, round(4 * fps))))

    def draw(self, image, i, stamp, active):
        # Reserve up to four crops above the footer, away from active lights.
        occupied = [(x-21, y-21, x+21, y+21) for x, y, _ in active.values()]
        crops = []
        for name in sorted(active)[:4]:
            x, y, _ = active[name]
            left = WIDTH - 290 - 280 * len(crops)
            if not any(left-40 <= u <= left+304 and v >= 765 for u, v, _ in active.values()):
                crops.append((name, left, inset(image, x, y)))
                occupied.append((left, 808, left+264, 994))

        draw = ImageDraw.Draw(image, "RGBA")
        for name in list(self.trails):
            if name not in active:
                del self.trails[name]
        for name, (x, y, _) in active.items():
            color = COLORS[self.info[name]["quality"]]
            path = self.trails[name]
            path.append((x, y))
            # Leave the aircraft pixels visible inside the marker.
            points = [p for p in path if math.dist(p, (x, y)) >= 16]
            if len(points) >= 2:
                draw.line(points, (*INK, 180), width=4)
                for part in range(6):
                    start = part * (len(points)-1) // 6
                    end = (part+1) * (len(points)-1) // 6
                    if end > start:
                        draw.line(points[start:end+1], (*color, 65 + 35*part), width=2)

        for name, (x, y, observed) in active.items():
            info = self.info[name]
            color = COLORS[info["quality"]]
            box = label_box(x, y, occupied)
            occupied.append(box)
            a, b, r, bottom = box
            near = min(max(x, a), r), min(max(y, b), bottom)
            distance = math.dist((x, y), near)
            if distance > 17:
                edge = (x + 16*(near[0]-x)/distance, y + 16*(near[1]-y)/distance)
                draw.line([edge, near], color, width=2)
            ring(draw, x, y, color, observed)
            draw.rounded_rectangle(box, radius=7, fill=(*INK, 235), outline=color, width=2)
            draw.text((a+10, b+18), name, fill=color, font=font(21), anchor="lm")
            draw.text((r-10, b+18), f"{info['confidence_score']:.1f}/100", fill=WHITE, font=font(18), anchor="rm")

        for name, left, crop in crops:
            color = COLORS[self.info[name]["quality"]]
            image.paste(crop, (left, 842))
            draw.rectangle((left, 808, left+263, 842), fill=INK)
            draw.rectangle((left, 808, left+263, 991), outline=color, width=2)
            draw.text((left+11, 824), name, fill=color, font=font(19), anchor="lm")
            draw.text((left+250, 824), "3x DETAIL", fill=MUTED, font=font(16), anchor="rm")

        draw.rectangle((0, 0, WIDTH, 54), fill=INK)
        draw.text((26, 29), "UTC", fill=ACCENT, font=font(21), anchor="lm")
        draw.text((92, 29), stamp[:23].replace("T", "  "), fill=WHITE, font=font(23), anchor="lm")
        draw.text((WIDTH-184, 29), "IE421    /    NIGHT VIDEO", fill=MUTED, font=font(19), anchor="rm")
        draw.text((WIDTH-26, 29), f"{len(active)} ACTIVE", fill=ACCENT, font=font(21), anchor="rm")

        draw.rectangle((0, 1005, WIDTH, HEIGHT), fill=INK)
        for x, observed, caption in ((38, True, "Observed"), (208, False, "Interpolated")):
            ring(draw, x, 1041, WHITE, observed, 13)
            draw.text((x+24, 1040), caption, fill=WHITE, font=font(20), anchor="lm")
        draw.text((666, 1040), "TRACK QUALITY", fill=MUTED, font=font(17), anchor="lm")
        for x, (level, color) in zip((842, 965, 1112), COLORS.items()):
            draw.ellipse((x, 1034, x+13, 1047), fill=color)
            draw.text((x+24, 1040), level.title(), fill=WHITE, font=font(20), anchor="lm")
        draw.text((WIDTH-26, 1040), f"FRAME   {i+1:,} / {self.count:,}", fill=WHITE, font=font(20), anchor="rm")
        draw.rectangle((0, HEIGHT-4, round(WIDTH*(i+1)/self.count), HEIGHT), fill=ACCENT)


def encoder_options(encoder):
    """Allow extra bits for high-detail city lights and small moving markers."""
    if encoder == "h264_nvenc":
        return ["-preset", "p6", "-profile:v", "high", "-rc", "vbr", "-cq", "17",
                "-b:v", "0", "-g", "90", "-bf", "3"]
    if encoder == "libx264":
        return ["-preset", "medium", "-crf", "17", "-g", "90"]
    return ["-b:v", "16M"]


def render(video, output, ffmpeg, encoder, stamps, tracks, detections, quality):
    """Stream every source frame once and only publish a complete, successfully encoded MP4."""
    fps = frame_rate(ffmpeg, video, len(stamps))
    frames = index_frames(stamps, tracks, detections)
    overlay = Overlay(quality, float(fps), len(frames))
    common = [ffmpeg, "-nostdin", "-loglevel", "error", "-xerror"]
    decode = common + ["-i", str(video), "-map", "0:v:0", "-vf", "scale=1920:1080:flags=area",
                       "-fps_mode", "passthrough", "-enc_time_base", "1:1000000",
                       "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    encode = common + ["-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", "1920x1080",
                       "-framerate", str(fps), "-i", "pipe:0", "-c:v", encoder, *encoder_options(encoder),
                       "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    # Windows preserves a moved file's permissions. Stage directly in the
    # destination folder so the published video inherits its normal access.
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".mp4", delete=False) as tmp:
        target = Path(tmp.name)
    try:
        with subprocess.Popen(decode, stdout=subprocess.PIPE) as src, \
                subprocess.Popen([*encode, "-y", str(target)], stdin=subprocess.PIPE) as dst:
            try:
                for i, active in enumerate(frames):
                    data = src.stdout.read(WIDTH * HEIGHT * 3)
                    if len(data) != WIDTH * HEIGHT * 3:
                        raise ValueError(f"missing or truncated video frame {i+1}")
                    image = Image.frombytes("RGB", (WIDTH, HEIGHT), data)
                    overlay.draw(image, i, stamps[i], active)
                    dst.stdin.write(image.tobytes())
                    if (i+1) % 1000 == 0:
                        print(f"Rendered {i+1}/{len(frames)} frames", flush=True)
                if src.stdout.read(1):
                    raise ValueError("more decoded frames than timestamps")
                dst.stdin.close()
                if src.wait() or dst.wait():
                    raise ValueError("FFmpeg failed while rendering the review copy")
            finally:
                for proc in (src, dst):
                    if proc.poll() is None:
                        proc.kill()
        frame_rate(ffmpeg, target, len(frames))  # check packet count before publishing
        target.replace(output)
    finally:
        target.unlink(missing_ok=True)
