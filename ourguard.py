#!/usr/bin/env python3
"""OurGuard single-file multi-instance Roblox manager.

Designed for Android/Termux/root usage and easy curl deployment.
"""
from __future__ import annotations
import argparse, json, math, os, re, shlex, subprocess, sys, time
from dataclasses import dataclass, field, asdict
from pathlib import Path

VERSION = "0.1.0"

DETECTOR_TEMPLATE = r'''-- OurGuard per-profile detector
local PROFILE_ID = "{{PROFILE_ID}}"
local EVENT_PATH = "{{EVENT_PATH}}"
local HEARTBEAT_INTERVAL = {{HEARTBEAT_INTERVAL}}
local HttpService = game:GetService("HttpService")
local Players = game:GetService("Players")
local GuiService = game:GetService("GuiService")
local TeleportService = game:GetService("TeleportService")
local function appendLine(path, line)
    if appendfile then appendfile(path, line .. "\n")
    elseif writefile and isfile and readfile then
        local old = ""; if isfile(path) then old = readfile(path) end
        writefile(path, old .. line .. "\n")
    end
end
local function emit(eventType, code, text, extra)
    extra = extra or {}; extra.profileId = PROFILE_ID; extra.type = eventType
    extra.code = code; extra.text = tostring(text or ""); extra.ts = os.time()
    extra.placeId = game.PlaceId; extra.jobId = game.JobId
    local lp = Players.LocalPlayer
    if lp then extra.player = lp.Name; extra.userId = lp.UserId end
    local ok, encoded = pcall(function() return HttpService:JSONEncode(extra) end)
    if ok then pcall(appendLine, EVENT_PATH, encoded) end
end
local function scanCoreGui()
    local ok, coreGui = pcall(function() return game:GetService("CoreGui") end)
    if not ok or not coreGui then return end
    for _, d in ipairs(coreGui:GetDescendants()) do
        if d:IsA("TextLabel") or d:IsA("TextButton") or d:IsA("TextBox") then
            local raw = tostring(d.Text or ""); local t = string.lower(raw)
            if t:find("disconnected") or t:find("connection") then emit("disconnect", 277, raw)
            elseif t:find("kicked") or t:find("you were kicked") then emit("kicked", 267, raw)
            elseif t:find("same account") or t:find("different device") then emit("same_account", 264, raw)
            elseif t:find("teleport failed") then emit("teleport_failed", 773, raw)
            elseif t:find("server has shut down") or t:find("shutdown") then emit("server_shutdown", 278, raw)
            elseif t:find("key") and (t:find("expired") or t:find("receive key") or t:find("get key")) then emit("key_expired", 900, raw)
            end
        end
    end
end
pcall(function() GuiService.ErrorMessageChanged:Connect(function(message) emit("gui_error", nil, message) end) end)
pcall(function() TeleportService.TeleportInitFailed:Connect(function(player, result, message) emit("teleport_failed", 773, tostring(message or result), {result=tostring(result), player=player and player.Name or nil}) end) end)
emit("detector_started", 0, "Detector started")
task.spawn(function() while task.wait(HEARTBEAT_INTERVAL) do emit("heartbeat", 0, "alive"); pcall(scanCoreGui) end end)
'''

AUTOEXEC_PATHS = [("Delta","/storage/emulated/0/Delta/Autoexecute/"),("Fluxus","/storage/emulated/0/Fluxus/Autoexec/"),("Arceus X","/storage/emulated/0/Arceus X/scripts/Autoexecute/"),("Ronix","/storage/emulated/0/RonixExploit/autoexec/"),("CodeX","/storage/emulated/0/CodeX/scripts/Autoexec/"),("Hydrogen","/storage/emulated/0/Hydrogen/Autoexecute/")]
RESTART_EVENTS = {"disconnect","kicked","same_account","teleport_failed","server_shutdown","gui_error","process_exit","stuck"}
IGNORE_EVENTS = {"heartbeat","detector_started","key_expired"}

@dataclass
class Settings:
    checkIntervalSec:int=10; restartDelaySec:int=5; exitDetectDelaySec:int=45; profileLaunchGapSec:int=3
    enableForceClose:bool=True; enableFreeform:bool=True; enableAutoTile:bool=True; enableJoinVerify:bool=True
    enableAutoExecute:bool=True; alwaysRejoin:bool=False; joinVerifyTimeoutSec:int=60
@dataclass
class Profile:
    id:str; name:str; packageName:str; launchUrl:str=""; enabled:bool=True; windowIndex:int=0
@dataclass
class Event:
    profileId:str|None; type:str; code:int|None; text:str; ts:float; raw:dict
@dataclass
class RuntimeState:
    restart_count:int=0; last_restart_at:float=0; last_event_at:float=0; status:str="idle"; restart_times:list[float]=field(default_factory=list)

class Shell:
    def __init__(self,use_su=True,timeout=25): self.use_su=use_su; self.timeout=timeout
    def run(self,cmd):
        wrapped=["su","-c",cmd] if self.use_su else cmd
        return subprocess.run(wrapped,shell=not self.use_su,text=True,capture_output=True,timeout=self.timeout)

def load_config(path):
    raw=json.loads(Path(path).read_text(encoding="utf-8-sig")); s=Settings(**{**Settings().__dict__, **raw.get("settings",{})})
    profiles=[Profile(id=str(p["id"]), name=str(p.get("name",p["id"])), packageName=str(p["packageName"]), launchUrl=str(p.get("launchUrl","")), enabled=bool(p.get("enabled",True)), windowIndex=int(p.get("windowIndex",0))) for p in raw.get("profiles",[])]
    return s,profiles

def save_config(path, settings, profiles):
    data={"settings":settings.__dict__,"profiles":[asdict(p) for p in profiles]}
    Path(path).parent.mkdir(parents=True,exist_ok=True); Path(path).write_text(json.dumps(data,indent=2),encoding="utf-8")

def list_packages(shell):
    p=shell.run("pm list packages"); return sorted({l.replace("package:","").strip() for l in p.stdout.splitlines() if l.startswith("package:")})

def detect_packages(shell, extra=None):
    pats=[re.compile(r"(^|\.)roblox(\.|$)",re.I), re.compile(r"roblox",re.I)]
    if extra: pats.append(re.compile(extra,re.I))
    return [pkg for pkg in list_packages(shell) if any(p.search(pkg) for p in pats)]

class Controller:
    def __init__(self,shell,settings): self.shell=shell; self.s=settings
    def pidof(self,pkg):
        p=self.shell.run(f"pidof {shlex.quote(pkg)}"); parts=p.stdout.strip().split(); return parts[0] if parts else None
    def installed(self,pkg): return pkg in self.shell.run(f"pm list packages {shlex.quote(pkg)}").stdout
    def freeform_preflight(self):
        for c in ["settings put global enable_freeform_support 1","settings put global force_resizable_activities 1"]: print("[freeform]",c,self.shell.run(c).returncode)
    def force_stop(self,profile): print(f"[{profile.id}] force-stop"); self.shell.run(f"am force-stop {shlex.quote(profile.packageName)}")
    def launch_cmd(self,profile,freeform=True):
        flag="--windowingMode 5 " if freeform else ""; pkg=shlex.quote(profile.packageName)
        return f"am start {flag}-a android.intent.action.VIEW -d {shlex.quote(profile.launchUrl)} {pkg}" if profile.launchUrl else f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1"
    def launch(self,profile,verify=True,freeform=None):
        if freeform is None: freeform=self.s.enableFreeform
        if not self.installed(profile.packageName): print(f"[{profile.id}] not installed {profile.packageName}"); return False
        if self.s.enableForceClose: self.force_stop(profile); time.sleep(1)
        print(f"[{profile.id}] launch freeform={freeform}"); p=self.shell.run(self.launch_cmd(profile,freeform))
        if p.returncode and freeform: print(f"[{profile.id}] freeform failed fallback"); return self.launch(profile,verify,False)
        time.sleep(2); pid=self.pidof(profile.packageName); print(f"[{profile.id}] pid={pid or 'none'}")
        if not pid: return False
        return self.verify(profile)=="SUCCESS" if verify and self.s.enableJoinVerify else True
    def verify(self,profile):
        start=time.time(); best=(0,0,0,0); pid=None
        succ=[re.compile(x,re.I) for x in ["join(ed|ing).*game","game.*loaded","placeid","datamodel","teleport.*success"]]
        err=[re.compile(x,re.I) for x in ["disconnect(ed)?","kicked","teleport.*fail","error\\s*code","server.*shut","same account"]]
        while time.time()-start<self.s.joinVerifyTimeoutSec:
            pid=self.pidof(profile.packageName)
            if not pid: time.sleep(3); continue
            lines=self.shell.run(f"logcat -d --pid={pid} -v time | tail -160").stdout.splitlines()
            s=sum(1 for l in lines for p in succ if p.search(l)); e=sum(1 for l in lines for p in err if p.search(l)); score=s*3-e*5
            best=max(best,(score,s,e,0),key=lambda x:x[0])
            if e>=1 and score<0: print(f"[{profile.id}] verify=ERROR score={score}"); return "ERROR"
            if s>=2 and score>=5: print(f"[{profile.id}] verify=SUCCESS score={score}"); return "SUCCESS"
            time.sleep(3)
        status="NO_PID" if not pid else "STUCK"; print(f"[{profile.id}] verify={status} best={best}"); return status
    def start_all(self,profiles,no_verify=False):
        if self.s.enableFreeform: self.freeform_preflight()
        active=sorted([p for p in profiles if p.enabled], key=lambda p:p.windowIndex)
        for p in active: print(f"[{p.id}] result={self.launch(p,verify=not no_verify)}"); time.sleep(self.s.profileLaunchGapSec)
        if self.s.enableAutoTile and len(active)>1: TileManager(self.shell).tile(active)

class TileManager:
    def __init__(self,shell): self.shell=shell; self.w=1280; self.h=720
    def tile(self,profiles):
        out=self.shell.run("wm size").stdout; m=re.search(r"(\d+)x(\d+)",out)
        if m: self.w,self.h=int(m.group(1)),int(m.group(2))
        active=sorted([p for p in profiles if p.enabled], key=lambda p:p.windowIndex); cols=math.ceil(math.sqrt(len(active))); rows=math.ceil(len(active)/cols)
        for i,p in enumerate(active):
            pid=Controller(self.shell,Settings()).pidof(p.packageName); cw=self.w//cols; ch=self.h//rows; x=i%cols; y=i//cols; b=f"{x*cw},{y*ch},{self.w if x==cols-1 else (x+1)*cw},{self.h if y==rows-1 else (y+1)*ch}"
            for c in [f"cmd activity task resize {pid} {b}", f"am stack resize 0 {b}"] if pid else []: print(f"[{p.id}] tile", self.shell.run(c).returncode, c)

class EventTail:
    def __init__(self,path): self.path=Path(path); self.off=self.path.stat().st_size if self.path.exists() else 0
    def poll(self):
        if not self.path.exists(): return []
        if self.path.stat().st_size<self.off: self.off=0
        with self.path.open("r",encoding="utf-8",errors="replace") as f: f.seek(self.off); lines=f.readlines(); self.off=f.tell()
        ev=[]
        for line in lines:
            try: r=json.loads(line); ev.append(Event(r.get("profileId"),str(r.get("type","unknown")),r.get("code"),str(r.get("text","")),float(r.get("ts",time.time())),r))
            except Exception: ev.append(Event(None,"malformed",None,line[:200],time.time(),{}))
        return ev

class Recovery:
    def __init__(self,shell,settings,profiles):
        self.c=Controller(shell,settings); self.s=settings; self.profiles={p.id:p for p in profiles if p.enabled}; self.st={k:RuntimeState() for k in self.profiles}; self.tails=[EventTail(f"/storage/emulated/0/ourguard/events/{p.id}.jsonl") for p in self.profiles.values()]; self.started=time.time()
    def should(self,p,e):
        st=self.st[p.id]; now=time.time(); st.restart_times=[t for t in st.restart_times if t>=now-600]
        if e.type in IGNORE_EVENTS or e.ts<self.started-5: return False
        if e.type not in RESTART_EVENTS and not self.s.alwaysRejoin: return False
        if now-st.last_restart_at<max(self.s.restartDelaySec+20,30): print(f"[{p.id}] cooldown"); return False
        if len(st.restart_times)>=5: print(f"[{p.id}] restart storm blocked"); st.status="blocked_restart_storm"; return False
        return True
    def restart(self,p,reason):
        st=self.st[p.id]; print(f"[{p.id}] restart {reason}"); st.status="restarting"; time.sleep(self.s.restartDelaySec); ok=self.c.launch(p); now=time.time(); st.restart_count+=1; st.last_restart_at=now; st.restart_times.append(now); st.status="running" if ok else "failed"
    def loop(self):
        print("recovery started")
        while True:
            for t in self.tails:
                for e in t.poll():
                    p=self.profiles.get(e.profileId or "")
                    if not p: print("[unknown] ignore",e.type); continue
                    if e.type=="heartbeat": self.st[p.id].status="running"; continue
                    print(f"[{p.id}] event {e.type} {e.text[:80]}")
                    if self.should(p,e): self.restart(p,e.type)
            for p in self.profiles.values():
                st=self.st[p.id]; pid=self.c.pidof(p.packageName); now=time.time()
                if pid: st.status="running"; continue
                if st.status=="running": st.status="not_running"; st.last_event_at=now; print(f"[{p.id}] process gone grace")
                elif st.status=="not_running" and now-st.last_event_at>=self.s.exitDetectDelaySec:
                    e=Event(p.id,"process_exit",None,"Process not running",now,{})
                    if self.should(p,e): self.restart(p,"process_exit")
            time.sleep(self.s.checkIntervalSec)

def install_detector(shell,profiles,executor=None,heartbeat=10):
    shell.run("mkdir -p /storage/emulated/0/ourguard/events /storage/emulated/0/ourguard/detectors")
    for p in profiles:
        code=DETECTOR_TEMPLATE.replace("{{PROFILE_ID}}",p.id).replace("{{EVENT_PATH}}",f"/storage/emulated/0/ourguard/events/{p.id}.jsonl").replace("{{HEARTBEAT_INTERVAL}}",str(heartbeat))
        local=f"/storage/emulated/0/ourguard/detectors/ourguard_detector_{p.id}.lua"
        # Quote-safe heredoc write through shell.
        tmp=Path(f"ourguard_detector_{p.id}.lua"); tmp.write_text(code,encoding="utf-8")
        shell.run(f"cp {shlex.quote(str(tmp))} {shlex.quote(local)}")
        for name,path in AUTOEXEC_PATHS:
            if executor and executor.lower() not in name.lower(): continue
            if shell.run(f"[ -d {shlex.quote(path)} ] && echo yes").stdout.strip()=="yes": print(f"install {p.id} -> {name}", shell.run(f"cp {shlex.quote(local)} {shlex.quote(path.rstrip('/')+'/'+Path(local).name)}").returncode)

def main():
    ap=argparse.ArgumentParser(description=f"OurGuard single-file manager v{VERSION}")
    ap.add_argument("cmd",choices=["init","detect","preflight","install-detector","start","start-all","stop","verify","tile","recover"])
    ap.add_argument("--config",default="config/profiles.local.json"); ap.add_argument("--profile",default="profile-1"); ap.add_argument("--url",default=""); ap.add_argument("--extra-regex"); ap.add_argument("--executor",default="Delta"); ap.add_argument("--no-su",action="store_true"); ap.add_argument("--no-verify",action="store_true")
    a=ap.parse_args(); shell=Shell(not a.no_su)
    if a.cmd in ["init","detect"]:
        pkgs=detect_packages(shell,a.extra_regex); profiles=[Profile(f"profile-{i+1}",f"Roblox {i+1}",pkg,a.url,True,i) for i,pkg in enumerate(pkgs)] or [Profile("profile-1","Main Roblox","com.roblox.client",a.url,True,0)]
        save_config(a.config,Settings(),profiles); print(json.dumps([asdict(p) for p in profiles],indent=2)); print("wrote",a.config); return
    s,profiles=load_config(a.config); c=Controller(shell,s); by={p.id:p for p in profiles}
    if a.cmd=="preflight": print("root",shell.run("id").stdout.strip()); c.freeform_preflight(); [print(p.id,c.installed(p.packageName),p.packageName) for p in profiles]
    elif a.cmd=="install-detector": install_detector(shell,[p for p in profiles if p.enabled],a.executor)
    elif a.cmd=="start-all": c.start_all(profiles,a.no_verify)
    elif a.cmd=="tile": TileManager(shell).tile(profiles)
    elif a.cmd=="recover": Recovery(shell,s,profiles).loop()
    else:
        p=by.get(a.profile); assert p, f"unknown profile {a.profile}"
        if a.cmd=="start": sys.exit(0 if c.launch(p,verify=not a.no_verify) else 1)
        if a.cmd=="stop": c.force_stop(p)
        if a.cmd=="verify": sys.exit(0 if c.verify(p)=="SUCCESS" else 1)
if __name__=="__main__": main()
