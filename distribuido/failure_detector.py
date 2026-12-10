import os
import threading
import time

import requests

from distribuido import logical_clock

HEARTBEAT_S = float(os.environ.get("HEARTBEAT_S", 1))
TIMEOUT_HEARTBEAT_S = float(os.environ.get("TIMEOUT_HEARTBEAT_S", 1.5))
FALHAS_PARA_MORTO = int(os.environ.get("FALHAS_PARA_MORTO", 3))

falhas = {}
trava = threading.Lock()


def classificar(seguidas):
    if seguidas == 0:
        return "vivo"
    if seguidas < FALHAS_PARA_MORTO:
        return "suspeito"
    return "morto"


def estado(url):
    with trava:
        return classificar(falhas.get(url, 0))


def registrar(url, respondeu, motivo):
    with trava:
        seguidas = falhas.get(url, 0)
        antes = classificar(seguidas)
        seguidas = 0 if respondeu else seguidas + 1
        falhas[url] = seguidas
        depois = classificar(seguidas)
    if antes != depois:
        carimbo = logical_clock.tick()
        print(f"[api] DETECTOR worker={url} {antes}->{depois} lamport={carimbo} motivo={motivo}", flush=True)


def registrar_sucesso(url):
    registrar(url, True, "voltou a responder")


def registrar_falha(url, motivo):
    registrar(url, False, motivo)


def verificar(url):
    try:
        respondeu = requests.get(f"{url}/health", timeout=TIMEOUT_HEARTBEAT_S).status_code == 200
    except requests.RequestException:
        respondeu = False
    if respondeu:
        registrar_sucesso(url)
    else:
        registrar_falha(url, "sem resposta ao heartbeat")


def vigiar(url):
    while True:
        verificar(url)
        time.sleep(HEARTBEAT_S)


def iniciar(urls):
    for url in urls:
        threading.Thread(target=vigiar, args=(url,), daemon=True).start()
