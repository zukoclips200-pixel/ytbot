import re, os, random, subprocess, asyncio, tempfile
import discord

def run(c):
    subprocess.run(c, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def make_edit(url, song, out):
    d = tempfile.mkdtemp()
    v = os.path.join(d, "v.mp4")
    run(["yt-dlp", "-f", "best[height<=720]/best", "-o", v, url])
    dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", v]).decode())
    n, cut = 12, 1.3
    step = max((dur - cut - 5) / n, 0.5)
    lst = os.path.join(d, "list.txt")
    with open(lst, "w") as f:
        for i in range(n):
            t = min(5 + i * step + random.uniform(0, max(step - cut, 0.1)), max(dur - cut - 0.1, 0))
            p = os.path.join(d, f"{i}.mp4")
            run(["ffmpeg", "-y", "-ss", str(t), "-t", str(cut), "-i", v, "-an",
                 "-vf", "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,eq=contrast=1.1:saturation=0.85:brightness=-0.03,fps=30",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "27", p])
            f.write(f"file '{p}'\n")
    cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst]
    if song:
        cmd += ["-i", song, "-map", "0:v", "-map", "1:a", "-shortest", "-c:v", "copy", "-c:a", "aac"]
    else:
        cmd += ["-c:v", "copy"]
    run(cmd + [out])

async def handle(message):
    m = re.search(r"https?://\S+", message.content)
    if not m:
        await message.channel.send("Send a video link (and attach a song).")
        return
    song = None
    for a in message.attachments:
        if (a.content_type or "").startswith("audio"):
            song = f"/tmp/{a.filename}"
            await a.save(song)
    await message.channel.send("Working on it, 1-3 minutes...")
    out = f"/tmp/edit_{message.id}.mp4"
    try:
        await asyncio.to_thread(make_edit, m.group(0), song, out)
        await message.channel.send(file=discord.File(out))
    except Exception as e:
        await message.channel.send(f"Something went wrong: {e}")
