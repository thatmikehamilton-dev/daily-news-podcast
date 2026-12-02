"""Build the daily briefing from clean RSS text and individually decoded voice takes."""
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from itertools import zip_longest
from html import unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request
import wave
import xml.etree.ElementTree as ET

GOOGLE_NEWS = "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en"
PUBLISHERS = {
    "NBC News": "https://feeds.nbcnews.com/nbcnews/public/news",
    "NPR": "https://feeds.npr.org/1001/rss.xml",
    "The New York Times": "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
    "The Guardian": "https://www.theguardian.com/world/rss",
    "BBC News": "https://feeds.bbci.co.uk/news/rss.xml",
}
PAUSE_SECONDS = 0.9
RATE = 24000


class FeedText(HTMLParser):
    """Keep prose and link labels separate. Google News descriptions are link lists."""
    def __init__(self, value):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self.links = []
        self.parts = []
        self.anchor = None
        self.has_list = False
        self.feed(value)
        self.close()
        self.end_block()

    def end_block(self):
        line = " ".join("".join(self.parts).split())
        if line:
            self.blocks.append(line)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"ol", "ul", "li"}:
            self.has_list = True
        if tag in {"p", "br", "li", "div"}:
            self.end_block()
        if tag == "a":
            self.anchor = []

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            self.links.append(" ".join("".join(self.anchor).split()))
            self.anchor = None
        if tag in {"p", "li", "div"}:
            self.end_block()

    def handle_data(self, data):
        self.parts.append(data)
        if self.anchor is not None:
            self.anchor.append(data)


def parse_text(value):
    # Some publishers escape the same entity more than once inside RSS XML.
    for _ in range(4):
        decoded = unescape(value)
        if decoded == value:
            break
        value = decoded
    return FeedText(value)


def usable(text):
    return bool(text) and not re.search(
        r"\.\.\.|…|&(?:#\w+|[a-z]{2,12});|\b(?:read more|continue reading)\s*[.!]?$",
        text, re.I)


def sentence(text):
    return text if re.search(r"[.!?][’”\x22']?$", text) else text + "."


def normalize(title):
    return " ".join(re.findall(r"[^\W_]+", title.casefold()))


def rss_items(url):
    req = urllib.request.Request(url, headers={"User-Agent": "DailyNewsBriefing/1.0"})
    with urllib.request.urlopen(req, timeout=18) as response:
        return ET.fromstring(response.read()).findall(".//item")


def summary_of(description):
    if description.has_list:
        return ""
    for block in description.blocks:
        if (usable(block) and sentence(block) == block and 8 <= len(block.split()) <= 85
                and block not in description.links):
            return sentence(block)
    return ""


def publisher_summaries(entry):
    outlet, url = entry
    try:
        rows = rss_items(url)
    except (OSError, ET.ParseError, TimeoutError) as error:
        print(f"Could not load supplemental feed for {outlet}: {type(error).__name__}")
        return {}
    result = {}
    for row in rows:
        title = " ".join(parse_text(row.findtext("title") or "").blocks)
        detail = summary_of(parse_text(row.findtext("description") or ""))
        if usable(title) and detail and normalize(title) != normalize(detail):
            result[normalize(title)] = (outlet, title, detail)
    return result


def fetch_live_rss_script():
    try:
        rows = rss_items(GOOGLE_NEWS)
    except (OSError, ET.ParseError) as error:
        print(f"Google News index unavailable: {type(error).__name__}. Using publisher feeds.")
        rows = []
    with ThreadPoolExecutor(max_workers=len(PUBLISHERS)) as pool:
        feeds = list(pool.map(publisher_summaries, PUBLISHERS.items()))
    summaries = {key: story for feed in feeds for key, story in feed.items()}
    selected = []
    used = set()

    def select(story):
        outlet, title, detail = story
        # Keep a related headline from a second outlet from repeating the same item.
        words = {w for w in normalize(title).split() if len(w) > 3}
        if not words or any(len(words & previous) / len(words | previous) >= 0.5 for previous in used):
            return
        used.add(frozenset(words))
        title = re.sub(r"\b(?:live updates?|live coverage)\s*:\s*", "", title, flags=re.I)
        if title and not normalize(detail).startswith(normalize(title)):
            body = sentence(title) + " " + detail
        else:
            body = detail
        selected.append(f"Story number {len(selected)+1}. From {outlet}. {body}")

    # Google ranks the topics. Its related links are lookup keys only, never narration.
    for row in rows[:12]:
        title = " ".join(parse_text(row.findtext("title") or "").blocks)
        source = row.findtext("source") or ""
        title = title.removesuffix(" - " + source) if source else title.rsplit(" - ", 1)[0]
        links = parse_text(row.findtext("description") or "").links
        match = next((summaries[normalize(label)] for label in [title, *links]
                      if normalize(label) in summaries), None)
        if match:
            select(match)
        if len(selected) == 6:
            break

    # Fill any remaining slots with complete briefs from the publishers' news feeds.
    for group in zip_longest(*(feed.values() for feed in feeds)):
        for story in group:
            if len(selected) == 6:
                break
            if story:
                select(story)
        if len(selected) == 6:
            break
    if not selected:
        raise RuntimeError("No complete news briefs available to narrate.")
    date = datetime.now(timezone.utc).strftime("%B %d, %Y")
    return [f"Welcome to the Daily News Briefing for {date}.", *selected,
            "That concludes the Daily News Briefing. Thanks for listening."]


def narration_text(text):
    # Keep the printed designation in the script and captions. Spell it out only for speech.
    return re.sub(r"\bAR\s*[-‐‑‒–—−]?\s*15(?=s?\b)", "A R fifteen", text, flags=re.I)


def synthesize(text, key):
    data = {"input": {"text": narration_text(text)}, "voice": {"languageCode": "en-US", "name": "en-US-Journey-F"},
            "audioConfig": {"audioEncoding": "MP3"}}
    req = urllib.request.Request("https://texttospeech.googleapis.com/v1/text:synthesize",
                                 data=json.dumps(data).encode(),
                                 headers={"Content-Type": "application/json", "X-Goog-Api-Key": key})
    with urllib.request.urlopen(req, timeout=90) as response:
        return base64.b64decode(json.load(response)["audioContent"], validate=True)


def ffmpeg(*args, capture=False):
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror",
                           "-y", *args], check=True, stdout=subprocess.PIPE if capture else None)


def theme_file(name):
    for folder in ["assets", "scripts"]:
        path = Path(folder, name + ".mp3")
        if path.is_file():
            return path
    raise FileNotFoundError(f"Missing show {name} music")


def build_episode(parts, key):
    intro, outro = theme_file("intro"), theme_file("outro")
    public = Path("public")
    public.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=public) as folder:
        tmp = Path(folder)
        voice_file = tmp / "voice.wav"
        with wave.open(str(voice_file), "wb") as voice:
            voice.setparams((1, 2, RATE, 0, "NONE", "uncompressed"))
            for index, paragraph in enumerate(parts):
                if not usable(paragraph):
                    raise ValueError(f"Unresolved markup or truncated text in section {index+1}")
                take = tmp / "take.mp3"
                take.write_bytes(synthesize(paragraph, key))
                pcm = ffmpeg("-i", take, "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1", capture=True).stdout
                if not pcm:
                    raise ValueError(f"Empty speech in section {index+1}")
                if index:
                    voice.writeframes(bytes(2 * round(RATE * PAUSE_SECONDS)))
                print(f"Section {index+1} starts at voice time {voice.getnframes()/RATE:.2f}s", flush=True)
                voice.writeframes(pcm)
        norm = "loudnorm=I=-17:TP=-2:LRA=9,aresample=48000,aformat=channel_layouts=stereo"
        mix = (f"[0:a]{norm}[open];[1:a]aformat=channel_layouts=stereo,{norm}[voice];"
               f"[2:a]{norm}[close];[open][voice][close]concat=n=3:v=0:a=1[out]")
        target = tmp / "episode.mp3"
        ffmpeg("-i", intro, "-i", voice_file, "-i", outro,
               "-filter_complex", mix, "-map", "[out]", "-ar", "48000", "-b:a", "160k", target)
        ffmpeg("-i", target, "-f", "null", "-")
        (tmp / "narration.txt").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
        (tmp / "narration.txt").replace(public / "narration.txt")
        target.replace(public / "podcast.mp3")


if __name__ == "__main__":
    build_episode(fetch_live_rss_script(), os.environ["GCP_TTS_API_KEY"])
