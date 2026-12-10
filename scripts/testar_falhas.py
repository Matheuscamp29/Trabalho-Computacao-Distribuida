import argparse
import time

import requests

CENARIOS = [
    ("sem falha", "nenhuma", 0, 200),
    ("um worker devolve erro em um bloco", "erro", 1, 200),
    ("um worker devolve resposta corrompida", "corromper", 1, 200),
    ("um worker congela no meio do pedido", "congelar", 1, 200),
    ("um worker cai no meio do pedido", "morrer", 1, 200),
    ("todos os workers caem", "morrer", None, 503),
    ("sem falha, depois da volta dos workers", "nenhuma", 0, 200),
]


def esperar_workers(api, prazo_s):
    limite = time.time() + prazo_s
    while time.time() < limite:
        try:
            saude = requests.get(f"{api}/health", timeout=5).json()
            if saude["status"] == "ok":
                return sorted(saude["workers"])
        except requests.RequestException:
            pass
        time.sleep(1)
    return None


def armar(worker, modo, segundos):
    resposta = requests.post(f"{worker}/falha", data={"modo": modo, "vezes": 1, "segundos": segundos}, timeout=5)
    if resposta.status_code != 200:
        raise SystemExit(f"não consegui armar a falha em {worker}: {resposta.status_code} {resposta.text.strip()}")


def contar(api, imagem, objeto):
    inicio = time.time()
    with open(imagem, "rb") as arquivo:
        resposta = requests.post(f"{api}/contar", files={"imagem": arquivo}, data={"objeto": objeto}, timeout=900)
    return resposta, time.time() - inicio


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Roda um pedido de contagem em cada cenário de falha e mostra o que a API fez.")
    parser.add_argument("--api", default="http://127.0.0.1:8000", help="endereço da API")
    parser.add_argument("--imagem", default="imagens/images.jpg", help="foto usada em todos os cenários")
    parser.add_argument("--objeto", default="garrafa de agua", help="objeto a contar")
    parser.add_argument("--congelar", type=float, default=25.0, help="segundos que o worker fica congelado")
    parser.add_argument("--espera", type=float, default=300.0, help="segundos de espera pela volta dos workers entre cenários")
    a = parser.parse_args()
    api = a.api.rstrip("/")

    referencia = None
    tempo_sem_falha = 0.0
    reprovados = 0
    print(f"{'cenário':42s} {'http':>4s} {'qtd':>4s}  {'tentativas':10s}  {'quem respondeu':34s} {'tempo':>7s}  resultado")
    for nome, modo, alvos, esperado in CENARIOS:
        workers = esperar_workers(api, a.espera)
        if workers is None:
            raise SystemExit(f"a API não voltou a ver todos os workers em {a.espera:.0f} s; suba os que caíram e rode de novo")
        if modo != "nenhuma":
            for worker in workers if alvos is None else workers[-alvos:]:
                armar(worker, modo, a.congelar)

        resposta, tempo = contar(api, a.imagem, a.objeto)
        quantidade, tentativas, respondeu = "-", "-", "-"
        aprovado = resposta.status_code == esperado
        if resposta.status_code == 200:
            corpo = resposta.json()
            quantidade = corpo["quantidade"]
            tentativas = " ".join(str(b["tentativas"]) for b in corpo["distribuicao"])
            respondeu = " ".join(b["worker"] for b in corpo["distribuicao"])
            if referencia is None:
                referencia = quantidade
                tempo_sem_falha = tempo
            aprovado = aprovado and quantidade == referencia
        reprovados += 0 if aprovado else 1
        print(f"{nome:42s} {resposta.status_code:4d} {quantidade!s:>4s}  {tentativas:10s}  {respondeu:34s} {tempo:6.1f}s  "
              f"{'ok' if aprovado else 'DIFERENTE DO ESPERADO'}", flush=True)
        if modo == "congelar":
            time.sleep(max(0.0, a.congelar - tempo) + tempo_sem_falha)

    for worker in esperar_workers(api, a.espera) or []:
        armar(worker, "nenhuma", 0)
    print(f"cenários fora do esperado: {reprovados}")
