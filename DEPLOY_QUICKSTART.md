# SignCounter — 10분 배포 & 심사기간 무중단 유지 가이드

공개 GitHub 저장소 → Render Free Web Service → curl 검증 4종 → UptimeRobot 5분 핑 → 제출 문안 URL 치환까지, 이 문서 하나로 끝낸다.

> **전제**
> - 이 폴더(`render.yaml`이 있는 폴더)가 곧 저장소 루트다. `python3 server.py`로 바로 실행되는 표준 라이브러리 전용 앱이며, `requirements.txt`는 주석뿐이라 빌드는 사실상 무동작이다.
> - 준비물: Sign-Speak 시크릿 키(`s8k_sk_...`, `client.sign-speak.com`에서 발급), GitHub 계정, Render 계정(카드 불필요), UptimeRobot 계정.
> - **실제 키는 절대 이 폴더의 파일에 쓰지 않는다.** Render 대시보드 환경변수에만 입력한다. `.env`는 `.gitignore`에 들어 있다.

---

## 0. 올리기 전 30초 점검 (로컬)

```bash
cd "<이 폴더>"        # render.yaml이 있는 폴더 = 저장소 루트
ls -a | grep -x ".env" || echo "no .env (OK)"
find . -name "__pycache__" -o -name "*.pyc" -o -name ".DS_Store" | wc -l   # 0 이어야 함
grep -rn "s8k_sk_" --exclude-dir=.git . | grep -v "unit_test\|s8k_sk_unit\|\.\.\." || true   # 0줄
python3 -m unittest discover -s tests 2>&1 | tail -3      # OK (전체 통과)
```

로컬 실행 확인(선택, 10초):

```bash
PORT=8765 python3 server.py --quiet &
sleep 1
curl -sS http://127.0.0.1:8765/api/health          # {"ok": true, "app": "SignCounter", "version": "2.7.1", "mode": "demo"}
kill %1
```

키 없이 돌리면 **DEMO PREVIEW**(외부 호출 0)로 뜬다. Render에서는 키를 넣어 **LIVE**로 올린다.

---

## 1. GitHub 공개 저장소 만들기 — 약 2분

저장소 이름은 **`signcounter`**로 짧게 한다.

### 방법 A — GitHub CLI (권장)

```bash
cd "<이 폴더>"
git init -b main
git config user.name "<your-handle>" && git config user.email "<id>+<your-handle>@users.noreply.github.com"   # git 신원 미설정 시 commit 이 "Author identity unknown"(exit 128) — 1회 설정
git add -A
git commit -m "SignCounter — IRIS 5 Hackathon submission"
gh repo create signcounter --public --source=. --remote=origin --push
```

`gh repo view --web` 로 열어 루트에 `server.py`, `render.yaml`, `DEPLOY_QUICKSTART.md`, `static/`이 보이는지 확인한다.

### 방법 B — 웹 업로드

GitHub → **New repository** → Repository name `signcounter` → **Public** → (README/.gitignore/license 추가 체크 해제) → Create → **uploading an existing file**로 이 폴더 내용 전체를 끌어다 놓고 Commit. 숨김 파일 `.gitignore`·`.env.example`도 포함되는지 확인한다.

- 저장소 주소: `https://github.com/<your-handle>/signcounter` → 제출 문안의 **`[REPO_URL]`**.

---

## 2. Render 연결·환경변수 설정 — 약 3분

### 방법 A — Blueprint (`render.yaml` 자동 적용, 권장)

1. <https://dashboard.render.com> → GitHub로 로그인.
2. **New +** → **Blueprint** → GitHub 저장소 `signcounter` 선택 → **Connect**.
3. Render가 `render.yaml`을 읽어 서비스 `signcounter`(Python · Free · Singapore · `python3 server.py` · Health Check `/api/health`)를 미리 채운다.
4. 환경변수 입력란에 **`SIGNSPEAK_API_KEY`** = `s8k_sk_...` (Secret) 를 붙여넣고 **Apply**.
5. 빌드 로그가 `Your service is live` 가 될 때까지 1~2분 기다린다.

### 방법 B — 수동 Web Service (Blueprint 없이)

**New +** → **Web Service** → `signcounter` 연결 후 아래 값으로 **Create Web Service**:

| 항목 | 값 |
|---|---|
| Name | `signcounter` |
| Region | `Singapore` |
| Branch | `main` |
| Root Directory | (비움 — 저장소 루트가 앱 폴더) |
| Runtime | `Python 3` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `python3 server.py` |
| Instance Type | **Free** |
| Health Check Path | `/api/health` |
| Environment Variables | `SIGNSPEAK_API_KEY` = `s8k_sk_...` (**Secret**) · `PYTHON_VERSION` = `3.12.7` · `SIGNSPEAK_SLG_MODEL` = `slg.3.md` · `SIGNCOUNTER_TRUST_PROXY_HOPS` = `1` |

- `SIGNCOUNTER_MODE`는 넣지 않는다. 키가 있으면 자동으로 `mode: live`가 된다.
- **`SIGNCOUNTER_TRUST_PROXY_HOPS` = `1`** (Render Blueprint는 `render.yaml`로 자동 설정): Render 뒤 1홉 프록시가 붙인 `X-Forwarded-For` 우측 값을 클라이언트 주소로 써서 방문자별 레이트리밋 버킷을 나눈다. 빠뜨리면(기본 0) 전 방문자가 프록시 소켓 주소 1개 버킷을 공유한다. 로컬 실행은 0(헤더 무시)이 안전한 기본값이다.
- 키가 비어 있으면 앱은 DEMO PREVIEW로 뜬다(외부 호출 차단). 검증에서 `mode`가 `live`인지 반드시 확인한다.
- 배정된 주소는 `https://signcounter.onrender.com` 또는 `https://signcounter-<접미사>.onrender.com`. 대시보드 상단 URL을 복사해 아래 `BASE`에 넣는다 → **`[HOSTED_DEMO_URL]`**.
  - 접미사가 붙어 URL이 길어지면(§5의 URL 합계 80자 초과) 다시 배포하지 말고 저장소 이름만 `sc-iris5`처럼 줄이거나, 제출 문안 Q4의 서술 문장을 더 압축한다(수치·인용·고유명은 그대로 두고 `Live check, 21 Dec 2026:` 같은 절의 서술만 짧게). 어느 쪽이든 §5의 `02_check_copy_lengths.py` ALL PASS와 Q4의 사실 항목 불변을 다시 확인한다.

---

## 3. 배포 검증 — `curl` 4종 + 30초 — 약 2분

```bash
BASE="https://signcounter.onrender.com"        # 실제 배정 URL로 바꿔 넣는다
```

첫 요청은 spin-up으로 최대 ~1분 걸릴 수 있다.

### ① 헬스 체크

```bash
curl -sS "$BASE/api/health"
# 기대: {"ok": true, "app": "SignCounter", "version": "2.7.1", "mode": "live"}
```

### ② 설정·모드·키 노출 확인

```bash
curl -sS "$BASE/api/config" | python3 -c "import sys,json;d=json.load(sys.stdin);print(d['mode'],'|',d['badge'],'|',d['key_configured'],'|',d['api_base_url'])"
# 기대: live | LIVE · Sign-Speak | True | https://api.sign-speak.com/v1
curl -sS "$BASE/api/config" | grep -c "s8k"     # 기대: 0 (키가 응답에 절대 없다)
```

### ③ 라이브 번역 (Sign-Speak IRIS 5)

```bash
curl -sS -X POST "$BASE/api/translate" -H 'Content-Type: application/json' \
  -d '{"clip_id":"clip-1","model":"iris.5.glance"}' \
  | python3 -c "import sys,json;d=json.load(sys.stdin);r=d.get('result',{});print(d.get('ok'),d.get('simulated'),r.get('id'),r.get('confidence'),repr(r.get('text'))[:90])"
# 기대: True False slrtx_... 0.xx '실제 문장'
```

### ④ 라이브 아바타 생성 (slg.3.md)

```bash
curl -sS -X POST "$BASE/api/generate" -H 'Content-Type: application/json' \
  -d '{"text":"Your prescription will be ready in 10 minutes."}' \
  | python3 -c "import sys,json;d=json.load(sys.stdin);r=d.get('result',{});print(d.get('ok'),d.get('simulated'),r.get('id'),r.get('model'),(r.get('video_url') or '')[:60])"
# 기대: True False slggen_... slg.3.md https://...
```

### 보너스 — 정적 파일·화면

```bash
curl -sS -o /dev/null -w "%{http_code} %{content_type}\n" "$BASE/"          # 200 text/html; charset=utf-8
curl -sS -o /dev/null -w "%{http_code} %{size_download}\n" "$BASE/tokens.css"   # 200
```

브라우저 **시크릿 창**으로 `$BASE/` 를 열어 데스크톱(1440) · 태블릿 가로(1194) · 폰(390)에서 확인: 상단 배지 `LIVE · Sign-Speak`, 리본 `LIVE · Sign-Speak API — clips are sent to Sign-Speak…`, 샘플 clip-1 → 실제 캡션, 퀵문구 → 아바타 영상 재생, Visit summary → Print / Copy / JSON, 콘솔 에러 0.

**막혔을 때**

| 증상 | 대응 |
|---|---|
| ③이 400으로 `invalid_parameter`/unknown field (`sign_language`, `language`) 를 말함 | `signcounter/adapter.py`의 요청 본문에서 해당 두 줄을 제거 → 커밋·푸시(자동 재배포) → 재검증 |
| ①·②의 `mode`가 `demo` | Render → Environment에서 `SIGNSPEAK_API_KEY` 값이 저장됐는지 확인 → Manual Deploy |
| Render 가입/생성에서 카드 요구 | Railway Free로 전환(같은 저장소, Start `python3 server.py`, Variables에 키) 후 ③④만 재검증 |
| 아바타가 **3분** 넘게 안 옴(서버 폴링 한도 180초, `adapter.py:359` → 504) | 업스트림 지연. UI가 에러를 표시하는 게 정상 동작(502/504) |

---

## 4. 심사기간 무중단 유지 — UptimeRobot 5분 핑 — 약 1분

Render Free는 **15분 무트래픽이면 spin-down**(첫 방문자가 ~1분 로딩 페이지를 봄). 5분마다 `/api/health`를 찔러 재운다. `/api/health`는 Sign-Speak를 호출하지 않아 크레딧 0이다.

1. <https://uptimerobot.com> 가입(무료) → **Add New Monitor**.
2. 값:

| 항목 | 값 |
|---|---|
| Monitor Type | `HTTP(s)` |
| Friendly Name | `SignCounter health` |
| URL | `https://signcounter.onrender.com/api/health` |
| Monitoring Interval | **5 minutes** |

3. Create. 20분 뒤 시크릿 창으로 `$BASE/` 재방문 → Render 로딩 페이지 없이 바로 뜨면 성공.
   (대안: cron-job.org 무료 5분 ping. GitHub Actions schedule은 최소 간격·지연 때문에 덜 확실하다.)

**운영 한도 메모**

- Render Free: 워크스페이스당 월 750 인스턴스-시간. 24/7 한 달(744h)도 한도 안이지만, 심사 창(12/22~1/6)만 켜 두면 12월 ≤240h · 1월 ≤144h로 여유.
- 심사기간 **동결**: 1/1 14:00 KST ~ 1/6 13:59 KST 사이에는 링크 복구 외 재배포·환경변수 변경 금지. 수상 검증 대비 **1/10 KST까지 그대로 유지**.
- 1/10 이후: UptimeRobot 모니터 삭제 → Render 서비스 Suspend(무료라 과금 없음) → Sign-Speak 키 비활성화.
- 대량 자동 테스트 호출 금지(라이브 크레딧·이용량 보호). `GET /v1/usage` 또는 Sign-Speak 대시보드로 잔량만 하루 1회 확인.

---

## 5. 제출 문안 URL 치환 명령 — 약 1분

배포·저장소가 준비되면 `02_submission_copy_and_script.md`(제출 문안 문서)와 **최종 정본 `08_final_submit_sheet_v2_4.md`(제출 시트)** 두 파일의 placeholder 세 개를 실제 값으로 바꾼다. 두 파일은 `02_check_copy_lengths.py`와 같은 폴더에 있고, 시트 §3-4와 같은 절차다. 아래 `COPY_MD`·`SHEET_MD`에 두 파일의 경로를 넣고 실행한다.

```bash
COPY_MD="<문안 폴더>/02_submission_copy_and_script.md"
SHEET_MD="<문안 폴더>/08_final_submit_sheet_v2_4.md"
HOSTED_DEMO_URL="https://signcounter.onrender.com"
REPO_URL="https://github.com/<your-handle>/signcounter"
DEMO_VIDEO_URL="https://youtu.be/<video-id>"     # 영상 업로드 후 값으로 (아직이면 placeholder 유지)

cp "$COPY_MD" "$COPY_MD.bak"; cp "$SHEET_MD" "$SHEET_MD.bak"     # 원본 백업
python3 - "$COPY_MD" "$SHEET_MD" "$HOSTED_DEMO_URL" "$REPO_URL" "$DEMO_VIDEO_URL" <<'PY'
import pathlib, sys
paths, hosted, repo, demo = sys.argv[1:3], *sys.argv[3:6]
pairs = {"[HOSTED_DEMO_URL]": hosted, "[REPO_URL]": repo}
if "<video-id>" not in demo:
    pairs["[DEMO_VIDEO_URL]"] = demo
for path in paths:
    p = pathlib.Path(path)
    s = p.read_text(encoding="utf-8")
    for k, v in pairs.items():
        s = s.replace(k, v)
    p.write_text(s, encoding="utf-8")
    left = {k: s.count(k) for k in ("[HOSTED_DEMO_URL]", "[REPO_URL]", "[DEMO_VIDEO_URL]")}
    print(path, "replaced:", list(pairs), "remaining:", left)
PY

python3 "$(dirname "$COPY_MD")/02_check_copy_lengths.py"   # ALL PASS 확인 (Q4 ≤ 1,000자)
```

- 치환 값이 잘못됐으면 `mv "$COPY_MD.bak" "$COPY_MD"` · `mv "$SHEET_MD.bak" "$SHEET_MD"` 로 되돌리고 다시 실행한다.
- **URL 길이 검산**: 실제 `HOSTED_DEMO_URL` + `REPO_URL` 두 길이의 합이 **80자 이하**여야 Q4가 1,000자 안에 든다.
  - 예: `https://signcounter.onrender.com`(32) + `https://github.com/<handle>/signcounter`(handle 15자면 46) = 78 → 통과(1,000자 안, **998자**). `https://github.com/<handle>/signcounter`는 `31 + handle`자이므로 `32 + 31 + handle ≤ 80` → **handle ≤ 17자**(80자면 정확히 1,000자 · 안전상 handle ≤ 16자 = 79자 → 999자 권장).
- `tryIt` 필드는 `HOSTED_DEMO_URL` 하나만 쓰므로 55자 예산 안이면 통과. `demo`는 `DEMO_VIDEO_URL` 하나만 46자 예산 안이면 통과(`https://youtu.be/<id>` 28자 → **482자**).
- 치환 후에는 `02_check_copy_lengths.py`만 실행한다. `08_check_video_copy_consistency.py`의 53/53 PASS는 치환 전 placeholder 상태에서 동결한 산출물이다(시트 §3-4).

---

## 6. 최종 체크리스트

- [ ] `ls -a` 에 `.env` 없음, `__pycache__`/`*.pyc`/`.DS_Store` 0개
- [ ] GitHub 저장소 Public, 루트에 `server.py` · `render.yaml` · `static/samples/clip-1~4.(jpg|mp4|webm)`
- [ ] Render `mode: live`, `key_configured: True`, `/api/config`에 `s8k` 0건
- [ ] curl ①~④ 기대값 일치 + 시크릿 창 3개 뷰포트 확인
- [ ] UptimeRobot 5분 모니터 Active, 20분 후 콜드 오픈 없음
- [ ] `02_check_copy_lengths.py` ALL PASS
- [ ] 심사기간(1/1~1/6) 동결 · 1/10까지 유지 일정 캘린더에 등록
