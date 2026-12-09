# /// script
# requires-python = ">=3.10"
# dependencies = ["faster-whisper>=1.1"]
# ///
"""받아쓰기(선택) : 작업폴더의 audio16k.wav를 받아써서 words.json과 islands_view.txt를 만든다.

  uv run transcribe.py <작업폴더> [--model large-v3-turbo] [--lang ko]

uv가 faster-whisper를 알아서 설치한다. 처음 한 번은 모델(약 1.6GB)을 받는다.
단어 시각은 읽기용이다. 실제 컷 지점은 cutedit.py가 소리 크기로 정한다.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cutedit import load_json, save_json, write_view  # noqa: E402


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("workdir")
    p.add_argument("--model", default="large-v3-turbo")
    p.add_argument("--lang", default="ko")
    args = p.parse_args()
    wd = Path(args.workdir).resolve()
    meta = load_json(wd / "meta.json", None)
    if meta is None:
        sys.exit("meta.json이 없습니다. cutedit.py analyze를 먼저 실행하세요.")
    from faster_whisper import WhisperModel

    t0 = time.time()
    model = WhisperModel(args.model, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(wd / "audio16k.wav"), language=args.lang, beam_size=5,
                                   word_timestamps=True)
    off = meta["start"]
    words = []
    for seg in segments:
        for w in seg.words or []:
            words.append({"w": w.word.strip(), "s": round(off + w.start, 3), "e": round(off + w.end, 3)})
    save_json(wd / "words.json", words)
    write_view(wd)
    print(f"받아쓰기 끝({time.time() - t0:.0f}초) : 단어 {len(words)}개 => islands_view.txt")


if __name__ == "__main__":
    main()
