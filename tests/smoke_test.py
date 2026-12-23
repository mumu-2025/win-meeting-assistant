from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "bin" / "python"
if not PY.exists():
    PY = Path(sys.executable)


def main() -> int:
    # 先跑单元测试
    r = subprocess.run([str(PY), str(ROOT / "tests" / "test_mute_and_recorder.py")], cwd=ROOT)
    if r.returncode != 0:
        return r.returncode

    env = dict(**{k: v for k, v in __import__("os").environ.items()})
    # 不提供真实 key；会议 start 应失败，但 API 状态/闸门可用
    # 置空而不是删除：本机 .env 里即使保存过 Key，测试也按“没有 Key”运行
    env["GEMINI_API_KEY"] = ""
    env["DASHSCOPE_API_KEY"] = ""
    env["OPENAI_API_KEY"] = ""

    proc = subprocess.Popen(
        [str(PY), "main.py", "--no-ui", "--mock-audio"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base = "http://127.0.0.1:8765"
    try:
        ok = False
        for _ in range(40):
            try:
                resp = httpx.get(f"{base}/health", timeout=0.5)
                if resp.status_code == 200:
                    ok = True
                    break
            except Exception:
                time.sleep(0.25)
        if not ok:
            print(proc.stdout.read() if proc.stdout else "")
            raise RuntimeError("API 未能启动")

        st = httpx.get(f"{base}/v1/status", timeout=2).json()
        assert st["allow_speak"] is False, st
        assert st["meeting_status"] == "idle", st

        allow = httpx.post(f"{base}/v1/speak/allow", timeout=2).json()
        assert allow["allow_speak"] is True
        forbid = httpx.post(f"{base}/v1/speak/forbid", timeout=2).json()
        assert forbid["allow_speak"] is False
        toggled = httpx.post(f"{base}/v1/speak/toggle", timeout=2).json()
        assert toggled["allow_speak"] is True
        httpx.post(f"{base}/v1/speak/forbid", timeout=2)
        nudged = httpx.post(f"{base}/v1/speak/nudge", timeout=2).json()
        assert nudged["allow_speak"] is True
        httpx.post(f"{base}/v1/speak/forbid", timeout=2)

        # 无 key 时开始会议应 400
        start = httpx.post(f"{base}/v1/meeting/start", timeout=3)
        assert start.status_code == 400, start.text
        assert ("API Key" in start.text) and ("复制" not in start.text), start.text

        print("smoke_test: PASS")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
