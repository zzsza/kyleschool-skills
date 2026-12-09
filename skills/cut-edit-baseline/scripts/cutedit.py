"""컷편집 베이스라인 : 무음 자르기, 확인본, 피드백 페이지.

필요한 것은 ffmpeg(6 이상)와 Python 3.9 이상뿐이다. 받아쓰기는 transcribe.py(선택)가 맡는다.

컷 지점은 받아쓰기 단어 시각이 아닌 소리 크기로 정한다. 받아쓰기 단어 시각은 0.3초 넘게 밀리기도 해서
그대로 자르면 말끝이 잘린다. 받아쓰기는 사람과 Claude가 "무슨 말을 했는지" 읽는 데만 쓴다.

명령
  analyze  <원본.mp4> <작업폴더> [--start 초] [--duration 초]
  build    <작업폴더>
  render   <작업폴더> [--final <출력.mp4>]
  review   <작업폴더> [--port 6812]
  wait     <작업폴더>
  view     <작업폴더>            받아쓰기를 나중에 했을 때 islands_view.txt 다시 만들기
  gaps     <작업폴더> <섬 번호>  섬 안의 틈(cut 끝점 후보)
"""
import argparse
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRAME = 0.01            # 음량을 재는 단위(초)
DEFAULTS = {            # rules.md의 시작값과 같다. edit_decisions.json의 "settings"로 바꾼다
    "min_gap": 0.4,     # 이보다 길게 조용하면 자른다(초)
    "pad": 0.05,        # 말 앞뒤에 남기는 여백(초)
    "tail_search": 0.15,  # 말꼬리, 말머리가 작게 이어지는지 더 찾아보는 길이(초)
    "min_island": 0.12,   # 이보다 짧은 소리 덩어리는 잡음으로 본다(초). 박수 후보는 따로 표시
    "sentence_pause": 0.15,  # 원래 쉼이 길었던 곳에 남기는 쉼(초). 다 자르면 문장이 붙어 들린다
}


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


def filter_script_args(path):
    """필터를 파일에서 읽는 옵션. ffmpeg 7부터 -/filter_complex를 쓰고 예전 옵션은 지원 중단 예정이다."""
    out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout
    m = re.search(r"ffmpeg version n?(\d+)", out)
    major = int(m.group(1)) if m else 7          # 직접 빌드한 버전 이름(N-xxxxx)은 최신으로 본다
    return ["-/filter_complex", str(path)] if major >= 7 else ["-filter_complex_script", str(path)]


def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,r_frame_rate,avg_frame_rate,duration",
         "-show_entries", "format=duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True).stdout
    info = json.loads(out)
    fps, rate, avg = 30.0, "30", None
    ends = [float(info["format"]["duration"])]
    for s in info.get("streams", []):
        if s.get("codec_type") == "video":
            num, den = s["r_frame_rate"].split("/")
            if float(den):
                fps, rate = float(num) / float(den), s["r_frame_rate"]
            an, ad = s.get("avg_frame_rate", "0/0").split("/")
            avg = float(an) / float(ad) if float(ad) else fps
        if s.get("codec_type") in ("video", "audio") and s.get("duration") not in (None, "N/A"):
            ends.append(float(s["duration"]))
    # 영상과 소리 중 짧은 쪽을 끝으로 본다. 넘어서 자르면 확인본 길이가 예상과 어긋난다
    return {"duration": min(ends), "fps": fps, "rate": rate,
            "vfr": avg is not None and abs(avg - fps) / fps > 0.01}   # 평균과 표시 프레임률이 1% 넘게 다르면 가변


def load_json(path, default):
    return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else default


def save_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def fmt(t):
    return f"{int(t // 60)}:{t % 60:05.2f}"


# ---------------------------------------------------------------- analyze

def measure_levels(wav, out_txt):
    """10ms마다 RMS, 피크(dBFS)를 ffmpeg astats로 잰다."""
    run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-af",
         "asetnsamples=n=160:p=0,astats=metadata=1:reset=1:measure_perchannel=none:"
         f"measure_overall=RMS_level+Peak_level,ametadata=mode=print:file={out_txt.name}",
         "-f", "null", "-"], cwd=out_txt.parent)
    rms, peak = [], []
    for line in out_txt.read_text().splitlines():
        if "RMS_level=" in line:
            v = line.split("=")[1]
            rms.append(-100.0 if "inf" in v else max(float(v), -100.0))
        elif "Peak_level=" in line:
            v = line.split("=")[1]
            peak.append(-100.0 if "inf" in v else max(float(v), -100.0))
    return rms, peak


def find_islands(rms, peak, offset, s):
    """소리가 큰 10ms 칸을 이어 '소리 덩어리(섬)'로 만든다. 섬 번호가 편집 결정의 기준이다."""
    ordered = sorted(rms)
    noise = ordered[int(len(ordered) * 0.10)]          # 하위 10%를 바닥 잡음으로 본다
    loud = min(max(-38.0, noise + 12), -28.0)          # 말소리로 보는 기준. 조용한 방이면 -38dB
    quiet = noise + 6                                  # 말꼬리 탐색을 멈추는 기준
    gap_frames = int(round(s["min_gap"] / FRAME))
    runs, start, last = [], None, None
    for i, v in enumerate(rms):
        if v >= loud:
            if start is None:
                start = i
            elif i - last > gap_frames:
                runs.append((start, last))
                start = i
            last = i
    if start is not None:
        runs.append((start, last))
    islands = []
    for a, b in runs:
        dur = (b - a + 1) * FRAME
        pk = max(peak[a:b + 1])
        kind = "speech"
        if dur < s["min_island"]:
            kind = "clap?" if pk > -20 else "noise"
        elif dur < 0.25 and pk > -12:
            kind = "clap?"
        islands.append({"id": len(islands), "s": round(offset + a * FRAME, 3),
                        "e": round(offset + (b + 1) * FRAME, 3), "peak": round(pk, 1), "kind": kind})
    return islands, {"noise_db": round(noise, 1), "loud_db": round(loud, 1), "quiet_db": round(quiet, 1)}


def cmd_analyze(args):
    src = Path(args.source).resolve()
    wd = Path(args.workdir).resolve()
    wd.mkdir(parents=True, exist_ok=True)
    info = probe(src)
    if info["vfr"]:
        sys.exit("가변 프레임률 영상입니다(휴대폰, 화면 녹화에 흔함). 그대로 자르면 화면과 소리가 어긋납니다.\n"
                 f"먼저 고정 프레임률로 바꾼 파일을 원본/에 만들고 그 파일로 다시 analyze하세요.\n"
                 f'  ffmpeg -i "{src}" -fps_mode cfr -r 30 -c:v libx264 -crf 18 -c:a copy "{src.with_name(src.stem + "_30fps.mp4")}"')
    start = args.start or 0.0
    duration = min(args.duration or 1e9, info["duration"] - start)   # 원본보다 길게 주면 원본 끝까지
    wav = wd / "audio16k.wav"
    t0 = time.time()
    run(["ffmpeg", "-v", "error", "-y", "-ss", str(start), "-t", str(duration), "-i", str(src),
         "-vn", "-ac", "1", "-ar", "16000", str(wav)])
    rms, peak = measure_levels(wav, wd / "levels.txt")
    s = dict(DEFAULTS, **load_json(wd / "edit_decisions.json", {}).get("settings", {}))
    islands, levels = find_islands(rms, peak, start, s)
    meta = {"source": str(src), "start": start, "duration": round(duration, 3), "fps": info["fps"], "rate": info["rate"],
            "levels": levels}
    save_json(wd / "meta.json", meta)
    save_json(wd / "islands.json", islands)
    save_json(wd / "levels.json", {"offset": start, "frame": FRAME, "rms": [round(v, 1) for v in rms]})
    if not (wd / "edit_decisions.json").exists():
        save_json(wd / "edit_decisions.json",
                  {"drop": {}, "cut": [], "keep": [], "hold": {}, "settings": {}})
    write_view(wd)
    speech = [x for x in islands if x["kind"] == "speech"]
    print(f"분석 끝({time.time() - t0:.1f}초) : 섬 {len(islands)}개(말소리 {len(speech)}, "
          f"박수 후보 {sum(x['kind'] == 'clap?' for x in islands)}), 바닥 잡음 {levels['noise_db']}dB, "
          f"말소리 기준 {levels['loud_db']}dB")
    print(f"다음 : transcribe.py로 받아쓰기(선택) => islands_view.txt 읽기 => edit_decisions.json => build")


def write_view(wd):
    """섬 한 줄에 번호, 원본 시각, 받아쓰기를 적는다. Claude와 사람이 이 파일로 리테이크를 찾는다."""
    islands = load_json(wd / "islands.json", [])
    words = load_json(wd / "words.json", [])
    lines = ["# 번호 | 원본 시각 | 길이 | 종류 | 받아쓰기(transcribe.py를 돌렸을 때)"]
    owner = {}
    for wi, w in enumerate(words):                    # 단어마다 가장 많이 겹치는 섬, 없으면 가장 가까운 섬
        best = max(islands, key=lambda x: (min(w["e"], x["e"]) - max(w["s"], x["s"]),
                                           -abs((x["s"] + x["e"]) / 2 - (w["s"] + w["e"]) / 2)), default=None)
        if best is not None:
            owner.setdefault(best["id"], []).append(w["w"])
    for isl in islands:
        text = " ".join(owner.get(isl["id"], []))
        mark = {"speech": "", "clap?": "👏박수?", "noise": "(잡음)"}[isl["kind"]]
        if words and isl["kind"] == "speech" and not text:
            mark = "(말 없음 : 숨, 헛기침?)"
        lines.append(f"#{isl['id']:03d} | {fmt(isl['s'])}-{fmt(isl['e'])} | {isl['e'] - isl['s']:.2f}s | "
                     f"{mark} | {text}")
    (wd / "islands_view.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- build

def cmd_build(args):
    wd = Path(args.workdir).resolve()
    meta = load_json(wd / "meta.json", None)
    if meta is None:
        sys.exit("meta.json이 없습니다. analyze를 먼저 실행하세요.")
    islands = load_json(wd / "islands.json", [])
    lv = load_json(wd / "levels.json", {})
    dec = load_json(wd / "edit_decisions.json", {})
    s = dict(DEFAULTS, **dec.get("settings", {}))
    rms, off = lv["rms"], lv["offset"]
    quiet = meta["levels"]["quiet_db"]
    fps = meta["fps"]
    end_all = meta["start"] + meta["duration"]

    def level(t):
        i = int(round((t - off) / FRAME))
        return rms[i] if 0 <= i < len(rms) else -100.0

    def extend(t, direction):
        """말꼬리(뒤), 말머리(앞)가 작게 이어지면 조용해질 때까지 최대 tail_search만큼 넓힌다."""
        for _ in range(int(s["tail_search"] / FRAME)):
            probe_t = t - FRAME if direction < 0 else t     # 넓히려는 쪽 바로 옆 10ms 칸
            if level(probe_t) < quiet:
                break
            t += direction * FRAME
        return t

    drop = {int(k) for k in dec.get("drop", {})}
    ranges = []
    for isl in islands:
        if isl["kind"] != "speech" or isl["id"] in drop:
            continue
        a = extend(isl["s"], -1) - s["pad"]
        b = extend(isl["e"], +1) + s["pad"]
        hold = float(dec.get("hold", {}).get(str(isl["id"]), 0))
        ranges.append([max(a, meta["start"]), min(b, end_all), hold, isl["id"]])
    for k in dec.get("keep", []):                      # 사람이 남기라고 한 구간(시연 화면 등)
        ranges.append([k["from"], k["to"], 0.0, None])
    ranges.sort()
    merged = []
    for r in ranges:
        if merged and r[0] <= merged[-1][1] + 0.02:
            merged[-1][1] = max(merged[-1][1], r[1])
            merged[-1][2] = max(merged[-1][2], r[2])
        else:
            merged.append(list(r))
    def quietest(t):
        """t 앞뒤 0.2초 안에서 가장 조용한 10ms 칸. 받아쓰기 시각으로 정한 끝점을 말 사이 틈으로 옮긴다."""
        cands = [t + k * FRAME for k in range(-20, 21)]
        return min(cands, key=lambda x: (level(x), abs(x - t)))

    for c in dec.get("cut", []):                       # 사람이 지정한 삭제 구간(리테이크, 피드백)
        moved = {"from": quietest(c["from"]), "to": quietest(c["to"])}
        print(f"  지정 삭제 {c['from']:.2f}~{c['to']:.2f} => {moved['from']:.2f}~{moved['to']:.2f} "
              f"(끝점 소리 {level(moved['from']):.0f}dB, {level(moved['to']):.0f}dB) {c.get('why', '')}")
        if max(level(moved["from"]), level(moved["to"])) > -45:
            print("    ⚠ 끝점이 말 중간입니다. gaps로 틈을 찾아 다시 고르세요")
        c = moved
        out = []
        for a, b, h, i in merged:
            if c["to"] <= a or c["from"] >= b:
                out.append([a, b, h, i])
                continue
            if c["from"] > a:
                out.append([a, c["from"], 0.0, i])
            if c["to"] < b:
                out.append([c["to"], b, h, i])
        merged = out

    def snap(t, up):
        f = t * fps
        return (math.ceil(f - 1e-6) if up else math.floor(f + 1e-6)) / fps

    last = snap(end_all, False)                       # 원본 끝을 넘는 프레임은 없다
    clips, pos = [], 0.0
    for n, (a, b, h, i) in enumerate(merged):
        a, b = snap(a, False), min(snap(b, True), last)   # 바깥쪽으로 맞춰 말머리, 말꼬리를 깎지 않는다
        if b - a < 2 / fps:
            continue
        nxt = merged[n + 1][0] if n + 1 < len(merged) else None
        if h == 0 and nxt is not None and nxt - b >= 0.6:
            h = s["sentence_pause"]                    # 원래 길게 쉰 곳에는 짧은 쉼을 남긴다
        b2 = min(snap(b + h, True), nxt if nxt is not None else last) if h else b
        clip = {"s": round(a, 4), "e": round(b2, 4), "edit_s": round(pos, 4)}
        if b2 > b:
            clip["mute_from"] = round(b, 4)            # 쉼은 화면만 잇고 소리는 끈다(숨소리가 남지 않게)
        clips.append(clip)
        pos += b2 - a
    save_json(wd / "clips.json", clips)
    before = meta["duration"]
    print(f"build 끝 : 구간 {len(clips)}개, {fmt(before)} => {fmt(pos)} "
          f"({(1 - pos / before) * 100:.1f}% 줄임). drop {len(drop)}개, 지정 삭제 {len(dec.get('cut', []))}곳, "
          f"자동 제외(박수 후보, 잡음) {sum(x['kind'] != 'speech' for x in islands)}개")


# ---------------------------------------------------------------- render

def cmd_render(args):
    wd = Path(args.workdir).resolve()
    meta = load_json(wd / "meta.json", None)
    clips = load_json(wd / "clips.json", None)
    if not clips:
        sys.exit("clips.json이 없습니다. build를 먼저 실행하세요.")
    final = args.final is not None
    out = Path(args.final).resolve() if final else wd / "review_preview.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    half = 0.5 / meta["fps"]                              # 프레임 시각과 소수 반올림이 어긋나도 경계 프레임을 놓치지 않게
    expr = "+".join(f"between(t,{c['s'] - half:.4f},{c['e'] - half:.4f})" for c in clips)
    scale = "" if final else ",scale=-2:720"
    script = wd / "render_filter.txt"
    mutes = "+".join(f"between(t,{c['mute_from']:.4f},{c['e']:.4f})" for c in clips if "mute_from" in c)
    mute = f"volume=0:enable='{mutes}'," if mutes else ""
    # 영상 : 프레임 단위로 고른다. 가변 프레임률 원본은 analyze가 경고한다(fps 필터를 앞에 두면 1ms 시간 단위 원본에서 프레임이 빠짐).
    # 소리 : aselect는 1024샘플(약 21ms) 묶음으로 골라서 컷마다 오차가 쌓인다(22분 139컷에서 최대 116ms 어긋남).
    #        atrim으로 샘플 단위로 잘라 이어 붙인다.
    n = len(clips)
    parts = [f"[0:v]select='{expr}',setpts=N/FRAME_RATE/TB{scale}[v]"]
    if n == 1:
        c = clips[0]
        parts.append(f"[0:a]{mute}atrim=start={c['s']:.4f}:end={c['e']:.4f},asetpts=PTS-STARTPTS[a]")
    else:
        parts.append(f"[0:a]{mute}asplit={n}" + "".join(f"[s{i}]" for i in range(n)))
        for i, c in enumerate(clips):
            parts.append(f"[s{i}]atrim=start={c['s']:.4f}:end={c['e']:.4f},asetpts=PTS-STARTPTS[t{i}]")
        parts.append("".join(f"[t{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[a]")
    script.write_text(";\n".join(parts), encoding="utf-8")
    vq = ["-crf", "18", "-preset", "medium"] if final else ["-crf", "28", "-preset", "veryfast"]
    t0 = time.time()
    stop = f"{meta['start'] + meta['duration']:.3f}"     # 분석한 구간 뒤는 읽지 않는다
    run(["ffmpeg", "-v", "error", "-y", "-to", stop, "-i", meta["source"], *filter_script_args(script),
         "-map", "[v]", "-map", "[a]", "-c:v", "libx264", *vq, "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)])
    expected = sum(c["e"] - c["s"] for c in clips)
    info = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json", str(out)],
        check=True, capture_output=True, text=True).stdout)
    lens = {x["codec_type"]: float(x["duration"]) for x in info["streams"] if x.get("duration") not in (None, "N/A")}
    vlen, alen = lens.get("video", 0.0), lens.get("audio", 0.0)
    print(f"{'최종본' if final else '확인본'} 끝({time.time() - t0:.0f}초) : {out}")
    print(f"  예상 {expected:.2f}초, 영상 {vlen:.2f}초({vlen - expected:+.2f}), 소리 {alen:.2f}초({alen - expected:+.2f})")
    if max(abs(vlen - expected), abs(alen - expected)) >= 0.1:
        print("  ⚠ 길이가 0.1초 넘게 다릅니다. 사용자에게 알리세요")
    if not final:
        v = load_json(wd / "review_version.json", {"version": 0})
        save_json(wd / "review_version.json", {"version": v["version"] + 1, "at": time.strftime("%H:%M:%S")})


# ---------------------------------------------------------------- review

def edit_to_source(clips, t):
    for c in clips:
        if c["edit_s"] <= t < c["edit_s"] + (c["e"] - c["s"]):
            return round(c["s"] + (t - c["edit_s"]), 3)
    return round(clips[-1]["e"], 3) if clips else 0.0


def cmd_review(args):
    import http.server
    wd = Path(args.workdir).resolve()
    video = wd / "review_preview.mp4"
    fb_path = wd / "review_feedback.json"

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_video(self):
            size = video.stat().st_size
            a, b = 0, size - 1
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m and (m[1] or m[2]):
                a = int(m[1]) if m[1] else max(size - int(m[2]), 0)
                b = min(int(m[2]), size - 1) if (m[1] and m[2]) else size - 1
                if a > b:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(b - a + 1))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                with open(video, "rb") as f:
                    f.seek(a)
                    left = b - a + 1
                    while left > 0:
                        chunk = f.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass   # 다른 지점으로 넘기면 브라우저가 이전 요청을 끊는다

        def do_GET(self):
            route = self.path.split("?")[0]
            if route == "/":
                body = (HERE / "review.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif route == "/video" and video.exists():
                self.send_video()
            elif route == "/api/state":
                self.send_json({"title": wd.name,
                                "version": load_json(wd / "review_version.json", {"version": 0}),
                                "feedback": load_json(fb_path, {"comments": [], "submitted_at": None})})
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != "/api/feedback":
                self.send_error(404)
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            except (ValueError, json.JSONDecodeError) as e:
                self.send_json({"error": f"요청을 읽지 못했습니다 : {e}"}, 400)
                return
            clips = load_json(wd / "clips.json", [])
            data = load_json(fb_path, {"comments": [], "submitted_at": None})
            old = {str(c.get("id")): c for c in data.get("comments", [])}
            toggled = {str(x) for x in body.get("toggled", [])}

            def status_of(c):
                # 사용자가 이번에 직접 바꾼 상태만 받는다. 새로고침 전의 페이지가 Claude가 쓴 done을 덮어쓰지 않게
                cid = str(c.get("id"))
                if cid in toggled or cid not in old:
                    return c.get("status", "open")
                return old[cid].get("status", "open")
            comments = []
            for c in body.get("comments", []):
                t = float(c.get("t", 0))
                t2 = c.get("t2")
                item = {"id": str(c.get("id")), "t": round(t, 3), "text": str(c.get("text", ""))[:2000],
                        "source_t": edit_to_source(clips, t), "status": status_of(c),
                        "reply": old.get(str(c.get("id")), {}).get("reply", "")}   # 답글은 Claude가 파일에 쓴다
                if t2 is not None:
                    item["t2"] = round(float(t2), 3)
                    item["source_t2"] = edit_to_source(clips, float(t2))
                comments.append(item)
            data["comments"] = comments
            if body.get("submit"):
                data["submitted_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                data["submit_n"] = data.get("submit_n", 0) + 1     # wait는 이 번호로 아직 처리하지 않은 제출을 찾는다
            save_json(fb_path, data)
            self.send_json({"ok": True, "submitted_at": data.get("submitted_at")})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), H)   # 이 컴퓨터에서만 열린다
    print(f"피드백 페이지 : http://127.0.0.1:{args.port}  (끄려면 Ctrl+C)")
    srv.serve_forever()


def cmd_gaps(args):
    """섬 안에서 소리가 잠깐 작아지는 틈을 보여 준다. 섬 일부만 지울 때(cut) 끝점을 여기서 고른다."""
    wd = Path(args.workdir).resolve()
    meta = load_json(wd / "meta.json", None)
    isl = next((x for x in load_json(wd / "islands.json", []) if x["id"] == args.island), None)
    if meta is None or isl is None:
        sys.exit(f"섬 #{args.island}을 찾지 못했습니다. analyze를 먼저 실행했는지 확인하세요.")
    lv = load_json(wd / "levels.json", {})
    rms, off = lv["rms"], lv["offset"]
    words = load_json(wd / "words.json", [])
    limit = meta["levels"]["loud_db"] - 8             # 말소리 기준보다 8dB 작으면 틈으로 본다
    i0, i1 = int(round((isl["s"] - off) / FRAME)), int(round((isl["e"] - off) / FRAME))
    gaps, start = [], None
    for i in range(i0, i1 + 1):
        quiet = i < len(rms) and rms[i] < limit
        if quiet and start is None:
            start = i
        elif not quiet and start is not None:
            if i - start >= 3:                        # 30ms 이상 이어진 틈만
                gaps.append((start, i))
            start = None
    print(f"섬 #{isl['id']:03d} {fmt(isl['s'])}-{fmt(isl['e'])} 안의 틈 {len(gaps)}개 (기준 {limit:.0f}dB 아래, 30ms 이상)")
    print("  가운데 시각을 cut의 from/to로 쓴다. 앞뒤 단어는 받아쓰기 기준이라 0.3초쯤 어긋날 수 있다")
    for a, b in gaps:
        mid = off + (a + b) / 2 * FRAME
        before = [w["w"] for w in words if w["e"] <= mid + 0.3 and w["e"] > mid - 2][-2:]
        after = [w["w"] for w in words if w["s"] >= mid - 0.3 and w["s"] < mid + 2][:2]
        print(f"  {mid:8.2f}초 ({fmt(mid)}) 길이 {(b - a) * FRAME:.2f}s, 가장 작은 소리 {min(rms[a:b]):.0f}dB"
              f"  | {' '.join(before)} / {' '.join(after)}")


def cmd_wait(args):
    """제출 버튼이 눌릴 때까지 기다렸다가 열린 의견을 출력하고 끝난다. Claude가 백그라운드로 돌린다."""
    wd = Path(args.workdir).resolve()
    fb = wd / "review_feedback.json"
    # 처리한 제출 번호를 파일에 남긴다. 다시 만드는 동안 들어온 제출도 다음 wait가 바로 받는다
    while True:
        data = load_json(fb, {})
        if data.get("submit_n", 0) > data.get("handled_n", 0):
            break
        time.sleep(2)
    data["handled_n"] = data["submit_n"]
    save_json(fb, data)
    cur = data.get("submitted_at")
    opened = [c for c in data.get("comments", []) if c.get("status", "open") == "open"]
    print(f"제출됨 {cur} : 열린 의견 {len(opened)}개")
    for c in opened:
        span = f"{fmt(c['source_t'])}~{fmt(c['source_t2'])}" if "source_t2" in c else fmt(c["source_t"])
        print(f"- [{c['id']}] 원본 {span} (확인본 {fmt(c['t'])}) : {c['text']}")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")   # Windows 기본 인코딩(cp949)으로 내보내면 한글이 깨진다
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze")
    a.add_argument("source")
    a.add_argument("workdir")
    a.add_argument("--start", type=float)
    a.add_argument("--duration", type=float)
    sub.add_parser("build").add_argument("workdir")
    r = sub.add_parser("render")
    r.add_argument("workdir")
    r.add_argument("--final")
    v = sub.add_parser("review")
    v.add_argument("workdir")
    v.add_argument("--port", type=int, default=6812)
    sub.add_parser("wait").add_argument("workdir")
    sub.add_parser("view").add_argument("workdir")
    g = sub.add_parser("gaps")
    g.add_argument("workdir")
    g.add_argument("island", type=int)
    args = p.parse_args()
    if args.cmd == "view":
        write_view(Path(args.workdir).resolve())
        return
    if args.cmd == "gaps":
        cmd_gaps(args)
        return
    {"analyze": cmd_analyze, "build": cmd_build, "render": cmd_render,
     "review": cmd_review, "wait": cmd_wait}[args.cmd](args)


if __name__ == "__main__":
    main()
