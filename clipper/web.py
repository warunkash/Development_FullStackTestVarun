"""Upload page for clipper, for use on your own machine.

    python web.py          then open http://127.0.0.1:8000
"""
import argparse
import json
import re
import shutil
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import clipper

PAGE = Path(__file__).with_name("index.html")


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, kind="application/json", headers={}):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        # Refuses other websites that point their own domain name at this machine.
        return urlsplit("//" + self.headers.get("Host", "")).hostname in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self.local():
            return self.reply(403, {"error": "forbidden"})
        parts = urlsplit(self.path).path.split("/")[1:]
        jobs = self.server.jobs
        if parts == [""]:
            return self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if len(parts) == 2 and parts[0] == "jobs" and parts[1] in jobs:
            return self.reply(200, jobs[parts[1]])
        if len(parts) == 3 and parts[0] == "files" and parts[1] in jobs:
            # Only names the job itself produced, so no path can escape the folder.
            if parts[2] in [clip["file"] for clip in jobs[parts[1]]["clips"]]:
                return self.send_clip(self.server.folder / parts[1] / parts[2])
        self.reply(404, {"error": "not found"})

    def send_clip(self, path):
        """Send a clip, or the byte range a video player asks for when seeking."""
        size = path.stat().st_size
        first, last, status, headers = 0, size - 1, 200, {"Accept-Ranges": "bytes"}
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if match and int(match[1]) < size:
            first = int(match[1])
            last = min(int(match[2] or last), last)
            status = 206
            headers["Content-Range"] = f"bytes {first}-{last}/{size}"
        with path.open("rb") as file:
            file.seek(first)
            self.reply(status, file.read(last - first + 1), "video/mp4", headers)

    def do_POST(self):
        url = urlsplit(self.path)
        # Another website cannot set a custom header without permission we never give.
        if not self.local() or self.headers.get("X-Clipper") != "1":
            return self.reply(403, {"error": "forbidden"})
        if url.path != "/jobs":
            return self.reply(404, {"error": "not found"})
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        try:
            limit = int(query.get("limit", 5))
            min_len = int(query.get("min", 15))
            max_len = int(query.get("max", 60))
            remaining = int(self.headers.get("Content-Length", 0))
        except (ValueError, TypeError):
            return self.reply(400, {"error": "Settings must be whole numbers."})
        if not (1 <= limit <= 20 and 1 <= min_len < max_len):
            return self.reply(400, {"error": "Check the clip count and lengths."})
        captions = query.get("captions") != "0"
        link = query.get("url")
        if link and urlsplit(link).scheme not in ("http", "https"):
            return self.reply(400, {"error": "The link must start with http:// or https://"})
        if not link and remaining <= 0:
            return self.reply(400, {"error": "Choose a video file or paste a link."})

        job_id = uuid.uuid4().hex
        folder = self.server.folder / job_id
        folder.mkdir(parents=True)
        source = link or self.save_upload(folder, query.get("name", ""), remaining)
        if not source:
            return

        job = {"id": job_id, "status": "queued", "message": "Waiting...", "clips": []}
        self.server.jobs[job_id] = job
        threading.Thread(target=work, args=(self.server, job, source, folder, limit, min_len, max_len, captions),
                         daemon=True).start()
        self.reply(202, {"id": job_id})

    def save_upload(self, folder, name, remaining):
        suffix = re.sub(r"[^.a-zA-Z0-9]", "", Path(name).suffix)[:10]
        source = folder / f"source{suffix}"
        with source.open("wb") as file:
            while remaining:
                chunk = self.rfile.read(min(remaining, 1 << 20))
                if not chunk:  # the browser gave up
                    shutil.rmtree(folder)
                    return None
                file.write(chunk)
                remaining -= len(chunk)
        return source

    def log_message(self, *args):
        pass


def work(server, job, source, folder, limit, min_len, max_len, captions):
    def progress(message):
        job.update(status="running", message=message)

    with server.busy:  # one video at a time
        try:
            clips = clipper.run(source, folder, limit=limit, min_len=min_len,
                                max_len=max_len, captions=captions, progress=progress)
            job.update(clips=clips, message="Done", status="done")
        except Exception as error:  # shown on the page, whatever went wrong
            message = re.sub(r"\x1b\[[0-9;]*m", "", str(error))  # terminal colour codes
            job.update(message=message, status="failed")
        finally:
            if isinstance(source, Path):  # an upload, not a link
                source.unlink(missing_ok=True)


def make_server(folder, port=8000):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.folder = Path(folder)
    server.jobs = {}
    server.busy = threading.Lock()
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-o", "--out", default="clips", help="output folder")
    parser.add_argument("-p", "--port", type=int, default=8000)
    args = parser.parse_args()
    server = make_server(args.out, args.port)
    print(f"Open http://127.0.0.1:{server.server_port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
