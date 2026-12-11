import contextlib
import io
import threading
import time
import types
import unittest
from unittest.mock import patch

import numpy as np
import requests
from PIL import Image

from distribuido import distributed_manager, failure_detector, logical_clock
from distribuido.distributed_manager import processar_distribuido

WORKERS = ["http://worker1:8001", "http://worker2:8001"]


class DistributedManagerTests(unittest.TestCase):
    def setUp(self):
        logical_clock.valor = 0
        failure_detector.falhas.clear()
        distributed_manager.vagas_ocupadas.clear()
        self.imagem = Image.new("RGB", (4, 4), "white")
        self.chamadas = []
        self.trava = threading.Lock()
        self.defeitos = {}
        self.liberar = threading.Event()
        self.simultaneas = 0
        self.pico = 0
        for nome, valor in (("ESPERA_S", 0), ("LIMITE_POR_WORKER", 4)):
            ajuste = patch.object(distributed_manager, nome, valor)
            ajuste.start()
            self.addCleanup(ajuste.stop)
        self.addCleanup(self.liberar.set)

    def post_falso(self, url, data, files, headers, timeout):
        task_id = headers["X-Task-Id"]
        carimbo = int(headers["X-Lamport-Timestamp"])
        with self.trava:
            self.chamadas.append((url, task_id, carimbo, data["segmentos"]))
            self.simultaneas += 1
            self.pico = max(self.pico, self.simultaneas)
        try:
            return self.responder(url, files, task_id, carimbo)
        finally:
            with self.trava:
                self.simultaneas -= 1

    def responder(self, url, files, task_id, carimbo):
        defeito = next((d for nome, d in self.defeitos.items() if nome in url), None)
        cabecalhos = {"X-Task-Id": task_id, "X-In-Reply-To": str(carimbo), "X-Lamport-Timestamp": str(carimbo + 2),
                      "X-Worker-Id": url.split("//")[1].split(":")[0]}
        if defeito == "conexao":
            raise requests.ConnectionError("conexão recusada")
        if defeito == "erro":
            return types.SimpleNamespace(status_code=500, content=b"", text="erro interno", headers=cabecalhos)
        if defeito == "outro_envio":
            cabecalhos["X-In-Reply-To"] = str(carimbo - 1)
        if defeito == "travar":
            self.liberar.wait(5)
        if defeito == "lento":
            time.sleep(0.05)
        largura, altura = Image.open(io.BytesIO(files["imagem"][1])).size
        conteudo = bytes([1] * (largura * altura))
        if defeito == "cortada":
            conteudo = conteudo[:-1]
        return types.SimpleNamespace(status_code=200, content=conteudo, text="", headers=cabecalhos)

    def processar(self, workers=WORKERS, imagem=None, parametros=None):
        with patch("distribuido.distributed_manager.requests.post", side_effect=self.post_falso):
            return processar_distribuido(imagem or self.imagem, "box", parametros or {}, workers)

    def chamadas_de(self, nome):
        return [c for c in self.chamadas if nome in c[0]]

    def declarar_morto(self, url):
        failure_detector.falhas[url] = failure_detector.FALHAS_PARA_MORTO

    def test_tiles_alternate_between_workers_and_clock_advances(self):
        mascara, distribuicao = self.processar()

        por_indice = sorted(self.chamadas, key=lambda c: int(c[1].rsplit("-", 1)[1]))
        self.assertEqual([c[0] for c in por_indice],
                         [f"{w}/process_tile" for w in (WORKERS[0], WORKERS[1], WORKERS[0], WORKERS[1])])
        self.assertEqual(len({c[1] for c in por_indice}), 4)
        self.assertTrue(all(c[2] > 0 for c in por_indice))
        self.assertGreater(logical_clock.atual(), max(c[2] + 2 for c in por_indice))
        np.testing.assert_array_equal(mascara, np.ones((4, 4), dtype=bool))
        self.assertEqual([b["worker"] for b in distribuicao], ["worker1", "worker2", "worker1", "worker2"])
        self.assertEqual([b["tentativas"] for b in distribuicao], [1, 1, 1, 1])

    def test_segmentos_proporcionais_a_area_do_tile(self):
        self.processar(imagem=Image.new("RGB", (100, 100), "white"), parametros={"segmentos": 600})

        self.assertEqual([c[3] for c in self.chamadas], [216, 216, 216, 216])

    def test_bloco_de_worker_fora_do_ar_e_reenviado_ao_outro(self):
        self.defeitos["worker2"] = "conexao"
        mascara, distribuicao = self.processar()

        np.testing.assert_array_equal(mascara, np.ones((4, 4), dtype=bool))
        self.assertEqual([b["worker"] for b in distribuicao], ["worker1"] * 4)
        self.assertEqual([b["tentativas"] for b in distribuicao], [1, 2, 1, 2])
        self.assertNotEqual(failure_detector.estado(WORKERS[1]), "vivo")

    def test_bloco_com_erro_do_worker_e_reenviado_sem_condenar_o_worker(self):
        self.defeitos["worker2"] = "erro"
        mascara, distribuicao = self.processar()

        np.testing.assert_array_equal(mascara, np.ones((4, 4), dtype=bool))
        self.assertEqual([b["worker"] for b in distribuicao], ["worker1"] * 4)
        self.assertEqual([b["tentativas"] for b in distribuicao], [1, 2, 1, 2])
        self.assertEqual(failure_detector.estado(WORKERS[1]), "vivo")

    def test_resposta_invalida_e_recusada_e_o_bloco_reenviado(self):
        for defeito in ("outro_envio", "cortada"):
            self.defeitos["worker2"] = defeito
            mascara, distribuicao = self.processar()

            np.testing.assert_array_equal(mascara, np.ones((4, 4), dtype=bool))
            self.assertEqual([b["worker"] for b in distribuicao], ["worker1"] * 4, defeito)
            self.assertEqual([b["tentativas"] for b in distribuicao], [1, 2, 1, 2], defeito)

    def test_desiste_depois_do_limite_de_tentativas(self):
        self.defeitos["worker"] = "erro"
        with self.assertRaisesRegex(RuntimeError, "Falha ao processar tiles"):
            self.processar()

        self.assertEqual(len(self.chamadas), 4 * distributed_manager.MAX_TENTATIVAS)

    def test_worker_declarado_morto_nao_recebe_blocos(self):
        self.declarar_morto(WORKERS[1])
        mascara, distribuicao = self.processar()

        np.testing.assert_array_equal(mascara, np.ones((4, 4), dtype=bool))
        self.assertEqual(self.chamadas_de("worker2"), [])
        self.assertEqual([b["worker"] for b in distribuicao], ["worker1"] * 4)
        self.assertEqual([b["tentativas"] for b in distribuicao], [1, 1, 1, 1])

    def test_sem_worker_vivo_falha_sem_enviar_nada(self):
        self.declarar_morto(WORKERS[0])
        self.declarar_morto(WORKERS[1])
        with self.assertRaisesRegex(RuntimeError, "Falha ao processar tiles"):
            self.processar()

        self.assertEqual(self.chamadas, [])

    def test_um_worker_sozinho_atende_tudo_respeitando_o_limite(self):
        self.defeitos["worker1"] = "lento"
        with patch.object(distributed_manager, "LIMITE_POR_WORKER", 2):
            mascara, distribuicao = self.processar([WORKERS[0]])

        np.testing.assert_array_equal(mascara, np.ones((4, 4), dtype=bool))
        self.assertEqual(len(self.chamadas), 4)
        self.assertEqual(self.pico, 2)

    def test_resposta_atrasada_de_worker_dado_como_morto_e_descartada(self):
        self.defeitos["worker2"] = "travar"
        saida = io.StringIO()

        def matar_quando_estiver_ocupado():
            while len(self.chamadas_de("worker2")) < 2:
                time.sleep(0.01)
            self.declarar_morto(WORKERS[1])

        threading.Thread(target=matar_quando_estiver_ocupado, daemon=True).start()
        with contextlib.redirect_stdout(saida):
            mascara, distribuicao = self.processar()
            self.liberar.set()
            limite = time.time() + 5
            while saida.getvalue().count("DISCARD") < 2 and time.time() < limite:
                time.sleep(0.01)

        np.testing.assert_array_equal(mascara, np.ones((4, 4), dtype=bool))
        self.assertEqual([b["worker"] for b in distribuicao], ["worker1"] * 4)
        self.assertEqual([b["tentativas"] for b in distribuicao], [1, 2, 1, 2])
        self.assertEqual(saida.getvalue().count("ABANDON"), 2)
        self.assertEqual(saida.getvalue().count("DISCARD"), 2)

    def test_requires_at_least_one_worker_address(self):
        with patch.object(distributed_manager, "WORKER_URLS", []):
            with self.assertRaises(ValueError):
                processar_distribuido(self.imagem, "box", {})


if __name__ == "__main__":
    unittest.main()
