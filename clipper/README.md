# clipper

Turns a long video into ranked, captioned 9:16 clips.

Whisper transcribes the speech on your machine, Claude picks the passages, and ffmpeg cuts them.

## Setup

Needs Python 3.10+ and [ffmpeg](https://ffmpeg.org/download.html) built with libass.
For YouTube links, also install [Deno](https://docs.deno.com/runtime/getting_started/installation/).

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart

## Use

    python clipper.py talk.mp4
    python clipper.py "https://..." -n 8 --min 20 --max 90
    python clipper.py captioned.mp4 --no-captions

Clips and `clips.json` (title, score, reason, times) go to `clips/`. A new run overwrites them.

The first run downloads the Whisper model. Only the transcript text is sent to Claude.
Claude calls are billed to your account. Download only videos you have the right to use.

## Web page

    python web.py

Open http://127.0.0.1:8000, choose a video or paste a link, and press "Make clips". `-o` and `-p` set the output
folder and port. It listens only on your own machine and has no login, so don't expose it to a
network. Each upload gets its own folder in `clips/`; the uploaded copy is deleted afterwards.
The job list is lost when you stop the server, but the clips stay on disk.

## Limits

- Captions are drawn over any the video already has. Switch ours off with `--no-captions`, or
  untick "Add captions" on the web page.
- YouTube may refuse a download with "Sign in to confirm you're not a bot". If it does, and you
  have the right to use the video, get the file another way and use that.
- The crop is a fixed centre crop. It does not follow faces.
- Clips are chosen from the transcript alone, so purely visual moments are missed.
- Videos without speech produce nothing.

## Test

    python -m pytest
