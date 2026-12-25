"""Exercise both optional CUDA workers on the same generated frames, offline."""

from tests.vision.fixtures.images import fixture
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep


from nowtime.adapters.models import tool_calls as deep_model, compatible as providers
from nowtime.adapters.vision.ocr import gpu_ocr
from nowtime.adapters.vision import local_vision
from nowtime.adapters.windows import watch


def main():
    assert __debug__ and providers.LOCAL_VISION.base_url == "http://127.0.0.1:18327/v1"
    assert gpu_ocr.available() and local_vision.available()
    # Whole-device samples include other applications. No process details are collected.
    samples = []
    with subprocess.Popen(
        [
            "nvidia-smi",
            "-i",
            "0",
            "--query-gpu=memory.used",
            "--format=csv,noheader,nounits",
            "-lms",
            "100",
        ],
        stdout=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as monitor:

        def sample():
            for line in monitor.stdout:
                if line.strip().isdigit():
                    samples.append(int(line))

        worker = Thread(target=sample, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if samples:
                    break
                sleep(0.02)
            assert samples, "nvidia-smi did not report memory"
            exercise()
        finally:
            monitor.terminate()
            monitor.wait(3)
            worker.join(2)
    print("Device MiB baseline, peak, increase", samples[0], max(samples), max(samples) - samples[0])


def exercise():
    reader = gpu_ocr.Worker()
    vision = local_vision.Managed()
    pool = deep_model.FlashSession(providers.LOCAL_VISION, text_reply=True, local_server=vision)
    stop = Event()

    def read(frame, start, answer):
        reader.submit(frame)
        while not (lines := reader.latest(frame)):
            assert not reader.failed and monotonic() - start < 95
            sleep(0.002)
        assert any(x.text.replace(" ", "") == f"Project{answer:02d}" for x in lines)
        return round(1000 * (monotonic() - start))

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            cases = (17, 25, 38, 46, 59, 62)
            exact = 0
            for version, i in enumerate(cases, start=1):
                pic = fixture(i)
                start = monotonic()
                frame = watch.Frame(version, start, True, pic.image, "", None, pic.rect, pic.title)
                pending = executor.submit(read, frame, start, i)
                events = []
                vision.ensure(stop)
                deep_model.run(
                    frame,
                    (),
                    "请只回复画面中 Project 后面的两位数字。",
                    [],
                    [],
                    False,
                    stop,
                    lambda k, v, record=events: record.append((k, v, monotonic())),
                    channel=pool,
                )
                assert events[0][0] == "chunk" and events[-1][0] == "finish"
                match = events[-1][1].strip() == str(i)
                exact += int(match)
                print(
                    "OCR ms, first chunk ms, exact reply",
                    pending.result(),
                    round(1000 * (events[0][2] - start)),
                    match,
                )
            print("Exact replies", exact, "/", len(cases))
            assert exact == len(cases), "Unexpected answer or format on a synthetic frame"
    finally:
        stop.set()
        pool.close()
        vision.close()
        reader.close()
        assert pool.wait_closed(5) and vision.wait_closed(5) and reader.wait_closed(5)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    main()
