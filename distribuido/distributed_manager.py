import io
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import numpy as np
import requests

from distribuido import failure_detector, logical_clock

WORKER_URLS = [u.strip().rstrip("/") for u in
               os.environ.get("WORKER_URLS", "http://127.0.0.1:8001,http://127.0.0.1:8002").split(",") if u.strip()]
TIMEOUT_S = int(os.environ.get("TIMEOUT_S", 300))
TIMEOUT_CONEXAO_S = float(os.environ.get("TIMEOUT_CONEXAO_S", 3))
MAX_TENTATIVAS = int(os.environ.get("MAX_TENTATIVAS", 3))
LIMITE_POR_WORKER = int(os.environ.get("LIMITE_POR_WORKER", 2))
ESPERA_S = float(os.environ.get("ESPERA_S", 0.5))

vagas_ocupadas = {}
trava_carga = threading.Lock()


def cortar_tiles(imagem, linhas=2, colunas=2, sobreposicao=0.2):
    largura, altura = imagem.size
    tile_largura = largura // colunas
    tile_altura = altura // linhas
    margem_x = int(tile_largura * sobreposicao)
    margem_y = int(tile_altura * sobreposicao)

    tiles = []
    for linha in range(linhas):
        for coluna in range(colunas):
            x0 = coluna * tile_largura
            y0 = linha * tile_altura
            x1 = (coluna + 1) * tile_largura if coluna < colunas - 1 else largura
            y1 = (linha + 1) * tile_altura if linha < linhas - 1 else altura

            rx0 = max(0, x0 - margem_x)
            ry0 = max(0, y0 - margem_y)
            rx1 = min(largura, x1 + margem_x)
            ry1 = min(altura, y1 + margem_y)

            tiles.append({
                "imagem": imagem.crop((rx0, ry0, rx1, ry1)),
                "recorte": (rx0, ry0, rx1, ry1),
                "centro": (x0, y0, x1, y1),
                "fracao": (rx1 - rx0) * (ry1 - ry0) / (largura * altura),
            })
    return tiles


def reservar_worker(urls, tentados, preferido):
    while True:
        vivos = [u for u in urls if failure_detector.estado(u) != "morto"]
        if not vivos:
            return None
        candidatos = [u for u in vivos if u not in tentados] or vivos
        with trava_carga:
            livres = [u for u in candidatos if vagas_ocupadas.get(u, 0) < LIMITE_POR_WORKER]
            if livres:
                escolhido = preferido if preferido in livres else min(livres, key=lambda u: vagas_ocupadas.get(u, 0))
                vagas_ocupadas[escolhido] = vagas_ocupadas.get(escolhido, 0) + 1
                return escolhido
        time.sleep(0.05)


def liberar_worker(url):
    with trava_carga:
        vagas_ocupadas[url] -= 1


def ler_resposta(resposta, task_id, carimbo_envio, tile):
    if resposta.status_code != 200:
        return None, f"worker respondeu {resposta.status_code}: {resposta.text[:200]}"
    if resposta.headers.get("X-Task-Id") != task_id:
        return None, "resposta de outra tarefa"
    if resposta.headers.get("X-In-Reply-To") != str(carimbo_envio):
        return None, "resposta não corresponde a este envio"
    carimbo_remoto = resposta.headers.get("X-Lamport-Timestamp", "")
    if not carimbo_remoto.isdigit() or int(carimbo_remoto) <= carimbo_envio:
        return None, "carimbo de Lamport ausente ou anterior ao envio"
    rx0, ry0, rx1, ry1 = tile["recorte"]
    if len(resposta.content) != (ry1 - ry0) * (rx1 - rx0):
        return None, "máscara com tamanho diferente do bloco"
    return np.frombuffer(resposta.content, dtype=np.uint8).reshape(ry1 - ry0, rx1 - rx0), None


def enviar_tile(url, tile, objeto, parametros, task_id, pedido):
    buffer = io.BytesIO()
    tile["imagem"].save(buffer, format="JPEG")

    with pedido["trava"]:
        if task_id in pedido["mascaras"]:
            return
        carimbo_envio = logical_clock.tick()
        pedido["vigente"][task_id] = carimbo_envio
        pedido["envios"][task_id] = pedido["envios"].get(task_id, 0) + 1
        tentativa = pedido["envios"][task_id]
    print(f"[api] SEND task={task_id} tentativa={tentativa} worker={url} lamport={carimbo_envio}", flush=True)

    try:
        resposta = requests.post(
            f"{url}/process_tile",
            data={
                "objeto": objeto,
                "limiar": parametros.get("limiar", 0.6),
                "segmentos": max(10, round(parametros.get("segmentos", 600) * tile["fracao"])),
                "compacidade": parametros.get("compacidade", 10.0),
                "janela": parametros.get("janela", 0.08),
            },
            files={"imagem": ("tile.jpg", buffer.getvalue(), "image/jpeg")},
            headers={"X-Task-Id": task_id, "X-Lamport-Timestamp": str(carimbo_envio)},
            timeout=(TIMEOUT_CONEXAO_S, TIMEOUT_S),
        )
    except requests.RequestException as e:
        carimbo = logical_clock.tick()
        print(f"[api] ERROR task={task_id} tentativa={tentativa} worker={url} lamport={carimbo} error={e}", flush=True)
        failure_detector.registrar_falha(url, "falha de comunicação no envio de um bloco")
        return

    failure_detector.registrar_sucesso(url)
    carimbo_remoto = resposta.headers.get("X-Lamport-Timestamp", "")
    if carimbo_remoto.isdigit():
        carimbo = logical_clock.receive(int(carimbo_remoto))
        print(f"[api] RECEIVE task={task_id} tentativa={tentativa} worker={url} remote={carimbo_remoto} lamport={carimbo}",
              flush=True)

    mascara, erro = ler_resposta(resposta, task_id, carimbo_envio, tile)
    if erro:
        carimbo = logical_clock.tick()
        print(f"[api] ERROR task={task_id} tentativa={tentativa} worker={url} lamport={carimbo} error={erro}", flush=True)
        return

    with pedido["trava"]:
        vigente = pedido["vigente"].get(task_id)
        if vigente == carimbo_envio:
            pedido["mascaras"][task_id] = mascara
            pedido["respondeu"][task_id] = resposta.headers.get("X-Worker-Id", url)
    if vigente != carimbo_envio:
        carimbo = logical_clock.tick()
        print(f"[api] DISCARD task={task_id} tentativa={tentativa} worker={url} lamport={carimbo} "
              f"motivo=resposta atrasada: responde ao envio {carimbo_envio}, o envio vigente é {vigente}", flush=True)


def resolver_tile(tile, objeto, parametros, task_id, urls, preferido, pedido):
    inicio = time.time()
    tentados = []
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        if tentativa > 1:
            time.sleep(ESPERA_S * 2 ** (tentativa - 2))
        worker = reservar_worker(urls, tentados, preferido)
        if worker is None:
            break
        tentados.append(worker)

        envio = threading.Thread(target=enviar_tile, args=(worker, tile, objeto, parametros, task_id, pedido), daemon=True)
        envio.start()
        while envio.is_alive() and failure_detector.estado(worker) != "morto":
            envio.join(0.05)
        liberar_worker(worker)

        with pedido["trava"]:
            resolvido = task_id in pedido["mascaras"]
        if resolvido:
            break
        if envio.is_alive():
            carimbo = logical_clock.tick()
            print(f"[api] ABANDON task={task_id} worker={worker} lamport={carimbo} motivo=worker declarado morto",
                  flush=True)

    with pedido["trava"]:
        if task_id not in pedido["mascaras"]:
            pedido["vigente"][task_id] = None
        return {
            "mascara": pedido["mascaras"].get(task_id),
            "worker": pedido["respondeu"].get(task_id),
            "tentativas": pedido["envios"].get(task_id, 0),
            "tempo_ms": int((time.time() - inicio) * 1000),
        }


def processar_distribuido(imagem, objeto, parametros, worker_urls=None):
    urls = worker_urls or WORKER_URLS
    if not urls:
        raise ValueError("WORKER_URLS deve conter pelo menos um worker")

    tiles = cortar_tiles(imagem)
    codigo = uuid4().hex[:12]
    pedido = {"trava": threading.Lock(), "vigente": {}, "envios": {}, "mascaras": {}, "respondeu": {}}

    with ThreadPoolExecutor(max_workers=len(tiles)) as pool:
        tarefas = []
        for i, tile in enumerate(tiles):
            preferido = urls[i % len(urls)]
            tarefas.append(pool.submit(resolver_tile, tile, objeto, parametros, f"{codigo}-{i}", urls, preferido, pedido))
        blocos = [t.result() for t in tarefas]

    falhas = [i for i, bloco in enumerate(blocos) if bloco["mascara"] is None]
    if falhas:
        estados = ", ".join(f"{u} {failure_detector.estado(u)}" for u in urls)
        raise RuntimeError(f"Falha ao processar tiles: {falhas} (workers: {estados})")

    largura, altura = imagem.size
    mascara_global = np.zeros((altura, largura), dtype=bool)
    for tile, bloco in zip(tiles, blocos):
        rx0, ry0, _, _ = tile["recorte"]
        x0, y0, x1, y1 = tile["centro"]
        mascara_global[y0:y1, x0:x1] = bloco["mascara"][y0 - ry0:y1 - ry0, x0 - rx0:x1 - rx0].astype(bool)
    print(f"[api] pedido={codigo} pixels positivos na máscara global: {int(mascara_global.sum())}", flush=True)

    distribuicao = [{"bloco": i, "worker": bloco["worker"], "tentativas": bloco["tentativas"], "tempo_ms": bloco["tempo_ms"]}
                    for i, bloco in enumerate(blocos)]
    return mascara_global, distribuicao
