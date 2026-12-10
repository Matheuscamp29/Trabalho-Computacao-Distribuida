import types
import unittest
from unittest.mock import patch

import requests

from distribuido import failure_detector, logical_clock

WORKER = "http://worker1:8001"


class FailureDetectorTests(unittest.TestCase):
    def setUp(self):
        logical_clock.valor = 0
        failure_detector.falhas.clear()

    def test_worker_desconhecido_comeca_vivo(self):
        self.assertEqual(failure_detector.estado(WORKER), "vivo")

    def test_falhas_seguidas_levam_a_suspeito_e_depois_a_morto(self):
        failure_detector.registrar_falha(WORKER, "teste")
        self.assertEqual(failure_detector.estado(WORKER), "suspeito")

        for _ in range(failure_detector.FALHAS_PARA_MORTO - 1):
            failure_detector.registrar_falha(WORKER, "teste")
        self.assertEqual(failure_detector.estado(WORKER), "morto")

    def test_uma_resposta_devolve_o_worker_a_vivo(self):
        for _ in range(failure_detector.FALHAS_PARA_MORTO):
            failure_detector.registrar_falha(WORKER, "teste")
        failure_detector.registrar_sucesso(WORKER)

        self.assertEqual(failure_detector.estado(WORKER), "vivo")

    def test_so_a_mudanca_de_estado_avanca_o_relogio(self):
        failure_detector.registrar_sucesso(WORKER)
        self.assertEqual(logical_clock.atual(), 0)

        failure_detector.registrar_falha(WORKER, "teste")
        self.assertEqual(logical_clock.atual(), 1)
        failure_detector.registrar_falha(WORKER, "teste")
        self.assertEqual(logical_clock.atual(), 1)
        failure_detector.registrar_falha(WORKER, "teste")
        self.assertEqual(logical_clock.atual(), 2)

    def test_heartbeat_sem_resposta_conta_como_falha(self):
        with patch("distribuido.failure_detector.requests.get", side_effect=requests.ConnectionError("fora do ar")):
            failure_detector.verificar(WORKER)
        self.assertEqual(failure_detector.estado(WORKER), "suspeito")

        with patch("distribuido.failure_detector.requests.get", return_value=types.SimpleNamespace(status_code=503)):
            failure_detector.verificar(WORKER)
        self.assertEqual(failure_detector.falhas[WORKER], 2)

    def test_heartbeat_respondido_zera_as_falhas(self):
        failure_detector.registrar_falha(WORKER, "teste")
        with patch("distribuido.failure_detector.requests.get", return_value=types.SimpleNamespace(status_code=200)):
            failure_detector.verificar(WORKER)

        self.assertEqual(failure_detector.falhas[WORKER], 0)
        self.assertEqual(failure_detector.estado(WORKER), "vivo")


if __name__ == "__main__":
    unittest.main()
