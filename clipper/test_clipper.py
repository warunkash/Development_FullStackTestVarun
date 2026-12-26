import json
import subprocess

import pytest

import clipper
from clipper import Pick, Word


def words(*spec):
    return [Word(start, end, text) for start, end, text in spec]


def test_sentences_split_on_punctuation_and_long_pauses():
    got = clipper.sentences(words(
        (0.0, 0.5, "Hello"), (0.5, 1.0, "there."),
        (1.1, 1.5, "No"), (1.5, 1.9, "stop"),
        (4.0, 4.5, "Later"),
    ))
    assert [[w.text for w in s] for s in got] == [["Hello", "there."], ["No", "stop"], ["Later"]]


def pick(first, last, score, title="t"):
    return Pick(first_line=first, last_line=last, score=score, title=title, reason="r")


def ten_second_lines(n):
    return [words((i * 10.0, i * 10.0 + 9.0, f"s{i}.")) for i in range(n)]


def test_select_ranks_by_score_and_applies_limit():
    lines = ten_second_lines(6)
    got = clipper.select(lines, [pick(0, 1, 50), pick(2, 3, 90), pick(4, 5, 70)], 15, 60, 2)
    assert [(c["start"], c["end"], c["score"]) for c in got] == [(20.0, 39.0, 90), (40.0, 59.0, 70)]


def test_select_drops_bad_ranges_wrong_lengths_and_overlaps():
    lines = ten_second_lines(10)
    picks = [
        pick(3, 2, 99),    # reversed
        pick(-1, 1, 99),   # below range
        pick(8, 10, 99),   # past the end
        pick(0, 0, 98),    # 9 s, too short
        pick(0, 9, 97),    # 99 s, too long
        pick(1, 3, 90),
        pick(3, 5, 80),    # overlaps the one above
    ]
    got = clipper.select(lines, picks, 15, 60, 10)
    assert [c["score"] for c in got] == [90]


def test_captions_are_relative_to_clip_start_and_grouped():
    ass = clipper.captions(words(
        (10.0, 10.4, "one"), (10.4, 10.8, "two"), (10.8, 11.2, "three"),
        (11.2, 11.6, "four"), (11.6, 12.0, "{five}"),
    ), clip_start=10.0)
    events = [line for line in ass.splitlines() if line.startswith("Dialogue:")]
    assert events[0].startswith("Dialogue: 0,0:00:00.00,0:00:01.60,")
    assert events[0].endswith(",one two three four")
    assert events[1].startswith("Dialogue: 0,0:00:01.60,0:00:02.00,")
    assert events[1].endswith(",five")


@pytest.mark.parametrize("size", ["640x360", "360x640", "400x400"])
def test_render_writes_vertical_clip_of_requested_length(tmp_path, size):
    source = tmp_path / "in put.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=25:duration=6",
         "-f", "lavfi", "-i", "sine=duration=6", "-shortest", str(source)],
        check=True,
    )
    out = tmp_path / "out" / "clip.mp4"
    out.parent.mkdir()

    clipper.render(source, out, 1.0, 4.0, words((1.0, 2.0, "hi")))

    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out)],
        check=True, capture_output=True, text=True,
    ).stdout)
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1080, 1920)
    assert float(probe["format"]["duration"]) == pytest.approx(3.0, abs=0.2)
    assert any(s["codec_type"] == "audio" for s in probe["streams"])


def test_render_without_captions_leaves_the_picture_alone(tmp_path):
    source = tmp_path / "in.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:size=360x640:duration=2",
                    str(source)], check=True)

    def brightest(name, **options):
        out = tmp_path / name
        clipper.render(source, out, 0.0, 2.0, words((0.0, 2.0, "HELLO")), **options)
        report = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(out), "-vf",
             "signalstats,metadata=print:key=lavfi.signalstats.YMAX:file=-", "-f", "null", "-"],
            check=True, capture_output=True, text=True,
        ).stdout
        return max(int(line.split("=")[1]) for line in report.splitlines() if "YMAX=" in line)

    assert brightest("with.mp4") > 200  # white text on black
    assert brightest("without.mp4", captions_on=False) < 40
    assert not list(tmp_path.glob("*.ass"))
