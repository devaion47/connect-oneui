"""산출물 폴더와 도구·다운로드 폴더 고르기.

BASE_DIR는 set_tools_dir가 바꾼다. 다른 모듈은 값을 복사하지 말고 folders.BASE_DIR처럼 읽어야 한다.
"""
import os
from pathlib import Path

from . import env
from . import toolchain as _tc
from .i18n import t
from .runner import ROOT
from .ui import Abort

# 펌웨어로 만든 베이스 이미지를 빌드할 때까지 두는 곳
BASE_DIR = _tc.TEMP / "base"


def default_output_dir():
    """산출물·백업 폴더의 기본값. NPAY_OUTPUT_DIR이 있으면 그것."""
    if os.environ.get("NPAY_OUTPUT_DIR"):
        return os.environ["NPAY_OUTPUT_DIR"]
    documents = Path.home() / "Documents"
    # 문서 폴더가 없으면 홈 아래에 두되, 한 줄 설치 위치(~/connect-oneui)와 겹치지 않는 이름을 쓴다.
    return str(documents / "connect-oneui" if documents.is_dir() else Path.home() / "connect-oneui-output")


def _make_outside_program(picked, inside_key):
    """picked 폴더를 만든다. 프로그램 폴더는 새 버전을 받을 때 바뀌므로 그 안이면 inside_key 문구로 멈춘다."""
    if picked == ROOT or ROOT in picked.parents:
        raise Abort(t(inside_key, path=ROOT))
    try:
        picked.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Abort(t("flow.output.cannot_create", path=picked, error=exc)) from exc
    return picked


def check_output_dir(path):
    """산출물·백업 폴더로 쓸 수 있는지 보고 만든다. 프로그램 폴더는 새 버전을 받을 때 바뀌므로 그 안은 안 된다."""
    text = str(path or "").strip()
    if not text:
        raise Abort(t("flow.output.empty"))
    return _make_outside_program(Path(os.path.expanduser(text)).resolve(), "flow.output.inside_program")


def check_tools_dir(path):
    """도구·다운로드 폴더로 쓸 수 있는지 보고 만든다. 비우면 기본(OS 임시 폴더)이라 None을 돌려준다.
    프로그램 폴더는 새 버전을 받을 때 바뀌므로 그 안은 안 된다."""
    text = str(path or "").strip()
    if not text:
        return None
    picked = Path(os.path.expanduser(text)).resolve()
    if picked == _tc.default_temp_root().resolve():
        return None
    return _make_outside_program(picked, "flow.tools.inside_program")


def set_tools_dir(path):
    """도구·다운로드 폴더를 바꾼다(None이면 기본). 이 프로세스에서 그 폴더를 쓰는 값도 함께 바꾼다. 이미 받은 도구는 옮기지 않고 1단계가 새 위치에 다시 받는다."""
    global BASE_DIR
    _tc.choose_temp_root(path)
    env.TC = _tc.DIR
    BASE_DIR = _tc.TEMP / "base"
    return _tc.TEMP
