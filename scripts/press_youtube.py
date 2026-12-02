"""Authorize the Press Time channel once and resume a single upload per dated edition."""
import argparse
from email.utils import formatdate
import fcntl
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlparse

from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

CHANNEL = "UCP6xmml1bQA9wJsvgCTIFrg"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
CONFIG = Path.home() / ".config/press-time"
TOKEN = CONFIG / "youtube-authorized.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]

def save(path,obj):
    with tempfile.NamedTemporaryFile("w",dir=path.parent,delete=False) as f:
        json.dump(obj,f);f.flush();os.fsync(f.fileno())
    os.replace(f.name,path)

def channel(session):
    res=session.get(API+"/channels",params={"part":"contentDetails","mine":"true"},timeout=30)
    res.raise_for_status()
    return next((c for c in res.json().get("items",[]) if c["id"]==CHANNEL),None)

def authorize(file):
    flow=InstalledAppFlow.from_client_secrets_file(str(file),SCOPES,autogenerate_code_verifier=True)
    port = int(os.environ.get("PRESS_TIME_SIGNIN_PORT", "8765"))
    cred=flow.run_local_server(host="127.0.0.1",port=port,open_browser=False,prompt="select_account consent",
                               access_type="offline",timeout_seconds=3600)
    if not cred.refresh_token or not channel(AuthorizedSession(cred)):
        raise SystemExit("Choose the Press Time Daily channel and grant offline access.")
    CONFIG.mkdir(parents=True,exist_ok=True,mode=0o700)
    save(TOKEN,json.loads(cred.to_json()))
    print("Press Time Daily channel verified. Bossman can now upload.")

def matching_video(session,playlist,details):
    res=session.get(API+"/playlistItems",params={"part":"snippet,contentDetails","playlistId":playlist,"maxResults":50},timeout=30)
    res.raise_for_status()
    day=details["day"]
    from datetime import date
    dt=date.fromisoformat(day)
    dates=(dt.strftime("%b ")+str(dt.day)+dt.strftime(", %Y"),dt.strftime("%B ")+str(dt.day)+dt.strftime(", %Y"),day)
    for row in res.json()["items"]:
        title=row["snippet"]["title"]
        if title==details["title"] or ("world headlines" in title.lower() and any(d in title for d in dates)):
            return row["contentDetails"]["videoId"]

def upload(folder):
    if not TOKEN.is_file():
        print("Awaiting one-time YouTube authorization for @PressTimeDaily.");return False
    lock=(folder/".upload.lock").open("a");fcntl.flock(lock,fcntl.LOCK_EX)
    ledger=folder/"upload.json"
    state=json.loads(ledger.read_text()) if ledger.exists() else {}
    if state.get("verified"):return True
    cred=Credentials.from_authorized_user_file(str(TOKEN),SCOPES)
    cred.refresh(Request());session=AuthorizedSession(cred)
    owner=channel(session)
    if not owner:raise RuntimeError("YouTube authorization belongs to a different channel.")
    details=json.loads((folder/"details.json").read_text())
    file=folder/"show.mp4";size=file.stat().st_size
    if not state.get("video"):
        found=matching_video(session,owner["contentDetails"]["relatedPlaylists"]["uploads"],details)
        if found:
            state={"video":found,"existing":True};save(ledger,state)
    if not state.get("video"):
        body={"snippet":{"title":details["title"],"description":details["description"],"categoryId":"25","tags":["Press Time Daily","World Headlines",details["day"]]},
              "status":{"privacyStatus":"public","selfDeclaredMadeForKids":False,"containsSyntheticMedia":True}}
        if not state.get("session"):
            res=session.post(UPLOAD+"/videos",params={"uploadType":"resumable","part":"snippet,status"},json=body,
                headers={"X-Upload-Content-Length":str(size),"X-Upload-Content-Type":"video/mp4"},timeout=30)
            res.raise_for_status();state={"session":res.headers["Location"]};save(ledger,state)
        url=state["session"]
        if urlparse(url).scheme!="https" or urlparse(url).hostname not in ("www.googleapis.com","youtube.googleapis.com"):
            raise ValueError("Unrecognized Google upload endpoint")
        res=session.put(url,headers={"Content-Range":f"bytes */{size}","Content-Length":"0"},timeout=30,allow_redirects=False)
        with file.open("rb") as source:
            while res.status_code==308:
                offset=int(res.headers["Range"].split("-")[-1])+1 if "Range" in res.headers else 0
                source.seek(offset);chunk=source.read(8*1024*1024)
                if not chunk:raise RuntimeError("Upload accepted bytes but completion is unconfirmed")
                res=session.put(url,data=chunk,headers={"Content-Range":f"bytes {offset}-{offset+len(chunk)-1}/{size}","Content-Type":"video/mp4"},timeout=150,allow_redirects=False)
        if res.status_code in (404,410):raise RuntimeError("Upload session expired. Reconcile the channel before another upload.")
        res.raise_for_status();state={"video":res.json()["id"]};save(ledger,state)
    vid=state["video"]
    if not state.get("existing") and not state.get("thumbnail"):
        with (folder/"thumbnail.jpg").open("rb") as thumb:
            res=session.post(UPLOAD+"/thumbnails/set",params={"videoId":vid,"uploadType":"media"},data=thumb,headers={"Content-Type":"image/jpeg"},timeout=60)
        res.raise_for_status();state["thumbnail"]=True;save(ledger,state)
    res=session.get(API+"/videos",params={"part":"snippet,status","id":vid},timeout=30);res.raise_for_status()
    rows=res.json()["items"]
    if not rows or rows[0]["snippet"]["channelId"]!=CHANNEL:return False
    state["visibility"]=rows[0]["status"]["privacyStatus"]
    state["processing"]=rows[0]["status"]["uploadStatus"]
    state["verified"]=state["visibility"]=="public" and state["processing"]=="processed"
    save(ledger,state)
    print(f"https://youtu.be/{vid} ({state['visibility']}, {state['processing']})")
    return state["verified"]

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--connect",type=Path);g.add_argument("--upload",type=Path)
    a=p.parse_args()
    if a.connect:authorize(a.connect)
    else:raise SystemExit(0 if upload(a.upload) else 3)
