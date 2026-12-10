import os
import threading
import time

PERMITIDA = os.environ.get("PERMITIR_FALHAS", "").strip().lower() in ("1", "true", "sim")
MODOS = ("nenhuma", "erro", "corromper", "atraso", "congelar", "morrer")

armada = {"modo": "nenhuma", "vezes": 0, "segundos": 0.0, "congelado_ate": 0.0}
trava = threading.Lock()


def armar(modo, vezes, segundos):
    with trava:
        armada["modo"] = modo
        armada["vezes"] = 0 if modo == "nenhuma" else vezes
        armada["segundos"] = segundos
        if modo == "nenhuma":
            armada["congelado_ate"] = 0.0


def consumir():
    with trava:
        if armada["vezes"] <= 0:
            return "nenhuma", 0.0
        armada["vezes"] -= 1
        if armada["modo"] == "congelar":
            armada["congelado_ate"] = time.time() + armada["segundos"]
        return armada["modo"], armada["segundos"]


def esperar_descongelar():
    while True:
        with trava:
            falta = armada["congelado_ate"] - time.time()
        if falta <= 0:
            return
        time.sleep(min(falta, 0.1))
