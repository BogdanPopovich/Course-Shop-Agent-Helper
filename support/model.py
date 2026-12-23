"""Запуск локального llama-server и выбор действия из закрытого списка."""


import json
import os
import secrets
import shutil
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from download_model import MODEL


class Planner:
    def __init__(self, port, key):
        self.url = f"http://127.0.0.1:{port}"
        self.headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}
        self.client = build_opener(ProxyHandler({}))

    def request(self, path, body=None, timeout=90):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = Request(self.url + path, data=data, headers=self.headers)
        with self.client.open(req, timeout=timeout) as response:
            return json.load(response)

    def complete(self, system, query, grammar, budget, seed):
        # Сообщение покупателя не может закрыть роль в ChatML.
        safe = query.replace("<|", "‹|").replace("|>", "|›")
        prompt = (f"<|im_start|>system\n{system}"
                  f"<|im_end|>\n<|im_start|>user\n{safe}<|im_end|>\n<|im_start|>assistant\n")
        output = self.request("/completion", {
            "prompt": prompt, "grammar": grammar,
            "temperature": 0.3, "seed": seed, "n_predict": budget, "cache_prompt": True,
        })
        return output["content"].strip(), output["tokens_evaluated"], output["tokens_predicted"]

    def choose(self, task, options, query, seed):
        menu = "\n".join(f"{k}. {v}" for k, v in options.items())
        grammar = "root ::= " + " | ".join(map(json.dumps, options))
        choice, n_in, n_out = self.complete(
            f"{task}\n{menu}\nОтветь только одной буквой.", query, grammar, 1, seed)
        if choice not in options:
            raise RuntimeError("Модель не выбрала допустимый вариант")
        return choice, n_in, n_out

    def quote(self, title, lines, query, seed):
        """Декодирование по грамматике из найденных фактов. Допустимы одна или две цитаты."""
        task = ("Ответь по разделу «" + title + "». Процитируй одну подходящую строку. "
                "Если вопрос составной, выбери две. Без подходящих фактов напиши НЕТ.\n"
                + "\n".join(lines))
        rule = 'root ::= "НЕТ" | fact ("\\n" fact)?\nfact ::= ' + " | ".join(
            json.dumps(line, ensure_ascii=False) for line in lines)
        return self.complete(task, query, rule, 240, seed)


def executable(engine):
    matches = list((MODEL.parent / engine).rglob("llama-server.exe"))
    path = matches[0] if matches else shutil.which("llama-server")
    if not path or not MODEL.is_file():
        raise SystemExit(f"Сначала выполните python download_model.py --windows {engine}")
    return Path(path)


@contextmanager
def local_model(engine):
    binary = executable(engine)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    key = secrets.token_hex(24)
    model = Planner(port, key)
    cmd = [str(binary), "-m", str(MODEL), "-c", "2048", "-np", "1",
           "--host", "127.0.0.1", "--port", str(port), "--no-ui",
           "-ngl", "0" if engine == "cpu" else "99", "-t", "6"]
    log = MODEL.parent / "server.log"
    with log.open("wb") as stream:
        process = subprocess.Popen(cmd, stdout=stream, stderr=subprocess.STDOUT,
                                   env={**os.environ, "LLAMA_API_KEY": key})
        try:
            for _ in range(600):
                if process.poll() is not None:
                    raise RuntimeError(f"Не удалось запустить модель. См. {log}")
                try:
                    if model.request("/health", timeout=1).get("status") == "ok":
                        break
                except (URLError, TimeoutError):
                    pass
                time.sleep(0.15)
            else:
                raise TimeoutError(f"Загрузка модели заняла слишком много времени. См. {log}")
            yield model
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
