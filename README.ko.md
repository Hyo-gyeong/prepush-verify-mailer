# prepush-verify-mailer

[English](README.md) | **한국어**

`git push` 직전에 비밀 유출·문법 오류·테스트 실패를 검사하고, 결과를 Gmail로 알려 주는 Claude Code 플러그인이에요.

## 설치

```
/plugin marketplace add Hyo-gyeong/prepush-verify-mailer
/plugin install prepush-verify-mailer@prepush-verify-mailer
```

Python 3 (`python` 명령)이 필요해요. 외부 패키지는 없어요.

## Gmail 설정 (메일 알림을 쓸 때)

1. 구글 계정에서 2단계 인증을 켜요.
2. 앱 비밀번호(16자리)를 발급해요. 계정 비밀번호가 아니라 메일 전송 전용이고, 언제든 폐기할 수 있어요.
3. 환경변수를 설정해요. 코드나 레포에는 절대 넣지 마세요.

| 환경변수 | 설명 | 기본값 |
|---|---|---|
| `GMAIL_USER` | 보내는 Gmail 주소 | 없음 |
| `GMAIL_APP_PASSWORD` | 앱 비밀번호 | 없음 |
| `NOTIFY_TO` | 받는 주소 | `GMAIL_USER` |
| `PUSHGUARD_MAIL` | `each`(건별) / `daily`(일일 요약) / `off` | `each` |
| `PUSHGUARD_MODE` | `mixed`(혼합) / `strict`(경고도 차단) / `warn`(차단 없음) | `mixed` |
| `PUSHGUARD_TEST_CMD` | 실행할 테스트 명령 (예: `pytest -q`) | 없음 |
| `PUSHGUARD_MAX_MB` | 대용량 파일 경고 기준 | `5` |
| `PUSHGUARD_DEPLOY_PATTERN` | 검증을 걸 추가 명령 정규식 (예: `npm run deploy`) | 없음 |
| `PUSHGUARD_HOME` | 로그·캐시 저장 위치 | `~/.push-guard` |

메일은 스타일이 적용된 HTML(인라인 CSS, Gmail 호환)로 가고, 텍스트 대체본도 함께 가요. 메일 본문에는 레포·브랜치·커밋 해시·검사 결과만 들어가요. 비밀 값이나 파일 내용은 담지 않아요.

## 동작

Claude가 `git push`를 실행하려 하면 `PreToolUse` 훅이 먼저 검증해요.

| 심각도 | 항목 | 결과 |
|---|---|---|
| 차단 | 민감 파일(`.env`, `*.pem`, `*.key`, `credentials.json` 등), 키·토큰 패턴, `.py`/`.json` 문법 오류, 테스트 실패 | push 취소, 사유와 권장 조치를 Claude에 전달 |
| 경고 | 대용량 파일, 커밋 안 된 변경 | push 진행, 경고만 표시 |

- **결과 캐시**: 같은 커밋을 이미 통과했으면 재검증과 메일을 건너뛰어요.
- **일일 요약**: `PUSHGUARD_MAIL=daily`면 새 날 첫 세션 시작 때 지난 검증 결과를 한 통으로 보내요.
- **우회 방지 로그**: 모든 검증과 `--no-verify` 사용 시도가 `audit.jsonl`에 남아요.
- **dry-run**: `python scripts/pushguard.py verify --dry` 는 메일·캐시·로그 없이 검사만 해요.

## 사람이 직접 push 할 때

Claude 밖에서 터미널로 push 하는 경우를 위해 git 훅도 설치할 수 있어요.

```
python scripts/pushguard.py install-git-hook
```

## 한계

- 비밀 검사는 정규식 기반이라 놓치거나 오탐할 수 있어요.
- `--no-verify`는 git 자체 훅만 우회해요. 이 플러그인은 그대로 검사하지만, 우회 시도는 로그에 남겨요. Claude를 거치지 않은 터미널 push는 git 훅을 설치해야 검사돼요.
- 일일 요약은 세션이 시작될 때 보내져요. 별도 스케줄러는 없어요.
