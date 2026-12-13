# blendsock

Claude Code가 열려 있는 Blender 장면을 읽고, 파이썬(bpy)으로 모델링하고, 스크린샷으로 확인하고, GLB로 내보낼 수 있게 하는 개인용 MCP 서버와 Blender 애드온입니다.

## 설치

```bash
uv sync
uv run python scripts/install_addon.py
```

1. Blender에서 Edit > Preferences > Add-ons > **Blendsock**를 켭니다.
2. Claude Code에 등록합니다 (`--scope`는 `user` 또는 `project`):

```bash
claude mcp add blendsock --scope user -- uv run --directory /path/to/blendsock blendsock
```

## 쓰는 법

- 3D 뷰에서 `N` > **Blendsock** 탭 > **Start**를 누르면 연결을 받습니다. 다 쓰면 **Stop**을 누르세요.
- Start 상태에서는 Claude가 이 Blender에서 파이썬을 실행할 수 있습니다. 작업 중인 파일은 미리 저장하세요.
- `run_python`과 `import_model`은 실행마다 undo 단계를 하나 남깁니다(Ctrl+Z).
- 애드온 코드를 고친 뒤에는 설치 스크립트를 다시 실행하고 Blender를 재시작합니다.

## 도구

| 도구 | 하는 일 |
|---|---|
| `scene_info` | 오브젝트 목록과 위치·회전·크기, 활성·선택 오브젝트 |
| `object_info` | 오브젝트 하나의 치수, 버텍스·면 수, 재질, 모디파이어 |
| `run_python` | bpy 코드 실행, 출력 반환. `timeout_s`는 기다리기만 멈추고 실행은 못 멈춥니다 |
| `viewport_screenshot` | 3D 뷰 PNG (Blender 창이 있어야 함) |
| `export_glb` | 장면 또는 선택을 `.glb`로 저장 |
| `import_model` | `.glb` `.gltf` `.fbx` `.obj` 불러오기 (`.blend`는 거부) |

`export_glb`와 `import_model`은 `BLENDSOCK_ROOT`(기본 `~/projects`) 아래 절대 경로만 받습니다. 기존 파일은 `overwrite=true`일 때만 덮어씁니다.

## 보안 설계

- **TCP 없음.** `~/Library/Application Support/Blendsock/blendsock.sock` 유닉스 소켓만 씁니다. 디렉터리 0700, 소켓 0600이라 내 계정만 접속할 수 있습니다.
- **토큰.** Start할 때마다 새 토큰을 만들어 같은 폴더의 `token`(0600)에 둡니다. 토큰이 틀린 요청은 답 없이 끊습니다.
- **수동 시작.** 자동 시작이 없습니다. Stop, 애드온 해제, Blender 종료 때 소켓과 토큰 파일을 지웁니다.
- **외부 네트워크 없음.** 텔레메트리, 업데이트 확인, 외부 서비스 호출이 없습니다. `tests/test_layout.py`가 네트워크 모듈과 TCP 소켓 사용을 검사합니다.
- **버전 고정.** `mcp==2.3.0`, `uv.lock`.
- `run_python`은 무엇이든 실행할 수 있으므로 진짜 경계는 소켓 접근 제한과 Claude Code의 도구 실행 허락입니다. 경로 제한은 실수 방지용입니다.

## 테스트

```bash
uv run pytest
```

`tests/test_blender_integration.py`는 화면 없는 Blender(`BLENDER_BIN`, 기본 `/Applications/Blender.app/...`)를 띄워 실제 애드온까지 확인합니다. 스크린샷과 undo는 창이 있어야 해서 직접 확인해야 합니다.
