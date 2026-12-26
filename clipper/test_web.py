import json
import threading
import time
import urllib.error
import urllib.request

import pytest

import clipper
import web


@pytest.fixture
def server(tmp_path):
    httpd = web.make_server(tmp_path, port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def call(url, data=None, headers={}):
    request = urllib.request.Request(url, data=data, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def upload(server, query="name=talk.mp4", headers={"X-Clipper": "1"}, data=b"video-bytes"):
    return call(f"{server}/jobs?{query}", data=data, headers=headers)


def finished(server, job_id):
    for _ in range(100):
        job = json.loads(call(f"{server}/jobs/{job_id}")[1])
        if job["status"] in ("done", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def fake_run(source, out, limit, min_len, max_len, captions, progress):
    fake_run.got = (source.read_bytes(), source.suffix, limit, min_len, max_len)
    progress("Transcribing...")
    (out / "clip_01.mp4").write_bytes(b"0123456789")
    return [{"file": "clip_01.mp4", "title": "T", "score": 9, "reason": "R"}]


def test_page_has_a_file_input(server):
    status, body, _ = call(server + "/")
    assert status == 200 and b'type="file"' in body


def test_upload_runs_the_pipeline_and_serves_the_clip(server, monkeypatch, tmp_path):
    monkeypatch.setattr(clipper, "run", fake_run)

    status, body, _ = upload(server, "name=talk.mp4&limit=3&min=10&max=40")
    job = finished(server, json.loads(body)["id"])

    assert status == 202
    assert job["status"] == "done" and job["clips"][0]["title"] == "T"
    assert fake_run.got == (b"video-bytes", ".mp4", 3, 10, 40)
    assert not list(tmp_path.glob("*/source*")), "upload is deleted afterwards"

    status, body, headers = call(f"{server}/files/{job['id']}/clip_01.mp4")
    assert (status, body) == (200, b"0123456789")
    status, body, headers = call(f"{server}/files/{job['id']}/clip_01.mp4",
                                 headers={"Range": "bytes=2-4"})
    assert (status, body, headers["Content-Range"]) == (206, b"234", "bytes 2-4/10")


def test_a_failure_is_reported_on_the_job(server, monkeypatch):
    def boom(*args, **kwargs):
        raise clipper.ClipError("No speech found")

    monkeypatch.setattr(clipper, "run", boom)
    job = finished(server, json.loads(upload(server)[1])["id"])
    assert (job["status"], job["message"]) == ("failed", "No speech found")


@pytest.mark.parametrize("headers", [{}, {"X-Clipper": "1", "Host": "evil.example"}])
def test_uploads_from_other_websites_are_refused(server, headers):
    assert upload(server, headers=headers)[0] == 403


@pytest.mark.parametrize("query", ["name=a.mp4&limit=0", "name=a.mp4&min=50&max=20",
                                   "name=a.mp4&limit=x"])
def test_bad_settings_are_refused(server, query):
    assert upload(server, query)[0] == 400


@pytest.mark.parametrize("path", ["/files/nope/clip_01.mp4", "/files/../web.py", "/jobs/nope"])
def test_unknown_paths_are_not_found(server, path):
    assert call(server + path)[0] == 404


def test_a_link_runs_the_pipeline_without_an_upload(server, monkeypatch):
    def run(source, out, limit, min_len, max_len, captions, progress):
        run.got = (source, limit)
        return []

    monkeypatch.setattr(clipper, "run", run)

    status, body, _ = upload(server, "url=https%3A%2F%2Fexample.com%2Fv%3Fa%3D1%26b%3D2&limit=2",
                             data=b"")
    job = finished(server, json.loads(body)["id"])

    assert (status, job["status"]) == (202, "done")
    assert run.got == ("https://example.com/v?a=1&b=2", 2)


@pytest.mark.parametrize("link", ["file%3A%2F%2F%2Fetc%2Fpasswd", "%2Fetc%2Fpasswd", "ftp%3A%2F%2Fx"])
def test_only_web_links_are_accepted(server, link):
    assert upload(server, f"url={link}", data=b"")[0] == 400


def test_terminal_colour_codes_are_removed_from_errors(server, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("\x1b[0;31mERROR:\x1b[0m video unavailable")

    monkeypatch.setattr(clipper, "run", boom)
    job = finished(server, json.loads(upload(server, "url=http%3A%2F%2Fx", data=b"")[1])["id"])
    assert job["message"] == "ERROR: video unavailable"


@pytest.mark.parametrize("query, expected", [("", True), ("&captions=1", True), ("&captions=0", False)])
def test_captions_can_be_switched_off(server, monkeypatch, query, expected):
    def run(source, out, limit, min_len, max_len, captions, progress):
        run.got = captions
        return []

    monkeypatch.setattr(clipper, "run", run)
    finished(server, json.loads(upload(server, "name=a.mp4" + query)[1])["id"])

    assert run.got is expected
