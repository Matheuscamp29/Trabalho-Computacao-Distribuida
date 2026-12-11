import io
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import api
from distribuido import failure_detector


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.cliente = api.app.test_client()
        imagem = Image.new("RGB", (40, 40), "white")
        saida = io.BytesIO()
        imagem.save(saida, format="PNG")
        self.imagem_bytes = saida.getvalue()

    def post(self, rota="/contar", **campos):
        dados = {"imagem": (io.BytesIO(self.imagem_bytes), "foto.png"), **campos}
        return self.cliente.post(rota, data=dados, content_type="multipart/form-data")

    def mascara_falsa(self, imagem, objeto, parametros, worker_urls=None):
        self.workers_usados = worker_urls
        largura, altura = imagem.size
        mascara = np.zeros((altura, largura), dtype=bool)
        mascara[5:15, 5:15] = True
        mascara[25:35, 25:35] = True
        distribuicao = [{"bloco": i, "worker": "worker1", "tentativas": 1, "tempo_ms": 5} for i in range(4)]
        return mascara, distribuicao

    def test_counts_objects_from_workers_mask(self):
        with patch("api.processar_distribuido", side_effect=self.mascara_falsa):
            resposta = self.post(objeto="caixa de leite")
        self.assertEqual(resposta.status_code, 200)
        corpo = resposta.get_json()
        self.assertEqual(corpo["quantidade"], 2)
        self.assertEqual(corpo["objeto_en"], "milk carton")
        self.assertEqual(len(corpo["instancias"]), 2)
        self.assertEqual(corpo["imagem_original"], {"largura": 40, "altura": 40})
        self.assertEqual([b["bloco"] for b in corpo["distribuicao"]], [0, 1, 2, 3])
        self.assertEqual(corpo["distribuicao"][0], {"bloco": 0, "worker": "worker1", "tentativas": 1, "tempo_ms": 5})
        self.assertNotIn("figura_png_base64", corpo)

    def test_figure_route_returns_png(self):
        with patch("api.processar_distribuido", side_effect=self.mascara_falsa):
            resposta = self.post("/contar/figura", objeto="caixa de leite")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.mimetype, "image/png")
        self.assertEqual(resposta.headers["X-Quantidade"], "2")

    def test_missing_object_is_rejected(self):
        resposta = self.post()
        self.assertEqual(resposta.status_code, 400)

    def test_worker_failure_returns_503(self):
        with patch("api.processar_distribuido", side_effect=RuntimeError("Falha ao processar tiles: [1]")):
            resposta = self.post(objeto="garrafa")
        self.assertEqual(resposta.status_code, 503)
        self.assertIn("Falha ao processar tiles", resposta.get_json()["erro"])

    def test_campo_workers_limita_quais_workers_recebem_o_pedido(self):
        with patch("api.processar_distribuido", side_effect=self.mascara_falsa):
            completo = self.post(objeto="caixa de leite")
            reduzido = self.post(objeto="caixa de leite", workers="1")
        self.assertEqual(completo.get_json()["parametros"]["workers"], len(api.WORKER_URLS))
        self.assertEqual(reduzido.status_code, 200)
        self.assertEqual(self.workers_usados, api.WORKER_URLS[:1])

    def test_campo_workers_fora_do_intervalo_e_recusado(self):
        for valor in ("0", str(len(api.WORKER_URLS) + 1)):
            resposta = self.post(objeto="caixa de leite", workers=valor)
            self.assertEqual(resposta.status_code, 400, valor)

    def test_health_mostra_o_estado_que_o_detector_atribui_a_cada_worker(self):
        failure_detector.falhas.clear()
        self.addCleanup(failure_detector.falhas.clear)
        primeiro, segundo = api.WORKER_URLS[0], api.WORKER_URLS[1]

        self.assertEqual(self.cliente.get("/health").get_json()["status"], "ok")

        failure_detector.falhas[segundo] = failure_detector.FALHAS_PARA_MORTO
        corpo = self.cliente.get("/health").get_json()
        self.assertEqual(corpo["status"], "degradado")
        self.assertEqual(corpo["workers"], {primeiro: "vivo", segundo: "morto"})

        failure_detector.falhas[primeiro] = failure_detector.FALHAS_PARA_MORTO
        self.assertEqual(self.cliente.get("/health").get_json()["status"], "indisponivel")


if __name__ == "__main__":
    unittest.main()
