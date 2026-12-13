<p align="center">
  <img src="https://raw.githubusercontent.com/handochan/aelix-ai/main/docs/assets/brand/lockup-stacked.png" width="360" alt="Aelix — A×X 마크와 Aelix 워드마크">
</p>

<p align="center">
  <strong>당신만의 에이전트 세계를, 파이썬 생태계 위에.</strong>
</p>

<p align="center">
  <a href="README.md">English README →</a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License: Apache 2.0"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.11+-blue.svg" alt="Python 3.11+"></a>
</p>

Aelix는 작은 코어입니다. 플러그인과 확장이 생태계이고, 확장은 그냥 파이썬 함수입니다 —
이미 쓰고 있는 스택이 그대로 에이전트의 도구가 됩니다. 직접 호스팅하고, 모든 코드를
감사하고, 이미 지불하고 있는 모델 예산 위에서 돌립니다.

<p align="center">
  <img src="https://raw.githubusercontent.com/handochan/aelix-ai/main/docs/assets/demo.gif" width="100%" alt="Aelix 데모 — 에이전트가 DuckDB 확장을 my_ext.py에 직접 작성하고, /reload로 재시작 없이 핫리로드한 뒤, 바로 다음 프롬프트에서 in-process로 실행">
</p>
<p align="center"><em>에이전트가 스스로를 확장합니다: <code>duckdb_query</code> 툴을 <code>my_ext.py</code>에 직접 작성하고, <code>/reload</code>로 재시작 없이 핫리로드한 뒤, 바로 다음 프롬프트에서 in-process로 실행합니다. 대기 구간은 잘라냈고, 2배속으로 재생됩니다.</em></p>

---

## Aelix란

순수 파이썬으로 만든 에이전트 런타임이자 확장 플랫폼입니다. 오늘은 그 위의 터미널 코딩
에이전트로 먼저 제공됩니다 — 첫 워크로드일 뿐, 경계가 아닙니다. 실행되는 모든 코드를 직접
읽을 수 있고, 에이전트 전체를 사내 경계 안에 두고 운영하며, 평범한 파이썬 함수로
확장합니다. DuckDB든 내부 SDK든 웨어하우스 클라이언트든 in-process로 그대로 import됩니다.

사용자에 관한 어떤 정보도 외부로 전송하지 않습니다 — 텔레메트리는 일절 없습니다. Aelix가
스스로 내보내는 요청이 몇 가지 있고, 그게 전부입니다: 하루 한 번의 릴리즈 확인(대화형 세션에서만
— 헤드리스 실행은 확인하지 않고, `/settings`의 **Check for updates**를 끄면 다음 실행부터
확인하지 않습니다), 모델 카탈로그 확인(릴리즈 사이에 게시된 모델: 실행할 때, 모델 picker를 열 때,
`/model`이 아무것도 찾지 못했을 때, `/login` 뒤에, 4시간에 최대 한 번, 그리고 `aelix update --models`를
실행할 때마다; aelix 버전을 보냅니다; `/settings`의 **Check model catalogs**를 끄면 명령만
남습니다), 최초 사용 시의 `ripgrep`/`fd` 다운로드, 그리고
확장 카탈로그 조회입니다. `--offline`은 확인 요청, 다운로드, HTTP(S) 카탈로그 갱신을
건너뜁니다. 등록한 Git-over-SSH 카탈로그는 갱신될 수 있고, 명시한 Git 소스와 설정한
모델 엔드포인트에는 연결합니다. [신뢰와 자체 호스팅](#신뢰와-자체-호스팅)을 참고하세요.

## 설치

Aelix는 체크섬을 검증하는 설치 스크립트로 GitHub Releases에서 설치됩니다. 필요하면
[uv](https://docs.astral.sh/uv/)를 부트스트랩하고, 모든 Aelix 휠을 릴리즈의
`SHA256SUMS`와 대조한 뒤, 그 매니페스트가 지정한 버전으로 전역 `aelix` 명령을
설치합니다.

```bash
# macOS, Linux
curl -fsSL https://raw.githubusercontent.com/handochan/aelix-ai/main/install.sh | sh
```

```powershell
# Windows — EXPERIMENTAL, v0.1.0-beta.2 이상 필요 (PowerShell 5.1 이상)
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/handochan/aelix-ai/main/install.ps1 | iex"
```

Windows는 `v0.1.0-beta.2`부터 쓸 수 있게 됐고, 설치 스크립트는 가장 새 릴리즈를
가져옵니다 — 그보다 오래된 릴리즈로 고정하면 위 줄이 이 문서의 내용이 하나도 통하지
않는 빌드를 설치합니다. 범위와 근거는 [플랫폼 지원](#플랫폼-지원)에 있습니다.

둘 다 같은 환경 변수를 읽습니다. `AELIX_VERSION`은 릴리즈 태그를 고정하고
(`vX.Y.Z`, 예: `v0.1.0`), `AELIX_EXTRAS`는 extras를 고르며(기본값 `tui`, 빈 값이면 헤드리스
CLI만 — POSIX에서만 됩니다), `AELIX_PYTHON`은 인터프리터를 요청하고(기본값은
설치하는 릴리즈가 도는 범위입니다. `v0.1.0`부터는 `>=3.11,<3.15`, 그 전
릴리즈는 `>=3.11,<3.14` — 그 릴리즈들이 고정한 OpenAI SDK는 3.14에서 턴 도중에
죽습니다. 두면 `uv tool install`이 그 머신에서 가장 새 인터프리터를 집습니다),
`GITHUB_TOKEN`은 익명 GitHub API 요청 한도를 올립니다.
다만 파이프 *건너편* 셸까지 값이 닿아야 해서, 가장 먼저 떠오르는 표기가 양쪽 다
틀립니다 — `VAR=x curl … | sh`는 `curl`에만 설정하고, PowerShell 프롬프트에서
`powershell -c "$env:VAR=…"`는 자식이 보기 전에 바깥 셸이 전개해 버립니다(pwsh 7.6에서
측정). 각 플랫폼에서 실제로 되는 형태는 [시작하기
가이드](docs/guides/getting-started.md#windows)에 있습니다. 업그레이드는 같은 줄을 다시
실행하면 됩니다. aelix가 실행 중이어도 됩니다: 릴리스마다 실행 중인 것 옆에 설치하고 실행이
확인되면 전환하며(Windows에서 #934 이전 설치로부터 처음 넘어갈 때는 그 설치의 열린 세션이
닫힌 뒤), 열린 세션은 재시작할 때까지 원래 버전으로 돕니다(#934,
[ADR-0322](docs/decisions/0322-the-install-line-installs-beside-the-running-aelix-and-switches.md)). `aelix --update`가 이 줄을 최신 릴리스로 고정해 대신 실행하고(`uv tool`·`pipx`·`pip` 설치는 그 업그레이드 명령), 새 릴리스가 나오면 TUI가 업데이트할지 묻고, 설치가 끝나면 같은 세션으로 재시작할지 묻습니다(#124,
[ADR-0323](docs/decisions/0323-aelix-update-and-the-launch-dialog-run-the-install-command-and-restart.md)). 그리고 `aelix extension install`로 설치한 확장은 새 환경으로 옮겨 담습니다.
옮기지 못한 확장은 이름과 함께 알려 줍니다. 파일·엔트리 포인트·의존성이 전과 달라진
확장에는 다시 설치하는 명령을, 출처가 사라진 확장에는 명령이 없는 이유를 붙이고, 새
릴리스와 함께 uv가 설치하지 못한 확장은 uv 자체 메시지 바로 뒤에
`uv could not install it with aelix <version>`으로 알리면서, 설치기가 쓰지 않는 인덱스에서
왔을 수 있는 인덱스 설치에만 명령을 붙입니다(#926,
[ADR-0321](docs/decisions/0321-an-aelix-reinstall-keeps-the-installed-extensions.md)).
`PATH`에 잡히지 않을 때는 두 설치 스크립트 모두 안내만 하는 대신
`uv tool update-shell`을 직접 실행합니다. 제거 명령은 시작하기 가이드의 *Upgrading and
uninstalling*에 있습니다. `uv tool uninstall aelix`로는 더 이상 제거되지 않습니다(ADR-0322).
**`v0.1.0-beta.2`까지는 업그레이드를 그 줄로 하세요. `uv tool install aelix@latest`로
하지 마세요** — uv가 직접 그 명령을 안내하지만, 그건 그 머신에서 가장 새 Python으로
환경을 다시 만들고 beta.2에서 그건 3.14, 즉 턴 도중 크래시입니다(#262). 실측: 올바르게
깔린 3.13 설치를 덮어씁니다. `v0.1.0`부터 aelix는 Python 3.14를 지원합니다
(#278): OpenAI SDK 하한이 3.14에서 도는 첫 릴리즈이고, CI가 Ubuntu와 Windows에서
3.14를 테스트합니다. 그래도 권장 경로는 설치 스크립트입니다 — `SHA256SUMS`를 검사하는
것은 그것뿐입니다.

> [PyPI에 정식 릴리즈 `0.1.2`](https://pypi.org/project/aelix/0.1.2/#files)가 게시되므로
> `uv tool install 'aelix[tui]'`와 `pipx install aelix`가 pre-release 플래그 없이 그것을 설치합니다
> ([ADR-0240](docs/decisions/0240-a-pre-release-tag-publishes-to-pypi-too.md)).
> `0.1.0b2` 전에는 네 PyPI 이름에 메타데이터만 담은 `0.0.0a0` 선점본이 올라가 있었습니다.
> 위 권장 설치 스크립트는 릴리즈의 `SHA256SUMS`를 확인합니다. 이 스크립트로 설치했다면
> 업그레이드할 때도 같은 스크립트를 다시 실행하세요.

## 플랫폼 지원

macOS, Linux, Windows. macOS와 Linux에서는 CI가 `install.sh`를 end to end로
실행합니다(`ubuntu-latest`·`macos-latest`, 각 여섯 번, #279·#278). 테스트 스위트 자체는
Ubuntu와 Windows에서 돕니다. Windows는 `v0.1.0-beta.2`에서 쓸 수 있게 됐고, 셋 중 근거가
가장 얇습니다. CI가 `ubuntu-latest`와 `windows-latest`에서 Python 3.11/3.12/3.13/3.14로 전체
스위트를 돌리고 `install.ps1`을 pwsh와 Windows PowerShell 5.1 양쪽에서 end to end로
실행하며, 2026-09-09에 사람 한 명이 beta.2 후보를 Windows 머신 한 대에서 직접 돌렸습니다 —
`bash` 호출이 낸 한국어 출력이 한국어로 나왔고, 모델은 자기가 PowerShell 위에 있다고
바르게 보고하며 `&&` 대신 PowerShell 문법을 썼고, TUI는 Windows 콘솔에서 제대로
그려졌습니다. beta.2의 Windows 근거는 그게 전부입니다 — 사람 하나, 머신 하나, 로케일 하나, 그리고 초록 레그
하나. 오래 돌려 본 적도, 두 번째 머신도, 세 번째 로케일도 없고, beta.2의 Windows
수정 중 셋은 소스와 CI만으로 논증한 것입니다. 0.1.2에서는
[`release.yml`](.github/workflows/release.yml)의 `candidate-smoke` 잡이 후보 wheel을
Windows·macOS·Linux에 설치하고, 게시 전에 설치된 명령으로 로컬 stub을 상대로 한 one-shot
print 턴을 요구합니다. 이 게이트는 워크플로가 정의할 뿐이고, 그 자체가 0.1.2 후보가
통과했다는 기록은 아닙니다.

Windows 콘솔을 직접 여는 프로그램 — git 자격 증명 프롬프트,
`Read-Host -AsSecureString`, `Get-Credential` — 은 거기서 여전히 프롬프트를 띄우고
명령의 타임아웃을 통째로 태울 수 있습니다. 이번 릴리즈가 바꾼 것 중 거기에 닿는 것은
없고, 그 레그의 어떤 테스트도 거기까지 가지 못합니다.

어느 수정이 어떻게 측정됐는지, 그리고 아직 열려 있는 것:
[시작하기 → Windows](docs/guides/getting-started.md#windows)와
[`SLICE-STATUS.md`](SLICE-STATUS.md). 포팅 현황은
[#110](https://github.com/handochan/aelix-ai/issues/110)에서 추적합니다.

## 빠른 시작

```bash
aelix                                            # 대화형 에이전트 (TUI)
aelix --print "이 저장소에서 뭐가 바뀌었지?"        # 원샷, 헤드리스
aelix --model anthropic/claude-haiku-4-5 "이 저장소를 요약해줘"
aelix status                                     # 신뢰·확장·TLS — 세션을 시작하지 않음
aelix docs                                       # 휠에 함께 실린 가이드
```

프로바이더 자격증명이 필요합니다: `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` /
`OPENROUTER_API_KEY`를 설정하거나, TUI 안에서 `/login`(Copilot·구독 OAuth)을 실행하거나,
`--api-key`를 넘기거나, `~/.aelix/agent/models.json`을 구성하세요.
[자격증명 가이드](docs/guides/credentials.md)를 참고하세요.

`grep`이나 `find`를 처음 쓸 때 Aelix는 `ripgrep`과 `fd`를 `~/.aelix/agent/bin`에
내려받습니다(둘 다 `.gitignore`를 존중하게 하려고). 런타임에 받아오는 바이너리는 이 둘뿐이고,
`--offline`이 이를 건너뛰며, `PATH`에 이미 있으면 그쪽을 우선합니다.
`@` 파일 메뉴도 이 `fd`를 찾으면 그대로 씁니다. 그래서 git이 무시하는 파일은 목록에서
빠집니다 — 디렉터리를 직접 입력하면 여전히 닿고(`@target/`), 다 보고 싶으면 `/settings`의
**Gitignore in @ menu**를 끄면 됩니다. `fd`가 없으면 무시 규칙을 전혀 적용하지 않는
디렉터리 순회로 돌아갑니다. 두 열거자 모두 20 000개에서 멈추고, 무시 규칙이 꺼진 상태에서는
큰 빌드 트리 하나가 실제 디렉터리에 닿기도 전에 그 예산을 다 써 버릴 수 있습니다.

## 왜 Aelix인가

- 🐍 **확장은 그냥 파이썬입니다.** 툴은 평범한 함수 하나입니다 — 플러그인 언어도, 프로세스
  밖 브리지도 없습니다. 같은 `ExtensionAPI`로 툴·슬래시 명령·프로바이더·렌더러·테마, 그리고
  자체 `/login` 플로우까지 등록하고, 모든 확장이 재시작 없이 핫리로드됩니다. 정책과
  가드레일조차 교체 가능한 내장 확장입니다.
- 💳 **이미 보유한 예산으로 돌아갑니다.** Anthropic, OpenAI, OpenRouter, Gemini/Vertex,
  Cloudflare, 그리고 이미 로그인해 쓰는 GitHub Copilot 좌석. 싼 작업과 어려운 추론을 한
  세션에서 다른 모델로 라우팅하세요. 종량제 크레딧도, 새 벤더도 없습니다.
- 🔍 **감사 가능한 자체 호스팅.** 완전한 오픈소스, 텔레메트리 없음, 폐쇄망을 전제로 한 설계.
  `--offline`은 자동 다운로드와 HTTP(S) 카탈로그 갱신을 건너뜁니다. 신뢰는 직접 읽을 수 있는
  코드에서 나옵니다 — *"내가 만들지 않은 에이전트를 왜 돌리는가?"* 에 대한 답입니다.
- ⚙️ **스크립트·헤드리스 구동.** `--print`, 라인 단위 `--mode json`, `--mode rpc` JSONL
  프로토콜로 파이프라인·CI·평가 루프에 그대로 임베드됩니다.

## 확장은 그냥 파이썬입니다 — 데이터 스택을 in-process로 질의

확장은 `setup(aelix)` 함수 하나입니다. 플러그인 언어도 브리지도 없으니, 툴이 기존 스택을
그대로 import해서 결과를 모델에 바로 넘깁니다:

```python
# my_ext.py  —  로드:  aelix -e ./my_ext.py
from typing import Any

import duckdb                              # 당신의 의존성, in-process로 import

from aelix_coding_agent.extensions.api import ExtensionAPI
from aelix_agent_core.types import AgentTool
from aelix_ai.tools import ToolExecutionContext, ToolResult
from aelix_ai.messages import TextContent


async def _query(args: dict[str, Any], context: ToolExecutionContext) -> ToolResult:
    # DuckDB는 Parquet/CSV/JSON을 그 자리에서 읽습니다 — 적재 단계도, 복사도 없습니다.
    rel = duckdb.sql(args["sql"]).limit(args.get("limit", 20))
    return ToolResult(content=[TextContent(text=str(rel))])


def setup(aelix: ExtensionAPI) -> None:
    aelix.register_tool(AgentTool(
        name="duckdb_query",
        description="Run DuckDB SQL straight against Parquet/CSV/JSON files. No load step.",
        parameters={
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "SELECT … FROM 'data/*.parquet'"},
                "limit": {"type": "integer", "description": "Max rows returned (default 20)."},
            },
            "required": ["sql"],
        },
        execute=_query,
    ))
```

**파이썬이 도는 곳이면 어디든** — 노트북, Airflow/Prefect/Dagster 태스크, CI 잡:

```bash
aelix --print "data/orders.parquet에서 churn_score가 비어 있는 채널이 어디야?"
aelix --mode json "평가 스위트를 돌리고 실패를 요약해줘"   # 라인 단위 이벤트
```

전체 확장 표면은 [확장 작성 가이드](docs/guides/extension-authoring.md)를, 공식 카탈로그는
[Aelix 마켓플레이스](https://handochan.github.io/aelix-marketplace/)를 보세요. 현재 공식
카탈로그의 캐시는 `aelix extension discover`로 확인하고,
`aelix extension discover --refresh`로 갱신할 수 있습니다.

## 프로바이더

어댑터는 손으로 썼고 벤더가 아니라 **와이어 프로토콜** 단위로 나뉩니다 — litellm도 범용 래퍼
레이어도 없어서, 프로바이더별 동작(Anthropic thinking 블록 리플레이, 모델별 `/responses` vs
`/chat/completions` 라우팅, Copilot 엔터프라이즈 호스트 해석)이 뭉개지지 않고 그대로
보존됩니다. 어댑터는 여섯 개이고 카탈로그 프로바이더들이 그 위에 올라탑니다 — OpenRouter와
Cloudflare Workers AI는 둘 다 `openai-completions`를, 번들된 OpenAI 모델은 전부
`openai-responses`를 씁니다.

| 프로바이더                              | 사용 어댑터            | 상태            |
| -------------------------------------- | --------------------- | -------------- |
| Anthropic                              | `anthropic-messages`  | ✅ 지원         |
| OpenRouter                             | `openai-completions`  | ✅ 지원         |
| GitHub Copilot (individual / Business) | 혼합                   | ✅ 지원         |
| OpenAI                                 | `openai-responses`    | 🧪 실험적       |
| GitHub Copilot (Enterprise)            | 혼합                   | 🧪 라이브 미검증 |
| Google Gemini / Vertex                 | `google-*`            | 🧪 실험적       |
| Cloudflare Workers AI                  | `openai-completions`  | 🧪 실험적       |

번들된 OpenAI 모델은 전부 `openai-responses`로 라우팅되므로, OpenAI 모델을 고르면 실험적
경로에 올라탑니다. `openai-completions` 어댑터의 실제 트래픽은 OpenRouter·Cloudflare와 기타
OpenAI 호환 호스트입니다.

Copilot Enterprise는 호스트 해석·도메인 입력·영속화까지 구현되어 있고 단위 테스트도 있지만,
실제 Enterprise 좌석에 대고 돌려본 적은 없습니다.

카탈로그에는 있지만 **이 빌드에 어댑터가 없는** 세 프로바이더(`amazon-bedrock`,
`azure-openai-responses`, `mistral`)는 `/model` 피커가 가리고, 디스패치가 지원 프로토콜을
알려주며 거부합니다 — 다만 해당 API 키를 설정하면 `--list-models`에는 여전히 나옵니다.
[프로바이더 가이드](docs/guides/providers-and-models.md)를 참고하세요.

## 신뢰와 자체 호스팅

폐쇄망과 고객사 설치를 전제로 만들었습니다. `--offline`은 `rg`/`fd` 다운로드, HTTP(S) 카탈로그
가져오기, 업데이트 확인을 건너뜁니다. 등록된 Git-over-SSH 카탈로그는 이 모드에서도
갱신할 수 있습니다. 명시하거나 등록한 인덱스가 없으면 확장 설치와
업데이트 시 패키지 인덱스 조회를 끕니다(#806). 설정한 모델 프로바이더에는 접근 가능한
엔드포인트가 필요합니다. `aelix --offline status`, `aelix --offline docs`,
`aelix --offline extension …`은 해당 명령을 실행합니다.
`aelix --offline update --models`는 업데이트 명령을 실행하고 갱신은 건너뜁니다. 이 root 명령 앞에는
`--offline`만 허용하며, 다른 실행 옵션을 붙이면 usage error(exit 2)로 거부합니다.
의도적으로 에이전트에게 묻는 경우에는 `aelix -p status` 또는 `aelix -- status`를 쓰세요.
`status`와 `docs`는 `--offline`을 명령 앞에만 받으며, 뒤에 붙이면 기존 파서가 거부합니다.
`git+https://` 설치 대상은 오프라인 모드에서도 진행됩니다. 정책과 가드레일이 내장 확장으로 집행되므로, 모든 툴 호출과 컨텍스트
변경이 감사 가능한 훅 이벤트로 남습니다.

빌드된 확장 아티팩트는 에어갭 설치에서도 살아남는 서명 공급망을 갖습니다 — `aelix extension
keygen | sign | trust add`, 그리고 `install --require-signature`는 fail-closed입니다. 경로나
인덱스로 설치하는 아티팩트가 대상이고, `git+` 대상과 editable 디렉터리는 이 플래그 아래에서
검증되는 게 아니라 **거부**됩니다. 그리고 **기본값도 아닙니다**: 아직 퍼스트파티 키가
프로비저닝되지 않았으므로, 이 플래그 없이는 서명이 없어도 최초 사용 시 그대로 통과합니다.

의도적으로 **게이트하지 않은** 입력이 하나 있습니다: 작업 디렉터리와 파일시스템 루트 사이에
있는 `AGENTS.md`는 프로젝트를 신뢰했는지와 무관하게 시스템 프롬프트로 읽히고, 그 내용은 설정한
프로바이더로 전송됩니다. `--no-context-files`로 끕니다. [SECURITY.md](SECURITY.md)와
[프로젝트 신뢰 가이드](docs/guides/project-trust.md)를 참고하세요.

## 시스템 프롬프트 파일

`~/.aelix/agent/APPEND_SYSTEM.md`로 모든 실행에 지침을 추가하거나, 신뢰한 프로젝트의
`.aelix/APPEND_SYSTEM.md`로 프로젝트별 지침을 추가할 수 있습니다. 같은 위치의
`SYSTEM.md`는 생성되는 기본 프롬프트 전체를 교체합니다. CLI 프롬프트 플래그가 우선하며
시작 화면 `[Context]`에 실제로 읽은 파일 경로가 표시됩니다. `/reload`와 세션 재구성 때
파일을 다시 읽습니다. 우선순위·에이전트 프로필·프로젝트 신뢰는
[시스템 프롬프트 가이드](docs/guides/getting-started.md#system-prompt-files)를 참고하세요.

## 알려진 한계

중요한 일에 Aelix를 붙이기 전에 알아둘 것이 여섯 가지입니다.

**한 번의 실행에 비용 상한이 없습니다.** 반복 횟수 제한도, 중복 호출 감지도, 누적
토큰·비용 예산도 없습니다 — 툴을 계속 부르는 모델은 끝나거나 멈출 때까지 계속 돈을
씁니다. `Esc`, `bash`의 600초 *기본* 타임아웃(호출이 값을 명시하면 최대 1시간까지
허용됩니다), 자동 컴팩션은 실재하는 안전장치지만 그중 어느 것도 비용을 묶지 않습니다
([#14](https://github.com/handochan/aelix-ai/issues/14), 반복 횟수 상한과 중복 호출 감지를
필요하면 확장으로 만들기로 하고 닫힘; [#6](https://github.com/handochan/aelix-ai/issues/6),
[#52](https://github.com/handochan/aelix-ai/issues/52)). 위임된 에이전트에도 시간
제한이 없습니다. 끝나거나 멈출 때까지 돌며, 턴 중에도 `/agents run` 중에도 `Esc`나
`Ctrl+C`로 멈춥니다 ([#604](https://github.com/handochan/aelix-ai/issues/604)).

**헤드리스 부모의 기본 권한 게이트는 변경 툴을 자동 승인합니다.** `--print`, `--mode json`,
`--mode rpc`에는 승인 대화상자를 그릴 터미널이 없어서 `write`·`edit`·`bash`와 MCP
서버·확장이 제공한 모든 툴이 묻지 않고 실행됩니다. 다만 `--permission-mode plan`은
여기서도 지켜집니다 — [#188](https://github.com/handochan/aelix-ai/issues/188) 이후
권한 게이트는 Aelix 자신의 읽기 전용 툴이 아닌 모든 툴을 변경 툴로 취급하므로, plan은
MCP·확장 툴도 차단하고 대화형 실행은 그런 툴마다 먼저 묻습니다
([ADR-0253](docs/decisions/0253-the-permission-gate-treats-any-tool-it-does-not-know-as-mutating.md)).
`GuardrailExtension`의 하드 거부 패턴은 여전히 툴을 누가 등록했든 이름만 보고
판단합니다 — `shell`이나 `write_file`이라는 이름의 확장 툴은 검사하지만, 항상
`<server>__<tool>` 이름을 받는 MCP 툴은 검사하지 않습니다. 헤드리스 실행에는
컨테이너나 버려도 되는 체크아웃을 주세요. `default` 권한의 위임 자식은 승인자가
없으면 `plan`으로 실행됩니다. 명시적으로 활성화한 RPC 호스트는
[자식 승인 요청](docs/guides/agent-approvals.md)에 응답할 수 있습니다.

**영구 세션마다 쓰기 프로세스는 하나입니다.** 파일 잠금을 지원하는 파일시스템에서 다른
터미널이 사용 중인 세션을 열면 대화형 시작 화면에서 **Fork**, **Open read-only**,
또는 **Cancel**을 선택할 수 있습니다. 헤드리스 시작은 해당 세션 열기를 거부하고 다른 세션이나
`--fork`를 제안합니다.
[두 터미널에서 세션 열기](docs/guides/getting-started.md#two-terminals-on-one-session)를 참고하세요
([#137](https://github.com/handochan/aelix-ai/issues/137)).

**트랜스크립트는 전부, 영구히, 원문 그대로 남습니다.** 모든 프롬프트·툴 인자·툴 결과가
그대로 기록되며 살균 단계가 없습니다 — 위임된 에이전트의 것도 부모 옆의 자기 세션 파일에
남습니다([#199](https://github.com/handochan/aelix-ai/issues/199)). macOS와 Linux에서는 소유자 전용(`0700` 안의
`0600`)이고, Windows에는 Aelix가 걸 수 있는 모드 비트 자체가 없습니다 — 어느 쪽이든
노출 대상은 홈 디렉터리를 복사해 가는 것들, 즉 백업·동기화 클라이언트·지원 번들입니다
([#138](https://github.com/handochan/aelix-ai/issues/138)).

**출력 수집 한도에 도달하면 `bash` 출력을 확인하세요.** 끝까지 수집했는지 확인할 수
없으면 `Output may be incomplete`가 표시됩니다. Windows에서는 마지막 파이프 점검
시점에 읽기 스레드가 지연되면 출력 끝부분이 빠질 수 있습니다. 끝부분이 중요하면
파일로 리디렉션하세요 ([#260](https://github.com/handochan/aelix-ai/issues/260)).

**위임 정리는 플랫폼마다 다릅니다.** macOS에서 부모가 종료되면 명령 inbox가 닫히면서
위임된 자식이 종료됩니다(#123).
[정리 실측 결과](docs/guides/background-jobs.md#if-aelix-itself-dies)에는 테스트한 위임
사례와 최상위 백그라운드 `bash` 사례가 나와 있습니다.
[정리 대상에서 벗어나는 프로세스](docs/guides/agent-profiles.md#resuming-an-agent)도 참고하세요
([#110](https://github.com/handochan/aelix-ai/issues/110)).

### 0.1.2에서 열려 있는 것들

아래 이슈들도 0.1.2에서 열려 있습니다. 각 줄은 언제 해당하는지 적고 이슈를 링크합니다.
[CHANGELOG](CHANGELOG.md)의 `[0.1.2]` 절도 같은 이슈들로 시작하고, 이어서 설치 줄을 다시
돌리거나 `aelix extension restore`를 해도 아직 빠지는 것들(#926, ADR-0321의 Known
limits), 설치 줄의 버전별 디렉터리 배치와 제약 조건이 아직 남기는 것들(#934·#932,
ADR-0322·ADR-0324), `aelix --update`와 그 대화창이 남기는 것들(#124, ADR-0323)을 적습니다.
Windows는 실험적입니다([플랫폼 지원](#플랫폼-지원)).

#### 평소 사용에서

- 컨텍스트 창이 거의 차면 출력 상한이 남은 공간만큼 줄어듭니다. 그 상한에서 잘린 답은
  그 턴의 답으로 남고, 그 답의 툴 호출은 어댑터가 살린 인자로 그대로 실행 단계에
  넘어갑니다. OpenAI 호환·Responses 어댑터는 잘리기 전에 파싱된 부분을 살리고 문자열
  중간에서 잘린 값은 버리며, Anthropic 어댑터는 인자를 파싱하지 못하면 `{}`로 둡니다.
  코드를 읽고 찾은 것이고, 잘린 인자가 검증을 통과해 실행되는지는 재지 않았습니다
  ([#569](https://github.com/handochan/aelix-ai/issues/569)).
- 한 aelix에서 OAuth 로그인을 로그아웃해도 이미 실행 중인 다른 aelix에는 닿지 않습니다.
  그쪽은 토큰이 만료될 때까지 캐시된 토큰을 계속 보냅니다. 만료되면 요청이 실패하고,
  오류는 이미 없는 `auth.json` 항목을 지우라고 안내합니다. `/logout` 뒤에는 다른 세션을
  다시 시작하세요 ([#481](https://github.com/handochan/aelix-ai/issues/481)).
- `defaultThinkingLevel`은 시작할 때만 적용됩니다. 추론하지 못하는 모델로 시작한 세션에서
  `/model`로 추론 모델로 바꾸면, `/thinking`으로 단계를 고를 때까지 thinking은 꺼진
  채입니다 ([#499](https://github.com/handochan/aelix-ai/issues/499)).
- 답이 스트리밍되는 동안 표의 한 행이 live 창(12줄)보다 길어지면(80칸에서 공백 없는
  700자짜리 셀, 또는 100단어쯤 되는 셀) 그 행이 끝나기 전에 앞줄이 스크롤백에 확정되고,
  같은 행의 뒤 셀은 화면에 나오지 않습니다. 세션에는 남아 있어서 `/resume`으로 다시
  그리면 보입니다
  ([#948](https://github.com/handochan/aelix-ai/issues/948)).
- `/cost`와 `/stats`는 내장 카탈로그 모델에만 값을 매깁니다. `models.json`에 정의한
  모델은 `cost`를 적어도 RPC `get_session_stats`가 `0.0`을, `/cost`가 `n/a`를 냅니다
  (`/cost`는 커스텀 프로바이더의 모델로 쟀습니다). 위임이 있었으면 둘 다 위임된 에이전트
  몫만 보여 주고, `/cost`는 `≥`로 표시합니다. 내장 모델에 `modelOverrides`로 준 cost는
  무시되어 RPC가 카탈로그 가격을 냅니다. TUI는 재지 않았습니다
  ([#739](https://github.com/handochan/aelix-ai/issues/739)).
- `SSL_CERT_FILE`이 없는 파일을 가리키면, OpenAI SDK 클라이언트를 쓰는 프로바이더에서
  `aelix -p`는 상관없는 traceback을 찍은 뒤 파일 이름 없는
  `[Errno 2] No such file or directory`를 냅니다. `aelix status`에 나오는 경로를
  확인하세요. Anthropic·Google 어댑터는 재지 않았습니다
  ([#557](https://github.com/handochan/aelix-ai/issues/557)).
- `/model` 선택기에는 Claude와 파트너 모델(Llama, gpt-oss, DeepSeek, Qwen, GLM,
  Kimi)의 google-vertex 행이 나옵니다. aelix는 이 행들에 Gemini의 요청 형식을 보내므로
  동작할 수 없습니다. 이 모델들은 Anthropic이나 OpenRouter로 쓰세요. 코드를 읽고 찾은
  것이고 Vertex에 실행해 보지는 않았습니다
  ([#560](https://github.com/handochan/aelix-ai/issues/560)).
- `--permission-mode auto`(명시적으로 켜는 모드, 기본 posture는 `default`)에서 셸이
  dash이면, dash가 일부를 명령으로 실행하는 몇몇 형태가 대화상자 없이 실행됩니다.
  `(( 1>FILE ))`는 `FILE`을 만들고, `(( crontab -r ))`는 dash라면 `crontab -r`를
  실행할 텐데도 허용됩니다(분류만 했고, dash의 해석은 명령 자리에 `echo`를 넣어
  확인했습니다). dash·ksh93·mksh에서는 `echo $[2>FILE]`이 `FILE]`을 만듭니다. 분류기는
  모든 셸을 하나의 POSIX 방언으로 읽고, `~/.bashrc` 같은 보호 경로에 쓰는 것은 여전히
  거부합니다 ([#793](https://github.com/handochan/aelix-ai/issues/793)).
- `aelix --agent <profile> --model <id>`는 의도대로 `<id>`로 돌고, 알림은
  `CLI flags override model`이라고만 할 뿐 프로필이 원한 모델 이름은 말하지 않습니다.
  `--model`로 시작한 세션의 `/agents use`도 같습니다
  ([#157](https://github.com/handochan/aelix-ai/issues/157)).
- `/model` 선택기의 상세 줄은 요청 키가 실제로 어디서 오든(`--api-key`, `auth.json`,
  `models.json` 등) 프로바이더의 환경 변수 이름(`API Key: OPENAI_API_KEY`)을 보여 줍니다
  ([#377](https://github.com/handochan/aelix-ai/issues/377)).
- TUI에서 시작할 때 찾지 못한 모델로 프롬프트를 보내면, 시작 경고가 말한 not-found
  이유 대신 일반 문구(`could not be resolved to a known API protocol`)로 거부합니다
  ([#378](https://github.com/handochan/aelix-ai/issues/378)).
- 저장된 세션을 다시 그리면(`/resume`, `--continue`, `--resume`) `edit` 결과는 diff 없이,
  `bash` 결과는 `exit N` 줄 없이 그려집니다. 저장된 툴 결과에는 `details`가 남지 않기
  때문입니다. 코드를 읽고 찾은 것입니다
  ([#168](https://github.com/handochan/aelix-ai/issues/168)).
- 가이드 목록은 가이드 파일에서 생성되지 않고 손으로 관리됩니다. 이 README의
  [문서](#문서) 줄은 가이드 16개 중 10개만 링크하고, `aelix docs`와
  [가이드 목록](docs/guides/README.md)은 16개를 모두 보여 줍니다
  ([#265](https://github.com/handochan/aelix-ai/issues/265)).
- 슬래시 명령·RPC 명령·환경 변수에 문서 항목이 없어도 실패하는 CI 게이트가 없습니다.
  2026-09-12에 이 이슈가 센 바로는 다른 표면들과 함께 슬래시 명령 36개 중 20개, RPC
  명령 29개 중 29개, 환경 변수 65개 중 34개에 문서 항목이 없었습니다. 0.1.0을 위해 다시
  세지는 않았습니다 ([#267](https://github.com/handochan/aelix-ai/issues/267)).

#### 스크립트와 RPC 호스트

- 답이 모델의 출력 토큰 한도에서 잘려도 `aelix -p`는 exit 0으로 끝나고 stderr에도
  아무것도 알리지 않습니다
  ([#543](https://github.com/handochan/aelix-ai/issues/543)).
- `message_update`, `get_session_stats`, `agents/run`에 `NaN`이나 `Infinity` 비용이
  실릴 수 있고, 엄격한 JSON 리더는 이를 거부합니다
  ([#875](https://github.com/handochan/aelix-ai/issues/875)).
- RPC 호스트가 `children/stop`으로 백그라운드 에이전트를 멈추면 두 보고가 서로 다르고
  어느 쪽도 호스트를 말하지 않습니다. `aelix_child` 끝 프레임은 세션이 멈췄다고 하고,
  모델이 받는 작업 결과는 사용자가 `/jobs`로 멈췄다고 합니다
  ([#855](https://github.com/handochan/aelix-ai/issues/855)).
- 로드에 실패한 확장의 파일 이름에 짝 없는 서로게이트가 있으면, 그 읽기 전용 툴 행의
  키를 `selections/set`에 보낼 때 그 행의 거부 대신 알 수 없는 행 오류가 오고, 그 행은
  같은 이름의 U+FFFD 표기와 `group`을 공유합니다
  ([#876](https://github.com/handochan/aelix-ai/issues/876)).
- RPC 호스트는 아직 실행 중 입력이 어디서 왔는지, 언제 소비되거나 철회됐는지 볼 수
  없습니다 ([#865](https://github.com/handochan/aelix-ai/issues/865)).
- RPC `set_thinking_level`과 확장의 `set_thinking_level`은 어떤 문자열이든 단계로 받아
  세션에 넘깁니다(실행해 보지 않고 코드에서 읽은 내용입니다). TUI의
  `/thinking <level>`은 단계가 아닌 문자열을 거부하지만, 이 둘은 아직 그렇지 않습니다.
  단계 이름을 소문자로 보내세요
  ([#949](https://github.com/handochan/aelix-ai/issues/949)).

#### 확장 작성자

- `ctx.abort()`는 재시도는 멈추지만 아직 스트리밍 중인 모델 요청은 멈추지 않습니다
  ([#545](https://github.com/handochan/aelix-ai/issues/545)).
- TUI가 쉬는 동안 확장이 `send_message(…, trigger_turn=True)`로 시작한 턴은 Esc나
  Ctrl+C로 멈출 수 없습니다. aelix를 끝내는 Ctrl+C 두 번만 그 턴을 끝냅니다
  ([#674](https://github.com/handochan/aelix-ai/issues/674)).
- 취소를 잡고 계속 도는 툴은 턴을 붙잡습니다. 순차 배치에서는 Esc가 듣지 않고, 병렬
  배치 뒤에는 `/exit`를 붙잡고 첫 SIGTERM에도 살아남습니다. 내장 툴은 해당하지 않습니다
  ([#692](https://github.com/handochan/aelix-ai/issues/692)).
- 다른 대화상자가 열린 동안 확장이 대화상자를 띄우면 앞의 것을 대신하고, 앞의 것은
  돌아오지 않습니다. 앞의 것이 툴 승인이었다면 턴은 Esc까지 기다립니다
  ([#713](https://github.com/handochan/aelix-ai/issues/713)).
- 확장의 단축키 handler가 예외를 내면 그 경고와 traceback이 TUI의 입력줄과 footer 위에
  찍힙니다. 잘못된 descriptor 모듈의 경고도 첫 화면을 그리기 전에 그대로 찍힙니다.
  테마·widget·descriptor 등 나머지 36곳의 경고도 코드상 같은 경로지만, 하나씩 띄워
  보지는 않았습니다 ([#714](https://github.com/handochan/aelix-ai/issues/714)).
- `ctx.ui.custom()` 컴포넌트는 키를 받지 못합니다. `handle_input`이 불리지 않고 Esc로도
  닫히지 않아, 확장이 `done()`을 부를 때까지 입력이 막힙니다
  ([#715](https://github.com/handochan/aelix-ai/issues/715)).
- 돌아오지 않는 `input`·`before_agent_start` 핸들러(아무도 답하지 않는 대화상자 등)는
  돌아올 때까지 `/new`, `/resume`, 종료를 붙잡습니다. RPC에서는 그런 대화상자가 300초 뒤
  끝납니다 ([#851](https://github.com/handochan/aelix-ai/issues/851)).
- 두 종류의 `tool_result` 훅이 취소된 위임의 보고를 마스킹 없이 되살립니다. 예외를 던지는
  훅과, 결과를 잘림 표시와 똑같은 글로 바꾸는 훅입니다. 그러면 다음 프롬프트와 함께 가는
  보고 복사본이 마스킹되지 않은 글을 모델과 세션 파일로 보냅니다. `[redacted]`처럼 다른
  글로 바꾸는 훅은 지켜집니다
  ([#839](https://github.com/handochan/aelix-ai/issues/839)).
- 확장의 새 wheel이 `aelix.extensions` 진입점을 빼면, `aelix extension update <name>`이
  번들이 고정한 예전 버전을 다시 설치하고도 exit 0으로 끝날 수 있습니다
  ([#878](https://github.com/handochan/aelix-ai/issues/878)).
- `session_start` 핸들러가 턴을 거는(`send_message(…, trigger_turn=True)`) 새 세션은
  이어 연 적이 없는데도 TUI에서 `↻ Resumed session (N messages)`로 시작합니다
  ([#373](https://github.com/handochan/aelix-ai/issues/373)).
- 모델 경로가 아직 정해지지 않은 시작에서 `session_start` 핸들러가 `trigger_turn=True`로
  걸고 기다리지 않은 턴은 핸들러가 끝난 뒤에 거부되는데, 거부 사유는 여전히
  `No turn runs while this session's session_start handlers run`입니다
  ([#372](https://github.com/handochan/aelix-ai/issues/372)).
- Google·Vertex 어댑터를 직접 부르는 코드가 `reasoning="off"`를 문자열로 주면 thinking이
  꺼지지 않습니다. 프로브에서 `gemini-2.5-pro`에 `thinkingBudget: 32768`이 갔습니다.
  `--thinking off`와 `/thinking off`는 해당하지 않습니다
  ([#259](https://github.com/handochan/aelix-ai/issues/259)).

#### Windows (실험적)

- Windows에서는 `auth.json`에 프로세스 간 잠금이 없습니다. 두 aelix 프로세스가 같은
  순간에 로그인을 저장하거나 갱신하면 한쪽 갱신이 사라지거나, aelix가 빈 파일로 되돌리는
  파일이 남아 저장된 로그인이 모두 지워질 수 있습니다. 그러면 `/login`을 다시 하세요
  ([#46](https://github.com/handochan/aelix-ai/issues/46)).
- junction이나 symlink 안에서 "Trust parent folder"를 고르면 실제 프로젝트의 부모가 아니라
  링크의 부모가 저장됩니다. 다음 실행에서 그 신뢰는 적용되지 않고, 링크를 담은 폴더가
  대신 신뢰됩니다 ([#584](https://github.com/handochan/aelix-ai/issues/584)).
- 세션이 다른 창에 열려 있을 때 aelix는 Aelix Studio와 CLI 중 누가 그 세션을 쥐고 있는지
  말하지 못하고, 보유자를 알 수 없음으로 보고합니다
  ([#881](https://github.com/handochan/aelix-ai/issues/881)).
- 아무것도 쓰지 않는 원천에서 `aelix`로 파이프하면 메시지 없이 멈춥니다.
  `AELIX_STDIN_TIMEOUT`은 macOS와 Linux에서만 적용됩니다
  ([#107](https://github.com/handochan/aelix-ai/issues/107)).

## 아키텍처

다섯 패키지(uv 워크스페이스)를 `Agent`와 `AgentHarness`가 오케스트레이션합니다:

- **`aelix-ai`** — 프로바이더 비의존 메시지·스트리밍 프리미티브·툴 정의. 루프도 훅도 없음.
- **`aelix-agent-core`** — 에이전트 루프, `Agent`, `AgentHarness`, 타입이 붙은 `HookBus`. 확장 의존 없음.
- **`aelix-coding-agent`** — `ExtensionAPI`, 확장 로더, 내장 `PolicyExtension` / `GuardrailExtension`.
- **`aelix-server`** — RPC 프로토콜을 HTTP(`/rpc`의 WebSocket)로 내보내는 로컬 데몬. PyPI에는 배포하지 않음. [패키지 README](packages/aelix-server/README.md) 참고.
- **`aelix`** — 워크스페이스 루트이자 설치하는 패키지([설치](#설치) 참고): `aelix` 명령, 그리고 맨 앞의 세 패키지(`aelix-ai`, `aelix-agent-core`, `aelix-coding-agent`)에 의존하며 그 주요 이름을 다시 내보내는 우산 모듈.

작은 커널과 넓은 확장 표면, 코어가 아니라 내장 확장으로 두는 정책·가드레일, 감사를 위한 명시적
훅 버스. 전체 근거는 [`docs/`](docs/README.md)에 있습니다.

## 문서

[시작하기](docs/guides/getting-started.md) ·
[프로바이더와 모델](docs/guides/providers-and-models.md) ·
[자격증명](docs/guides/credentials.md) ·
[컴팩션](docs/guides/compaction.md) ·
[커스텀 모델](docs/guides/models-json.md) ·
[에이전트 프로필](docs/guides/agent-profiles.md) ·
[확장 작성](docs/guides/extension-authoring.md) ·
[프로바이더 확장](docs/guides/extension-providers.md) ·
[프로젝트 신뢰](docs/guides/project-trust.md) ·
[프라이빗 카탈로그](docs/guides/private-catalog.md) ·
[릴리즈](RELEASING.md)

`RELEASING.md`를 뺀 모든 가이드가 휠 안에 함께 실리므로, 설치된 머신은 네트워크도 체크아웃도
없이 읽습니다 — `aelix docs`, `aelix docs project-trust`, `aelix docs --search register_tool`.

[홈페이지 →](https://handochan.github.io/aelix-ai/) ·
[확장 카탈로그 →](https://handochan.github.io/aelix-marketplace/)

## 소스에서 빌드하기

```bash
uv sync                  # .venv 생성 + 워크스페이스 패키지 전체 설치
uv run pytest            # 테스트 스위트
uv run aelix --help      # 진짜 CLI
```

라이브 프로바이더 자격증명은 `.env.example`을 `.env`로 복사해 넣으세요. `.env`는 프로바이더
자격증명과 짧은 프로바이더 설정값 목록만 받아들이고 그 외에는 무시하며, Aelix가 디렉터리를
신뢰하는지 알기 전에 읽습니다. 이 허용 목록은 좁지만 비어 있지는 않습니다: 클론한 저장소의
`.env`가 **세션이 쓸 API 키를 넣을 수 있고**, 그 경로에 사용자 자신의 키가 없으면 프롬프트가
공격자 계정으로 갑니다. `models.json`이 내장 프로바이더를 게이트웨이로 돌려놓은 경우에도
런타임·저장된 자격증명 다음에는 확장/JSON의 설정 키가 환경변수보다 먼저 전달됩니다
([키 순서](docs/guides/models-json.md#which-key-a-request-carries)). 다만 프로그램을 실행하거나, 자격증명 저장소를 옮기거나, 자기 게이트를
넓히거나, 프로바이더를 진짜 호스트에서 떼어내지는 못하고
([ADR-0203](docs/decisions/0203-dotenv-admission-control.md)), 모델 문자열이 어느 프로바이더로
갈지도 고르지 못합니다 — `.env`의 키는 경로를 인증할 뿐 고르지 않고, 직접 쓴 base URL
템플릿의 `{NAME}` 호스트를 채우지도 않습니다
([ADR-0250](docs/decisions/0250-model-routing-follows-pi-and-a-dotenv-credential-cannot-choose-a-route.md)).
CA 번들·SDK 노브·base URL은 셸에 두세요.

## 라이선스와 저작자 표시

[Apache-2.0](LICENSE), 명시적 특허 허여 포함. **이름과 로고**는 코드 라이선스와 별개이며,
[TRADEMARK.md](TRADEMARK.md)는 Apache-2.0 §6보다 더 넓게 허용합니다: 당신의 작업을 Aelix 기반·
호환·확장이라고 설명하는 데 허가가 필요 없고, 패키지 이름을 `aelix-<something>`으로 짓는 것도
마찬가지입니다.

Aelix의 상당 부분은 [pi](https://github.com/earendil-works/pi)(기준 커밋 `734e08e`, Copyright
© 2025 [Mario Zechner](https://github.com/badlogic), MIT)를 TypeScript에서 파이썬으로 옮긴
것입니다. 번들 모델 카탈로그는 [models.dev](https://models.dev)(MIT)의 데이터에서 파생됩니다.
서드파티 라이선스 전문은 모든 휠과 sdist에 함께 실립니다([NOTICE](NOTICE),
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)). 의존성 인벤토리는 [`sbom/`](sbom/)의
CycloneDX SBOM입니다.

Anthropic, OpenAI, Google Gemini, GitHub Copilot, OpenRouter, Cloudflare는 각 소유자의
상표입니다. Aelix는 독립 프로젝트이며, 이름은 연결 가능한 서비스를 식별하기 위해서만
사용합니다.
