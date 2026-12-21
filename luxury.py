"""Luxury lifestyle mode for /autoclip: finds flex shots (cars, watches, cash...), money talk and
trading-profit screens. Turned on with the Railway variable LOOK_FOR=luxury."""
import asyncio, base64, json, logging, math, os, re, time, uuid
from pathlib import Path

import requests

import smart, vod
from clipper import CLIP_DIR, _run

log = logging.getLogger("luxury")

VISION_MODEL = os.getenv("GROQ_VISION_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")
MAX_FRAMES = 150                    # pictures looked at per run
MAX_SCAN_SECONDS = 90 * 60          # longer than this: pictures are skipped (use start/end)
FONT = os.getenv("FONT_PATH") or "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

smart.TYPES["luxury"] = (
    "Luxury lifestyle and money content (trader, entrepreneur, flex). Pick three kinds of moments: "
    "(1) FLEX: lines marked [ON SCREEN: ...] showing expensive cars, watches, jewelry, cash, mansions, jets, "
    "yachts or designer clothes. For silent flex footage pick a run of consecutive '(no speech)' lines, "
    "10-25 seconds. (2) MONEY TALK: he says a big amount of money, explains how he made it, his biggest win "
    "or loss, or a broke-to-rich story. (3) PROFIT SCREENS: trading profits, green charts, balances, payouts. "
    "Best of all: money talk while a flex or profit shot is on screen, give those the highest score. "
    "Start on the hook. 15-45 seconds.")
smart.LENGTHS["luxury"] = (10, 45)

PROMPT = (
    "This image is a grid of video frames. Each frame has a yellow number in its corner. For each frame decide:\n"
    "- flex = clearly visible luxury: expensive or racing cars, watches, jewelry, piles of cash, mansions, "
    "yachts, private jets, designer clothes, luxury travel\n"
    "- profit = a trading screen showing profit or gains, green charts, an account balance, a payout screenshot\n"
    "- otherwise ignore the frame. Only mark what is clearly visible; ordinary things don't count.\n"
    'Answer as JSON listing only flex/profit frames: {"frames": [{"n": 3, "type": "flex", "what": "red Ferrari"}]}. '
    'If none, answer {"frames": []}.')


def _vision(jpg: Path):
    b64 = base64.b64encode(jpg.read_bytes()).decode()
    body = {"model": VISION_MODEL, "temperature": 0, "max_completion_tokens": 700,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}]}
    for _ in range(6):
        r = requests.post(f"{smart.GROQ_URL}/chat/completions", json=body,
                          headers={"Authorization": f"Bearer {smart._key()}"}, timeout=120)
        if r.status_code == 429:
            wait = float(r.headers.get("retry-after") or 15)
            if wait > 120:
                raise RuntimeError("Groq's picture limit is used up for now")
            time.sleep(min(wait, 70) + 1)
            continue
        if r.status_code == 400 and "response_format" in body and "json" in r.text.lower():
            body.pop("response_format")
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"{r.status_code}: {r.text[:120]}")
        text = r.json()["choices"][0]["message"].get("content") or ""
        m = re.search(r"\{.*\}", text, re.S)
        try:
            return json.loads(m.group(0) if m else text)
        except Exception:
            continue
    raise RuntimeError("the picture AI kept failing")


async def _download_video(url, cid, s0, e0, ranged):
    sect = ["--download-sections", f"*{s0:.0f}-{e0:.0f}"] if ranged else []
    rc, _, err = await _run("yt-dlp", *vod.cookie_args(), "--no-playlist", "--no-warnings", "-N", "4",
                            "-f", "bv*[height<=360]/bv*[height<=480]/worst", *sect,
                            "-o", str(CLIP_DIR / f"vis_{cid}.%(ext)s"), "--", url)
    files = [f for f in CLIP_DIR.glob(f"vis_{cid}.*") if not f.name.endswith((".part", ".ytdl"))]
    if rc or not files:
        raise RuntimeError("picture download failed: " + vod._reason(err)[-120:])
    return files[0]


async def _make_sheets(video, cid, span):
    """One small picture every few seconds, 9 per sheet, each numbered."""
    step = max(4, math.ceil(span / MAX_FRAMES))
    vf = (f"fps=1/{step},scale=320:180:force_original_aspect_ratio=decrease,"
          f"pad=320:180:(ow-iw)/2:(oh-ih)/2,"
          f"drawtext=fontfile={FONT}:text='%{{eif\\:n+1\\:d}}':x=6:y=4:fontsize=30:fontcolor=yellow:"
          f"borderw=3:bordercolor=black,tile=3x3")
    rc, _, err = await _run("ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(video),
                            "-vf", vf, "-q:v", "6", str(CLIP_DIR / f"vissheet_{cid}_%03d.jpg"))
    sheets = sorted(CLIP_DIR.glob(f"vissheet_{cid}_*.jpg"))
    if rc or not sheets:
        raise RuntimeError("couldn't make the picture sheets: " + err[-120:])
    return step, sheets


async def visual_scan(url, s0, e0, status, ranged):
    """Returns (flags, step, note). flags = [(seconds, 'flex: red Ferrari')]."""
    span = e0 - s0
    if span > MAX_SCAN_SECONDS:
        return [], 0, "pictures skipped: this part is over 90 minutes, use start and end"
    cid = uuid.uuid4().hex[:8]
    try:
        await status("🖼️ Downloading a small copy to look at the pictures…")
        video = await _download_video(url, cid, s0, e0, ranged)
        step, sheets = await _make_sheets(video, cid, span)
        flags = []
        for k, sheet in enumerate(sheets, 1):
            await status(f"👀 Looking for flashy shots ({k}/{len(sheets)})…")
            try:
                data = await asyncio.to_thread(_vision, sheet)
            except Exception:
                if flags:
                    break          # keep what we found
                raise
            for f in data.get("frames") or []:
                try:
                    n, typ = int(f["n"]), str(f.get("type", "")).lower()
                except (KeyError, TypeError, ValueError):
                    continue
                if typ in ("flex", "profit") and 1 <= n <= 9 * len(sheets):
                    label = "trading profit" if typ == "profit" else "flex"
                    flags.append((s0 + (n - 1) * step, f"{label}: {str(f.get('what', ''))[:40]}".strip(": ")))
        return sorted(set(flags)), step, ""
    except Exception as e:
        log.warning("picture scan failed: %s", e)
        return [], 0, f"picture scan unavailable ({str(e)[:80]})"
    finally:
        for f in CLIP_DIR.glob(f"vis_{cid}*"):
            f.unlink(missing_ok=True)
        for f in CLIP_DIR.glob(f"vissheet_{cid}*"):
            f.unlink(missing_ok=True)


def merge_visual(segs, flags, step):
    """Adds what is on screen to the transcript, and adds silent flex footage as extra lines."""
    if not flags:
        return segs
    out = []
    for s, e, t in segs:
        tags = list(dict.fromkeys(w for ts, w in flags if ts < e and ts + step > s))
        out.append((s, e, t + (f" [ON SCREEN: {'; '.join(tags)}]" if tags else "")))
    for ts, w in flags:
        if not any(s < ts + step and ts < e for s, e, _ in segs):
            out.append((ts, ts + step, f"(no speech) [ON SCREEN: {w}]"))
    return sorted(out)


async def find_clips(url, count, status, start=None, end=None):
    smart._key()
    await status("🔎 Checking the video…")
    meta = await vod.info(url)
    if meta.get("is_live"):
        raise smart.SmartError("That's still live. Wait until the stream has ended, then send the link.")
    dur = float(meta.get("duration") or 0)
    if not dur or dur > smart.MAX_VIDEO:
        raise smart.SmartError("I can't read this video's length, or it's longer than 48 hours.")
    s0 = max(0.0, start or 0.0)
    e0 = min(dur, end) if end else dur
    if e0 - s0 < 60:
        raise smart.SmartError("That part is shorter than a minute. Check the start and end times.")
    if e0 - s0 > smart.MAX_RANGE + 60:
        raise smart.SmartError("That's over 4 hours. Use start and end to do it in parts.")
    ads = [a for a in await asyncio.to_thread(smart.sponsor_segments, meta.get("id") or vod.video_id(url))
           if a[1] > s0 and a[0] < e0]
    ranged = s0 > 0 or e0 < dur
    try:
        segs, source = await smart.get_transcript(url, s0, e0, status, count, ranged)
    except smart.SmartError as e:
        log.warning("no transcript: %s", e)
        segs, source = [], "no speech found"
    flags, step, note = await visual_scan(url, s0, e0, status, ranged)
    segs = merge_visual(segs, flags, step)
    source = f"{source} + picture scan" if flags else (f"{source}; {note}" if note else source)
    if not segs:
        raise smart.SmartError("I couldn't hear anything or spot anything flashy in this video.")
    await status("✂️ Finding the flashiest and richest moments…")
    cands = await asyncio.to_thread(smart.pick, meta, "luxury", segs, ads, count, None)
    clips = smart.clean(segs, cands, ads, "luxury", None)[:count]
    if not clips:
        raise smart.SmartError("I couldn't find any flashy or money moments strong enough to clip.")
    clips.sort(key=lambda c: c["start"])
    await status(f"✍️ Writing titles and captions for {len(clips)} clips…")
    await asyncio.to_thread(smart.write_captions, meta, "luxury", clips)
    return "luxury", source, clips


# Plug in: /autoclip uses this mode when LOOK_FOR=luxury (or when a look_for option is passed).
_orig_find_clips = smart.find_clips


async def _find_clips(url, count, status, start=None, end=None, look_for=None):
    mode = (look_for or os.getenv("LOOK_FOR") or "").lower().strip()
    if mode.startswith("lux"):
        return await find_clips(url, count, status, start, end)
    return await _orig_find_clips(url, count, status, start, end)


smart.find_clips = _find_clips
