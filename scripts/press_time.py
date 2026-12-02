"""Render the Press Time Daily format using the show's reference recordings on Bossman."""
import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
import re
import subprocess
import tempfile
import wave
from zoneinfo import ZoneInfo

import numpy as np
import sherpa_onnx

from scripts.generate_audio import fetch_live_rss_script, narration_text, publisher_summaries, usable

ROOT = Path.home() / ".local/share/press-time"
ASSETS = ROOT / "press-time-assets"
RATE = 44100
NEWSROOM_GAIN_DB = -2.0


def create_presenter():
    model = ROOT / "sherpa-onnx-pocket-tts-int8-2026-01-26"
    files = dict(lm_flow="lm_flow.int8.onnx", lm_main="lm_main.int8.onnx", encoder="encoder.onnx",
                 decoder="decoder.int8.onnx", text_conditioner="text_conditioner.onnx",
                 vocab_json="vocab.json", token_scores_json="token_scores.json")
    pocket = sherpa_onnx.OfflineTtsPocketModelConfig(**{key: str(model / file) for key, file in files.items()})
    config = sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(
        num_threads=3, provider="cpu", pocket=pocket))
    with wave.open(str(ASSETS / "presenter.wav")) as wav:
        options = sherpa_onnx.GenerationConfig()
        options.reference_sample_rate = wav.getframerate()
        options.reference_audio = np.frombuffer(wav.readframes(wav.getnframes()), "<i2").astype("float32") / 32768

    options.num_steps = 5
    return sherpa_onnx.OfflineTts(config), options


def spoken_date():
    day = datetime.now(ZoneInfo("America/Chicago"))
    return f"{day:%A, %B} {day.day}"


def live_edition():
    lines = fetch_live_rss_script()[1:-1]
    stories = [re.sub(r"^Story number \d+\. ", "", s) for s in lines]
    headlines = [re.split(r"(?<=[.!?])\s+(?=[A-Z])", s.split(". ", 1)[-1], maxsplit=1)[0] for s in stories[:2]]
    extras = publisher_summaries(("BBC Sport", "https://feeds.bbci.co.uk/sport/rss.xml"))
    excluded = re.compile(r"\b(death|dead|killed|dies|abuse|assault|guilty|investigation|hospital|cancer|racis\w+|drugs|doping|suspended|suspension|war|injur\w+)\b", re.I)
    extras = [s[2] for s in extras.values() if not excluded.search(s[1] + " " + s[2])][:2]
    if not extras:
        # A neutral break remains truthful if there is no suitable lighter item.
        if len(stories) < 2:
            raise RuntimeError("Too few complete stories for a two-part bulletin")
        extras = [stories.pop()]
    return dict(tease=" ".join(headlines), date=spoken_date(), iso_date=datetime.now(ZoneInfo("America/Chicago")).date().isoformat(), stories=stories,
                after=extras, light=all(not s.startswith("From ") for s in extras))


def ffmpeg(*args, data=None):
    return subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-xerror", "-y", *args],
                          input=data, stdout=subprocess.PIPE, check=True).stdout


def render(edition, output, cache):
    engine, options = create_presenter()
    bed_data = ffmpeg("-i", str(ASSETS / "newsroom.flac"), "-f", "f32le", "-ar", str(RATE), "-ac", "2", "-")
    bed = np.frombuffer(bed_data, "<f4").reshape(-1, 2) * np.float32(10 ** (NEWSROOM_GAIN_DB / 20))
    cursor = 0
    markers = []

    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        tmp = Path(temp)
        with (tmp / "program.pcm").open("wb") as stream:
            def mark(kind, text, index=0, offset_frames=0):
                markers.append(dict(at=(stream.tell() // 8 + offset_frames) / RATE, kind=kind, text=text, index=index))

            def sound(name):
                data = ffmpeg("-i", str(ASSETS / (name + ".flac")), "-ar", str(RATE), "-ac", "2", "-f", "f32le", "-")
                stream.write(data)

            def read(text, *, first_headline=False):
                nonlocal cursor
                if not usable(text):
                    raise ValueError("Invalid text in narration")
                spoken = narration_text(text)
                key = hashlib.sha256(spoken.encode()).hexdigest()
                f = cache / (key + ".pcm")
                if not f.exists():
                    pieces = []
                    # Short phrases keep the reference-conditioned read clear and avoid model limits.
                    sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z“])', spoken.replace("U.S.", "US").replace("F.A.A.", "FAA"))
                    for sentence in sentences:
                        if not sentence.strip():
                            continue
                        audio = engine.generate(sentence, options)
                        samples = np.asarray(audio.samples, dtype="<f4")
                        if len(samples) < audio.sample_rate * .15:
                            raise ValueError("Empty presenter take")
                        raw = ffmpeg("-f", "f32le", "-ar", str(audio.sample_rate), "-ac", "1", "-i", "-",
                                     "-af", "highpass=f=55", "-ar", str(RATE), "-ac", "1", "-f", "f32le", "-", data=samples.tobytes())
                        pieces.append(np.frombuffer(raw, "<f4"))
                        pieces.append(np.zeros(int(.15 * RATE), dtype="<f4"))
                    mono = np.concatenate(pieces)
                    # Calibrate the foreground against the reference presenter's active speech.
                    blocks = mono[:len(mono)//882*882].reshape(-1,882)
                    rms = np.sqrt(np.mean(blocks**2, axis=1))
                    gain = .102 / max(float(np.percentile(rms,75)), .001)
                    mono *= min(gain, .9 / max(float(np.abs(mono).max()), .001))
                    staged = f.with_suffix(".tmp")
                    mono.tofile(staged)
                    staged.replace(f)
                mono = np.fromfile(f, dtype="<f4")
                if first_headline:
                    # Use the dry presenter track so the station ID and room noise cannot trigger the cut.
                    window = RATE // 100
                    frames = mono[:len(mono) // window * window].reshape(-1, window)
                    active = np.flatnonzero(np.mean(frames ** 2, axis=1) > 0.005 ** 2)
                    if not active.size:
                        raise ValueError("The opening headline contains no audible speech")
                    mark("open", "Today's headlines", offset_frames=int(active[0]) * window)
                indices = (np.arange(len(mono)) + cursor) % len(bed)
                stream.write((np.clip(mono[:,None] + bed[indices], -.99, .99)).astype("<f4").tobytes())
                cursor = (cursor + len(mono)) % len(bed)
                print("Recorded:", text[:60], flush=True)

            mark("station-id", "Today's headlines")
            sound("station-open")
            read(edition["tease"], first_headline=True)
            sound("tease-sting")
            sound("good-morning")
            read("It's " + edition["date"] + ".")
            sound("show-introduction")
            sound("lead-sting")
            for index, story in enumerate(edition["stories"]):
                mark("story", story, index)
                read(story)
                pause = int(.38 * RATE)
                stream.write(bed[(np.arange(pause)+cursor)%len(bed)].tobytes())
                cursor = (cursor + pause) % len(bed)
            mark("break", "Coming up")
            if edition["light"]:
                sound("break-toss")
            else:
                read("Stay with us. More in a moment.")
            sound("break")
            mark("lighter", "Welcome back")
            sound("welcome-back")
            for index, story in enumerate(edition["after"], len(edition["stories"])):
                mark("after", story, index)
                read(story)
            mark("close", "Sign-off")
            sound("thanks")
            sound("signoff")
            end_time = stream.tell() / (RATE*2*4)
        ffmpeg("-f","f32le","-ar",str(RATE),"-ac","2","-i",str(tmp/"program.pcm"),
               "-c:a","libmp3lame","-b:a","192k","-metadata","title=The World Before Breakfast",
               "-metadata","album=Press Time Daily",str(tmp/"episode.mp3"))
        ffmpeg("-i",str(tmp/"episode.mp3"),"-f","null","-")
        (tmp/"episode.mp3").replace(output)
        output.with_suffix(".edition.json").write_text(json.dumps(dict(edition=edition, markers=markers, duration=end_time)), encoding="utf-8")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--edition", type=Path)
    parser.add_argument("--output", type=Path, default=Path("public/podcast.mp3"))
    parser.add_argument("--takes", type=Path, help="Retain reusable presenter takes for this edition")
    args=parser.parse_args()
    edition=json.loads(args.edition.read_text(encoding="utf-8-sig")) if args.edition else live_edition()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.takes:
        args.takes.mkdir(exist_ok=True, parents=True)
        render(edition, args.output, args.takes)
    else:
        with tempfile.TemporaryDirectory(dir=args.output.parent) as cache:
            render(edition, args.output, Path(cache))
    transcript = ["Press Time Daily dot com.", edition["tease"], "Good morning. It's " + edition["date"] +
                  ", and this is The World Before Breakfast. The stories that matter in under ten minutes. Let's get you caught up.",
                  *edition["stories"], "Stay with us. A few lighter stories to send you off right after this." if edition["light"]
                  else "Stay with us. More in a moment.", "Welcome back.", *edition["after"],
                  "Thanks for starting your day with us. We're back tomorrow morning.",
                  "This has been The World Before Breakfast. For more news, visit PressTimeDaily.com, where we gather the most important news from around the world. And you can check out our other shows, like Versus and World News That Matters. That's PressTimeDaily.com."]
    args.output.with_suffix(".txt").write_text("\n\n".join(transcript)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()
