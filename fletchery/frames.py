"""Retention for captured film frames: lossless BMP to PNG conversion, then thinning. See docs/Collection.md.

Only files named frame-<digits>.bmp or .png are ever changed. Everything else in a capture folder (logs, tables,
reports, films, meshes) is counted at most. Each step has its own switch per root: "off", "report" or "on".

  convert  each BMP is written as a PNG beside it, read back from disk, compared pixel for pixel, and only then removed.
  thin     a complete run keeps its first frame, its last frame and every twelfth.
  film     (with thin) before a run is thinned, every frame goes into all-frames.mp4 beside them. The film is decoded again
           and compared with the frames; without a film that matches, nothing is thinned.

A folder is left alone when it, or any folder above it, holds a .keep file; when a process or a queued job names it;
when it changed too recently; or when it changes while it is being worked on. Links are never followed. Conversion needs
Pillow; without it the step reports an error and changes nothing.
"""
from __future__ import annotations

import fnmatch
import io
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import time

import scratch

FRAME = re.compile(r"frame-(\d{4,8})\.(bmp|png)")
MARKER = "CONVERTED-TO-PNG.txt"
MARKER_HEAD = "Fletchery converted BMP frames in this folder to PNG."
TEMP = ".fletchery-tmp"
STEP = 12
FILM = "all-frames.mp4"
FILM_PSNR = 32.0        # dB, average over the whole film against its frames
SWITCH = ("off", "report", "on")
LEAST_IDLE_HOURS = 8.0      # no profile, however short of space, may act on anything younger
KEYS = {"root", "owner", "convert", "thin", "convertIdleHours", "thinIdleHours", "low", "minFrames", "convertMinutes",
        "only", "hold", "skip", "queue", "gameHold", "note", "film",
         "laneDepth", "filmMinutes"}


class Changed(RuntimeError):
    """The folder is not what it was when it was planned. Stop working in it."""


def long(path) -> str:
    return scratch._long(str(path))


def is_link(info) -> bool:
    return scratch.stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def rule_hours(rule: dict, name: str, default: float, low: bool) -> float:
    """The idle time a step needs. On a drive that is short of space the profile may state a shorter one, within limits."""
    normal = float(rule.get(name, default))
    short = float((rule.get("low") or {}).get(name, normal))
    if short > normal or short < LEAST_IDLE_HOURS:
        raise ValueError(f"{name} must be at least {LEAST_IDLE_HOURS:g} hours, and no longer when space is low")
    return short if low else normal


def check_root(value) -> Path:
    root = Path(value)
    if not root.is_absolute() or root == Path(root.anchor) or not os.path.isdir(long(root)):
        raise ValueError(f"Not an absolute existing folder: {value}")
    for part in (root, *root.parents):
        if part != Path(part.anchor) and is_link(os.lstat(long(part))):
            raise ValueError(f"Reached through a link: {value}")
    return root


def kept_above(path: Path) -> bool:
    return any(os.path.lexists(long(part / ".keep")) for part in (path, *path.parents))


def matches(relative: str, patterns) -> str:
    """The pattern that covers this relative path or a folder above it, else ''."""
    parts = relative.lower().split("/")
    for pattern in patterns or ():
        wanted = str(pattern).replace("\\", "/").strip("/").lower()
        if any(fnmatch.fnmatchcase("/".join(parts[:n]), wanted) for n in range(1, len(parts) + 1)):
            return str(pattern)
    return ""


def names_whole(root: Path, lines) -> bool:
    """A command that names the root itself could be using anything in it."""
    spelled = re.escape(str(root).replace("\\", "/").rstrip("/").lower())
    return any(re.search(spelled + r"/?(?=$|[\s\"'])", line) for line in lines)


def in_use(root: Path, folder: Path, rule: dict, lines) -> bool:
    """Does a command name this folder, anything in its lane, or (as a whole) a folder above it? The lane is the folder
    `laneDepth` levels under the root (usually 1): the takes of one job, which one of its programs may all be using."""
    parts = folder.relative_to(root).parts
    depth = min(len(parts), int(rule.get("laneDepth", 1)))
    above = [root.joinpath(*parts[:n]) for n in range(depth)]
    return any(names_whole(p, lines) for p in above) or scratch.named_by(folder, lines) or \
        scratch.named_by(root.joinpath(*parts[:depth]), lines)


def listing(folder: Path) -> dict:
    """Everything directly in a folder: {name: (size, modified ns, is folder, is link)}."""
    found = {}
    with os.scandir(long(folder)) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            found[entry.name] = (info.st_size, info.st_mtime_ns, entry.is_dir(follow_symlinks=False), is_link(info))
    return found


def read_run(folder: Path, files: dict, folder_mtime: float) -> dict | None:
    frames = sorted((int(m[1]), name, files[name][0], files[name][1]) for name in files
                    if (m := FRAME.fullmatch(name)) and not files[name][2] and not files[name][3])
    if not frames:
        return None
    newest = max([folder_mtime] + [f[1] / 1e9 for n, f in files.items() if not f[2] and n != MARKER])
    return {"path": folder, "frames": frames, "newest": newest,
            "bmp": sum(f[2] for f in frames if f[1].endswith(".bmp")), "bytes": sum(f[2] for f in frames),
            "others": sum(1 for n, f in files.items() if not f[2] and not FRAME.fullmatch(n))}


def survey(root: Path, rule: dict, deadline: float) -> tuple[list[dict], bool]:
    """Every folder with frames under the root, with why it is held (if it is). Returns (runs, finished in time)."""
    runs, stack = [], [(root, "held: .keep above the root" if kept_above(root) else "")]
    while stack:
        if time.monotonic() >= deadline:
            return runs, False
        folder, held = stack.pop()
        relative = folder.relative_to(root).as_posix()
        if relative != "." and matches(relative, rule.get("skip")):
            continue
        try:
            files, mtime = listing(folder), os.stat(long(folder)).st_mtime
        except OSError as exc:
            runs.append({"path": folder, "frames": [], "newest": 0, "bmp": 0, "bytes": 0, "others": 0,
                         "held": f"error: cannot be read ({type(exc).__name__})"})
            continue
        if ".git" in files:
            continue
        if ".keep" in files:
            held = "held: .keep"
        if not held and relative != "." and (why := matches(relative, rule.get("hold"))):
            held = "held: " + rule["hold"][why]
        stack += [(folder / name, held) for name, f in files.items() if f[2] and not f[3]]
        run = read_run(folder, files, mtime)
        if run:
            if not held and rule.get("only") is not None and not matches(relative, rule["only"]):
                held = "held: not released in the profile"
            runs.append({**run, "held": held})
    return runs, True


def shape(numbers: list[int]) -> str:
    """complete: no number missing. thinned: only the ends and every twelfth are left. gaps: anything else."""
    if len(numbers) != len(set(numbers)):
        return "double"
    if numbers[-1] - numbers[0] + 1 == len(numbers):
        return "complete"
    steps = [b - a for a, b in zip(numbers, numbers[1:])]
    if len(steps) >= 2 and steps[0] <= STEP and steps[-1] <= STEP and all(s == STEP for s in steps[1:-1]):
        return "thinned"
    return "gaps"


def spare(frames: list) -> list:
    return [f for f in frames[1:-1] if f[0] % STEP]


def verdicts(run: dict, rule: dict, now: float, low: bool, lines, root: Path, begun: dict) -> tuple[str, str]:
    """(conversion, thinning) for one run: 'ready', 'done', or why not."""
    if run["held"]:
        return run["held"], run["held"]
    folder = run["path"]
    if in_use(root, folder, rule, lines):
        return "busy: a process or queued job names it", "busy: a process or queued job names it"
    idle = max(0.0, now - run["newest"]) / 3600
    numbers = [f[0] for f in run["frames"]]
    form = shape(numbers)
    need = rule_hours(rule, "convertIdleHours", 24, low)
    if not run["bmp"]:
        convert = "done"
    elif idle < need:
        convert = f"young: needs {need:g} idle hours"
    else:
        convert = "ready"
    need = rule_hours(rule, "thinIdleHours", 168, low)
    # A pass that was interrupted is taken up again, but only if every frame it should have kept is still there.
    resumed = (form == "gaps" and begun.get(str(folder)) == [numbers[0], numbers[-1]]
               and not {n for n in range(numbers[0], numbers[-1] + 1) if n % STEP == 0} - set(numbers))
    least = int(rule.get("minFrames", 60))
    if form == "double":
        thin = "unusual: a frame number is there twice"
    elif form == "thinned" or not spare(run["frames"]):
        thin = "done"
    elif form == "gaps" and not resumed:
        thin = "unusual: frame numbers are missing"
    elif len(numbers) < least and not resumed:
        thin = f"short: under {least} frames"
    elif idle < need:
        thin = f"young: needs {need:g} idle hours"
    elif run["bmp"] and rule.get("convert", "off") == "on":
        thin = "later: its BMP frames are converted first"
    else:
        thin = "ready"
    return convert, thin


# --- conversion -----------------------------------------------------------------------------------------------------

def bmp_pixels(data: bytes) -> tuple[int, int, bytes]:
    """(width, height, blue-green-red bytes from the top row down) of a plain BMP. Anything unusual is refused, so
    nothing that a PNG here would lose (transparency, palettes, extra data) is ever converted."""
    if len(data) < 54 or data[:2] != b"BM":
        raise ValueError("not a BMP")
    offset, head, width, height, planes, bits, packing = struct.unpack("<IIiiHHI", data[10:34])
    if head != 40 or planes != 1 or packing or bits not in (24, 32) or width <= 0 or not height:
        raise ValueError("not a plain 24 or 32 bit BMP")
    rows, stride = abs(height), (width * bits // 8 + 3) & ~3
    if offset != 54 or len(data) != offset + stride * rows:
        raise ValueError("BMP length does not match its header")
    body = memoryview(data)[offset:]
    order = range(rows) if height < 0 else range(rows - 1, -1, -1)
    if bits == 24:
        return width, rows, b"".join(body[y * stride:y * stride + width * 3] for y in order)
    flat = b"".join(body[y * stride:(y + 1) * stride] for y in order)
    fourth = flat[3::4]
    if fourth.count(0) != len(fourth) and fourth.count(255) != len(fourth):
        raise ValueError("BMP has a used fourth channel")
    packed = bytearray(width * rows * 3)
    for channel in range(3):
        packed[channel::3] = flat[channel::4]
    return width, rows, bytes(packed)


def encode(width: int, height: int, pixels: bytes) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.frombytes("RGB", (width, height), pixels, "raw", "BGR").save(out, "PNG", compress_level=6)
    return out.getvalue()


def same_pixels(png: bytes, width: int, height: int, pixels: bytes) -> bool:
    from PIL import Image
    with Image.open(io.BytesIO(png)) as image:
        image.load()
        return (image.format, image.mode, image.size) == ("PNG", "RGB", (width, height)) and \
            image.tobytes("raw", "BGR") == pixels


def read(path) -> bytes:
    with open(long(path), "rb") as handle:
        return handle.read()


def unchanged(path: Path, size: int, modified: int) -> None:
    info = os.lstat(long(path))
    if is_link(info) or (info.st_size, info.st_mtime_ns) != (size, modified):
        raise Changed(f"{path.name} changed")


def convert_frame(folder: Path, name: str, size: int, modified: int) -> int:
    """Replace one BMP. Returns the bytes saved. On any failure the BMP is still there and nothing new is left."""
    source, target = folder / name, folder / (name[:-4] + ".png")
    temp = folder / (target.name + TEMP)
    unchanged(source, size, modified)
    width, height, pixels = bmp_pixels(read(source))
    if os.path.lexists(long(target)):       # a pass was cut off between the last two steps, or it is someone else's
        found = read(target)
        if not same_pixels(found, width, height, pixels):
            raise Changed(f"{target.name} exists already and is different")
        unchanged(source, size, modified)
        os.unlink(long(source))
        return size - len(found)
    made = placed = False
    try:
        with open(long(temp), "xb") as handle:
            made = True
            handle.write(encode(width, height, pixels))
            handle.flush()
            os.fsync(handle.fileno())
        written = read(temp)
        if not same_pixels(written, width, height, pixels):
            raise ValueError("the PNG did not match the BMP")
        os.utime(long(temp), ns=(modified, modified))
        unchanged(source, size, modified)
        if os.path.lexists(long(target)):
            raise Changed(f"{target.name} appeared")
        os.rename(long(temp), long(target))     # on Windows this never replaces a file
        placed = True
        os.unlink(long(source))
        return size - len(written)
    except BaseException:
        if placed and os.path.lexists(long(source)):
            os.unlink(long(target))
        elif made and not placed:
            os.unlink(long(temp))
        raise


def convert_run(run: dict, pause, deadline: float, result: dict) -> None:
    folder = run["path"]
    before = os.stat(long(folder))
    for name in listing(folder):
        if name.endswith(TEMP) and FRAME.fullmatch(name[:-len(TEMP)]):
            os.unlink(long(folder / name))      # our own half-written file from a pass that was cut off
    expected = set(listing(folder))
    marker = folder / MARKER
    if MARKER in expected and not read(marker).decode("utf-8", "replace").startswith(MARKER_HEAD):
        raise Changed(f"{MARKER} was written by something else")
    done = 0
    try:
        for _, name, size, modified in [f for f in run["frames"] if f[1].endswith(".bmp")]:
            why = "time limit; it goes on next run" if time.monotonic() >= deadline else pause()
            if why:
                result["stopped"] = why
                break
            if set(listing(folder)) != expected:
                raise Changed("a file appeared or went away during the work")
            saved = convert_frame(folder, name, size, modified)
            expected = expected - {name} | {name[:-4] + ".png"}
            done += 1
            result["files"] += 1
            result["freed_bytes"] += saved
    finally:
        if done:
            left = sum(1 for n in expected if FRAME.fullmatch(n) and n.endswith(".bmp"))
            with open(long(marker), "w", encoding="utf-8") as handle:
                handle.write(f"{MARKER_HEAD}\nEach PNG was compared pixel for pixel before its BMP was removed. Frame "
                             f"numbers are the same.\nLast worked on {scratch._now_iso()}. BMP frames left: {left}.\n")
            if set(listing(folder)) == expected | {MARKER}:     # our own work must not make the run look new
                os.utime(long(folder), ns=(before.st_atime_ns, before.st_mtime_ns))
            result["runs"].append(str(folder))


def ffmpeg(args: list, seconds: float) -> str:
    """Runs ffmpeg at low priority and returns what it said. Raises when it fails or takes too long."""
    import imageio_ffmpeg
    done = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", *args], capture_output=True,
                          timeout=seconds, creationflags=0x08004000 if os.name == "nt" else 0)   # no window, below normal
    said = done.stderr.decode("utf-8", "replace")
    if done.returncode:
        raise RuntimeError("ffmpeg failed: " + said.strip()[-160:])
    return said


def check_film(film: Path, source: list, count: int, seconds: float) -> None:
    said = ffmpeg(["-i", str(film), *source, "-lavfi", "[0:v]settb=1/30,setpts=N,format=yuv420p[a];[1:v]settb=1/30,setpts=N,format=yuv420p[b];"
                   "[a][b]psnr=shortest=0:eof_action=endall", "-fps_mode", "passthrough", "-f", "null", "-"], seconds)
    alone = ffmpeg(["-i", str(film), "-map", "0:v", "-fps_mode", "passthrough", "-f", "null", "-"], seconds)
    counts = [int((re.findall(r"frame=\s*(\d+)", text) or ["0"])[-1]) for text in (said, alone)]
    match = re.search(r"PSNR.*average:(inf|[\d.]+)", said)
    if counts != [count, count] or not match or float(match[1]) < FILM_PSNR:
        raise RuntimeError(f"the film does not match its {count} frames (has {counts}, {match[1] if match else 'no'} dB)")


def film_run(run: dict, deadline: float) -> None:
    """Every frame of a complete run into one checked film beside them. Raises unless that film is there and right."""
    folder, frames, film = run["path"], run["frames"], run["path"] / FILM
    names = [f[1] for f in frames]
    if shape([f[0] for f in frames]) != "complete":     # a thinning that was cut off: its film was checked before it began
        if os.path.lexists(long(film)):
            return
        raise RuntimeError("frames are missing and there is no film")
    if len({(len(n), n[-4:]) for n in names}) != 1:
        raise RuntimeError("mixed frame names, so no film can be made")
    digits, kind = len(names[0]) - 10, names[0][-4:]
    source = ["-framerate", "30", "-start_number", str(frames[0][0]), "-i",
              str(folder).replace("%", "%%") + os.sep + f"frame-%0{digits}d{kind}"]
    before, temp = os.stat(long(folder)), folder / ("film" + TEMP + ".mp4")
    left = lambda: max(30.0, deadline - time.monotonic())
    if os.path.lexists(long(film)):
        check_film(film, source, len(frames), left())
        return
    try:
        make = lambda codec: ffmpeg(["-y", *source, "-frames:v", str(len(frames)), "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                                     *codec, "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(temp)], left())
        try:        # the graphics card's own encoder: it leaves the processor to the work that is going on
            make(["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "19", "-b:v", "0"])
        except RuntimeError:
            make(["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-threads", "6"])
        check_film(temp, source, len(frames), left())
        for _, name, size, modified in frames:
            unchanged(folder / name, size, modified)
        # Our own work must not make the run look new.
        os.utime(long(temp), ns=(before.st_mtime_ns, before.st_mtime_ns))
        os.rename(long(temp), long(film))
    finally:
        if os.path.lexists(long(temp)):
            os.unlink(long(temp))
        os.utime(long(folder), ns=(before.st_atime_ns, before.st_mtime_ns))


def thin_run(run: dict, begun: dict, save, result: dict) -> None:
    folder, frames = run["path"], run["frames"]
    expected = set(listing(folder))
    begun[str(folder)] = [frames[0][0], frames[-1][0]]
    save()
    removed = 0
    try:
        for index, (_, name, size, modified) in enumerate(spare(frames)):
            if index % 25 == 0 and set(listing(folder)) != expected:
                raise Changed("a file appeared or went away during the work")
            unchanged(folder / name, size, modified)
            os.unlink(long(folder / name))
            expected.discard(name)
            removed += 1
            result["files"] += 1
            result["freed_bytes"] += size
    finally:
        if removed:
            result["runs"].append(str(folder))
    begun.pop(str(folder), None)
    save()


# --- a pass ---------------------------------------------------------------------------------------------------------

def queue_state(rule: dict) -> tuple[str, list[str]]:
    """Whether a capture job runs now, and what the waiting jobs name. Read only; anything unreadable counts as busy."""
    if not rule.get("queue"):
        return "", []
    queue, lines = Path(rule["queue"]), []
    try:
        running = [n for n in os.listdir(queue / "tickets") if n.endswith(".running")]
        for name in os.listdir(queue / "waiting"):
            if name.endswith(".job"):
                text = (queue / "jobs" / name[:-4] / "run.ps1").read_text(encoding="utf-8", errors="replace")
                lines += [line.replace("\\", "/").lower() for line in text.splitlines()]
    except OSError as exc:
        return f"the capture queue cannot be read ({type(exc).__name__})", lines
    return ("a capture job is running" if running else ""), lines


def game_state(rule: dict, lines) -> str:
    """'' only when the game hold is provably watching and not holding."""
    hold = rule.get("gameHold")
    if not hold:
        return ""
    if not any(str(hold["process"]).lower() in line for line in lines):
        return "the game hold is not running, so whether a game is on is unknown"
    try:
        rows = Path(hold["log"]).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "the game hold's log cannot be read"
    words = next((r.split(" ", 1)[1] for r in reversed(rows) if re.match(r"\S+ (started|holding|released)\b", r)), "")
    if words.startswith(("released", "started")):
        return ""
    return "a game is running (" + words[:60] + ")" if words.startswith("holding") else "the game hold's log is unclear"


def total(runs) -> dict:
    return {"folders": len(runs), "files": sum(len(r["frames"]) for r in runs), "bytes": sum(r["bytes"] for r in runs)}


def check_rule(rule: dict) -> None:
    unknown = set(rule) - KEYS
    if unknown:
        raise ValueError("Unknown capture setting: " + ", ".join(sorted(unknown)))
    if any(rule.get(k, "off") not in SWITCH for k in ("convert", "thin")) or rule.get("film", "off") not in ("off", "on"):
        raise ValueError("convert and thin are off, report or on; film is off or on")
    if type(rule.get("laneDepth", 1)) is not int or rule.get("laneDepth", 1) < 1:
        raise ValueError("laneDepth is a whole number from 1")
    if not 0 < float(rule.get("filmMinutes", 10)) <= 120:
        raise ValueError("filmMinutes is a number up to 120")
    if any(not isinstance(rule.get(k, []), list) for k in ("only", "skip")) or not isinstance(rule.get("hold", {}), dict):
        raise ValueError("only and skip are lists of folders; hold is folder and reason")
    for name, default in (("convertIdleHours", 24), ("thinIdleHours", 168)):
        rule_hours(rule, name, default, True)


def measure(runs: list, rule: dict, samples: int, errors: list) -> None:
    """What each step would free. A few frames are really compressed, in memory, to measure the saving."""
    ratios = {}
    if rule.get("convert", "off") != "off":
        for run in sorted((r for r in runs if r["bmp"] and not r["held"]), key=lambda r: -r["bmp"])[:samples]:
            frames = [f for f in run["frames"] if f[1].endswith(".bmp")]
            frame = frames[len(frames) // 2]
            try:
                ratios[run["path"]] = len(encode(*bmp_pixels(read(run["path"] / frame[1])))) / frame[2]
            except ImportError:
                errors.append("Pillow is not installed for this Python, so nothing can be converted")
                break
            except (OSError, ValueError) as exc:
                errors.append(f"{run['path']}: {str(exc)[:150]}")
    usual = sum(ratios.values()) / len(ratios) if ratios else None
    for run in runs:
        ratio = ratios.get(run["path"], usual)
        extra = [] if run["thin"].startswith(("done", "unusual", "short")) else spare(run["frames"])
        run["saves"] = {"convert": int(run["bmp"] * (1 - ratio)) if ratio is not None else 0,
                        "thin": sum(f[2] for f in extra),
                        "thin_after_convert": int(sum(f[2] * (ratio if ratio is not None and f[1].endswith(".bmp") else 1)
                                                      for f in extra))}


def collect(rule: dict, lines, now: float, act: bool, low: bool = False, blind: str = "", state: Path | None = None,
            deadline: float | None = None, samples: int = 12, view=None) -> dict:
    """One root. `act` is false in a preview. `blind` says why the process list is incomplete: then nothing changes."""
    check_rule(rule)
    root = check_root(rule["root"])
    if any(os.path.lexists(long(part / ".git")) for part in (root, *root.parents)):
        raise ValueError("Capture root inside a checkout")
    view = view or scratch.command_lines
    deadline = time.monotonic() + 600 if deadline is None else deadline
    memory = state / "thinning.json" if state else None
    try:
        begun = json.loads(memory.read_text(encoding="utf-8")) if memory else {}
    except (OSError, ValueError):
        begun = {}

    def save():
        if memory:
            memory.parent.mkdir(parents=True, exist_ok=True)
            memory.write_text(json.dumps(begun, indent=1), encoding="utf-8")

    busy, queued = queue_state(rule)
    lines = [*lines, *queued]
    runs, finished = survey(root, rule, deadline)
    steps = {name: {"mode": rule.get(name, "off"), "waiting": "", "files": 0, "freed_bytes": 0, "runs": [],
                    "errors": [], "stopped": "", "groups": {}} for name in ("convert", "thin")}
    result = {"root": str(root), "owner": rule.get("owner", ""), "scanned": finished, "frames": total(runs),
              **steps, "folders": [], "freed_bytes": 0}
    for run in runs:
        run["convert"], run["thin"] = verdicts(run, rule, now, low, lines, root, begun)
    for step in steps.values():
        step["waiting"] = blind or ("" if finished else "the scan reached its time limit, so nothing was changed")
    steps["convert"]["waiting"] = steps["convert"]["waiting"] or busy or game_state(rule, lines)
    measure(runs, rule, samples, steps["convert"]["errors"])
    for name, step in steps.items():
        for run in runs:
            group = step["groups"].setdefault(run[name].split(":", 1)[0],
                                              {"folders": 0, "bytes": 0, "saves": 0, "saves_after_convert": 0})
            group["folders"] += 1
            group["bytes"] += run["bytes"]
            group["saves"] += run["saves"][name]
            group["saves_after_convert"] += run["saves"]["thin_after_convert" if name == "thin" else "convert"]

    for name, step in steps.items():
        if not act or step["mode"] != "on" or step["waiting"]:
            continue
        limit = min(deadline, time.monotonic() + float(rule.get("convertMinutes", 10)) * 60) if name == "convert" else deadline
        # Films take time: the short ones first, so that a few long ones cannot use up every pass.
        filmed = name == "thin" and rule.get("film", "off") == "on"
        for run in sorted((r for r in runs if r[name] == "ready"),
                          key=lambda r: (len(r["frames"]) if filmed else 0, r["newest"])):
            if step["stopped"] or time.monotonic() >= limit:
                step["stopped"] = step["stopped"] or "time limit; it goes on next run"
                break
            try:
                # Look again just before: at the processes, the queue and the folder itself.
                fresh_queue = queue_state(rule)[1]
                fresh = [*view(), *fresh_queue]
                again = read_run(run["path"], listing(run["path"]), os.stat(long(run["path"])).st_mtime)
                if not again or again["frames"] != run["frames"] or kept_above(run["path"]):
                    raise Changed("the folder changed since it was looked at")
                if verdicts({**again, "held": ""}, rule, now, low, fresh, root, begun)[name == "thin"] != "ready":
                    raise Changed("the folder came into use")
                if name == "convert":
                    convert_run(run, lambda: queue_state(rule)[0] or game_state(rule, fresh), limit, step)
                else:
                    if filmed:
                        film_run(run, min(limit, time.monotonic() + float(rule.get("filmMinutes", 10)) * 60))
                        now_there = read_run(run["path"], listing(run["path"]), 0)
                        if now_there["frames"] != run["frames"] or kept_above(run["path"]) or \
                                in_use(root, run["path"], rule, [*view(), *queue_state(rule)[1]]):
                            raise Changed("the folder came into use while its film was made")
                        step["films"] = step.get("films", 0) + 1
                    thin_run(run, begun, save, step)
            except subprocess.TimeoutExpired:
                if time.monotonic() >= limit:
                    step["stopped"] = "time limit; it goes on next run"
                else:
                    step["errors"].append(f"{run['path']}: its film took over {rule.get('filmMinutes', 10):g} minutes; nothing "
                                          "was thinned and it is tried again next run")
            except scratch.Blind as exc:
                step["stopped"] = str(exc)
            except (OSError, ValueError, RuntimeError, ImportError) as exc:
                step["errors"].append(f"{run['path']}: {str(exc)[:200]}")
    result["freed_bytes"] = sum(step["freed_bytes"] for step in steps.values())
    for run in sorted(runs, key=lambda r: -r["bytes"])[:300]:
        numbers = [f[0] for f in run["frames"]]
        result["folders"].append({
            "path": str(run["path"]), "frames": len(numbers), "bytes": run["bytes"], "bmp_bytes": run["bmp"],
            "first": numbers[0] if numbers else None, "last": numbers[-1] if numbers else None,
            "shape": shape(numbers) if numbers else "", "other_files": run["others"],
            "newest": scratch._iso(run["newest"]), "idle_hours": round(max(0, now - run["newest"]) / 3600, 1),
            "convert": run["convert"], "thin": run["thin"], "saves": run["saves"]})
    return result
