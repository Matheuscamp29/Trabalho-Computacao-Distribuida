import logging
import os
import time

import numpy as np
from flask import Flask, Response, jsonify, request
from PIL import Image

from distribuido import fault_injection, logical_clock
from visao.classifier import carregar_clip
from visao.pipeline import gerar_mascara

WORKER_ID = os.environ.get("WORKER_ID", f"worker-{os.getpid()}")

app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)
clip = carregar_clip()
print(f"[{WORKER_ID}] CLIP '{clip['nome']}' carregado (device={clip['device']})", flush=True)


@app.get("/health")
def health():
    fault_injection.esperar_descongelar()
    return jsonify(status="ok", worker=WORKER_ID)


@app.post("/falha")
def falha():
    if not fault_injection.PERMITIDA:
        return jsonify(erro="injeção de falhas desligada: suba o worker com PERMITIR_FALHAS=1"), 403
    modo = request.form.get("modo", "nenhuma")
    if modo not in fault_injection.MODOS:
        return jsonify(erro=f"modo deve ser um de: {', '.join(fault_injection.MODOS)}"), 400
    vezes = request.form.get("vezes", 1, type=int)
    segundos = request.form.get("segundos", 10.0, type=float)
    fault_injection.armar(modo, vezes, segundos)
    print(f"[{WORKER_ID}] FALHA armada modo={modo} vezes={vezes} segundos={segundos}", flush=True)
    return jsonify(worker=WORKER_ID, modo=modo, vezes=vezes, segundos=segundos)


@app.post("/process_tile")
def process_tile():
    task_id = request.headers.get("X-Task-Id")
    carimbo_remoto = request.headers.get("X-Lamport-Timestamp", type=int)
    if not task_id or carimbo_remoto is None or carimbo_remoto < 0:
        return jsonify(erro="cabeçalhos X-Task-Id e X-Lamport-Timestamp são obrigatórios"), 422
    if "imagem" not in request.files or "objeto" not in request.form:
        return jsonify(erro="campos 'imagem' e 'objeto' são obrigatórios"), 422

    carimbo = logical_clock.receive(carimbo_remoto)
    print(f"[{WORKER_ID}] RECEIVE task={task_id} remote={carimbo_remoto} lamport={carimbo}", flush=True)
    cabecalhos = {"X-Task-Id": task_id, "X-In-Reply-To": str(carimbo_remoto), "X-Worker-Id": WORKER_ID}

    modo, segundos = fault_injection.consumir()
    if modo != "nenhuma":
        print(f"[{WORKER_ID}] FALHA modo={modo} task={task_id}", flush=True)
    if modo == "morrer":
        os._exit(1)
    if modo == "atraso":
        time.sleep(segundos)
    fault_injection.esperar_descongelar()

    try:
        if modo == "erro":
            raise RuntimeError("falha injetada")
        imagem = np.array(Image.open(request.files["imagem"].stream).convert("RGB"))
        print(f"[{WORKER_ID}] processando task={task_id} tile={imagem.shape[1]}x{imagem.shape[0]}", flush=True)
        mascara, _, _, _ = gerar_mascara(
            clip, imagem, request.form["objeto"],
            n_segmentos=request.form.get("segmentos", 600, type=int),
            compacidade=request.form.get("compacidade", 10.0, type=float),
            limiar=request.form.get("limiar", 0.6, type=float),
            janela_frac=request.form.get("janela", 0.08, type=float),
        )
        corpo = mascara.astype(np.uint8).tobytes()
        if modo == "corromper":
            corpo = corpo[:-1]
        carimbo = logical_clock.tick()
        print(f"[{WORKER_ID}] SEND task={task_id} lamport={carimbo}", flush=True)
        return Response(corpo, mimetype="application/octet-stream",
                        headers={**cabecalhos, "X-Lamport-Timestamp": str(carimbo)})
    except Exception as e:
        carimbo = logical_clock.tick()
        print(f"[{WORKER_ID}] SEND_ERROR task={task_id} lamport={carimbo} error={e}", flush=True)
        return Response(str(e), status=500, headers={**cabecalhos, "X-Lamport-Timestamp": str(carimbo)})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8001)))
