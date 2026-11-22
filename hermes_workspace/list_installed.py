"""Read-only: list installed games (Steam / Epic / Xbox / others) or installed programs on this PC.

  python list_installed.py games            installed games, grouped by store
  python list_installed.py apps [--filter X] installed programs (name, version, publisher)
  python list_installed.py launch "RimWorld"  start an installed game (right store id) and confirm it runs

games/apps only read store manifests and the Uninstall registry keys; launch only starts the game.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

try:
    import winreg                                  # Windows only; pc_helper_linux.py reuses the rest of this file
except ImportError:
    winreg = None

STEAM_ROOTS = [Path(r"C:\Program Files (x86)\Steam"), Path(r"C:\Program Files\Steam")]
EPIC_MANIFESTS = Path(r"C:\ProgramData\Epic\EpicGamesLauncher\Data\Manifests")
NOT_GAMES = re.compile(r"(steamworks|redistributable|wallpaper engine|proton|soundtrack|dedicated server|sdk)", re.I)
GAME_PUBLISHERS = re.compile(r"(blizzard|riot games|ubisoft|electronic arts|ea games|nexon|ncsoft|netmarble|"
                             r"kakao games|smilegate|pearl abyss|hoyoverse|mihoyo|krafton|bandai|square enix|"
                             r"capcom|sega|valve|rockstar|cd projekt|bethesda|2k|activision)", re.I)


def uninstall_entries() -> list[dict]:
    keys = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
    seen, out = set(), []
    for hive, path in keys:
        try:
            root = winreg.OpenKey(hive, path)                     # read-only access (KEY_READ default)
        except OSError:
            continue
        for i in range(winreg.QueryInfoKey(root)[0]):
            try:
                sub = winreg.OpenKey(root, winreg.EnumKey(root, i))
                vals = {}
                for name in ("DisplayName", "DisplayVersion", "Publisher", "InstallLocation", "SystemComponent"):
                    try:
                        vals[name] = winreg.QueryValueEx(sub, name)[0]
                    except OSError:
                        pass
            except OSError:
                continue
            name = str(vals.get("DisplayName") or "").strip()
            if not name or vals.get("SystemComponent") == 1 or name.lower() in seen:
                continue
            seen.add(name.lower())
            out.append({"name": name, "version": str(vals.get("DisplayVersion") or ""),
                        "publisher": str(vals.get("Publisher") or ""), "location": str(vals.get("InstallLocation") or "")})
    return sorted(out, key=lambda e: e["name"].lower())


def steam_entries() -> list[dict]:
    """Installed Steam games from appmanifest_<appid>.acf: name, appid, install folder."""
    out, seen = [], set()
    for root in STEAM_ROOTS:
        vdf = root / "steamapps" / "libraryfolders.vdf"
        libraries = {root}
        if vdf.exists():
            libraries |= {Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', vdf.read_text(errors="ignore"))}
        for lib in libraries:
            for acf in (lib / "steamapps").glob("appmanifest_*.acf"):
                text = acf.read_text(errors="ignore")
                name = re.search(r'"name"\s+"([^"]+)"', text)
                appid = re.search(r'"appid"\s+"(\d+)"', text)
                folder = re.search(r'"installdir"\s+"([^"]+)"', text)
                size = re.search(r'"SizeOnDisk"\s+"(\d+)"', text)
                if name and appid and not NOT_GAMES.search(name.group(1)) and appid.group(1) not in seen:
                    seen.add(appid.group(1))
                    out.append({"store": "Steam", "name": name.group(1), "id": appid.group(1),
                                "dir": str(lib / "steamapps" / "common" / folder.group(1)) if folder else "",
                                "size": int(size.group(1)) if size else None})
    return sorted(out, key=lambda e: e["name"].lower())


def epic_entries() -> list[dict]:
    out = []
    for item in EPIC_MANIFESTS.glob("*.item") if EPIC_MANIFESTS.exists() else []:
        try:
            data = json.loads(item.read_text(encoding="utf-8", errors="ignore"))
        except ValueError:
            continue
        name, app = data.get("DisplayName"), data.get("AppName") or ""
        if name and not NOT_GAMES.search(name) and "UE_" not in app:
            out.append({"store": "Epic Games", "name": name, "id": app, "dir": data.get("InstallLocation") or ""})
    return sorted(out, key=lambda e: e["name"].lower())


def steam_games() -> list[str]:
    return [e["name"] for e in steam_entries()]


def epic_games() -> list[str]:
    return [e["name"] for e in epic_entries()]


def xbox_games() -> list[str]:
    root = Path(r"C:\XboxGames")
    skip = {"GameSave", "Minecraft Launcher"}
    return sorted([p.name for p in root.iterdir() if p.is_dir() and p.name not in skip], key=str.lower) \
        if root.exists() else []


def other_games(known: set[str]) -> list[str]:
    out = []
    clients = re.compile(r"^(steam|epic games launcher|battle\.net|ubisoft connect|ea app|origin|riot client|"
                         r"xbox|gog galaxy)$", re.I)
    for e in uninstall_entries():
        low = e["name"].lower()
        if any(low == k.lower() for k in known) or NOT_GAMES.search(e["name"]) or clients.match(e["name"]):
            continue
        if "steamapps" in e["location"].lower() or "epic games" in e["location"].lower():
            continue                                              # same game as a Steam/Epic entry above
        if GAME_PUBLISHERS.search(e["publisher"]) and not re.search(r"(launcher|app|client|update|helper|driver)", low):
            out.append(e["name"])
    return out


KO_ALIASES = {"림월드": "rimworld", "프로젝트좀보이드": "projectzomboid", "좀보이드": "projectzomboid",
              "좀비보이드": "projectzomboid", "존보이드": "projectzomboid", "프로젝트존보이드": "projectzomboid",
              "붉은사막": "crimsondesert", "크림슨데저트": "crimsondesert",
              "크림데저트": "crimsondesert", "크림슨디저트": "crimsondesert", "크림디저트": "crimsondesert",
              "마인크래프트": "minecraft", "마크": "minecraft", "자바": "java", "데드락": "deadlock",
              "디비니티": "divinity", "폴아웃": "fallout", "발헤임": "valheim"}


def _key(s: str) -> str:
    k = re.sub(r"[^0-9a-z가-힣]", "", s.lower())
    for ko, en in KO_ALIASES.items():
        k = k.replace(ko, en)
    return k


def all_entries() -> list[dict]:
    xbox = [{"store": "Xbox", "name": n, "id": "", "dir": str(Path(r"C:\XboxGames") / n)} for n in xbox_games()]
    return steam_entries() + epic_entries() + xbox


def find_game(query: str) -> list[dict]:
    from difflib import SequenceMatcher
    q = _key(query)
    entries = all_entries()
    hits = [e for e in entries if q and (q in _key(e["name"]) or _key(e["name"]) in q)]
    if not hits:
        scored = sorted(((SequenceMatcher(None, q, _key(e["name"])).ratio(), e) for e in entries), key=lambda x: -x[0])
        hits = [e for score, e in scored if score >= 0.6][:3]
    exact = [e for e in hits if _key(e["name"]) == q]
    return exact or hits


# How the user says them: the agent read 'Crimson Desert' as '크림데저트' (05:20). Shown next to the store name.
KO_NAMES = {"crimsondesert": "크림슨 데저트", "projectzomboid": "프로젝트 좀보이드", "rimworld": "림월드",
            "minecraft": "마인크래프트", "valheim": "발헤임", "deadlock": "데드락", "fallout": "폴아웃"}


def ko_name(name: str) -> str:
    """'Crimson Desert Enhanced' -> 'Crimson Desert Enhanced(크림슨 데저트)'."""
    k = re.sub(r"[^0-9a-z]", "", name.lower())
    ko = next((v for en, v in KO_NAMES.items() if en in k), None)
    return f"{name}({ko})" if ko else name


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f}GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f}MB"


def _measure(g: dict) -> int:
    """Bytes on disk: Steam's SizeOnDisk, else the install folder walked."""
    size = g.get("size") or 0
    if not size and g.get("dir") and os.path.isdir(g["dir"]):
        for root, _dirs, files in os.walk(g["dir"]):
            for f in files:
                try:
                    size += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    return size


def game_size(query: str) -> int:
    """How much disk an installed game really takes: Steam's own SizeOnDisk, else the folder is measured.
    The agent used to web-search a store page ('약 150GB') for a game that is right here (05:20 '크림슨 데저트')."""
    hits = find_game(query)
    if not hits:
        print(f"'{query}'와 맞는 설치된 게임이 없어요. 설치된 게임: " + ", ".join(e["name"] for e in all_entries()))
        return 1
    if len(hits) > 1:
        # two editions of one game (Minecraft for Windows + Java): give both instead of asking (05:32, the
        # question went to the agent and took 35 s)
        parts = []
        for e in hits[:4]:
            s = _measure(e)
            label = re.sub(r"^.*?\bfor\b\s*", "", e["name"]) if " for " in e["name"] else e["name"].split("- ")[-1]
            parts.append(f"{label} {_gb(s)}" if s else f"{label} 용량 확인 불가")
        said = (re.search(r"\(([^()]+)\)$", ko_name(hits[0]["name"])) or [None, hits[0]["name"]])[1]
        print(f"{said}는 {len(hits)}개 설치돼 있어요: " + ", ".join(parts) + ".")
        return 0
    g = hits[0]
    size = _measure(g)
    if not size:
        print(f"{g['name']}의 설치 폴더를 찾지 못해서 용량을 잴 수 없어요.")
        return 1
    drive = os.path.splitdrive(g["dir"])[0] or "C:"
    ko = ko_name(g["name"])
    said = re.search(r"\(([^()]+)\)$", ko).group(1) if ko != g["name"] else g["name"]   # the name as spoken
    try:
        import shutil
        free = shutil.disk_usage(drive + "\\").free
        print(f"{said}, {drive[0]} 드라이브에 {_gb(size)} 설치돼 있어요. 그 드라이브 남은 공간은 {_gb(free)}예요.")
    except OSError:
        print(f"{said}, {_gb(size)} 설치돼 있어요.")
    return 0


def processes_in(folder: str) -> list[str]:
    if not folder:
        return []
    ps = f"Get-Process | ? {{ $_.Path -and $_.Path.StartsWith('{folder}', 'OrdinalIgnoreCase') }} | % ProcessName"
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=20)
    return sorted(set(r.stdout.split()))


def launch(query: str, dry_run: bool = False, wait: int = 45) -> int:
    hits = find_game(query)
    if not hits:
        print(f"'{query}'와 맞는 설치된 게임이 없어요. 설치된 게임: " + ", ".join(e["name"] for e in all_entries()))
        return 1
    if len(hits) > 1:
        print("어느 게임인지 골라 주세요: " + ", ".join(f"{e['name']} ({e['store']})" for e in hits))
        return 2
    g = hits[0]
    running = processes_in(g["dir"])
    if running:
        print(f"{g['name']}은(는) 이미 실행 중이에요 (프로세스: {', '.join(running)}).")
        return 0
    if g["store"] == "Steam":
        target = f"steam://rungameid/{g['id']}"
    elif g["store"] == "Epic Games":
        target = f"com.epicgames.launcher://apps/{g['id']}?action=launch&silent=true"
    else:
        ps = "Get-StartApps | % { $_.Name + '|' + $_.AppID }"
        apps = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=20).stdout.splitlines()
        match = [a.split("|", 1)[1] for a in apps if "|" in a and _key(g["name"]) in _key(a.split("|", 1)[0])
                 or "|" in a and _key(a.split("|", 1)[0]) in _key(g["name"]) and len(_key(a.split("|", 1)[0])) > 4]
        if not match:
            print(f"{g['name']}의 시작 메뉴 항목을 찾지 못해서 실행할 수 없어요.")
            return 1
        target = f"shell:AppsFolder\\{match[0]}"
    if dry_run:
        print(f"[dry-run] {g['name']} ({g['store']}) -> {target} | 확인 폴더: {g['dir']}")
        return 0
    os.startfile(target)                                     # Steam/Epic/Windows start it; the game outlives us
    for _ in range(wait // 3):
        time.sleep(3)
        running = processes_in(g["dir"])
        if running:
            print(f"{g['name']} 실행 확인 (프로세스: {', '.join(running)}). 참고: 게임이 켜지면 그래픽 메모리를 비우려고 "
                  "로컬 AI(Strata)가 자동으로 꺼지고, 게임을 끄면 다시 켜져요.")
            return 0
    print(f"{g['name']} 실행을 요청했지만 {wait}초 안에 게임 프로세스가 뜨지 않았어요. "
          f"{g['store']} 창에 업데이트·로그인·오류 메시지가 떠 있는지 확인해 주세요.")
    return 3


# ── open: any app (built-in Windows app, Start-menu app, or game) by a spoken Korean/English name ──
BUILTIN = [  # (spoken names, what to start, process that proves it started)
    (["메모장", "노트패드", "notepad", "메모"], "notepad.exe", "Notepad"),
    (["계산기", "calculator", "calc"], "calc.exe", "CalculatorApp"),
    (["그림판", "paint", "페인트"], "mspaint.exe", "mspaint"),
    (["파일탐색기", "탐색기", "explorer", "내pc", "내컴퓨터"], "explorer.exe", None),
    (["설정", "윈도우설정", "settings", "windowssettings"], "ms-settings:", "SystemSettings"),
    (["작업관리자", "taskmanager"], "taskmgr.exe", "Taskmgr"),
    (["캡처도구", "캡쳐도구", "snippingtool"], "snippingtool.exe", "SnippingTool"),
    (["제어판", "controlpanel"], "control.exe", None),
]
SPOKEN_EN = {"노트패드플러스플러스": "notepadplusplus", "노트플러스플러스": "notepadplusplus", "노트패드": "notepad",
             "크롬": "chrome", "엣지": "edge", "파이어폭스": "firefox", "디스코드": "discord", "스팀": "steam",
             "카카오톡": "kakaotalk", "카톡": "kakaotalk", "브이에스코드": "visualstudiocode", "vs코드": "visualstudiocode",
             "엑셀": "excel", "워드": "word", "파워포인트": "powerpoint", "포토샵": "photoshop", "옵시디언": "obsidian",
             "오픈코드": "opencode", "클로드": "claude", "노션": "notion", "스포티파이": "spotify", "유튜브": "youtube",
             "제미나이": "gemini", "재미나이": "gemini", "제미니": "gemini", "구글제미나이": "googlegemini",
             "챗지피티": "chatgpt", "지피티": "chatgpt", "코파일럿": "copilot", "텔레그램": "telegram",
             "슬랙": "slack", "줌": "zoom", "팀즈": "teams", "왓츠앱": "whatsapp", "라인": "line"}


def _okey(s: str) -> str:
    k = re.sub(r"\s+", "", s.lower())
    for ko, en in sorted(SPOKEN_EN.items(), key=lambda x: -len(x[0])):
        k = k.replace(ko, en)
    k = k.replace("++", "plusplus").replace("플러스플러스", "plusplus")
    k = re.sub(r"[^0-9a-z가-힣]", "", k)
    return _key(k) if k else k


def _jamo(s: str) -> str:
    """Hangul syllables -> jamo, so ASR slips ('매모짱') still resemble the word ('메모장')."""
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out += [chr(0x1100 + c // 588), chr(0x1161 + (c % 588) // 28)] + ([chr(0x11A7 + c % 28)] if c % 28 else [])
        else:
            out.append(ch)
    return "".join(out)


_RR_INIT = ["g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h"]
_RR_MED = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu",
           "eu", "ui", "i"]
_RR_FIN = ["", "k", "k", "ks", "n", "nj", "nh", "t", "l", "lk", "lm", "lb", "ls", "lt", "lp", "lh", "m", "p", "ps",
           "t", "t", "ng", "t", "t", "k", "t", "p", "t"]


def _romanize(s: str) -> str:
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out.append(_RR_INIT[c // 588] + _RR_MED[(c % 588) // 28] + _RR_FIN[c % 28])
        else:
            out.append(ch)
    return "".join(out)


def _sound(s: str) -> str:
    """A loose pronunciation key shared by Korean and English spellings: '파세오' -> 'paseo' = 'Paseo',
    '디스코드' ~ 'Discord'. Before this, '파세오' found nothing and 'PASIO' listed Paseo as 'similar' but refused it."""
    k = _romanize(s.lower())
    k = re.sub(r"[^a-z0-9]", "", k)
    for a, b in (("eu", ""), ("eo", "o"), ("ae", "e"), ("ph", "p"), ("th", "t"), ("ch", "c"), ("sh", "s"),
                 ("f", "p"), ("v", "b"), ("q", "k"), ("x", "ks"), ("z", "j"), ("c", "k"), ("l", "r"),
                 ("y", "i"), ("w", "u")):
        k = k.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", k)                    # 'pp' -> 'p'


def _sound_match(query: str, names: list[str]) -> tuple[str | None, float]:
    """The name that clearly sounds most like the query (and how close), or None when it's not clear."""
    from difflib import SequenceMatcher
    q = _sound(query)
    if len(q) < 3:
        return None, 0.0
    scored = sorted({(SequenceMatcher(None, q, _sound(n)).ratio(), n) for n in names if _sound(n)}, reverse=True)
    if not scored:
        return None, 0.0
    best, name = scored[0]
    second = next((s for s, n in scored[1:] if _sound(n) != _sound(name)), 0.0)
    return (name, best) if best >= 0.8 and best - second >= 0.08 else (None, best)


def start_apps() -> list[tuple[str, str]]:
    ps = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | % { $_.Name + '|' + $_.AppID }"
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30)
    return [tuple(line.split("|", 1)) for line in r.stdout.splitlines() if "|" in line]


def new_processes(since: float) -> list[str]:
    ps = (f"$t=[DateTimeOffset]::FromUnixTimeSeconds({int(since)}).LocalDateTime; "
          "Get-Process | ? { $_.StartTime -gt $t -and $_.ProcessName -notmatch '^(powershell|conhost|python|pwsh)$' } "
          "| % ProcessName")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=20)
    return sorted(set(r.stdout.split()))


WEB_SITES = {  # spoken names -> (display name, home page, search URL or None)
    ("유튜브", "youtube", "유투브", "유튭"): ("유튜브", "https://www.youtube.com", "https://www.youtube.com/results?search_query={}"),
    ("네이버", "naver"): ("네이버", "https://www.naver.com", "https://search.naver.com/search.naver?query={}"),
    ("구글", "google"): ("구글", "https://www.google.com", "https://www.google.com/search?q={}"),
    ("지메일", "gmail", "구글메일"): ("지메일", "https://mail.google.com", None),
    ("넷플릭스", "netflix"): ("넷플릭스", "https://www.netflix.com", None),
    ("나무위키", "namuwiki"): ("나무위키", "https://namu.wiki", "https://namu.wiki/Search?q={}"),
    ("쿠팡", "coupang"): ("쿠팡", "https://www.coupang.com", "https://www.coupang.com/np/search?q={}"),
    ("깃허브", "github"): ("깃허브", "https://github.com", None),
    ("치지직", "chzzk"): ("치지직", "https://chzzk.naver.com", None),
    ("트위치", "twitch"): ("트위치", "https://www.twitch.tv", None),
    ("네이버지도", "카카오맵", "지도"): ("지도", "https://map.naver.com", "https://map.naver.com/p/search/{}"),
}
# Web services that are usually not an installed app: opened in the browser ONLY when no app matched (an installed
# Claude / Notion app still wins). 2026-11-22: '재미나이 좀 열어줘' -> "'재미나이'라는 앱은 없네요 … 열어드릴까요?"
WEB_FALLBACK = {
    ("제미나이", "재미나이", "제미니", "구글제미나이", "gemini", "googlegemini"): ("제미나이", "https://gemini.google.com"),
    ("챗지피티", "챗gpt", "지피티", "chatgpt", "gpt"): ("챗GPT", "https://chatgpt.com"),
    ("클로드", "claude"): ("클로드", "https://claude.ai"),
    ("코파일럿", "copilot"): ("코파일럿", "https://copilot.microsoft.com"),
    ("퍼플렉시티", "perplexity"): ("퍼플렉시티", "https://www.perplexity.ai"),
    ("노션", "notion"): ("노션", "https://www.notion.so"),
    ("파파고", "papago"): ("파파고", "https://papago.naver.com"),
    ("구글드라이브", "드라이브", "googledrive"): ("구글 드라이브", "https://drive.google.com"),
}


def open_web_fallback(query: str, dry_run: bool) -> int | None:
    """The service's web page when the name is a known web service and no installed app matched; None otherwise."""
    low = re.sub(r"\s+", "", query.lower())
    low = _WEB_FILLER.sub("", low)
    for names, (display, url) in WEB_FALLBACK.items():
        if any(low == n or low.startswith(n) for n in names):
            if dry_run:
                print(f"[dry-run] {display} -> {url} (설치된 앱이 없어서 웹으로)")
                return 0
            _open_web(url)
            print(f"{display}는 이 PC에 앱이 없어서 웹으로 열었어요.")
            return 0
    return None


_WEB_FILLER = re.compile(r"(에서|으로|로|좀|틀어|켜|열어|보여|검색|찾아|줘|주세요|영상|동영상|사이트|홈페이지|들어가)+")


_URL = re.compile(r"^(?:https?://)?(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:[/?#]\S*)?$", re.I)
_YT_HANDLE = re.compile(r"^(?:유튜브|youtube|유투브)\s*(?:에서\s*)?(@[\w.\-가-힣]+)", re.I)


def _open_web(url: str) -> None:
    """Open the page in the default browser AND put that browser window in front. os.startfile alone only adds a
    tab: the window stayed behind whatever the user had in front (04:23 '연합뉴스 유튜브': said, not shown)."""
    import ctypes
    before = {w["hwnd"]: w["title"] for w in _windows() if w["name"] in BROWSERS}
    os.startfile(url)
    target = None
    for _ in range(15):                  # wait until the browser shows the new page (title changes / new window)
        time.sleep(0.3)
        wins = [w for w in _windows() if w["name"] in BROWSERS]   # EnumWindows: top of the z-order first
        changed = [w for w in wins if before.get(w["hwnd"]) != w["title"]]
        if changed:
            target = changed[0]["hwnd"]
            break
        if wins:
            target = wins[0]["hwnd"]
    if not target:
        return
    for _ in range(2):                   # focusing too early can be undone by the browser handling the URL
        _focus(target)
        time.sleep(0.5)
        if ctypes.windll.user32.GetForegroundWindow() == target:
            return


def open_url(query: str, dry_run: bool) -> int | None:
    """A web address ('https://www.youtube.com/@wepoll_original', 'youtube.com/@x', 'www.naver.com') or a YouTube
    handle ('유튜브 @wepoll_original') opens as that page. Before this, 'youtube.com/@x' was read as '유튜브' +
    search terms '.com/@x', so asking for a channel only ever opened a search page."""
    raw = query.strip().strip("'\"")
    m = _YT_HANDLE.match(raw)
    url = f"https://www.youtube.com/{m.group(1)}" if m else (raw if _URL.match(raw) else None)
    if not url:
        return None
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    if dry_run:
        print(f"[dry-run] 웹 페이지 -> {url}")
        return 0
    _open_web(url)                                           # default browser, window in front
    print(f"{url} 페이지를 브라우저로 열었어요.")
    return 0


def open_website(query: str, dry_run: bool) -> int | None:
    """'유튜브' -> youtube.com; '유튜브에서 고양이 영상' -> a YouTube search. None if no site is named."""
    from urllib.parse import quote_plus
    direct = open_url(query, dry_run)
    if direct is not None:
        return direct
    raw = query.strip()
    low = raw.lower().replace(" ", "")
    for names, (display, home, search) in WEB_SITES.items():
        hit = next((n for n in names if low.startswith(n)), None)
        if not hit:
            continue
        rest = raw[raw.lower().find(hit[:2]) + len(hit):] if raw.lower().find(hit[:2]) >= 0 else ""
        terms = _WEB_FILLER.sub(" ", rest).strip()
        url = search.format(quote_plus(terms)) if (search and terms) else home
        if dry_run:
            print(f"[dry-run] {display} -> {url}")
            return 0
        _open_web(url)                                       # default browser, window in front
        print(f"{display}" + (f"에서 '{terms}' 검색 결과를" if search and terms else "를") + " 브라우저로 열었어요.")
        return 0
    return None


def open_app(query: str, dry_run: bool = False) -> int:
    from difflib import SequenceMatcher
    site = open_website(query, dry_run)
    if site is not None:
        return site
    q = _okey(query)
    if not q:
        print("무엇을 열지 이름을 알려 주세요.")
        return 1
    cands = []                                                  # (display name, kind, target, proof process)
    for names, target, proof in BUILTIN:
        cands += [(names[0] + " (Windows 기본 앱)", "builtin", target, proof, _okey(n)) for n in names]
    for g in all_entries():
        label = f"{g['name']} ({g['store']} 게임)"
        cands.append((label, "game", g["name"], None, _okey(g["name"])))
        gk = _okey(g["name"])
        for ko, en in KO_ALIASES.items():       # Korean spellings too, so ASR slips ('좀보이들') still match by sound
            if len(en) >= 5 and en in gk:
                cands.append((label, "game", g["name"], None, ko))
    for name, appid in start_apps():
        cands.append((name, "startapp", f"shell:AppsFolder\\{appid}", None, _okey(name)))
    exact = [c for c in cands if c[4] == q]
    partial = [c for c in cands if len(q) >= 3 and c[4] and
               (q in c[4] or (c[4] in q and len(c[4]) >= max(4, 0.75 * len(q))))]   # 'notepad' ≠ 'notepad++'
    if exact:
        hits = exact
    elif partial:
        hits = partial
    else:
        jq = _jamo(q)
        hangul = bool(re.search(r"[가-힣]", q))           # spelling slips are an ASR thing (Korean); be strict on English
        scored = sorted(((SequenceMatcher(None, jq, _jamo(c[4])).ratio(), c) for c in cands if c[4]), key=lambda x: -x[0])
        hits = [c for s, c in scored if s >= (0.7 if hangul else 0.85)][:1]
        if not hits:                                     # by sound: '파세오' / 'PASIO' -> Paseo
            name, sim = _sound_match(query, [c[0] for c in cands])
            if name:
                hits = [c for c in cands if c[0] == name][:1]
                print(f"('{query}'은(는) '{name}'와 소리가 가장 비슷해서 그걸 열어요)")
        if not hits:
            near = []
            for s, c in scored:
                if c[0] not in near:
                    near.append(c[0])
                if len(near) == 3:
                    break
            web = open_web_fallback(query, dry_run)
            if web is not None:
                return web
            print(f"'{query}'와 맞는 앱을 이 PC에서 찾지 못했어요. 비슷한 설치된 앱: {', '.join(near)}")
            return 1
    # the same app seen twice (built-in + its Start-menu entry, a game + its shortcut): keep the better one
    strong = [c for c in hits if c[1] != "startapp"]
    if any(c[1] == "builtin" for c in hits):
        hits = [c for c in hits if c[1] == "builtin"]
    elif strong:
        keys = {c[4] for c in strong}
        hits = strong + [c for c in hits if c[1] == "startapp" and c[4] not in keys and
                         not any(k in c[4] or c[4] in k for k in keys) and "steam://" not in c[2]]
    unique = list(dict.fromkeys(c[0] for c in hits))
    if len(unique) > 1:
        print("어느 걸 열까요? " + ", ".join(unique[:5]))
        return 2
    display, kind, target, proof = hits[0][:4]
    if kind == "game":
        return launch(target, dry_run)
    if dry_run:
        print(f"[dry-run] {display} -> {target}")
        return 0
    # Watch the windows instead of the process list: it shows the new window (or the new tab in a running Notepad)
    # and lets us put it in front. Before, the window opened behind whatever was in front (04:46 '메모장 열어줘'),
    # and polling Get-Process every 1.5 s cost up to 7 s.
    before = {w["hwnd"]: w["title"] for w in _windows()}
    proof_key = (proof or "").lower()
    title_key = display.split(" (")[0].lower()               # Store apps run in ApplicationFrameHost: '계산기'
    os.startfile(target)
    for _ in range(25):
        time.sleep(0.3)
        fresh = [w for w in _windows() if before.get(w["hwnd"]) != w["title"]
                 and (not proof_key or proof_key in w["name"] or proof_key in w["title"].lower()
                      or title_key in w["title"].lower())]
        if fresh:
            _focus(fresh[0]["hwnd"])
            print(f"{display} 열었어요.")
            return 0
    if proof_key:                                            # already open, nothing changed: show the existing one
        same = [w for w in _windows() if proof_key in w["name"]]
        if same:
            _focus(same[0]["hwnd"])
            print(f"{display} 창을 앞으로 띄웠어요.")
            return 0
    print(f"{display} 실행을 요청했어요.")
    return 0


# ── close: the opposite of open (website tab, app window or game) ──
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "whale.exe", "opera.exe", "brave.exe"}
SITE_TITLES = {"유튜브": ["YouTube", "유튜브"], "네이버": ["NAVER", "네이버"], "구글": ["Google"], "지메일": ["Gmail"],
               "넷플릭스": ["Netflix", "넷플릭스"], "나무위키": ["나무위키"], "쿠팡": ["쿠팡", "Coupang"],
               "깃허브": ["GitHub"], "치지직": ["CHZZK", "치지직"], "트위치": ["Twitch"], "지도": ["지도", "Map"]}


def _windows() -> list[dict]:
    """Visible top-level windows: hwnd, title, exe name, pid."""
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        h = kernel32.OpenProcess(0x1000, False, pid.value)             # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            pbuf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, pbuf, ctypes.byref(size)):
                exe = pbuf.value
            kernel32.CloseHandle(h)
        out.append({"hwnd": hwnd, "title": buf.value, "exe": exe, "name": os.path.basename(exe).lower(), "pid": pid.value})
        return True
    user32.EnumWindows(cb, 0)
    return out


def _focus(hwnd: int) -> bool:
    """Bring the window to the front; True only if it really is the foreground window now (keys go there)."""
    import ctypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    for attempt in range(3):
        user32.keybd_event(0x12, 0, 0, 0)                                # Alt tap: lets us take the foreground
        user32.keybd_event(0x12, 0, 2, 0)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)                                   # SW_RESTORE (only if minimized)
        if attempt:                                                      # stubborn: borrow the foreground thread's input
            fg = user32.GetForegroundWindow()
            a, b = user32.GetWindowThreadProcessId(fg, None), kernel32.GetCurrentThreadId()
            user32.AttachThreadInput(b, a, True)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.AttachThreadInput(b, a, False)
        else:
            user32.SetForegroundWindow(hwnd)
        time.sleep(0.3)
        if user32.GetForegroundWindow() == hwnd:
            return True
    # Windows' foreground lock refused all of the above when we run in the background (voice app / agent); a
    # minimize + restore is shown in front (04:25 test: Firefox stayed behind Notepad until this). SW_RESTORE
    # returns a maximized window to maximized.
    user32.ShowWindow(hwnd, 6)                                           # SW_MINIMIZE
    time.sleep(0.25)
    user32.ShowWindow(hwnd, 9)                                           # SW_RESTORE
    time.sleep(0.4)
    return user32.GetForegroundWindow() == hwnd


def _title(hwnd: int) -> str | None:
    import ctypes
    user32 = ctypes.windll.user32
    if not user32.IsWindow(hwnd):
        return None
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _ctrl_w() -> None:
    import ctypes
    user32 = ctypes.windll.user32
    for vk, flags in ((0x11, 0), (0x57, 0), (0x57, 2), (0x11, 2)):     # Ctrl down, W down, W up, Ctrl up
        user32.keybd_event(vk, 0, flags, 0)
    time.sleep(0.4)


def _wm_close(hwnd: int) -> None:
    import ctypes
    ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)                # WM_CLOSE: polite, apps may ask to save


def close_app(query: str, dry_run: bool = False) -> int:
    wins = _windows()
    q = query.lower().replace(" ", "")
    # 1) a website: close the browser tab showing it (Ctrl+W on that window), never the whole browser
    for names, (display, _home, _search) in WEB_SITES.items():
        if any(q.startswith(n) for n in names):
            keys = SITE_TITLES.get(display, [display])
            tabs = [w for w in wins if w["name"] in BROWSERS and any(k.lower() in w["title"].lower() for k in keys)]
            if not tabs:
                print(f"열려 있는 {display} 창(현재 보이는 탭)을 찾지 못했어요. 다른 탭 뒤에 있으면 그 탭을 먼저 띄워야 해요.")
                return 1
            if dry_run:
                print(f"[dry-run] {display} 탭 닫기: " + " | ".join(w["title"][:50] for w in tabs))
                return 0
            # Close the front tab while it still shows the site: several YouTube tabs in one window used to stop
            # after one Ctrl+W ('아직 열려 있어요'), and keys are only sent once the window really is in front.
            closed, no_focus = 0, False
            showing = lambda h: (t := _title(h)) is not None and any(k.lower() in t.lower() for k in keys)
            for w in tabs:
                for _ in range(10):
                    if not showing(w["hwnd"]):
                        break
                    if not _focus(w["hwnd"]):
                        no_focus = True
                        break
                    _ctrl_w()
                    closed += 1
                    time.sleep(0.4)
            left = [w for w in tabs if showing(w["hwnd"])]
            if not left:
                print(f"{display} 탭을 닫았어요." + (f" (탭 {closed}개)" if closed > 1 else ""))
                return 0
            print(f"{display} 탭 {closed}개를 닫았지만 아직 {display}가 보이는 창이 있어요."
                  + (" 브라우저 창을 앞으로 가져오지 못했어요." if no_focus else ""))
            return 3
    # 2) a game: windows of processes inside its install folder
    games = find_game(query)
    targets, display = [], query
    if len(games) == 1 and games[0]["dir"]:
        display = games[0]["name"]
        targets = [w for w in wins if w["exe"].lower().startswith(games[0]["dir"].lower())]
    # 3) an app: built-in process names, else window titles containing the name
    if not targets:
        for names, target, proof in BUILTIN:
            if any(_okey(n) == _okey(query) or _okey(n) in _okey(query) for n in names):
                display = names[0]
                exe = (proof or target.split(".")[0]).lower()
                targets = [w for w in wins if w["name"].startswith(exe.lower()) or names[0] in w["title"]
                           or (proof and proof.lower() in w["title"].lower())]
                break
    if not targets:
        key = _okey(query)
        targets = [w for w in wins if key and (key in _okey(w["title"]) or key in _okey(w["name"].replace(".exe", "")))
                   and w["name"] not in ("explorer.exe",)]
    if not targets:                                      # by sound: '파세오 꺼 줘' -> the Paseo window
        procs = {w["name"].replace(".exe", ""): w for w in wins if w["name"] not in ("explorer.exe",)}
        name, _sim = _sound_match(query, list(procs) + [w["title"] for w in wins])
        if name:
            targets = [w for w in wins if w["name"].replace(".exe", "") == name or w["title"] == name]
            display = name
    if not targets:
        print(f"'{query}'(으)로 열려 있는 창을 찾지 못했어요.")
        return 1
    if dry_run:
        print(f"[dry-run] 닫을 창: " + " | ".join(f"{w['title'][:40]} ({w['name']})" for w in targets))
        return 0
    for w in targets:
        _wm_close(w["hwnd"])
    time.sleep(1.5)
    left = [w for w in _windows() if w["hwnd"] in {t["hwnd"] for t in targets}]
    if left:
        print(f"{display} 창에 닫기를 요청했어요. 저장할지 묻는 창이 떠 있으면 직접 골라 주세요.")
    else:
        print(f"{display} 닫았어요.")
    return 0


# ── YouTube: play a channel's newest upload ──
# The agent used to open the channel's video list (nothing played) or guess a video from stale web-search results
# (65 s, not necessarily the newest). The channel's own RSS feed lists its uploads newest first.
_YT_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "youtube_channels.json")
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
       "Accept-Language": "ko-KR,ko;q=0.9"}


def _http(url: str) -> str:
    import urllib.request
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8", "replace")


def _yt_channel(query: str) -> tuple[str, str] | None:
    """(channel id, channel name) from '@handle', a channel URL, a 'UC…' id, or a spoken name ('위폴')."""
    import json as _json
    from urllib.parse import quote_plus
    q = query.strip().strip("'\"")
    q = re.sub(r"^(유튜브|youtube|유투브)\s*(에서|채널)?\s*", "", q, flags=re.I)
    q = re.sub(r"\s*(채널|유튜브|youtube|의|최신|영상|동영상)+$", "", q, flags=re.I).strip()
    try:
        cache = _json.load(open(_YT_CACHE, encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    key = q.lower()
    if key in cache:
        return tuple(cache[key])
    m = re.search(r"(UC[\w-]{22})", q)
    if m:
        cid, name = m.group(1), q
    else:
        if re.match(r"^(https?://|www\.|youtube\.com/|@)", q, re.I):
            url = q if q.startswith("http") else "https://www.youtube.com/" + q.split("youtube.com/")[-1].lstrip("/")
        else:                                            # a name: YouTube's own channel search, first result
            url = "https://www.youtube.com/results?search_query=" + quote_plus(q) + "&sp=EgIQAg%3D%3D"
        html = _http(url)
        m = re.search(r'"channelId":"(UC[\w-]{22})"', html) or re.search(r'"externalId":"(UC[\w-]{22})"', html)
        if not m:
            return None
        cid = m.group(1)
        t = re.search(r'"title":\{"simpleText":"([^"]+)"', html) or re.search(r'<meta property="og:title" content="([^"]+)"', html)
        name = t.group(1) if t else q
    cache[key] = [cid, name]
    try:
        _json.dump(cache, open(_YT_CACHE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except OSError:
        pass
    return cid, name


_SHORTS_WORD = re.compile(r"(숏츠|쇼츠|숏폼|shorts?)", re.I)
_KIND_KO = {"videos": "동영상", "shorts": "숏츠", "all": "영상"}


def youtube_latest(query: str, dry_run: bool = False, kind: str | None = None) -> int:
    """kind: 'videos' (동영상 - regular uploads only, the default), 'shorts' (숏츠), or 'all'. Each channel has
    per-type upload playlists: UULF… = regular videos (no Shorts, no lives), UUSH… = Shorts."""
    import html as _html
    if kind is None:
        kind = "shorts" if _SHORTS_WORD.search(query) else "videos"
    query = _SHORTS_WORD.sub("", query).strip()
    try:
        ch = _yt_channel(query)
        if not ch:
            print(f"'{query}' 유튜브 채널을 찾지 못했어요. 채널 주소(@핸들)를 알려 주세요.")
            return 1
        cid, name = ch
        src = {"videos": f"playlist_id=UULF{cid[2:]}", "shorts": f"playlist_id=UUSH{cid[2:]}",
               "all": f"channel_id={cid}"}[kind]
        feed = _http(f"https://www.youtube.com/feeds/videos.xml?{src}")
    except Exception as exc:
        if kind != "all" and "404" in str(exc):          # no playlist of that type: the channel has none
            print(f"{query} 채널에는 올라온 {_KIND_KO[kind]}이 없어요.")
            return 1
        print(f"유튜브에서 '{query}' 채널 정보를 가져오지 못했어요 ({type(exc).__name__}).")
        return 1
    author = re.search(r"<author>\s*<name>(.*?)</name>", feed, re.S)   # the channel's real name (the page's
    if author:                                                         # first 'title' can be a popup text)
        name = _html.unescape(author.group(1))
    entry = re.search(r"<entry>(.*?)</entry>", feed, re.S)
    if not entry:
        print(f"{name} 채널에 올라온 {_KIND_KO[kind]}을 찾지 못했어요.")
        return 1
    vid = re.search(r"<yt:videoId>([\w-]+)</yt:videoId>", entry.group(1)).group(1)
    title = _html.unescape(re.search(r"<title>(.*?)</title>", entry.group(1), re.S).group(1))
    date = re.search(r"<published>(\d{4})-(\d\d)-(\d\d)", entry.group(1))
    when = f"{int(date.group(2))}월 {int(date.group(3))}일에 올라온 " if date else ""
    url = f"https://www.youtube.com/{'shorts/' if kind == 'shorts' else 'watch?v='}{vid}"
    if dry_run:
        print(f"[dry-run] {name} 최신 {_KIND_KO[kind]}: {title} ({date.group(0)[11:] if date else '?'}) -> {url}")
        return 0
    _open_web(url)
    print(f"{name} 채널의 최신 {_KIND_KO[kind]}, {when}'{title}'을(를) 재생했어요.")
    return 0


def youtube_channel(query: str, dry_run: bool = False) -> int:
    """Open a channel's page by its spoken name ('위폴'), @handle or URL. Saves the agent a web search plus a
    second model pass over the results (04:13: 77 s of an 86 s turn); the name -> id lookup is cached."""
    try:
        ch = _yt_channel(query)
    except Exception as exc:
        print(f"유튜브에서 '{query}' 채널 정보를 가져오지 못했어요 ({type(exc).__name__}).")
        return 1
    if not ch:
        print(f"'{query}' 유튜브 채널을 찾지 못했어요. 채널 주소(@핸들)를 알려 주세요.")
        return 1
    cid, name = ch
    url = f"https://www.youtube.com/channel/{cid}"
    if dry_run:
        print(f"[dry-run] {name} 채널 -> {url}")
        return 0
    _open_web(url)
    print(f"{query} 유튜브 채널을 열었어요.")
    return 0


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", default="games",
                    choices=["games", "apps", "launch", "open", "close", "latest", "channel", "size"])
    ap.add_argument("name", nargs="?", default="")
    ap.add_argument("--filter", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kind", choices=["videos", "shorts", "all"], default=None)
    a = ap.parse_args()
    if a.mode == "launch":
        sys.exit(launch(a.name or a.filter, a.dry_run))
    if a.mode == "open":
        sys.exit(open_app(a.name or a.filter, a.dry_run))
    if a.mode == "close":
        sys.exit(close_app(a.name or a.filter, a.dry_run))
    if a.mode == "latest":
        sys.exit(youtube_latest(a.name or a.filter, a.dry_run, a.kind))
    if a.mode == "channel":
        sys.exit(youtube_channel(a.name or a.filter, a.dry_run))
    if a.mode == "size":
        sys.exit(game_size(a.name or a.filter))
    if a.mode == "apps":
        apps = [e for e in uninstall_entries() if a.filter.lower() in (e["name"] + e["publisher"]).lower()]
        print(f"설치된 프로그램 {len(apps)}개" + (f" ('{a.filter}' 포함)" if a.filter else ""))
        for e in apps:
            print(f"- {e['name']}" + (f" {e['version']}" if e["version"] else "") + (f" ({e['publisher']})" if e["publisher"] else ""))
        return
    steam, epic, xbox = steam_games(), epic_games(), xbox_games()
    others = other_games(set(steam) | set(epic) | set(xbox))
    total = len(steam) + len(epic) + len(xbox) + len(others)
    print(f"설치된 게임 {total}개")
    for label, items in (("Steam", steam), ("Epic Games", epic), ("Xbox/Microsoft Store", xbox), ("기타", others)):
        if items:
            print(f"[{label}] " + ", ".join(ko_name(i) for i in items))


if __name__ == "__main__":
    main()
