# 카일스쿨 Claude Code 스킬

카일스쿨 유튜브 Claude Code 시리즈에서 만들고 쓰는 스킬 모음입니다.

| 스킬 | 하는 일 | 영상 |
|---|---|---|
| `memory-place` | 다시 가고 싶은 곳을 걸어 다니는 3D 공간으로 만들기. 묻기 → 기획안 → 구현 → 고치기 → 공유 | 2편 |
| `cloudflare-deploy` | 만든 페이지를 Cloudflare에 올려 링크를 받은 사람끼리 같이 보기 | 2편 |
| `cut-edit-baseline` | 말하는 영상 컷편집 시작용. 무음, 숨, 리테이크 자르기 → 720p 확인본 → 피드백 페이지에서 의견 → 반영. 고친 내용이 규칙으로 쌓임 | 활용편(컷편집 자동화) |
| `consultant-spec` | 만들고 싶은 것이나 불편한 점을 컨설턴트처럼 정리해서 AI에게 맡길 Spec 파일로 만들기. 문제 한 줄 → 현황 진단 → 문제 쪼개기(로직 트리, MECE) → 먼저 풀 문제 고르기(2x2) → Spec 쓰기 → 사용 후 피드백, 개선 | DevFest 인천 2026 발표 |

## 설치

스킬은 작업할 프로젝트 폴더에 설치합니다. Claude Code를 그 폴더에서 열고 이렇게 말하면 됩니다.

```
https://github.com/zzsza/kyleschool-skills 의 skills 폴더에 있는 스킬을 이 프로젝트의 .claude/skills 폴더에 설치해 줘
```

직접 설치하려면 프로젝트 폴더의 터미널에서 아래 세 줄을 실행합니다.

```bash
git clone https://github.com/zzsza/kyleschool-skills.git
mkdir -p .claude/skills && cp -R kyleschool-skills/skills/* .claude/skills/
rm -rf kyleschool-skills
```

설치한 뒤 Claude Code를 그 프로젝트 폴더에서 새로 열면 스킬이 보입니다. 다른 폴더에서 쓰려면 그 폴더에도 설치합니다.

Antigravity에서는 `.claude/skills` 대신 프로젝트 폴더의 `.agents/skills`에 넣습니다. `consultant-spec`은 질문 창이 없는 도구에서도 글로 물어 가며 진행합니다.

## 쓰는 법

- "다시 가고 싶은 곳 만들어 줘" : `memory-place`가 장소와 사진을 묻고 기획안부터 씁니다.
- "Cloudflare에 올려줘" : `cloudflare-deploy`가 로그인, 배포, 링크 2개(공유 링크, 주인 링크)까지 처리합니다.
- "원본/강의.mp4 컷편집 해줘" : `cut-edit-baseline`이 확인본을 만들고 피드백 페이지 주소를 알려 줍니다. 원본은 프로젝트 폴더의 `원본/`에 넣습니다.
- "이거 만들고 싶은데 어디서부터?" : `consultant-spec`이 문제를 한 줄로 정리하고 쪼갠 뒤 `specs/` 폴더에 Spec 파일을 씁니다. 코드를 몰라도 쓸 수 있습니다.

## 필요한 것

- Claude Code
- 친구와 같이 볼 때만 : Node.js 22 이상(`npx`), Cloudflare 무료 계정
- 컷편집 : ffmpeg(7.1에서 확인), Python 3.9 이상. 받아쓰기까지 하려면 uv

`memory-place`, `cloudflare-deploy`는 Mac과 Windows 11(Git Bash)에서 확인했습니다. `cut-edit-baseline`은 Mac에서 확인했고 Windows는 아직 확인하지 않았습니다.

## 라이선스

MIT
