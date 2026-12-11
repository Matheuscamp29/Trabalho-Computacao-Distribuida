import argparse
import json
import math
import statistics
import sys
import time

import requests
from PIL import Image

from distribuido.distributed_manager import cortar_tiles

CASOS = [
    ("imagens/images.jpg", "garrafa de agua"),
    ("imagens/prateleira.jpg", "caixa de cereal"),
    ("imagens/armario.jpg", "caixa de leite"),
]


def avisar(texto):
    print(texto, file=sys.stderr, flush=True)


def medir_local(repeticoes):
    from visao.classifier import carregar_clip
    from visao.pipeline import contar_objetos

    clip = carregar_clip()
    medicoes = []
    for imagem, objeto in CASOS:
        contar_objetos(clip, imagem, objeto)
        tempos = []
        contagens = []
        for i in range(repeticoes):
            inicio = time.perf_counter()
            resultado = contar_objetos(clip, imagem, objeto)
            tempos.append(int((time.perf_counter() - inicio) * 1000))
            contagens.append(resultado["contagem"])
            avisar(f"1 máquina, {imagem}, execução {i + 1} de {repeticoes}: {tempos[-1]} ms, contagem {contagens[-1]}")
        medicoes.append({"workers": 0, "imagem": imagem, "objeto": objeto, "tempos_ms": tempos,
                         "contagens": contagens, "reenvios": 0})
    return medicoes


def pedir(api, imagem, objeto, workers):
    with open(imagem, "rb") as arquivo:
        resposta = requests.post(f"{api}/contar", files={"imagem": arquivo},
                                 data={"objeto": objeto, "workers": workers}, timeout=900)
    if resposta.status_code != 200:
        raise SystemExit(f"a API respondeu {resposta.status_code} com workers={workers}: {resposta.text.strip()[:200]}")
    return resposta.json()


def medir_distribuido(api, lista_workers, repeticoes):
    saude = requests.get(f"{api}/health", timeout=10).json()
    if saude["status"] != "ok" or len(saude["workers"]) < max(lista_workers):
        raise SystemExit(f"a API precisa de {max(lista_workers)} workers vivos para esta medição; estado atual: {saude}")

    medicoes = []
    for workers in lista_workers:
        for imagem, objeto in CASOS:
            pedir(api, imagem, objeto, workers)
            tempos = []
            contagens = []
            reenvios = 0
            for i in range(repeticoes):
                corpo = pedir(api, imagem, objeto, workers)
                tempos.append(corpo["tempo_ms"])
                contagens.append(corpo["quantidade"])
                reenvios += sum(bloco["tentativas"] - 1 for bloco in corpo["distribuicao"])
                avisar(f"{workers} worker(s), {imagem}, execução {i + 1} de {repeticoes}: {tempos[-1]} ms, "
                       f"contagem {contagens[-1]}")
            medicoes.append({"workers": workers, "imagem": imagem, "objeto": objeto, "tempos_ms": tempos,
                             "contagens": contagens, "reenvios": reenvios})
    return medicoes


def ganho_previsto(workers):
    tiles = cortar_tiles(Image.new("RGB", (1000, 1000)))
    blocos_no_worker_mais_cheio = math.ceil(len(tiles) / workers)
    return 1 / (blocos_no_worker_mais_cheio * tiles[0]["fracao"])


def mostrar_tabela(arquivos):
    medicoes = []
    for caminho in arquivos:
        with open(caminho, encoding="utf-8") as arquivo:
            medicoes += json.load(arquivo)
    medicoes.sort(key=lambda m: (m["imagem"], m["workers"]))
    base = {m["imagem"]: statistics.mean(m["tempos_ms"]) for m in medicoes if m["workers"] == 0}

    ganhos = {}
    print(f"{'foto':24s} {'configuração':12s} {'média':>8s} {'desvio':>8s} {'ganho':>6s} {'previsto':>8s}  {'contagem':8s} reenvios")
    for m in medicoes:
        media = statistics.mean(m["tempos_ms"])
        desvio = statistics.stdev(m["tempos_ms"]) if len(m["tempos_ms"]) > 1 else 0.0
        nome = "1 máquina" if m["workers"] == 0 else f"{m['workers']} worker(s)"
        ganho = "-"
        previsto = "-"
        if m["workers"] > 0:
            previsto = f"{ganho_previsto(m['workers']):.2f}"
            if m["imagem"] in base:
                ganhos.setdefault(m["workers"], []).append(base[m["imagem"]] / media)
                ganho = f"{base[m['imagem']] / media:.2f}"
        contagem = "/".join(str(c) for c in sorted(set(m["contagens"])))
        print(f"{m['imagem']:24s} {nome:12s} {media / 1000:7.1f}s {desvio / 1000:7.1f}s {ganho:>6s} {previsto:>8s}  "
              f"{contagem:8s} {m['reenvios']}")

    for workers in sorted(ganhos):
        print(f"ganho médio com {workers} worker(s): {statistics.mean(ganhos[workers]):.2f} "
              f"(previsto {ganho_previsto(workers):.2f})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mede o tempo da contagem em uma máquina e no modo distribuído.")
    parser.add_argument("modo", choices=["local", "distribuido", "tabela"],
                        help="local mede uma máquina só, distribuido mede pela API, tabela junta os resultados")
    parser.add_argument("arquivos", nargs="*", help="no modo tabela, os arquivos JSON gerados pelos outros dois modos")
    parser.add_argument("--api", default="http://127.0.0.1:8000", help="endereço da API")
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4], help="quantidades de workers a medir")
    parser.add_argument("--repeticoes", type=int, default=5, help="execuções medidas por foto, fora uma de aquecimento")
    a = parser.parse_args()

    if a.modo == "tabela":
        mostrar_tabela(a.arquivos)
    elif a.modo == "local":
        json.dump(medir_local(a.repeticoes), sys.stdout, ensure_ascii=False, indent=2)
    else:
        json.dump(medir_distribuido(a.api.rstrip("/"), a.workers, a.repeticoes), sys.stdout, ensure_ascii=False, indent=2)
