"""Generate one dated audio/video edition and resume queued uploads without regenerating it."""
import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

from scripts.press_time import live_edition
from scripts.press_youtube import TOKEN, upload, save

ARCHIVE = Path.home()/"podcast-episodes/daily-news"
QUEUE = ARCHIVE/"youtube"

def replace_copy(source,target):
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as temp, source.open("rb") as src:
        shutil.copyfileobj(src,temp)
    os.replace(temp.name,target)

def daily(edition_source=None):
    day=datetime.now(ZoneInfo("America/Chicago")).date().isoformat()
    folder=QUEUE/day
    folder.mkdir(parents=True,exist_ok=True)
    lock=(QUEUE/".production.lock").open("a");fcntl.flock(lock,fcntl.LOCK_EX)
    source=folder/"script.json"
    if not source.is_file():
        e=json.loads(edition_source.read_text(encoding="utf-8-sig")) if edition_source else live_edition()
        if e["iso_date"]!=day:raise ValueError("Edition date does not match production day")
        save(source,e)
    master=folder/"show.mp3"
    if not all(master.with_suffix(ext).is_file() for ext in (".mp3",".txt",".edition.json")):
        subprocess.run([sys.executable,"-m","scripts.press_time","--edition",str(source),"--output",str(master),
                        "--takes",str(folder/"takes")],check=True)
    target=ARCHIVE/(day+".mp3")
    if target.exists() and not (folder/"audio-installed").exists():
        revisions=ARCHIVE/"revisions";revisions.mkdir(exist_ok=True)
        old=revisions/(day+"-previous.mp3")
        if not old.exists():replace_copy(target,old)
    if not (folder/"audio-installed").exists():
        replace_copy(master,target)
        public=Path("public");public.mkdir(exist_ok=True)
        replace_copy(master, public/"podcast.mp3")
        replace_copy(master.with_suffix(".txt"),public/"narration.txt")
        (folder/"audio-installed").touch()
    if not all((folder/name).is_file() for name in ("show.mp4","details.json","thumbnail.jpg","captions.ass")):
        subprocess.run([sys.executable,"-m","scripts.press_video",str(master),str(folder)],check=True)
    print(f"Edition ready in {folder}")

def drain():
    if not TOKEN.is_file():
        print("YouTube queue retained. Authorize @PressTimeDaily on Bossman.");return
    if (QUEUE/"hold-publication").exists():
        print("Editions are queued for review of the new presenter match.");return
    for file in sorted(QUEUE.glob("*/show.mp4")):
        if (file.parent/"hold").is_file():continue
        if not upload(file.parent): print("Awaiting YouTube processing or visibility:",file.parent.name)

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument("--queue-only",action="store_true")
    a=p.parse_args()
    if not a.queue_only:daily()
    drain()
