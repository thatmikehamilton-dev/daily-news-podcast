"""Make the chaptered 720p Press Time Daily edition from a finished radio master."""
import argparse
from datetime import date
from difflib import SequenceMatcher
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

import numpy as np
from faster_whisper import WhisperModel
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont
from scripts.press_time import ASSETS, ROOT

W,H = 1280,720
RED = "#df242c"
WHITE = "#f7f6f4"
BG = "#0d1116"
PLACES = {"Washington":(38.9,-77.0),"Ukraine":(49,32),"Spain":(40,-3),"Chicago":(41.88,-87.63),
          "London":(51.5,-.12),"New York":(40.7,-74),"Brussels":(50.85,4.35),"Iowa":(42,-93),
          "Ohio":(40.4,-82.9),"Russia":(56,40),"California":(36.8,-119.4),"Germany":(51,10),
          "France":(46,2),"Iran":(32,53),"Israel":(31.4,35),"China":(35,104),"Japan":(36,138),
          "India":(21,78),"United States":(38,-98),"England":(52,-1),"Poland":(52,19)}
def font(size, bold=False):
    return ImageFont.truetype(str(ASSETS / ("Barlow-Bold.ttf" if bold else "Anton.ttf")),size)

def lines(text,face,width):
    out=[]
    for word in text.split():
        if not out or face.getlength(out[-1]+" "+word)>width: out.append(word)
        else: out[-1]+=" "+word
    return out

def cards_for(edition):
    if edition.get("cards"): return edition["cards"]
    cards=[]
    for text in edition["stories"]+edition["after"]:
        s=re.sub(r"^From [^.]+\. ","",text)
        headline,_,detail=s.partition(". ")
        key=next((p for p in PLACES if re.search(r"\b"+p+r"\b",s,re.I)),None)
        lat,lon=PLACES[key] if key else (None,None)
        cards.append([headline.rstrip("."),key or "World",lat,lon,detail or ""])
    return cards

def map_panel(world,size,lat=None,lon=None):
    if lat is None: return ImageEnhance.Brightness(world.resize(size,Image.Resampling.LANCZOS)).enhance(.54)
    w,h=world.size
    px,py=(lon+180)*w/360,(90-lat)*h/180
    span=int(w*.16); vh=round(span*size[1]/size[0])
    cy=max(vh//2,min(h-vh//2,py))
    wrap=Image.new("RGB",(w*3,h))
    for i in range(3):wrap.paste(world,(w*i,0))
    box=(round(px+w-span/2),round(cy-vh/2),round(px+w+span/2),round(cy+vh/2))
    panel=wrap.crop(box).resize(size,Image.Resampling.LANCZOS)
    panel=ImageEnhance.Brightness(panel).enhance(.70)
    x=size[0]//2;y=round(size[1]/2+(py-cy)*size[1]/vh)
    d=ImageDraw.Draw(panel);d.ellipse((x-23,y-23,x+23,y+23),outline=RED,width=3)
    d.ellipse((x-6,y-6,x+6,y+6),fill=RED,outline=WHITE,width=2)
    return panel

def frame(marker,cards,world,stamp):
    k=marker["kind"]; i=marker["index"]
    if k=="station-id":
        with Image.open(ASSETS/"station-logo.png") as logo:
            return logo.convert("RGB").resize((W,H), Image.Resampling.LANCZOS)
    if k=="close": return Image.open(ASSETS/"endcard.jpg").convert("RGB")
    if k=="show-title":
        im = ImageEnhance.Brightness(map_panel(world, (W, H))).enhance(.46)
        draw = ImageDraw.Draw(im)
        with Image.open(ASSETS/"bug.png") as bug:
            im.paste(bug.convert("RGB"), (56, 45))
        with Image.open(Path(__file__).parent / "assets" / "coffee-cup.png") as source:
            cup = source.convert("RGBA")
            cup.thumbnail((248, 220), Image.Resampling.LANCZOS)
            im.paste(cup, (78, 305), cup)
        draw.text((365, 323), "The World Before Breakfast:", font=font(70), fill=WHITE, anchor="lm")
        draw.rectangle((368, 381, 488, 385), fill=RED)
        draw.text((365, 436), "Stories That Matter", font=font(48, True), fill=WHITE, anchor="lm")
        return im
    banner=k in ("open","break","lighter")
    im=Image.new("RGB",(W,H),BG); d=ImageDraw.Draw(im)
    if banner:
        im.paste(map_panel(world,(W,H)),(0,0)); im=ImageEnhance.Brightness(im).enhance(.40);d=ImageDraw.Draw(im)
        title=cards[0][0] if k=="open" else ("STAY WITH US" if k=="break" else "WELCOME BACK")
        label={"open":"TODAY’S HEADLINES","break":"PRESS TIME DAILY","lighter":"THE WORLD BEFORE BREAKFAST"}[k]
        d.text((640,210),label,font=font(22,True),fill="#ff565c",anchor="mm")
        face=font(62); title_lines=lines(title.upper(),face,1030)
        while len(title_lines)>3:
            face=font(face.size-3);title_lines=lines(title.upper(),face,1030)
        for j,line in enumerate(title_lines):d.text((640,276+77*j),line,font=face,fill=WHITE,anchor="mm")
        d.rectangle((527,293+77*len(title_lines),753,296+77*len(title_lines)),fill=RED)
        return im
    title,place,lat,lon,detail=cards[i]
    im.paste(Image.open(ASSETS/"bug.png").convert("RGB"),(0,0))
    d.text((83,19),"THE LIGHTER SIDE" if k=="after" else "WORLD",font=font(19),fill=WHITE)
    d.text((265,20),"THE WORLD BEFORE BREAKFAST",font=font(18,True),fill="#aaaeb3")
    d.text((1240,20),f"{i+1:02d} / {len(cards):02d}    {stamp}",font=font(18,True),fill=WHITE,anchor="ra")
    d.rectangle((0,63,W,68),fill="#3a2024");d.rectangle((0,63,round((i+1)*W/len(cards)),68),fill=RED)
    im.paste(map_panel(world,(620,478),lat,lon),(52,95));d.rectangle((46,95,52,573),fill=RED)
    pf=font(19,True)
    if lat is not None:
        ww=pf.getlength(place.upper())+20;d.rectangle((364,360,364+ww,392),fill=WHITE)
        d.text((374,363),place.upper(),font=pf,fill=BG)
    d.rectangle((711,95,735+pf.getlength(place.upper()),125),fill=RED);d.text((722,97),place.upper(),font=pf,fill=WHITE)
    face=font(49); rows=lines(title.upper(),face,520)
    while len(rows)*int(face.size*1.19)>220 and face.size>22:
        face=font(face.size-2);rows=lines(title.upper(),face,520)
    y=144
    for line in rows:d.text((710,y),line,font=face,fill=WHITE);y+=int(face.size*1.19)
    if detail:
        y+=24;df=font(24,True);rows=lines(detail,df,485)
        if len(rows)>6:rows=rows[:6]; rows[-1]=rows[-1].rstrip(".,;:")+"…"
        d.rectangle((712,y,717,y+len(rows)*31),fill=RED)
        for line in rows:d.text((735,y),line,font=df,fill="#dadde0");y+=31
    return im

STEAM_FRAMES = 100  # A four-second loop at the slideshow input rate of 25 fps.

def with_steam(card, frame_index):
    mist = Image.new("L", (150, 164))
    brush = ImageDraw.Draw(mist)
    for offset, x in ((0.0, 47), (.37, 68), (.71, 85)):
        progress = (frame_index / STEAM_FRAMES + offset) % 1
        opacity = round(155 * math.sin(math.pi * progress) ** .85)
        points = []
        for step in range(37):
            t = step / 36
            drift = (5 + 8*t) * math.sin(2*math.pi*(t + progress - offset/2))
            points.append((x + drift + 10*progress, 156 - 86*progress - 58*t))
        brush.line(points, fill=opacity, width=3)
    soft = mist.filter(ImageFilter.GaussianBlur(2.4))
    result = card.copy()
    result.paste((250, 242, 224), (113, 167, 263, 331), soft)
    return result

def norm(w):return re.sub(r"[^a-z0-9]","",w.lower().replace("’","'"))
def captions(audio,script,first_story_at):
    model=WhisperModel("base.en",device="cpu",compute_type="int8",cpu_threads=3,
                       download_root=str(ROOT/"asr"),local_files_only=True)
    raw=subprocess.check_output(["ffmpeg","-nostdin","-v","error","-i",str(audio),"-ar","16000","-ac","1","-f","f32le","-"])
    segments,_=model.transcribe(np.frombuffer(raw,"<f4").copy(),language="en",word_timestamps=True,beam_size=2)
    heard=[w for s in segments for w in s.words]
    if not heard:raise ValueError("Caption recognition returned no words")
    words=script.split(); times={}
    for a,b,n in SequenceMatcher(None,[norm(x) for x in words],[norm(x.word) for x in heard],autojunk=False).get_matching_blocks():
        for t in range(n):times[a+t]=(heard[b+t].start,heard[b+t].end)
    if len(times)<.75*len(words):raise ValueError(f"Word alignment too low: {len(times)}/{len(words)}")
    indices=list(times)
    starts=np.interp(np.arange(len(words)),indices,[times[k][0] for k in indices])
    ends=np.interp(np.arange(len(words)),indices,[times[k][1] for k in indices])
    # The intro follows a variable-length tease and date. Use its spoken words
    # and exclude the later sign-off, which repeats the program name.
    intro = "and this is the world before breakfast".split()
    normalized = [norm(word) for word in words]
    title_at = next((float(starts[i+3]) for i in range(len(words)-len(intro)+1)
                     if normalized[i:i+len(intro)] == intro and starts[i+3] < first_story_at), None)
    def ts(t):
        v=round(t*100);return f"{v//360000}:{v//6000%60:02}:{v//100%60:02}.{v%100:02}"
    header="""[Script Info]
PlayResX: 1280
PlayResY: 720
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Caption,Barlow,34,&H00FFFFFF,&H0050D8FF,&H00151515,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,55,55,34,1
[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    events=[];i=0
    while i<len(words):
        j=i+1
        while j<len(words) and j-i<8 and len(" ".join(words[i:j+1]))<=56 and starts[j]-ends[j-1]<.7 and not re.search(r"[.!?]$",words[j-1]):j+=1
        text=" ".join(words[i:j]).replace("{","").replace("}","")
        events.append(f"Dialogue: 0,{ts(starts[i])},{ts(max(starts[i]+.22,ends[j-1]))},Caption,,0,0,0,,{text}")
        i=j
    return header+"\n".join(events)+"\n", title_at

def main():
    parser=argparse.ArgumentParser();parser.add_argument("audio",type=Path);parser.add_argument("folder",type=Path)
    args=parser.parse_args();audio=args.audio.resolve();out=args.folder.resolve();out.mkdir(parents=True,exist_ok=True)
    meta=json.loads(audio.with_suffix(".edition.json").read_text());edition=meta["edition"];cards=cards_for(edition)
    day=date.fromisoformat(edition["iso_date"]);stamp=day.strftime("%b %d, %Y").upper()
    world=Image.open(ASSETS/"world.jpg").convert("RGB");markers=meta["markers"];duration=meta["duration"]
    title=edition.get("youtube_title") or f"World Headlines: {cards[0][0][:65]} | {day:%b %d, %Y}"
    chapters=[];last=-10
    for m in markers:
        if m["kind"]=="open" and chapters:
            continue  # The station ID and headline tease share the opening chapter.
        sec=int(m["at"]);label=cards[m["index"]][0] if m["kind"] in ("story","after") else m["text"]
        if sec-last>=10 and duration-sec>=10 and m["kind"] not in ("lighter","break"):
            chapters.append(f"{sec//60}:{sec%60:02d} {label}");last=sec
    description=(f"The day’s important news, fast. {day:%A, %B %d, %Y}. {edition['tease']}\n\nMore news, gathered from around the world: https://presstimedaily.com\n\nCHAPTERS\n"+"\n".join(chapters)+"\n\nHOW THIS IS MADE\nHeadlines are compiled from published news reports. The anchor and announcer voices are AI-generated.")
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root=Path(tmp);lst=[]
        first_story_at = next(m["at"] for m in markers if m["kind"]=="story")
        subtitles, title_at = captions(audio, audio.with_suffix(".txt").read_text(), first_story_at)
        video_markers = list(markers)
        if title_at is not None:
            video_markers.append(dict(at=title_at, kind="show-title", index=0))
            video_markers.sort(key=lambda m: m["at"])
        for i,m in enumerate(video_markers):
            card = frame(m,cards,world,stamp)
            sec=(video_markers[i+1]["at"] if i+1<len(video_markers) else duration)-m["at"]
            if m["kind"] == "show-title":
                for tick in range(math.ceil(sec*25)):
                    phase = tick % STEAM_FRAMES
                    filename = f"steam-{phase:03}.png"
                    if tick < STEAM_FRAMES:
                        with_steam(card, phase).save(root/filename, compress_level=1)
                    lst.extend([f"file '{filename}'", f"duration {min(.04, sec-tick/25):.6f}"])
                continue
            filename=f"s{i:02}.png";card.save(root/filename)
            lst.extend([f"file '{filename}'",f"duration {sec:.6f}"])
        lst.append(f"file '{filename}'");(root/"frames.txt").write_text("\n".join(lst))
        (root/"captions.ass").write_text(subtitles,encoding="utf-8-sig")
        thumb=map_panel(world,(W,H),cards[0][2],cards[0][3]);td=ImageDraw.Draw(thumb)
        td.rectangle((0,0,695,H),fill="#0c0e10");thumb.paste(Image.open(ASSETS/"bug.png").resize((132,112)),(42,35))
        face=font(70); head=lines(cards[0][0].upper(),face,595)
        while len(head)>4: face=font(face.size-4);head=lines(cards[0][0].upper(),face,595)
        for j,l in enumerate(head):td.text((42,183+j*89),l,font=face,fill=RED if j==len(head)-1 else WHITE)
        td.rectangle((42,601,610,659),fill=RED);td.text((60,610),f"{len(cards)} STORIES  ·  {round(duration/60)} MINUTES",font=font(31,True),fill=WHITE)
        thumb.save(root/"thumbnail.jpg",quality=92)
        subprocess.run(["ffmpeg","-nostdin","-loglevel","error","-y","-f","concat","-safe","0","-i","frames.txt","-i",str(audio),
            "-vf",f"fps=30,ass=captions.ass:fontsdir={ASSETS}","-c:v","libx264","-threads","3","-preset","veryfast","-crf","21","-pix_fmt","yuv420p",
            "-c:a","aac","-b:a","192k","-shortest","-movflags","+faststart","show.mp4"],cwd=root,check=True)
        (root/"details.json").write_text(json.dumps(dict(title=title[:100],description=description,day=day.isoformat()),ensure_ascii=False))
        for name in ["thumbnail.jpg","captions.ass","details.json","show.mp4"]:(root/name).replace(out/name)
if __name__=="__main__":main()
