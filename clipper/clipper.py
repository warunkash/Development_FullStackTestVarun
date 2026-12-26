"""Turn a long video into ranked, captioned vertical clips.

    python clipper.py VIDEO_FILE_OR_URL [-o clips] [-n 5]
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

import anthropic
from pydantic import BaseModel

MODEL = "claude-opus-5-6"


class Word(NamedTuple):
    start: float
    end: float
    text: str


class Pick(BaseModel):
    first_line: int
    last_line: int
    score: int
    title: str
    reason: str


class Picks(BaseModel):
    clips: list[Pick]


def download(url, folder):
    from yt_dlp import YoutubeDL

    options = {"outtmpl": str(Path(folder) / "source.%(ext)s"), "merge_output_format": "mp4",
               "noplaylist": True}
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        return Path(info["requested_downloads"][0]["filepath"])


def transcribe(source, model_size):
    from faster_whisper import WhisperModel

    model = WhisperModel(model_size, compute_type="int8")
    segments, _ = model.transcribe(str(source), word_timestamps=True, vad_filter=True)
    return [Word(w.start, w.end, w.word.strip()) for s in segments for w in s.words]


def sentences(words, max_pause=1.0):
    """Group words into lines that are safe places to start or end a clip."""
    lines, line = [], []
    for word in words:
        if line and word.start - line[-1].end > max_pause:
            lines.append(line)
            line = []
        line.append(word)
        if word.text.endswith((".", "?", "!")):
            lines.append(line)
            line = []
    if line:
        lines.append(line)
    return lines


def ask_claude(lines, min_len, max_len, limit):
    transcript = "\n".join(
        f"{i} [{line[0].start:.1f}-{line[-1].end:.1f}] {' '.join(w.text for w in line)}"
        for i, line in enumerate(lines)
    )
    prompt = (
        f"Below is a video transcript, one numbered line per sentence, with times in seconds.\n"
        f"Choose up to {limit} passages that would work best as standalone short videos. "
        f"Each must run {min_len}-{max_len} seconds, open with a hook, make sense without the "
        f"rest of the video and end on a complete thought. They must not overlap.\n"
        f"For each give first_line, last_line, a short title, a score from 0 to 100 for how "
        f"likely people are to watch it through, and a one-sentence reason.\n\n{transcript}"
    )
    client = anthropic.Anthropic()
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,
        output_config={"effort": "medium"},
        output_format=Picks,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        response = stream.get_final_message()
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"Claude returned no usable answer: {response.stop_reason}")
    return response.parsed_output.clips


def select(lines, picks, min_len, max_len, limit):
    """Keep the best-scoring picks that are in range, the right length and apart."""
    chosen = []
    for pick in sorted(picks, key=lambda p: p.score, reverse=True):
        if not 0 <= pick.first_line <= pick.last_line < len(lines):
            continue
        words = [w for line in lines[pick.first_line:pick.last_line + 1] for w in line]
        start, end = words[0].start, words[-1].end
        if not min_len <= end - start <= max_len:
            continue
        if any(start < c["end"] and end > c["start"] for c in chosen):
            continue
        chosen.append({"title": pick.title, "score": pick.score, "reason": pick.reason,
                       "start": start, "end": end, "words": words})
        if len(chosen) == limit:
            break
    return chosen


ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,80,&H00FFFFFF,&H00000000,-1,1,5,0,2,60,60,420,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _timestamp(seconds):
    cs = round(max(seconds, 0) * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def captions(words, clip_start, per_caption=4):
    events = []
    for i in range(0, len(words), per_caption):
        group = words[i:i + per_caption]
        # Braces and backslashes are ASS formatting commands.
        text = " ".join(w.text for w in group).translate(str.maketrans("", "", "{}\\"))
        events.append(
            f"Dialogue: 0,{_timestamp(group[0].start - clip_start)},"
            f"{_timestamp(group[-1].end - clip_start)},Default,,0,0,0,,{text}"
        )
    return ASS_HEADER + "\n".join(events) + "\n"


def render(source, out, start, end, words, captions_on=True):
    """Cut [start, end], centre-crop to 9:16 and, unless switched off, burn in captions."""
    out = Path(out)
    subtitles = out.with_suffix(".ass")
    filters = "crop='min(iw,ih*9/16)':'min(ih,iw*16/9)',scale=1080:1920,setsar=1"
    if captions_on:
        subtitles.write_text(captions(words, start), encoding="utf-8")
        filters += f",ass={subtitles.name}"
    # Run inside the output folder so the filter needs no path escaping.
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(Path(source).resolve()),
         "-t", f"{end - start:.3f}", "-vf", filters, "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", out.name],
        cwd=out.parent, check=True,
    )
    subtitles.unlink(missing_ok=True)


class ClipError(Exception):
    """A problem to show the user as it is."""


def run(source, out, limit=5, min_len=15, max_len=60, whisper="small",
        captions=True, progress=print):
    """Make clips from a file path or URL into the folder `out`."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        if str(source).startswith(("http://", "https://")):
            progress("Downloading...")
            source = download(source, tmp)
        elif not Path(source).is_file():
            raise ClipError(f"No such file: {source}")

        progress("Transcribing...")
        lines = sentences(transcribe(source, whisper))
        if not lines:
            raise ClipError("No speech found, so there is nothing to choose clips from.")

        progress("Choosing clips...")
        picks = ask_claude(lines, min_len, max_len, limit)
        clips = select(lines, picks, min_len, max_len, limit)
        if not clips:
            raise ClipError("No passage fitted the length limits. Try different limits.")

        for number, clip in enumerate(clips, 1):
            progress(f"Rendering clip {number} of {len(clips)}...")
            clip["file"] = f"clip_{number:02}.mp4"
            render(source, out / clip["file"], clip["start"], clip["end"], clip.pop("words"),
                   captions_on=captions)

    (out / "clips.json").write_text(json.dumps(clips, indent=2), encoding="utf-8")
    return clips


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", help="video file or URL")
    parser.add_argument("-o", "--out", default="clips", help="output folder")
    parser.add_argument("-n", "--limit", type=int, default=5, help="maximum number of clips")
    parser.add_argument("--min", type=int, default=15, dest="min_len", help="seconds")
    parser.add_argument("--max", type=int, default=60, dest="max_len", help="seconds")
    parser.add_argument("--whisper", default="small", help="speech-to-text model size")
    parser.add_argument("--no-captions", action="store_false", dest="captions",
                        help="for videos that already have captions")
    args = parser.parse_args(argv)

    try:
        clips = run(args.source, args.out, args.limit, args.min_len, args.max_len, args.whisper,
                   args.captions)
    except ClipError as error:
        sys.exit(str(error))
    for clip in clips:
        print(f"{clip['file']}  score {clip['score']}  {clip['title']}")


if __name__ == "__main__":
    main()
