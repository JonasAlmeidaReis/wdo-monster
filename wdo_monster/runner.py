"""Ordinary local child process, deliberately not a sandbox."""

import multiprocessing as mp
import traceback

from .models import Signal


def _worker(pipe, code, params):
    try:
        namespace = {"__name__": "wdo_strategy"}
        exec(compile(code, "<strategy>", "exec"), namespace)
        callback = namespace["on_bar"]
        state = {}
        pipe.send({"ready": True})
        while True:
            command, data = pipe.recv()
            if command == "close":
                break
            if command == "state":
                state = data
                pipe.send({"ok": True})
            else:
                result = Signal.model_validate(callback(data, state, params)).model_dump(mode="json")
                pipe.send({"signal": result, "state": state})
    except (EOFError, BrokenPipeError):
        pass
    except BaseException:
        try:
            pipe.send({"error": traceback.format_exc(limit=5)})
        except (EOFError, BrokenPipeError):
            pass
    finally:
        pipe.close()


class Runner:
    def __init__(self, code, params, timeout=2):
        self.timeout = timeout
        self.state = {}
        ctx = mp.get_context("spawn")
        self.pipe, child = ctx.Pipe()
        self.process = ctx.Process(target=_worker, args=(child, code, params), daemon=True)
        self.process.start()
        child.close()
        try:
            self._receive(15)
        except BaseException:
            self.close()
            raise

    def _receive(self, timeout=None):
        if not self.pipe.poll(timeout or self.timeout):
            self.close()
            raise TimeoutError("Estratégia excedeu o tempo de resposta")
        response = self.pipe.recv()
        if "error" in response:
            self.close()
            raise RuntimeError(response["error"])
        return response

    def evaluate(self, context):
        self.pipe.send(("bar", context))
        response = self._receive()
        self.state = response["state"]
        return Signal.model_validate(response["signal"])

    def set_state(self, state):
        self.pipe.send(("state", state))
        self._receive()
        self.state = state

    def filled(self, side, day):
        self.set_state({**self.state, day.isoformat() + side: True})

    def close(self):
        if self.process.is_alive():
            self.process.terminate()
        self.process.join(timeout=2)
        self.pipe.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
