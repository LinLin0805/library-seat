"""로컬 비밀 설정 파일(instance/config.py) 생성.

사용법: python -m app.local_setup

세션 비밀 키를 무작위로 만들어 Git에서 제외된 instance/config.py에 저장한다.
이미 파일이 있으면 덮어쓰지 않는다.
"""

import secrets
import sys
from pathlib import Path

INSTANCE_DIR = Path(__file__).resolve().parent.parent / "instance"


def write_config(instance_dir: Path = INSTANCE_DIR) -> Path:
    path = instance_dir / "config.py"
    if path.exists():
        raise FileExistsError(f"{path} 파일이 이미 있습니다. 덮어쓰지 않습니다.")
    instance_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(f'SECRET_KEY = "{secrets.token_hex(32)}"\n', encoding="utf-8")
    return path


def main() -> int:
    try:
        path = write_config()
    except FileExistsError as error:
        print(error)
        return 1
    print(f"세션 비밀 키를 만들었습니다: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
